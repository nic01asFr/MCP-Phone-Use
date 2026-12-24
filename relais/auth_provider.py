"""Authorization Server provider — device-agent, mono-utilisateur.

Adapte le pattern officiel du SDK MCP (examples/servers/simple-auth) a un cas
mono-utilisateur : un seul compte autorise (Nicolas), identifiants via variables
d'environnement, pas de credentials par defaut affiches dans le formulaire.

Ne PAS reutiliser tel quel pour un service multi-utilisateurs.
"""

import html
import os
import secrets
import time
from typing import Any
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

ACCESS_TOKEN_TTL_SECONDS = 3600  # 1h — session de dev active, pas d'acces permanent
REFRESH_TOKEN_TTL_SECONDS = 60 * 60 * 24 * 7  # 7 jours, avec rotation a chaque usage
AUTH_CODE_TTL_SECONDS = 300
LOGIN_REQUEST_TTL_SECONDS = 600
MAX_CLIENTS = 200
DEFAULT_REDIRECT_HOSTS = "claude.ai,claude.com"
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _same_text(a: str, b: str) -> bool:
    """Comparaison a temps constant ; en octets, car compare_digest refuse les accents."""
    return secrets.compare_digest(a.encode(), b.encode())


class DeviceAgentAuthSettings:
    """Identifiants et scope, charges depuis l'environnement (jamais en dur)."""

    def __init__(self) -> None:
        username = os.environ.get("DEVICE_AGENT_USERNAME")
        password = os.environ.get("DEVICE_AGENT_PASSWORD")
        if not username or not password:
            raise RuntimeError(
                "DEVICE_AGENT_USERNAME et DEVICE_AGENT_PASSWORD doivent etre definies "
                "(voir .env.example) — aucun identifiant par defaut n'est fourni."
            )
        self.username = username
        self.password = password
        self.mcp_scope = "device-control"
        # Seuls ces services peuvent recevoir un acces : sans cette liste, un lien
        # piege ferait envoyer le code d'autorisation a n'importe quel site.
        hosts = os.environ.get("DEVICE_AGENT_REDIRECT_HOSTS") or DEFAULT_REDIRECT_HOSTS
        self.redirect_hosts = {h.strip().lower() for h in hosts.split(",") if h.strip()}


class SingleUserOAuthProvider(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    """Authorization Server mono-utilisateur pour device-agent.

    Un seul compte autorise. Authorization Code + PKCE (RFC 7636), audience
    binding RFC 8707 (`resource`). Les jetons issus d'une meme connexion forment
    une famille : revoquer l'un, ou rejouer un jeton de renouvellement deja
    utilise, coupe toute la famille.
    """

    def __init__(self, settings: DeviceAgentAuthSettings, auth_callback_url: str, server_url: str):
        self.settings = settings
        self.auth_callback_url = auth_callback_url
        self.server_url = server_url
        self.clients: dict[str, OAuthClientInformationFull] = {}
        self._registration_timestamps: list[float] = []  # limite globale, protege contre le remplissage memoire via /register (non authentifie par design DCR)
        self.auth_codes: dict[str, AuthorizationCode] = {}
        self.tokens: dict[str, AccessToken] = {}
        self.refresh_tokens: dict[str, RefreshToken] = {}
        self.state_mapping: dict[str, dict[str, Any]] = {}  # identifiant interne -> demande de connexion
        self.families: dict[str, str] = {}                   # jeton ou code -> famille
        self.spent_refresh_tokens: dict[str, float] = {}     # jeton deja utilise -> expiration

    # --- Familles de jetons -------------------------------------------------
    def _revoke_family(self, token: str) -> None:
        family = self.families.get(token)
        if family is None:
            return
        for member in [t for t, f in self.families.items() if f == family]:
            del self.families[member]
            self.tokens.pop(member, None)
            self.refresh_tokens.pop(member, None)
            self.spent_refresh_tokens.pop(member, None)

    def _purge_expired(self) -> None:
        now = time.time()
        self.state_mapping = {k: d for k, d in self.state_mapping.items() if d["expires_at"] > now}
        self.auth_codes = {k: c for k, c in self.auth_codes.items() if c.expires_at > now}
        self.tokens = {k: t for k, t in self.tokens.items() if (t.expires_at or now + 1) > now}
        self.refresh_tokens = {k: t for k, t in self.refresh_tokens.items() if (t.expires_at or now + 1) > now}
        self.spent_refresh_tokens = {k: e for k, e in self.spent_refresh_tokens.items() if e > now}
        alive = self.tokens.keys() | self.refresh_tokens.keys() | self.spent_refresh_tokens.keys()
        self.families = {k: f for k, f in self.families.items() if k in alive}

    def _issue_tokens(self, client_id: str, scopes: list[str], resource: str | None,
                      subject: str | None, family: str) -> OAuthToken:
        self._purge_expired()
        now = int(time.time())
        access, refresh = f"dvc_{secrets.token_hex(32)}", f"dvcr_{secrets.token_hex(32)}"
        self.tokens[access] = AccessToken(
            token=access, client_id=client_id, scopes=scopes,
            expires_at=now + ACCESS_TOKEN_TTL_SECONDS, resource=resource, subject=subject,
        )
        self.refresh_tokens[refresh] = RefreshToken(
            token=refresh, client_id=client_id, scopes=scopes,
            expires_at=now + REFRESH_TOKEN_TTL_SECONDS, resource=resource, subject=subject,
        )
        self.families[access] = self.families[refresh] = family
        return OAuthToken(
            access_token=access, token_type="Bearer", expires_in=ACCESS_TOKEN_TTL_SECONDS,
            scope=" ".join(scopes), refresh_token=refresh,
        )

    # --- Clients ------------------------------------------------------------
    def _redirect_allowed(self, uri: str) -> bool:
        parts = urlsplit(uri)
        if parts.username is not None or parts.password is not None:
            return False
        host = (parts.hostname or "").lower()
        if host in LOOPBACK_HOSTS:
            return parts.scheme in {"http", "https"}
        return parts.scheme == "https" and host in self.settings.redirect_hosts

    def _make_room_for_client(self) -> None:
        if len(self.clients) < MAX_CLIENTS:
            return
        self._purge_expired()
        in_use = {t.client_id for t in self.refresh_tokens.values()}
        # Le plus ancien sans acces d'abord (un dict garde l'ordre d'insertion).
        victim = next((c for c in self.clients if c not in in_use), next(iter(self.clients)))
        del self.clients[victim]

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        return self.clients.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.client_id:
            raise ValueError("No client_id provided")
        # /register est ouvert sans authentification par design (DCR standard) --
        # limite globale simple pour empecher un remplissage memoire illimite,
        # generreuse pour un usage legitime multi-clients.
        now = time.time()
        self._registration_timestamps = [t for t in self._registration_timestamps if now - t < 60]
        if len(self._registration_timestamps) >= 30:
            raise RegistrationError(
                error="invalid_client_metadata",
                error_description="Trop d'enregistrements de client recents, reessaie plus tard.",
            )
        self._registration_timestamps.append(now)
        if not client_info.redirect_uris or not all(
            self._redirect_allowed(str(uri)) for uri in client_info.redirect_uris
        ):
            raise RegistrationError(
                error="invalid_redirect_uri",
                error_description="Adresse de retour non autorisee (voir DEVICE_AGENT_REDIRECT_HOSTS).",
            )
        self._make_room_for_client()
        self.clients[client_info.client_id] = client_info

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        server = self.server_url.rstrip("/")
        if params.resource and params.resource != server and not params.resource.startswith(server + "/"):
            raise AuthorizeError(
                error="invalid_request", error_description="Cette ressource n'est pas servie par ce relais."
            )
        self._purge_expired()
        # L'etat du client n'est jamais affiche ni utilise comme cle : il lui est
        # seulement rendu a la fin. La page ne voit que notre identifiant.
        request_id = secrets.token_urlsafe(24)
        self.state_mapping[request_id] = {
            "client_state": params.state,
            "client_name": client.client_name or "Client sans nom",
            "redirect_uri": str(params.redirect_uri),
            "code_challenge": params.code_challenge,
            "redirect_uri_provided_explicitly": params.redirect_uri_provided_explicitly,
            "client_id": client.client_id,
            "resource": params.resource,  # RFC 8707
            "expires_at": time.time() + LOGIN_REQUEST_TTL_SECONDS,
        }
        return f"{self.auth_callback_url}?state={request_id}"

    def _login_request(self, request_id: str) -> dict[str, Any]:
        request = self.state_mapping.get(request_id)
        if not request or request["expires_at"] < time.time():
            self.state_mapping.pop(request_id, None)
            raise HTTPException(400, "Demande de connexion inconnue ou expiree")
        return request

    async def get_login_page(self, request_id: str) -> HTMLResponse:
        login_request = self._login_request(request_id)
        target = urlsplit(login_request["redirect_uri"])
        client_name = html.escape(login_request["client_name"][:80])
        target_host = html.escape(target.hostname or "")
        page = f"""
        <!DOCTYPE html>
        <html>
        <head>
            <title>MCP Phone Use — connexion</title>
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <link rel="icon" type="image/svg+xml" href="{self.server_url.rstrip('/')}/icon.svg">
            <style>
                * {{ box-sizing: border-box; }}
                body {{
                    font-family: -apple-system, "Segoe UI", Roboto, sans-serif;
                    background: #1C1B1F;
                    color: #E6E1E5;
                    max-width: 380px;
                    margin: 0 auto;
                    padding: 48px 24px;
                }}
                .logo {{
                    width: 64px; height: 64px;
                    border-radius: 50%;
                    background: #4C6EF5;
                    display: flex; align-items: center; justify-content: center;
                    margin: 0 auto 20px;
                }}
                .logo svg {{ width: 28px; height: 28px; }}
                h2 {{ text-align: center; margin: 0 0 4px; font-size: 20px; }}
                .subtitle {{ text-align: center; color: #938F99; font-size: 13px; margin-bottom: 24px; }}
                .hint {{ font-size: 12px; color: #6b6870; margin-bottom: 20px; text-align: center; line-height: 1.5; }}
                .hint code {{ color: #7B9EFF; font-family: monospace; }}
                .form-group {{ margin-bottom: 14px; }}
                label {{ font-size: 12px; color: #938F99; display: block; margin-bottom: 4px; }}
                input {{
                    width: 100%; padding: 12px; box-sizing: border-box;
                    background: transparent; border: 1.5px solid #49454F; border-radius: 8px;
                    color: #E6E1E5; font-size: 15px;
                }}
                input:focus {{ outline: none; border-color: #4C6EF5; }}
                button {{
                    background: #4C6EF5; color: #fff; padding: 13px 16px; border: none;
                    border-radius: 24px; cursor: pointer; width: 100%; font-size: 14px;
                    font-weight: 600; margin-top: 8px;
                }}
            </style>
        </head>
        <body>
            <div class="logo">
                <svg viewBox="0 0 24 24" fill="#fff" fill-rule="evenodd" xmlns="http://www.w3.org/2000/svg">
                    <path d="M15.688 2.343a2.588 2.588 0 0 0 -3.61 0l-9.626 9.44a.863 .863 0 0 1 -1.203 0 .823 .823 0 0 1 0 -1.18l9.626 -9.44a4.313 4.313 0 0 1 6.016 0 4.116 4.116 0 0 1 1.204 3.54 4.3 4.3 0 0 1 3.609 1.18l.05 .05a4.115 4.115 0 0 1 0 5.9l-8.706 8.537a.274 .274 0 0 0 0 .393l1.788 1.754a.823 .823 0 0 1 0 1.18 .863 .863 0 0 1 -1.203 0l-1.788 -1.753a1.92 1.92 0 0 1 0 -2.754l8.706 -8.538a2.47 2.47 0 0 0 0 -3.54l-.05 -.049a2.588 2.588 0 0 0 -3.607 -.003l-7.172 7.034 -.002 .002 -.098 .097a.863 .863 0 0 1 -1.204 0 .823 .823 0 0 1 0 -1.18l7.273 -7.133a2.47 2.47 0 0 0 -.003 -3.537z"/>
                    <path d="M14.485 4.703a.823 .823 0 0 0 0 -1.18 .863 .863 0 0 0 -1.204 0l-7.119 6.982a4.115 4.115 0 0 0 0 5.9 4.314 4.314 0 0 0 6.016 0l7.12 -6.982a.823 .823 0 0 0 0 -1.18 .863 .863 0 0 0 -1.204 0l-7.119 6.982a2.588 2.588 0 0 1 -3.61 0 2.47 2.47 0 0 1 0 -3.54l7.12 -6.982z"/>
                </svg>
            </div>
            <h2>MCP Phone Use</h2>
            <p class="subtitle">Connexion au relais — un seul compte autorise</p>
            <p class="hint">« {client_name} » demande a voir et piloter ton telephone.<br>
            L'acces sera remis a <code>{target_host}</code>.<br>
            Si tu n'as rien demande, ferme cette page.</p>
            <form action="{self.server_url.rstrip('/')}/login/callback" method="post">
                <input type="hidden" name="state" value="{html.escape(request_id)}">
                <div class="form-group">
                    <label>Identifiant</label>
                    <input type="text" name="username" required autofocus>
                </div>
                <div class="form-group">
                    <label>Mot de passe</label>
                    <input type="password" name="password" required>
                </div>
                <button type="submit">Se connecter</button>
            </form>
        </body>
        </html>
        """
        return HTMLResponse(
            content=page,
            headers={
                "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
                "Content-Security-Policy": (
                    "default-src 'none'; style-src 'unsafe-inline'; img-src 'self'; base-uri 'none'; "
                    # L'adresse de retour est contrainte a la liste autorisee ; les
                    # navigateurs appliquent form-action aussi a la redirection finale.
                    f"form-action 'self' {target.scheme}://{target.netloc}; frame-ancestors 'none'"
                ),
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def handle_login_callback(self, request: Request) -> Response:
        form = await request.form()
        username = form.get("username")
        password = form.get("password")
        state = form.get("state")
        if not isinstance(username, str) or not isinstance(password, str) or not isinstance(state, str):
            raise HTTPException(400, "Missing or invalid form fields")
        redirect_uri = await self._handle_credentials(username, password, state)
        return RedirectResponse(url=redirect_uri, status_code=302)

    async def _handle_credentials(self, username: str, password: str, state: str) -> str:
        state_data = self._login_request(state)

        # Les deux comparaisons sont toujours faites, a temps constant.
        valid_username = _same_text(username, self.settings.username)
        valid_password = _same_text(password, self.settings.password)
        if not (valid_username and valid_password):
            raise HTTPException(401, "Invalid credentials")

        redirect_uri = state_data["redirect_uri"]
        new_code = f"dvc_{secrets.token_hex(16)}"
        self.auth_codes[new_code] = AuthorizationCode(
            code=new_code,
            client_id=state_data["client_id"],
            redirect_uri=AnyHttpUrl(redirect_uri),
            redirect_uri_provided_explicitly=state_data["redirect_uri_provided_explicitly"],
            expires_at=time.time() + AUTH_CODE_TTL_SECONDS,
            scopes=[self.settings.mcp_scope],
            code_challenge=state_data["code_challenge"],
            resource=state_data["resource"],
            subject=username,
        )
        del self.state_mapping[state]
        return construct_redirect_uri(redirect_uri, code=new_code, state=state_data["client_state"])

    async def load_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: str
    ) -> AuthorizationCode | None:
        return self.auth_codes.get(authorization_code)

    async def exchange_authorization_code(
        self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode
    ) -> OAuthToken:
        if authorization_code.code not in self.auth_codes:
            raise ValueError("Invalid authorization code")
        if not client.client_id:
            raise ValueError("No client_id provided")

        del self.auth_codes[authorization_code.code]
        return self._issue_tokens(
            client.client_id, authorization_code.scopes, authorization_code.resource,
            authorization_code.subject, family=secrets.token_hex(16),
        )

    async def load_access_token(self, token: str) -> AccessToken | None:
        access_token = self.tokens.get(token)
        if not access_token:
            return None
        if access_token.expires_at and access_token.expires_at < time.time():
            del self.tokens[token]
            return None
        return access_token

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        if refresh_token in self.spent_refresh_tokens:
            # Deja echange : soit vole, soit rejoue. On ne sait pas qui est legitime.
            self._revoke_family(refresh_token)
            return None
        token = self.refresh_tokens.get(refresh_token)
        if not token:
            return None
        if token.expires_at and token.expires_at < time.time():
            del self.refresh_tokens[refresh_token]
            return None
        return token

    async def exchange_refresh_token(
        self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]
    ) -> OAuthToken:
        """Echange un refresh token contre un nouvel access token, avec rotation.

        Rotation : l'ancien refresh token est invalide des l'usage, un nouveau est
        emis. Un jeton rejoue coupe toute la famille (voir load_refresh_token).
        """
        if refresh_token.token not in self.refresh_tokens:
            raise ValueError("Invalid or already-used refresh token")

        spent = self.refresh_tokens.pop(refresh_token.token)
        self.spent_refresh_tokens[spent.token] = float(spent.expires_at or 0)
        return self._issue_tokens(
            spent.client_id, scopes or spent.scopes, spent.resource, spent.subject,
            family=self.families[spent.token],
        )

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        self._revoke_family(token.token)

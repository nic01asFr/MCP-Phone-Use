"""Garanties de securite du relais. Chaque test decrit une attaque qui doit echouer."""

import asyncio
import base64
import hashlib
import logging
import secrets
import time
from urllib.parse import parse_qs, urlparse

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

RETOUR = "http://127.0.0.1:9999/callback"


# --- Aides -----------------------------------------------------------------

def appairer(serveur, client, device_id="android-essai"):
    cle = ec.generate_private_key(ec.SECP256R1())
    publique = cle.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    code = serveur.device_registry.generate_enrollment_code()
    r = client.post("/device/enroll", json={
        "enrollment_code": code, "device_id": device_id,
        "public_key_der_b64": base64.b64encode(publique).decode(),
    })
    assert r.status_code == 200, r.text
    return cle


def ouvrir_session(client, cle, device_id="android-essai"):
    nonce = client.post("/device/challenge", json={"device_id": device_id}).json()["nonce"]
    signature = cle.sign(nonce.encode(), ec.ECDSA(hashes.SHA256()))
    r = client.post("/device/session", json={
        "device_id": device_id, "nonce": nonce,
        "signature_b64": base64.b64encode(signature).decode(),
    })
    assert r.status_code == 200, r.text
    return r.json()["session_token"]


def porteur(jeton):
    return {"Authorization": f"Bearer {jeton}"}


def enregistrer(client, retour=RETOUR, nom="Claude essai"):
    return client.post("/register", json={
        "redirect_uris": [retour], "client_name": nom,
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    })


def demander(client, state="etat-client", nom="Claude essai", **extra):
    """Enregistre un client et ouvre une demande : (client_id, verifieur, adresse de connexion)."""
    client_id = enregistrer(client, nom=nom).json()["client_id"]
    verifieur = secrets.token_urlsafe(48)
    defi = base64.urlsafe_b64encode(hashlib.sha256(verifieur.encode()).digest()).rstrip(b"=").decode()
    r = client.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": RETOUR, "state": state,
        "code_challenge": defi, "code_challenge_method": "S256", **extra,
    })
    return client_id, verifieur, r.headers["location"]


def etat_de(adresse):
    return parse_qs(urlparse(adresse).query)["state"][0]


def se_connecter(client, adresse, mot_de_passe="phrase-de-test", **kw):
    return client.post("/login/callback", data={
        "username": "essai", "password": mot_de_passe, "state": etat_de(adresse),
    }, **kw)


def jetons(client):
    client_id, verifieur, adresse = demander(client)
    code = parse_qs(urlparse(se_connecter(client, adresse).headers["location"]).query)["code"][0]
    r = client.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": RETOUR,
        "client_id": client_id, "code_verifier": verifieur,
    })
    assert r.status_code == 200, r.text
    return client_id, r.json()


def renouveler(client, client_id, jeton):
    return client.post("/token", data={
        "grant_type": "refresh_token", "refresh_token": jeton, "client_id": client_id,
    })


# --- Canal du telephone ----------------------------------------------------

def test_lire_les_commandes_exige_la_session(serveur, client):
    appairer(serveur, client)
    serveur.command_bus.queue_command("android-essai", "type_text", {"text": "secret"})
    for entetes in ({}, porteur("faux")):
        r = client.post("/device/commands/poll", json={"device_id": "android-essai"}, headers=entetes)
        assert r.status_code == 401
        assert "secret" not in r.text


def test_repondre_exige_la_session(serveur, client):
    commande = serveur.command_bus.queue_command("android-essai", "dump_ui", {})
    r = client.post("/device/commands/result", json={"command_id": commande, "result": {"ok": True}})
    assert r.status_code == 401
    assert commande not in serveur.command_bus.results


def test_le_telephone_connecte_recoit_et_repond(serveur, client):
    cle = appairer(serveur, client)
    jeton = ouvrir_session(client, cle)
    commande = serveur.command_bus.queue_command("android-essai", "dump_ui", {})
    recues = client.post("/device/commands/poll", json={}, headers=porteur(jeton)).json()["commands"]
    assert [c["id"] for c in recues] == [commande]
    r = client.post("/device/commands/result", headers=porteur(jeton),
                    json={"command_id": commande, "result": {"ok": True}})
    assert r.json() == {"ok": True}


def test_un_appareil_ne_repond_pas_pour_un_autre(serveur, client):
    cle = appairer(serveur, client)
    jeton = ouvrir_session(client, cle)
    commande = serveur.command_bus.queue_command("autre-appareil", "dump_ui", {})
    r = client.post("/device/commands/result", headers=porteur(jeton),
                    json={"command_id": commande, "result": {"ok": True}})
    assert r.json() == {"ok": False}


def test_une_session_expiree_ne_recoit_plus_rien(serveur, client):
    cle = appairer(serveur, client)
    jeton = ouvrir_session(client, cle)
    serveur.device_registry.sessions[jeton].expires_at = time.time() - 1
    assert client.post("/device/commands/poll", json={}, headers=porteur(jeton)).status_code == 401


def test_une_commande_sans_reponse_ne_part_pas_plus_tard(serveur):
    bus = serveur.command_bus

    async def scenario():
        commande = bus.queue_command("a", "tap", {"x": 1, "y": 1})
        assert await bus.wait_for_result(commande, timeout=0.01) is None

    asyncio.run(scenario())
    assert bus.poll_and_clear("a") == []


def test_la_deconnexion_vide_les_commandes_en_attente(serveur, client):
    cle = appairer(serveur, client)
    jeton = ouvrir_session(client, cle)
    serveur.command_bus.queue_command("android-essai", "tap", {"x": 1, "y": 1})
    client.post("/device/disconnect", json={"session_token": jeton})
    assert serveur.command_bus.poll_and_clear("android-essai") == []


def test_un_nouvel_appareil_retire_l_ancien(serveur, client):
    ancienne = appairer(serveur, client, "ancien")
    jeton = ouvrir_session(client, ancienne, "ancien")
    appairer(serveur, client, "nouveau")
    assert list(serveur.device_registry.devices) == ["nouveau"]
    assert client.post("/device/commands/poll", json={}, headers=porteur(jeton)).status_code == 401


def test_les_signatures_fausses_sont_limitees(serveur, client):
    appairer(serveur, client)
    codes = [client.post("/device/session", json={
        "device_id": "android-essai", "nonce": "x", "signature_b64": "eA=="}).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_un_corps_trop_gros_est_refuse(client):
    r = client.post("/device/challenge", json={"device_id": "a" * 100_000})
    assert r.status_code == 413


def test_un_rapport_de_panne_ne_forge_pas_de_ligne_de_journal(client, caplog):
    with caplog.at_level(logging.INFO):
        client.post("/device/crash", json={"device_id": "a\nFAUX", "stack_trace": "b\nFAUX JOURNAL"})
    assert all("\nFAUX" not in m for m in caplog.messages)


# --- Page de connexion -----------------------------------------------------

def test_la_page_n_injecte_pas_l_etat_recu(client):
    r = client.get("/login", params={"state": '"><script>alert(1)</script>'})
    assert r.status_code == 400
    assert "<script>" not in r.text


def test_l_etat_du_client_n_atteint_pas_la_page_et_lui_revient_intact(client):
    piege = '"><script>alert(1)</script>'
    _, _, adresse = demander(client, state=piege)
    assert "<script>" not in client.get(adresse).text
    retour = se_connecter(client, adresse).headers["location"]
    assert parse_qs(urlparse(retour).query)["state"] == [piege]


def test_la_page_nomme_le_client_et_sa_destination_sans_les_injecter(client):
    _, _, adresse = demander(client, nom="<b>Claude</b>")
    page = client.get(adresse).text
    assert "&lt;b&gt;Claude&lt;/b&gt;" in page and "<b>Claude</b>" not in page
    assert "127.0.0.1" in page


def test_la_page_interdit_scripts_et_cadres(client):
    _, _, adresse = demander(client)
    entetes = client.get(adresse).headers
    assert "default-src 'none'" in entetes["content-security-policy"]
    assert "frame-ancestors 'none'" in entetes["content-security-policy"]
    assert entetes["cache-control"] == "no-store"


@pytest.mark.parametrize("retour", [
    "https://attaquant.example/cb", "https://claude.ai.attaquant.example/cb", "http://claude.ai/cb",
    "https://claude.ai@attaquant.example/cb",
])
def test_un_client_ne_peut_pas_renvoyer_ailleurs(client, retour):
    assert enregistrer(client, retour).status_code == 400


@pytest.mark.parametrize("retour", [
    "https://claude.ai/api/mcp/auth_callback", "https://claude.com/api/mcp/auth_callback",
    "http://localhost:4321/callback",
])
def test_les_clients_claude_restent_acceptes(client, retour):
    assert enregistrer(client, retour).status_code == 201


def test_une_demande_de_connexion_expire(serveur, client):
    _, _, adresse = demander(client)
    for demande in serveur.oauth_provider.state_mapping.values():
        demande["expires_at"] = time.time() - 1
    assert se_connecter(client, adresse).status_code == 400


def test_un_jeton_pour_un_autre_service_est_refuse(client):
    _, _, adresse = demander(client, resource="http://localhost:8000.attaquant.example/")
    assert "error=" in adresse and "code=" not in adresse


def test_un_identifiant_accentue_est_refuse_proprement(client):
    _, _, adresse = demander(client)
    assert se_connecter(client, adresse, "clé").status_code == 401


def test_le_blocage_suit_l_adresse_reelle_derriere_le_proxy(serveur, client, monkeypatch):
    monkeypatch.setattr(serveur, "TRUST_PROXY", True)
    _, _, adresse = demander(client)
    # Le premier element est ecrit par l'attaquant, le dernier par notre proxy.
    for i in range(5):
        r = se_connecter(client, adresse, "faux", headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.9"})
        assert r.status_code == 401
    assert se_connecter(client, adresse, "faux", headers={"X-Forwarded-For": "203.0.113.9"}).status_code == 429
    assert se_connecter(client, adresse, headers={"X-Forwarded-For": "198.51.100.7"}).status_code == 302


def test_sans_proxy_declare_l_en_tete_est_ignore(serveur, client):
    _, _, adresse = demander(client)
    codes = [se_connecter(client, adresse, "faux", headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code
             for i in range(6)]
    assert codes == [401] * 5 + [429]


# --- Jetons d'acces --------------------------------------------------------

def test_un_jeton_de_renouvellement_rejoue_coupe_tout(serveur, client):
    client_id, premier = jetons(client)
    second = renouveler(client, client_id, premier["refresh_token"]).json()
    assert renouveler(client, client_id, premier["refresh_token"]).status_code == 400
    assert renouveler(client, client_id, second["refresh_token"]).status_code == 400
    assert asyncio.run(serveur.oauth_provider.load_access_token(second["access_token"])) is None


def test_la_revocation_coupe_acces_et_renouvellement(serveur, client):
    client_id, recus = jetons(client)
    r = client.post("/revoke", data={"token": recus["access_token"], "client_id": client_id, "client_secret": ""})
    assert r.status_code == 200, r.text
    assert asyncio.run(serveur.oauth_provider.load_access_token(recus["access_token"])) is None
    assert renouveler(client, client_id, recus["refresh_token"]).status_code == 400


def test_les_clients_enregistres_ne_s_accumulent_pas(serveur):
    from mcp.shared.auth import OAuthClientInformationFull

    fournisseur = serveur.oauth_provider

    async def remplir():
        for i in range(400):
            fournisseur._registration_timestamps.clear()
            await fournisseur.register_client(
                OAuthClientInformationFull(client_id=f"c{i}", redirect_uris=[RETOUR]))

    asyncio.run(remplir())
    assert len(fournisseur.clients) <= 200
    assert "c399" in fournisseur.clients


# --- Outils ----------------------------------------------------------------

def test_le_journal_dit_l_action_sans_son_contenu(serveur, client, caplog):
    cle = appairer(serveur, client)
    ouvrir_session(client, cle)

    async def pas_de_reponse(command_id, timeout=8.0):
        return {"ok": True}

    serveur.command_bus.wait_for_result = pas_de_reponse
    with caplog.at_level(logging.INFO):
        asyncio.run(serveur.device_action(None, "type_text", text="mot-tres-prive"))
    assert any("type_text" in m for m in caplog.messages)
    assert "mot-tres-prive" not in caplog.text


@pytest.mark.parametrize("touche", ["notifications", "split_screen", None])
def test_seules_les_touches_annoncees_passent(serveur, client, touche):
    cle = appairer(serveur, client)
    ouvrir_session(client, cle)
    assert "error" in asyncio.run(serveur.device_action(None, "key", key=touche))
    assert serveur.command_bus.poll_and_clear("android-essai") == []


@pytest.mark.parametrize("route", ["enroll", "challenge", "session", "disconnect", "revoke"])
def test_une_valeur_d_un_type_inattendu_est_refusee_proprement(client, route):
    corps = {c: ["x"] for c in ("enrollment_code", "device_id", "public_key_der_b64", "nonce",
                                "signature_b64", "session_token")}
    assert client.post(f"/device/{route}", json=corps).status_code == 400

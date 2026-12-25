# Security

This document honestly describes MCP Phone Use's security model — what's tested and confirmed, and what remains a knowingly accepted limitation. The code is public: this project's security relies on the robustness of the model and the secrecy of the keys, never on the secrecy of the design itself.

## Security model

**Double lock** — no control tool (`get_ui_tree`, `device_action`, `get_screen`) responds unless both conditions are met simultaneously:
1. A valid OAuth 2.1/PKCE session on the MCP client side
2. The Android app actively connected on the phone's side (recent challenge-response, not expired)

**After enrollment, no shared secret is ever retransmitted.** The server only knows the device's *public* key; every connection proves possession of the private key (stored in the Android Keystore, non-exportable) by signing a single-use nonce.

**Every phone exchange is authenticated.** Reading commands and returning a result both require the session opened by the phone's key. It lasts 30 minutes at most, and only a tap on "Connect", on the phone, opens another one. The "Cut" button in the notification ends it immediately.

**A command never runs late**: it disappears when the tool that issued it stops waiting, or when the session ends.

**Protected screens on the phone**: no reading, no image and no gesture while a bank, a messaging app, a password manager, the settings, the notification shade or this app itself is visible. The Android app enforces this, so it holds even if the relay is compromised. Password fields are masked and cannot be filled remotely.

**Explicit sign-in**: the page names the client and the service that will receive access; only the services in `DEVICE_AGENT_REDIRECT_HOSTS` are accepted. Replaying a refresh token cuts every access issued from the same sign-in.

**A log without content**: the action, the client and the outcome, never the typed text or the screen.

**Sensitive comparisons run in constant time** (password) — no information leak through response-time measurement.

## What has been actively tested, not just assumed

- Resistance to a real brute-force attack (fast, repeated attempts) on entry points with a guessable secret
- TLS configuration: protocol version, cipher strength, certificate validity and issuer, rejection of outdated protocols, HTTP → HTTPS redirect
- Behavior against deliberately malformed or oversized inputs (no error-trace leak, no exploitable crash)
- Resistance to memory exhaustion through entry points that are unauthenticated by nature (OAuth client registration)
- Real distinction between a light disconnect and a device revocation (tested separately, confirmed distinct behaviors)

## Known, accepted limitations

- **Single-user design**: one account, no multi-factor authentication. Suited to a personal, self-hosted use, not to a service shared between several people as-is.
- **Only the pairing is kept on disk**, when `DEVICE_AGENT_STATE_FILE` is set: the phone's identifier and public key. Whoever can write this file can have another phone accepted. Sessions, tokens and codes stay in memory: a restart wipes them. Full revocation in case of doubt: delete this file, then restart the relay.
- **A newly enrolled device replaces the previous one**: the old key and session are removed, and the relay logs it. No notification is sent.
- **The list of protected screens is not exhaustive**: it relies on app names. An unknown bank remains visible. A heads-up message blocks the screen while it is shown, provided Android reports it as a system window.
- **A website opened in the browser is not protected**, even a bank's.
- **The relay sees what passes through it**: encrypted with HTTPS on the network, not end to end. No screen content or command is written to disk.
- **App signing**: distributed APKs are debug-signed. A production signature is the responsibility of whoever deploys their own instance (see `CONTRIBUTING.md`).

## Reporting a vulnerability

Personal project, no dedicated security team: open an issue on the repo, or contact the maintainer directly via their GitHub profile for any sensitive report before public disclosure.

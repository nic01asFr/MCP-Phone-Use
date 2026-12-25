"""L'appairage survit a un redemarrage du relais, jamais les sessions ni un appareil retire."""

import importlib
import json
import sys
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from test_securite import appairer, ouvrir_session, porteur


@pytest.fixture
def fichier(tmp_path, monkeypatch):
    chemin = tmp_path / "etat" / "appareil.json"
    monkeypatch.setenv("DEVICE_AGENT_STATE_FILE", str(chemin))
    return chemin


def demarrer():
    """Un processus neuf : seul le fichier d'etat relie deux demarrages."""
    sys.modules.pop("server", None)
    serveur = importlib.import_module("server")
    client = TestClient(
        serveur.mcp.streamable_http_app(), base_url="http://localhost:8000", raise_server_exceptions=False
    )
    return serveur, client


def defi(client, device_id="android-essai"):
    return client.post("/device/challenge", json={"device_id": device_id}).status_code


def test_l_appairage_survit_au_redemarrage(fichier):
    cle = appairer(*demarrer())
    _, client = demarrer()
    assert ouvrir_session(client, cle)


def test_une_session_ne_survit_pas_au_redemarrage(fichier):
    serveur, client = demarrer()
    jeton = ouvrir_session(client, appairer(serveur, client))
    _, client = demarrer()
    r = client.post("/device/commands/poll", json={}, headers=porteur(jeton))
    assert r.status_code == 401


def test_le_fichier_ne_contient_que_la_cle_publique(fichier):
    serveur, client = demarrer()
    jeton = ouvrir_session(client, appairer(serveur, client))
    contenu = fichier.read_text(encoding="utf-8")
    assert set(json.loads(contenu)) == {"device_id", "public_key_der_b64"}
    assert jeton not in contenu


def test_un_appareil_retire_ne_revient_pas(fichier):
    serveur, client = demarrer()
    jeton = ouvrir_session(client, appairer(serveur, client))
    assert client.post("/device/revoke", json={"session_token": jeton}).json()["revoked"] is True
    assert not fichier.exists()
    _, client = demarrer()
    assert defi(client) == 404


def test_un_appareil_remplace_ne_revient_pas(fichier):
    serveur, client = demarrer()
    appairer(serveur, client, "ancien")
    appairer(serveur, client, "nouveau")
    _, client = demarrer()
    assert defi(client, "ancien") == 404
    assert defi(client, "nouveau") == 200


@pytest.mark.parametrize("contenu", [
    "", "{", "[]", "null", '{"device_id": "android-essai"}',
    '{"device_id": "android-essai", "public_key_der_b64": "AAAA"}',
    '{"device_id": 3, "public_key_der_b64": "AAAA"}', "[" * 100_000,
])
def test_un_fichier_abime_n_ouvre_rien(fichier, contenu):
    fichier.parent.mkdir()
    fichier.write_text(contenu, encoding="utf-8")
    serveur, client = demarrer()
    assert defi(client) == 404
    appairer(serveur, client)
    assert defi(client) == 200


def test_disque_plein_l_ancien_appareil_ne_revient_pas(fichier, monkeypatch):
    serveur, client = demarrer()
    appairer(serveur, client, "ancien")

    def disque_plein(*a, **kw):
        raise OSError("disque plein")

    with monkeypatch.context() as m:
        m.setattr("device_registry.os.replace", disque_plein)
        appairer(serveur, client, "nouveau")
        assert defi(client, "nouveau") == 200
    _, client = demarrer()
    assert defi(client, "ancien") == 404


def test_un_retrait_impossible_a_enregistrer_est_signale(fichier, monkeypatch):
    serveur, client = demarrer()
    jeton = ouvrir_session(client, appairer(serveur, client))

    def refuse(*a, **kw):
        raise PermissionError("lecture seule")

    monkeypatch.setattr(Path, "unlink", refuse)
    r = client.post("/device/revoke", json={"session_token": jeton})
    assert r.status_code == 500
    assert defi(client) == 404
    assert client.post("/device/commands/poll", json={}, headers=porteur(jeton)).status_code == 401


def test_sans_fichier_declare_rien_n_est_garde(tmp_path, monkeypatch):
    monkeypatch.delenv("DEVICE_AGENT_STATE_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    appairer(*demarrer())
    assert list(tmp_path.iterdir()) == []
    _, client = demarrer()
    assert defi(client) == 404

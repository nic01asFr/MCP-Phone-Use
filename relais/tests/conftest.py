import importlib
import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("DEVICE_AGENT_USERNAME", "essai")
os.environ.setdefault("DEVICE_AGENT_PASSWORD", "phrase-de-test")
os.environ.setdefault("DEVICE_AGENT_SERVER_URL", "http://localhost:8000")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def serveur():
    """Un relais neuf par test : tout son etat vit dans le module."""
    sys.modules.pop("server", None)
    return importlib.import_module("server")


@pytest.fixture
def client(serveur):
    from starlette.testclient import TestClient

    return TestClient(
        serveur.mcp.streamable_http_app(),
        base_url="http://localhost:8000",
        follow_redirects=False,
    )

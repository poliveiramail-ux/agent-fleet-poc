import pytest


@pytest.fixture(autouse=True)
def _registo_local(monkeypatch):
    """Os testes automáticos usam o registo local (registry/app.py), sem nuvem."""
    monkeypatch.setenv("FLEET_REGISTRY", "local")

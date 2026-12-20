import pytest


@pytest.fixture(autouse=True)
def _registo_local(monkeypatch):
    """Os testes automáticos usam o registo local (registry/app.py), sem nuvem."""
    monkeypatch.setenv("FLEET_REGISTRY", "local")


@pytest.fixture(autouse=True)
def _cache_do_registo_limpa():
    """A cache do Agent Registry (fleet/agent_registry.py) não passa de um teste para outro."""
    from fleet import agent_registry

    agent_registry.limpar_cache()
    yield
    agent_registry.limpar_cache()


@pytest.fixture(autouse=True)
def _cache_de_ficheiros_limpa():
    """A cache das definições (fleet/cache_ficheiros.py) não passa de um teste para outro."""
    from fleet import cache_ficheiros

    cache_ficheiros.limpar()
    yield
    cache_ficheiros.limpar()

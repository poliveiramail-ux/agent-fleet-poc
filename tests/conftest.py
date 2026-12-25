import pytest


@pytest.fixture(autouse=True)
def _chave(monkeypatch):
    """Sem isto, um teste sem FLEET_HOME criava o ficheiro da chave na pasta do repositório."""
    monkeypatch.setenv("FLEET_A2A_KEY", "chave-de-teste")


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


@pytest.fixture(autouse=True)
def _sem_sobreposicoes(monkeypatch):
    """A comparação dos cartões é feita por um modelo: aqui não encontra nada (ver tests/test_sobreposicao.py)."""
    import json

    from fleet import sobreposicao as s

    async def pedir(instrucao, texto, esquema, modelo):
        if esquema is s.Contradicoes:
            return s.Contradicoes(contradicoes=[])
        if esquema is s.Dependencia:
            return s.Dependencia(depende=False, vai_acabar=False)
        return s.Comparacoes(comparacoes=[
            s.Comparacao(numero=c["number"], relacao=s.NADA) for c in json.loads(texto)["existing"]])

    s.limpar_cache()
    monkeypatch.setattr(s, "_pedir_ao_modelo", pedir)

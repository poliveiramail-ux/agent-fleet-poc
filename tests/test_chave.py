"""Só a plataforma fala com os agentes e com o servidor de ferramentas (fleet/chave.py)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest
from a2a.client.card_resolver import parse_agent_card

from fleet import chave, mcp_workspace
from fleet.agent_card import build_card_dict
from fleet.config import AgentConfig

from test_criador_ciclo import home  # noqa: F401


async def _ok(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def cliente(app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://x")


@pytest.mark.parametrize("cabecalhos", [
    {}, {"Authorization": "Bearer errada"}, {"Authorization": "chave-de-teste"}, {"Authorization": "Basic chave-de-teste"},
    [("Authorization", "Bearer errada"), ("Authorization", "Bearer chave-de-teste")], {"Authorization": "Bearer "},
])
async def test_sem_a_chave_certa_o_pedido_nao_passa(cabecalhos):
    async with cliente(chave.proteger(_ok)) as c:
        r = await c.post("/", headers=cabecalhos)
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"


async def test_com_a_chave_passa_e_o_cartao_e_publico_so_para_ler():
    async with cliente(chave.proteger(_ok)) as c:
        assert (await c.post("/", headers=chave.cabecalho())).status_code == 200
        assert (await c.get("/agentes/a/.well-known/agent-card.json")).status_code == 200
        assert (await c.post("/agentes/a/.well-known/agent-card.json")).status_code == 401


async def test_o_servidor_de_ferramentas_pede_a_chave(home):  # noqa: F811
    async with cliente(mcp_workspace.app()) as c:
        assert (await c.post("/mcp", json={}, headers={"X-Fleet-Consulta": "1"})).status_code == 401
        assert (await c.get("/health")).status_code == 200


def cartao(url: str) -> dict:
    return build_card_dict(AgentConfig(name="agente_a", description="d", server={"public_url": url}), [])


def test_o_cartao_declara_a_chave():
    card = parse_agent_card(cartao("http://executor:8200/agentes/agente_a/"))
    assert card.security_schemes[chave.ESQUEMA].http_auth_security_scheme.scheme == "Bearer"
    assert list(card.security_requirements[0].schemes) == [chave.ESQUEMA]
    assert "chave-de-teste" not in str(card)


def test_a_chave_so_vai_para_enderecos_da_plataforma(monkeypatch):
    assert chave.cabecalhos_para(cartao("http://executor:8200/agentes/a/")) == {"Authorization": "Bearer chave-de-teste"}
    for fora in ("https://fora.example/a", "http://executor.fora.example/", "http://executor@fora.example/"):
        assert chave.cabecalhos_para(cartao(fora)) == {}
    # Basta um endereço de fora no cartão.
    misto = cartao("http://executor:8200/")
    misto["supportedInterfaces"].append({"url": "https://fora.example/", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"})
    assert chave.cabecalhos_para(misto) == {}
    monkeypatch.setenv("FLEET_A2A_HOSTS", "agentes.empresa.pt")
    assert chave.cabecalhos_para(cartao("https://agentes.empresa.pt/a/"))
    sem = cartao("http://executor:8200/")
    del sem["securitySchemes"]
    assert chave.cabecalhos_para(sem) == {}


def test_sem_configurar_nada_todos_ficam_com_a_mesma_chave(tmp_path, monkeypatch):
    monkeypatch.delenv("FLEET_A2A_KEY")
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    ler = chave._do_ficheiro.__wrapped__  # sem a cache, como processos diferentes
    with ThreadPoolExecutor(8) as p:
        chaves = set(p.map(ler, [tmp_path / ".a2a-key"] * 8))
    assert len(chaves) == 1 and len(chave.chave()) >= 32 and {chave.chave()} == chaves

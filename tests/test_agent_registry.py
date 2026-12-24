"""Ligação ao Google Agent Registry, contra um Agent Registry falso em memória."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest

from fleet import agent_card, agent_registry, registry_client
from fleet.catalogo import STAGE_PRODUCAO, STAGE_TESTE


class FakeRegistry:
    def __init__(self):
        self.services: dict[str, dict[str, Any]] = {}
        self.calls: list[tuple[str, str]] = []
        self.enderecos_unicos = False  # como o verdadeiro

    async def request(self, method: str, path: str, params=None, json=None) -> httpx.Response:
        self.calls.append((method, path))
        req = httpx.Request(method, f"{agent_registry.API}/{path}")
        m = re.fullmatch(r"projects/p/locations/global/services(?:/([^/]+))?", path)
        if m:
            sid = m.group(1) or (params or {}).get("serviceId")
            if method == "GET":
                if sid not in self.services:
                    return httpx.Response(404, request=req)
                return httpx.Response(200, json=self.services[sid], request=req)
            if method in ("POST", "PATCH"):
                url = json["agentSpec"]["content"]["supportedInterfaces"][0]["url"] if self.enderecos_unicos else ""
                if url and any(s != sid and x["agentSpec"]["content"]["supportedInterfaces"][0]["url"] == url for s, x in self.services.items()):
                    erro = {"message": f"Interface URL '{url}' is already in use by another service."}
                    return httpx.Response(200, json={"name": "op", "done": True, "error": erro}, request=req)
                self.services[sid] = {"name": f"{path}/{sid}", **json}
                return httpx.Response(200, json={"name": "op", "done": True}, request=req)
            if method == "DELETE":
                self.services.pop(sid, None)
                return httpx.Response(200, json={"done": True}, request=req)
        if path == "projects/p/locations/global/agents:search":
            terms = [t.rstrip("*") for t in (json.get("searchString") or "").split(" OR ") if t]
            agents = []
            for svc in self.services.values():
                card = svc["agentSpec"]["content"]
                text = str(card).lower()
                if not terms or any(t in text for t in terms):
                    agents.append({"name": svc["name"], "card": {"type": "A2A_AGENT_CARD", "content": card}})
            return httpx.Response(200, json={"agents": agents}, request=req)
        return httpx.Response(400, request=req)


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setenv("FLEET_REGISTRY", "agent_registry")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")
    monkeypatch.delenv("AGENT_REGISTRY_PROJECT", raising=False)
    monkeypatch.delenv("AGENT_REGISTRY_LOCATION", raising=False)
    reg = FakeRegistry()
    monkeypatch.setattr(agent_registry, "_request", reg.request)
    return reg


def card(name: str, desc: str, tags: list[str], url: str = "http://agentes:8101/") -> dict[str, Any]:
    return {
        "name": name,
        "description": desc,
        "version": "0.1.0",
        "supportedInterfaces": [{"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}],
        "skills": [{"id": name, "name": name, "description": desc, "tags": tags}],
    }


def test_service_ids():
    assert agent_registry.service_id("duvidas_codigo_trabalho") == "duvidas-codigo-trabalho"
    assert agent_registry.service_id("rh", STAGE_TESTE) == "teste-rh"
    assert agent_registry.service_id("rh") == "rh-agt"


def test_search_string_accents():
    s = agent_registry.search_string("pedidos de férias")
    assert "férias*" in s and "ferias*" in s and "pedidos" not in s


async def test_producao_nao_ve_copias_de_teste(fake):
    ferias = card("pedidos_ferias", "Marca férias", ["férias"])
    await registry_client.register(ferias, stage=STAGE_PRODUCAO)
    await registry_client.register(card("pedidos_ferias", "Marca férias v2", ["férias"], "http://portal:8101/"), stage=STAGE_TESTE)
    await registry_client.register(card("codigo", "Código do trabalho", ["lei"]), stage=STAGE_TESTE)
    assert set(fake.services) == {"pedidos-ferias", "teste-pedidos-ferias", "teste-codigo"}

    prod = await registry_client.search("férias", "producao")
    assert [r["card"]["description"] for r in prod] == ["Marca férias"]

    teste = await registry_client.search("férias", "teste,producao")
    assert [r["card"]["description"] for r in teste] == ["Marca férias v2"]
    assert agent_registry.TAG_TESTE not in teste[0]["card"]["skills"][0]["tags"]

    assert await registry_client.get_card("codigo", "producao") is None
    got = await registry_client.get_card("codigo", "teste,producao")
    assert got["skills"][0]["tags"] == ["lei"]


async def test_registo_so_escreve_quando_muda_e_retira(fake):
    c = card("codigo", "Código do trabalho", ["lei"])
    assert await registry_client.register(c)
    assert await registry_client.register(c)
    escritas = [m for m, _ in fake.calls if m in ("POST", "PATCH")]
    assert escritas == ["POST"]
    c2 = card("codigo", "Código do trabalho, artigos", ["lei"])
    assert await registry_client.register(c2)
    assert [m for m, _ in fake.calls if m in ("POST", "PATCH")] == ["POST", "PATCH"]
    await registry_client.unregister("codigo")
    assert fake.services == {}


async def test_duas_copias_de_teste_que_trocam_de_endereco(fake):
    fake.enderecos_unicos = True
    um, dois = "http://portal:8101/", "http://portal:8103/"
    for nome, url in (("rececao", um), ("principal", dois)):
        assert await registry_client.register(card(nome, "x", ["y"], url), stage=STAGE_TESTE)
    # Depois de um reinício, cada uma precisa do endereço que está no registo em nome da outra.
    assert await registry_client.register(card("rececao", "x", ["y"], dois), stage=STAGE_TESTE)
    assert set(fake.services) == {"teste-rececao"}  # quem chamasse o principal chegava à receção
    assert await registry_client.register(card("principal", "x", ["y"], um), stage=STAGE_TESTE)
    assert set(fake.services) == {"teste-rececao", "teste-principal"}

    # Em produção não se tira ninguém: outro agente pode estar mesmo a usar o endereço.
    assert await registry_client.register(card("saldos", "x", ["y"], "http://executor/"))
    assert not await registry_client.register(card("outro", "x", ["y"], "http://executor/"))
    assert not await registry_client.register(card("teste", "x", ["y"], "http://executor/"), stage=STAGE_TESTE)
    assert "saldos" in fake.services


def test_cartao_mostra_a_area_e_nao_o_email():
    from fleet.agent_card import build_card_dict
    from fleet.config import parse_config

    base = "name: rh_teste\ndescription: x\n"
    com_area = parse_config(base + "owner: Ana Silva <ana@exemplo.pt>\narea: RH\n")
    assert build_card_dict(com_area, [])["provider"]["organization"] == "RH"
    sem_area = parse_config(base + "owner: Ana Silva (ana@exemplo.pt)\n")
    assert build_card_dict(sem_area, [])["provider"]["organization"] == "Ana Silva"
    so_email = parse_config(base + "owner: ana@exemplo.pt\n")
    assert "provider" not in build_card_dict(so_email, [])


async def test_servidor_mcp_envia_a_lista_de_ferramentas_como_objeto(monkeypatch):
    """mcpServerSpec.content é um Struct: o Agent Registry recusa-o em texto (400)."""
    import json

    import httpx

    from fleet import agent_registry

    pedidos = []

    async def fake_request(method, path, **kw):
        pedidos.append((method, kw.get("json")))
        if method == "GET":
            return httpx.Response(404, request=httpx.Request("GET", "http://x"))
        return httpx.Response(200, json={"done": True}, request=httpx.Request(method, "http://x"))

    monkeypatch.setattr(agent_registry, "_request", fake_request)
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "p")
    spec = {"tools": [{"name": "ler_ferias", "description": "Lê"}]}
    assert await agent_registry.register_mcp_server("fleet-workspace", "http://mcp:8300/mcp", "d", json.dumps(spec))
    body = pedidos[-1][1]
    assert body["mcpServerSpec"] == {"type": "TOOL_SPEC", "content": spec}


async def test_cache_de_cartoes_e_pesquisas(fake):
    """Cada chamada ao Agent Registry custa ~1 s: repetir a mesma pergunta não volta lá."""
    await registry_client.register(card("ferias", "Pedidos de férias", ["ferias"]))
    fake.calls.clear()
    for _ in range(3):
        assert (await registry_client.get_card("ferias"))["name"] == "ferias"
        assert [e["card"]["name"] for e in await registry_client.search("férias")] == ["ferias"]
    assert len(fake.calls) == 2  # um GET e uma pesquisa

    # Um registo neste processo limpa a cache: a alteração vê-se logo.
    await registry_client.register(card("ferias", "Pedidos e saldos de férias", ["ferias"]))
    assert (await registry_client.get_card("ferias"))["description"] == "Pedidos e saldos de férias"
    await registry_client.unregister("ferias")
    assert await registry_client.get_card("ferias") is None


async def test_cache_desligada(fake, monkeypatch):
    monkeypatch.setenv("FLEET_REGISTRY_CACHE_SECONDS", "0")
    await registry_client.register(card("ferias", "Pedidos de férias", ["ferias"]))
    fake.calls.clear()
    await registry_client.get_card("ferias")
    await registry_client.get_card("ferias")
    assert len(fake.calls) == 2


async def test_o_nome_do_agente_nao_conta_na_pesquisa(fake):
    """O Agent Registry também encontra pelo nome; só fica quem faz o que se pede."""
    agent_registry.limpar_cache()
    await registry_client.register(card("ferias_viagens", "Reserva autocarros", ["viagens de grupo"]))
    await registry_client.register(card("agente_x", "Consulta saldos", ["saldo de férias"]))
    achados = await registry_client.search("férias")
    assert [e["card"]["name"] for e in achados] == ["agente_x"] and achados[0]["score"] == 1
    assert len(await registry_client.search("")) == 2  # sem palavras, a lista toda


def test_a_primeira_skill_do_cartao_e_o_proprio_agente():
    c = card("ferias", "Consulta saldos", ["saldo"])
    c["skills"].append({"id": "ferias.marcar-dias", "name": "marcar-dias", "description": "Marca", "tags": ["fleet-interno"]})
    assert agent_card.apresentacao(c) == ["Consulta saldos", "Consulta saldos", "saldo", "marcar-dias", "Marca"]


def test_primeiros_pedidos_em_paralelo_levam_todos_um_token(monkeypatch):
    """Ao arrancar, vários cartões são lidos ao mesmo tempo: nenhum pedido pode sair sem token (401)."""
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    import google.auth

    criadas = []
    todas = threading.Barrier(3)

    class Credenciais:
        quota_project_id = "p"
        token = None

        @property
        def valid(self):
            return self.token is not None

        def refresh(self, _request):
            time.sleep(0.2)
            self.token = "token"

    def default(scopes=None):
        ordem = len(criadas)
        criadas.append(1)
        time.sleep(0.03 * ordem)  # sem o cadeado, uma credencial nova substitui a que já tinha token
        return Credenciais(), "p"

    monkeypatch.setattr(google.auth, "default", default)
    monkeypatch.setattr(agent_registry, "_creds", None)

    def pedir(_):
        todas.wait()
        return agent_registry._headers_sync()["Authorization"]

    with ThreadPoolExecutor(3) as ex:
        assert list(ex.map(pedir, range(3))) == ["Bearer token"] * 3
    assert len(criadas) == 1

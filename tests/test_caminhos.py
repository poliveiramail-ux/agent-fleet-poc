"""Descoberta dinâmica: um caminho só se guarda depois de um pedido concreto o descobrir,
usa-se nos seguintes sem pesquisar, e deixa de valer quando o outro agente deixa de servir."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import AsyncGenerator

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types

from fleet import a2a_tools, cache_ficheiros, caminhos, ciclo, registry_client


def card(nome="saldos_ferias", descricao="Saldos de férias", tags=("férias",), url="http://b/"):
    return {"name": nome, "description": descricao, "supportedInterfaces": [{"url": url}],
            "skills": [{"id": nome, "name": nome, "description": descricao, "tags": list(tags)}]}


@pytest.fixture
def rede(tmp_path, monkeypatch):
    """Registo e chamadas A2A falsos; o resto (ficheiros, estado, decisões) é o real."""
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    cache_ficheiros.limpar()
    d = tmp_path / "agents" / "frota"
    d.mkdir(parents=True)
    (d / "agent.yaml").write_text(yaml.safe_dump({"name": "frota", "description": "Combustível", "owner": "Pedro"}))
    r = SimpleNamespace(cards={"saldos_ferias": card()}, pesquisas=[], enviados=[], falha=None)

    async def search(q, stages):
        r.pesquisas.append(q)
        return [{"card": c} for c in r.cards.values()]

    async def get_card(nome, stages):
        return r.cards.get(nome)

    async def enviar(card_json, request):
        r.enviados.append(dict(request.metadata))
        if r.falha:
            raise r.falha
        return "22 dias", "ctx"

    monkeypatch.setattr(registry_client, "search", search)
    monkeypatch.setattr(registry_client, "get_card", get_card)
    monkeypatch.setattr(a2a_tools, "enviar", enviar)
    yield r
    cache_ficheiros.limpar()


def pedido(n: int, cadeia: str = "") -> SimpleNamespace:
    rc = SimpleNamespace(custom_metadata={"a2a_metadata": {"cadeia": cadeia}} if cadeia else {})
    return SimpleNamespace(state={}, invocation_id=f"inv-{n}", agent_name="frota", run_config=rc)


async def descobrir(n=1, stage="producao"):
    find, call, _ = a2a_tools.make_a2a_tools(stage)
    ctx = pedido(n)
    assert (await find("Saldo de Férias", ctx))["agents"][0]["name"] == "saldos_ferias"
    assert caminhos.referencias("frota", stage) == []  # pesquisar não chega
    assert (await call("saldos_ferias", "saldo?", ctx))["status"] == "ok"


async def test_so_guarda_depois_de_um_pedido_descobrir_e_responder(rede):
    assert caminhos.instrucao("frota", "producao") == ""
    # Saber o nome não chega: sem o ter encontrado pelo cartão, não o chama.
    _, call, _ = a2a_tools.make_a2a_tools()
    r = await call("saldos_ferias", "saldo?", pedido(0))
    assert r["status"] == "error" and "find_agents" in r["error"] and rede.enviados == []
    assert caminhos.referencias("frota", "producao") == []

    await descobrir()
    [ref] = caminhos.referencias("frota", "producao")
    assert ref["agente"] == "saldos_ferias" and ref["temas"] == ["saldo de férias"]
    assert "saldos_ferias" in caminhos.instrucao("frota", "producao")
    # No pedido seguinte chama logo, sem pesquisar.
    rede.pesquisas.clear()
    assert (await call("saldos_ferias", "saldo?", pedido(2)))["status"] == "ok"
    assert rede.pesquisas == []


async def test_teste_nao_passa_para_producao(rede):
    await descobrir(stage="teste")
    assert caminhos.referencias("frota", "teste") and not caminhos.referencias("frota", "producao")


async def test_uma_chamada_que_falha_nao_guarda_e_evita_o_agente_neste_pedido(rede):
    rede.falha = RuntimeError("em baixo")
    find, call, _ = a2a_tools.make_a2a_tools()
    ctx = pedido(1)
    await find("férias", ctx)
    r = await call("saldos_ferias", "saldo?", ctx)
    assert r["status"] == "error" and "find_agents" in r["error"]
    assert caminhos.referencias("frota", "producao") == []
    assert (await find("férias", ctx))["agents"] == []


@pytest.mark.parametrize("motivo", ["apagado", "falha", "mudou", "outra_area"])
async def test_referencia_invalida_e_esquecida_e_volta_a_pesquisar(rede, motivo):
    await descobrir()
    if motivo == "apagado":
        rede.cards.clear()
    elif motivo == "falha":
        rede.falha = RuntimeError("em baixo")
    elif motivo == "mudou":
        rede.cards["saldos_ferias"] = card(descricao="Só feriados")
    else:
        c = card(tags=("férias", "fleet-interno"))
        rede.cards["saldos_ferias"] = {**c, "provider": {"organization": "Outra"}}
    _, call, _ = a2a_tools.make_a2a_tools()
    r = await call("saldos_ferias", "saldo?", pedido(2))
    assert r["status"] == "error" and "find_agents" in r["error"]
    assert caminhos.referencias("frota", "producao") == []
    if motivo == "mudou":  # continua a poder ser o certo: descobre-se outra vez
        await descobrir(3)
        assert len(caminhos.referencias("frota", "producao")) == 1


async def test_mudar_so_o_endereco_nao_invalida(rede):
    await descobrir()
    rede.cards["saldos_ferias"] = card(url="http://outro/")
    _, call, _ = a2a_tools.make_a2a_tools()
    assert (await call("saldos_ferias", "saldo?", pedido(2)))["status"] == "ok"


async def test_agente_diz_que_o_assunto_nao_e_dele(rede):
    await descobrir()
    find, _, forget = a2a_tools.make_a2a_tools()
    ctx = pedido(2)
    await forget("saldos_ferias", "não trata disso", ctx)
    assert caminhos.referencias("frota", "producao") == []
    assert (await find("férias", ctx))["agents"] == []


async def test_dono_escolhe_preferencial_ou_pesquisar_sempre(rede):
    await descobrir()
    frota = ciclo.Componente(ciclo.AGENTE, "frota")
    with pytest.raises(PermissionError):
        frota.decidir_caminho("saldos_ferias", "preferencial", "Marta")
    versao = frota.versao()
    frota.decidir_caminho("saldos_ferias", "preferencial", "Pedro")
    assert frota.versao() == versao  # decidir não obriga a testar outra vez
    _, call, forget = a2a_tools.make_a2a_tools()

    # Preferencial: resiste a uma falha, a mudanças e ao forget_agent; não ao desaparecimento.
    rede.falha = RuntimeError("em baixo")
    assert (await call("saldos_ferias", "x", pedido(2)))["status"] == "error"
    rede.falha = None
    rede.cards["saldos_ferias"] = card(descricao="Outra descrição")
    assert (await call("saldos_ferias", "x", pedido(3)))["status"] == "ok"
    await forget("saldos_ferias", "x", pedido(4))
    assert "(preferred)" in caminhos.instrucao("frota", "producao")
    rede.cards.clear()
    assert (await call("saldos_ferias", "x", pedido(5)))["status"] == "error"
    assert caminhos.referencias("frota", "producao") == []

    # Pesquisar sempre: nunca mais se guarda.
    rede.cards["saldos_ferias"] = card()
    frota.decidir_caminho("saldos_ferias", "nao", "Pedro")
    find, call, _ = a2a_tools.make_a2a_tools()
    ctx = pedido(6)
    await find("férias", ctx)
    assert (await call("saldos_ferias", "x", ctx))["status"] == "ok"
    assert caminhos.referencias("frota", "producao") == []


async def test_um_pedido_nao_volta_a_quem_ja_o_tem(rede):
    find, call, _ = a2a_tools.make_a2a_tools()
    ctx = pedido(1, cadeia="rececao_chat,saldos_ferias")
    assert (await find("férias", ctx))["agents"] == []
    assert "already has this request" in (await call("saldos_ferias", "x", ctx))["error"]
    rede.cards["outro"] = card("outro")
    await find("férias", ctx)
    assert (await call("outro", "x", ctx))["status"] == "ok"
    assert rede.enviados[-1]["cadeia"] == "rececao_chat,saldos_ferias,frota"


async def test_ficheiro_estragado_so_obriga_a_pesquisar(rede, tmp_path):
    await descobrir()
    (tmp_path / "caminhos" / "producao" / "frota.json").write_text("{")
    cache_ficheiros.limpar()
    assert caminhos.referencias("frota", "producao") == []
    await descobrir(2)
    assert json.loads((tmp_path / "caminhos" / "producao" / "frota.json").read_text())["saldos_ferias"]


async def test_portal_mostra_e_decide(rede):
    from fleet.portal import create_app
    from fleet.relacoes_mapa import mapa

    await descobrir()
    c = TestClient(create_app(SimpleNamespace(registry_url="", instancias={}, erros={})))
    [x] = c.get("/api/componente/agente/frota").json()["caminhos"]
    assert x["para"] == "saldos_ferias" and x["fases"] == ["producao"] and x["decisao"] == ""
    assert c.post("/api/caminhos/frota", json={"para": "inventado", "decisao": "preferencial", "por": "Pedro"}).status_code == 404
    assert c.post("/api/caminhos/frota", json={"para": "saldos_ferias", "decisao": "preferencial", "por": "Rui"}).status_code == 409
    r = c.post("/api/caminhos/frota", json={"para": "saldos_ferias", "decisao": "preferencial", "por": "Pedro"})
    assert r.json()["caminhos"][0]["decisao"] == "preferencial"
    assert any("In production, frota called saldos_ferias" in f for f in mapa(ciclo.Componente(ciclo.AGENTE, "frota"))["resumo"])


# --- ponta a ponta: agentes ADK a sério, por A2A, com um modelo falso ---------------------------
class ModeloA(BaseLlm):
    """Segue as instruções: se já conhece quem ajuda chama-o; se não, ou se falhou, pesquisa."""

    model: str = "falso"

    async def generate_content_async(self, req: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        fr = [p.function_response for p in req.contents[-1].parts if p.function_response]
        nome, args, texto = "find_agents", {"capability": "currency"}, None
        if fr and fr[0].name == "call_agent":
            if fr[0].response["status"] == "ok":
                texto = fr[0].response["response"]
        elif fr:
            ags = [a["name"] for a in fr[0].response["agents"]]
            if ags:
                nome, args = "call_agent", {"agent_name": ags[0], "message": "x"}
            else:
                texto = "ninguém trata disso"
        elif "- agente_b" in str(req.config.system_instruction):
            nome, args = "call_agent", {"agent_name": "agente_b", "message": "x"}
        part = types.Part(text=texto) if texto else types.Part(function_call=types.FunctionCall(name=nome, args=args))
        yield LlmResponse(content=types.Content(role="model", parts=[part]))


class ModeloQueFalha(BaseLlm):
    model: str = "falso-f"

    async def generate_content_async(self, req: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        raise RuntimeError("sem modelo")
        yield


async def test_ponta_a_ponta(tmp_path, monkeypatch):
    from fleet import FleetAgent
    from fleet.plataforma import conversar
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from registry import app as registo
    from test_end_to_end import AnswerModel, free_port, make_agent, serve

    pr, pb = free_port(), free_port()
    monkeypatch.setenv("FLEET_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("FLEET_REGISTRY_URL", f"http://127.0.0.1:{pr}")
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    cache_ficheiros.limpar()
    registo._agents.clear()
    servidores = [serve(registo.app, pr)]
    b = FleetAgent(make_agent(tmp_path, "agente_b", pb, ["skill-exemplo"]), model=AnswerModel())
    servidores.append(serve(b.a2a_app(register=False), pb))
    url = f"http://127.0.0.1:{pr}/agents"
    httpx.post(url, json=b.card_dict, params={"stage": "producao"}).raise_for_status()
    a = FleetAgent(make_agent(tmp_path, "agente_a", free_port(), []), model=ModeloA())
    runner = Runner(app_name="a", agent=a.agent, session_service=InMemorySessionService())

    async def pergunta():
        r = await conversar(runner, "câmbio?", None, "portal")
        return r["resposta"], [f["nome"] for f in r["ferramentas"]]

    try:
        assert await pergunta() == ("São horas de testar.", ["find_agents", "call_agent"])
        assert await pergunta() == ("São horas de testar.", ["call_agent"])  # caminho guardado
        b.agent.model = ModeloQueFalha()  # responde por A2A, mas o pedido fica em falha
        texto, usadas = await pergunta()
        assert usadas[:2] == ["call_agent", "find_agents"] and texto == "ninguém trata disso"
        assert caminhos.referencias("agente_a", "producao") == []
        b.agent.model = AnswerModel()
        assert await pergunta() == ("São horas de testar.", ["find_agents", "call_agent"])
        httpx.delete(f"{url}/agente_b", params={"stage": "producao"}).raise_for_status()
        assert await pergunta() == ("ninguém trata disso", ["call_agent", "find_agents"])
        assert caminhos.referencias("agente_a", "producao") == []
    finally:
        for s in reversed(servidores):
            s.should_exit = True
            s.thread.join(timeout=10)
        registo._agents.clear()
        cache_ficheiros.limpar()


async def test_uma_referencia_de_nascenca_vale_entre_areas_e_depois_segue_as_mesmas_regras(rede):
    interno = {**card(tags=("férias", "fleet-interno")), "provider": {"organization": "Outra"}}
    rede.cards["saldos_ferias"] = interno
    _, call, _ = a2a_tools.make_a2a_tools("teste")
    assert (await call("saldos_ferias", "saldo?", pedido(1)))["status"] == "error"  # de outra área, não se vê
    caminhos.nascer("frota", "teste", "admissao", {"saldos_ferias": ["Abrir saldo"]})
    assert (await call("saldos_ferias", "saldo?", pedido(2)))["status"] == "ok" and rede.pesquisas == []
    # A partir da primeira resposta é como as descobertas: se o outro mudar, esquece e procura.
    rede.cards["saldos_ferias"] = {**interno, "description": "Só feriados"}
    r = await call("saldos_ferias", "saldo?", pedido(3))
    assert r["status"] == "error" and "has changed" in r["error"]
    assert caminhos.referencias("frota", "teste") == []

"""O principal entrega as respostas dos outros agentes tal como vieram, sem as reescrever."""

from __future__ import annotations

import yaml
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService

from fleet import a2a_tools
from fleet.builder import FleetAgent
from fleet.plataforma import conversar

from test_caminhos import card, rede  # noqa: F401
from test_criador_ciclo import _call, _text

RESPOSTAS = {"saldos_ferias": "Tem 4 dias.", "principal_juridico": "Até 30 de abril, por acordo.\n\n**English**\nUntil 30 April, by agreement."}


class Passa(BaseLlm):
    """Procura, chama os agentes de `chamar` (em paralelo), entrega os de `entregar` e, se ainda for chamado, resume mal."""

    model: str = "passa"
    chamar: list[str] = []
    entregar: list[str] = []
    pedidos: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.pedidos.append(llm_request)
        feitas = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        if not feitas:
            yield _call("find_agents", {"capability": "férias"})
        elif feitas[0].name == "find_agents":
            r = _call("call_agent", {"agent_name": self.chamar[0], "message": "?"})
            for n in self.chamar[1:]:
                r.content.parts += _call("call_agent", {"agent_name": n, "message": "?"}).content.parts
            yield r
        elif feitas[0].name == "call_agent":
            yield _call("entregar_respostas", {"agentes": self.entregar})
        else:
            yield _text(f"Resumo. {feitas[0].response.get('error', '')}")


async def pedir(rede, monkeypatch, tmp_path, chamar, entregar):  # noqa: F811
    async def enviar(card_json, request):
        return RESPOSTAS[card_json["name"]], "ctx"

    monkeypatch.setattr(a2a_tools, "enviar", enviar)
    rede.cards = {n: {**card(), "name": n, "provider": {"organization": a}}
                  for n, a in (("saldos_ferias", "Férias"), ("principal_juridico", "Jurídico"))}
    d = tmp_path / "agents" / "principal_ferias"
    d.mkdir(parents=True)
    (d / "agent.yaml").write_text(yaml.safe_dump({
        "name": "principal_ferias", "description": "Férias", "area": "Férias", "papel": "principal", "can_call_agents": True}))
    modelo = Passa(chamar=chamar, entregar=entregar, pedidos=[])
    agente = FleetAgent(d, model=modelo)
    runner = Runner(app_name="t", agent=agente.agent, session_service=InMemorySessionService())
    r = await conversar(runner, "pergunta", "s", "a2a")
    return r, modelo, runner


async def test_a_resposta_de_um_agente_vai_palavra_por_palavra(rede, monkeypatch, tmp_path):  # noqa: F811
    r, modelo, runner = await pedir(rede, monkeypatch, tmp_path, ["principal_juridico"], ["principal_juridico"])
    assert r["resposta"] == RESPOSTAS["principal_juridico"]
    assert len(modelo.pedidos) == 3  # procurar, chamar, entregar: o modelo não volta a escrever
    # O pedido seguinte da mesma conversa começa de novo.
    r = await conversar(runner, "outra", "s", "a2a")
    assert len(modelo.pedidos) == 6 and r["resposta"] == RESPOSTAS["principal_juridico"]


async def test_varias_respostas_vao_cada_uma_com_a_sua_area(rede, monkeypatch, tmp_path):  # noqa: F811
    os_dois = ["saldos_ferias", "principal_juridico"]
    r, *_ = await pedir(rede, monkeypatch, tmp_path, os_dois, os_dois)
    assert r["resposta"] == f"**Férias**\n\n{RESPOSTAS['saldos_ferias']}\n\n**Jurídico**\n\n{RESPOSTAS['principal_juridico']}"


async def test_nao_se_entrega_o_que_ninguem_respondeu(rede, monkeypatch, tmp_path):  # noqa: F811
    r, *_ = await pedir(rede, monkeypatch, tmp_path, ["saldos_ferias"], ["saldos_ferias", "principal_juridico"])
    assert r["resposta"] == "Resumo. No answer from principal_juridico in this request: call them first."


def test_nao_se_entrega_com_partes_por_responder():
    from types import SimpleNamespace

    ctx = SimpleNamespace(invocation_id="i", state={})
    a2a_tools.guardar_resposta(ctx, "saldos_ferias", "Férias", "Tem 4 dias. O resto não é comigo.")
    r = a2a_tools.entregar_respostas(["saldos_ferias"], ctx, ["passar dias para o ano seguinte"])
    assert r["status"] == "error" and "passar dias" in r["error"] and not a2a_tools.resposta_a_entregar(ctx)
    assert a2a_tools.entregar_respostas(["saldos_ferias"], ctx, [])["status"] == "ok"


def _ctx():
    from types import SimpleNamespace

    return SimpleNamespace(invocation_id="i", state={})


def test_quantas_areas_e_especialistas_forem_precisos():
    ctx = _ctx()
    for de, area in (("saldos", "Férias"), ("marcacoes", "Férias"), ("p_juridico", "Jurídico"), ("p_salarios", "Salários")):
        a2a_tools.guardar_resposta(ctx, de, area, f"resposta de {de}")
    assert a2a_tools.entregar_respostas(["saldos", "p_juridico", "marcacoes", "p_salarios"], ctx, [])["status"] == "ok"
    assert a2a_tools.resposta_a_entregar(ctx) == (
        "**Férias**\n\nresposta de saldos\n\nresposta de marcacoes\n\n**Jurídico**\n\nresposta de p_juridico"
        "\n\n**Salários**\n\nresposta de p_salarios")
    # Dois especialistas da mesma área: não é preciso título.
    assert a2a_tools.entregar_respostas(["saldos", "marcacoes"], ctx, [])["status"] == "ok"
    assert a2a_tools.resposta_a_entregar(ctx) == "resposta de saldos\n\nresposta de marcacoes"


def test_duas_respostas_do_mesmo_agente_nao_se_apagam():
    ctx = _ctx()
    a2a_tools.guardar_resposta(ctx, "p_juridico", "Jurídico", "Sobre férias.")
    a2a_tools.guardar_resposta(ctx, "p_juridico", "Jurídico", "Sobre férias.")
    assert a2a_tools.entregar_respostas(["p_juridico"], ctx)["status"] == "ok"  # iguais: conta uma vez
    a2a_tools.guardar_resposta(ctx, "p_juridico", "Jurídico", "Sobre faltas.")
    r = a2a_tools.entregar_respostas(["p_juridico"], ctx)
    assert r["status"] == "error" and "more than once" in r["error"]


async def test_a_rececao_nao_esconde_uma_area_que_falhou(monkeypatch):
    from fleet import chat

    async def areas_em_producao():
        return [{"area": a, "principal": a, "trata": [], "palavras_chave": []} for a in ("Férias", "Salários")]

    async def get_card(nome, stage):
        return {**card(), "name": nome}

    async def enviar(card_json, request):
        if card_json["name"] == "Salários":
            raise RuntimeError("em baixo")
        return "Tem 4 dias.", "ctx"

    monkeypatch.setattr(chat, "areas_em_producao", areas_em_producao)
    monkeypatch.setattr(chat.registry_client, "get_card", get_card)
    monkeypatch.setattr(chat, "enviar", enviar)
    c, ctx = chat.Chat(model=RececaoQueResume()), _ctx()
    perguntar, entregar = c._ferramenta_perguntar(), c._ferramenta_entregar()
    for area in ("Salários", "Férias"):
        await perguntar(area, "?", ctx)
    r = entregar(["Férias", "Salários"], ctx, [])
    assert r["status"] == "error" and "Salários" in r["error"]


def test_o_que_um_especialista_nao_cobre_nao_chega_a_pessoa():
    texto, falta = a2a_tools.separar_por_cobrir("Tem 4 dias.\n\n**NOT COVERED: passar dias para o ano seguinte**\nNOT COVERED: subsídio\n")
    assert texto == "Tem 4 dias." and falta == ["passar dias para o ano seguinte", "subsídio"]
    assert a2a_tools.separar_por_cobrir("Tem 4 dias.") == ("Tem 4 dias.", [])
    ctx = _ctx()
    a2a_tools.guardar_resposta(ctx, "saldos", "Férias", texto, falta)
    r = a2a_tools.entregar_respostas(["saldos"], ctx, [])
    assert r["status"] == "error" and "subsídio" in r["error"]
    a2a_tools.guardar_resposta(ctx, "p_juridico", "Jurídico", "Até 30 de abril.")
    assert a2a_tools.entregar_respostas(["saldos", "p_juridico"], ctx, [])["status"] == "ok"
    assert "NOT COVERED" not in a2a_tools.resposta_a_entregar(ctx)


async def test_o_principal_recebe_a_parte_o_que_falta(rede, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setitem(RESPOSTAS, "saldos_ferias", "Tem 4 dias.\nNOT COVERED: a lei")
    r, modelo, _ = await pedir(rede, monkeypatch, tmp_path, ["saldos_ferias"], ["saldos_ferias"])
    chamada = [p.function_response for p in modelo.pedidos[2].contents[-1].parts if p.function_response][0].response
    assert chamada["response"] == "Tem 4 dias." and chamada["not_covered"] == ["a lei"]
    assert r["resposta"].startswith("Resumo. Not finished")  # sem ninguém que trate da lei, não se entrega assim


def test_so_um_especialista_a_quem_se_reparte_o_pedido_recebe_essa_regra(tmp_path):
    from types import SimpleNamespace

    from fleet.builder import REPARTE_INSTRUCTION

    def regras(papel, meta):
        d = tmp_path / f"{papel}{len(meta)}"
        d.mkdir()
        (d / "agent.yaml").write_text(yaml.safe_dump({"name": "agente", "description": "x", "area": "Férias", "papel": papel}))
        postas = []
        pedido = SimpleNamespace(append_instructions=postas.extend)
        ctx = SimpleNamespace(run_config=SimpleNamespace(custom_metadata={"a2a_metadata": meta}), state={}, invocation_id="i")
        FleetAgent(d, model=Passa()).agent.before_model_callback(ctx, pedido)
        return postas

    assert REPARTE_INSTRUCTION in regras("especialista", {"reparte": "1"})
    assert REPARTE_INSTRUCTION not in regras("especialista", {})
    assert REPARTE_INSTRUCTION not in regras("principal", {"reparte": "1"})


async def test_a_rececao_pergunta_a_uma_area_de_cada_vez_e_leva_a_mensagem_original(monkeypatch):
    import asyncio

    from google.genai import types

    from fleet import chat

    enviados = []

    async def areas_em_producao():
        return [{"area": a, "principal": a, "trata": [], "palavras_chave": []} for a in ("Férias", "Jurídico")]

    async def get_card(nome, stage):
        return {**card(), "name": nome}

    async def enviar(card_json, request):
        enviados.append((card_json["name"], request.message.parts[0].text))
        return "Tem 4 dias.", "ctx"

    monkeypatch.setattr(chat, "areas_em_producao", areas_em_producao)
    monkeypatch.setattr(chat.registry_client, "get_card", get_card)
    monkeypatch.setattr(chat, "enviar", enviar)
    c, ctx = chat.Chat(model=RececaoQueResume()), _ctx()
    ctx.user_content = types.Content(role="user", parts=[types.Part(text="Quantos dias tenho e posso guardá-los?")])
    perguntar, entregar = c._ferramenta_perguntar(), c._ferramenta_entregar()
    a, b = await asyncio.gather(perguntar("Férias", "saldo", ctx), perguntar("Jurídico", "guardar dias", ctx))
    assert a["status"] == "ok" and b["status"] == "error" and [n for n, _ in enviados] == ["Férias"]
    assert "Quantos dias tenho e posso guardá-los?" in enviados[0][1]
    # Se falta mesmo uma parte, a receção pode então perguntar à outra área.
    assert entregar(["Férias"], ctx, ["guardar dias"])["status"] == "error"
    assert (await perguntar("Jurídico", "guardar dias", ctx))["status"] == "ok"


class RececaoQueResume(BaseLlm):
    """A receção pergunta à área e entrega; se ainda for chamada depois disso, resume mal."""

    model: str = "rececao"

    async def generate_content_async(self, llm_request, stream=False):
        feitas = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        if not feitas:
            yield _call("perguntar_area", {"area": "Jurídico", "pedido": "?"})
        elif feitas[0].name == "perguntar_area":
            # Também a área que o principal já consultou por si: não se lhe volta a perguntar.
            yield _call("entregar_resposta", {"areas": ["Jurídico", "Férias"]})
        else:
            yield _text("Resumo.")


async def test_a_rececao_do_chat_entrega_a_resposta_da_area_palavra_por_palavra(monkeypatch, tmp_path):
    from fleet import chat

    async def areas_em_producao():
        return [{"area": "Jurídico", "principal": "principal_juridico", "trata": [], "palavras_chave": []}]

    async def get_card(nome, stage):
        return {**card(), "name": nome}

    async def enviar(card_json, request):
        return RESPOSTAS[card_json["name"]], "ctx"

    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setattr(chat, "areas_em_producao", areas_em_producao)
    monkeypatch.setattr(chat.registry_client, "get_card", get_card)
    monkeypatch.setattr(chat, "enviar", enviar)
    r = await chat.Chat(model=RececaoQueResume()).pedido("ana@empresa.pt", "Ana", "pergunta", "c1")
    assert r["resposta"] == RESPOSTAS["principal_juridico"] and r["areas"] == ["Jurídico"]

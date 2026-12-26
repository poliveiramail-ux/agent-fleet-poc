"""O principal entrega as respostas dos outros agentes tal como vieram, sem as reescrever."""

from __future__ import annotations

import yaml
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService

from fleet import a2a_tools
from fleet.agent_card import TAG_PRINCIPAL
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


def _meta(request):
    from google.protobuf.json_format import MessageToDict

    return MessageToDict(request).get("metadata") or MessageToDict(request.message).get("metadata") or {}


async def pedir(rede, monkeypatch, tmp_path, chamar, entregar):  # noqa: F811
    async def enviar(card_json, request):
        rede.enviado = request.message.parts[0].text
        rede.partes = {**getattr(rede, "partes", {}), card_json["name"]: _meta(request).get("parte", "")}
        return RESPOSTAS[card_json["name"]], "ctx"

    monkeypatch.setattr(a2a_tools, "enviar", enviar)
    rede.cards = {n: {**card(), "name": n, "provider": {"organization": a}}
                  for n, a in (("saldos_ferias", "Férias"), ("principal_juridico", "Jurídico"))}
    juridico = rede.cards["principal_juridico"]
    juridico["skills"] = [{**juridico["skills"][0], "tags": [TAG_PRINCIPAL]}]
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
    assert not a2a_tools.partes_a_escolher(ctx)
    # Diferentes: vão as duas como vieram, e a revisão escolhe as que chegam. Reescritas, a lei saía mudada.
    assert a2a_tools.entregar_respostas(["p_juridico"], ctx)["status"] == "ok"
    assert a2a_tools.resposta_a_entregar(ctx) == "Sobre férias.\n\nSobre faltas."
    assert a2a_tools.partes_a_escolher(ctx) == [{"area": "Jurídico", "textos": ["Sobre férias.", "Sobre faltas."]}]


def test_o_que_um_especialista_nao_cobre_nao_chega_a_pessoa():
    texto, falta = a2a_tools.separar_por_cobrir("Tem 4 dias.\n\n**NOT COVERED: passar dias para o ano seguinte**\nNOT COVERED: subsídio\n")
    assert texto == "Tem 4 dias." and falta == ["passar dias para o ano seguinte", "subsídio"]
    assert a2a_tools.separar_por_cobrir("Tem 4 dias.") == ("Tem 4 dias.", [])
    for nada in ("none", "nenhuma parte", "nenhuma parte do pedido ficou fora do meu âmbito.",
                 "none of the parts of this request fall outside my job", "nothing; the whole question is about holidays.",
                 "none. The whole request is about holidays.", "none identified; the whole question is about holidays."):
        assert a2a_tools.separar_por_cobrir(f"Tem 4 dias.\nNOT COVERED: {nada}") == ("Tem 4 dias.", [])
    for parte in ("no pay for days left", "nothing about the salary date, which is outside my area",
                  "nada sobre o portátil: está fora da minha área", "nenhuma parte ficou fora, exceto a data do salário"):
        assert a2a_tools.separar_por_cobrir(f"Tem 4.\nNOT COVERED: {parte}")[1] == [parte]
    ctx = _ctx()
    a2a_tools.guardar_resposta(ctx, "saldos", "Férias", texto, falta)
    r = a2a_tools.entregar_respostas(["saldos"], ctx, [])
    assert r["status"] == "error" and "subsídio" in r["error"]
    a2a_tools.guardar_resposta(ctx, "p_juridico", "Jurídico", "Até 30 de abril.")
    assert a2a_tools.entregar_respostas(["saldos", "p_juridico"], ctx, [])["status"] == "ok"
    assert "NOT COVERED" not in a2a_tools.resposta_a_entregar(ctx)


async def test_o_principal_recebe_a_parte_o_que_falta(rede, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setitem(RESPOSTAS, "saldos_ferias", "Tem 4 dias.\nRESULT: DONE\nNOT COVERED: a lei")
    r, modelo, _ = await pedir(rede, monkeypatch, tmp_path, ["saldos_ferias"], ["saldos_ferias"])
    assert a2a_tools.REPARTE_NOTA in rede.enviado
    chamada = [p.function_response for p in modelo.pedidos[2].contents[-1].parts if p.function_response][0].response
    assert chamada["response"] == "Tem 4 dias." and chamada["not_covered"] == ["a lei"]
    assert r["resposta"].startswith("Resumo. Not finished")  # sem ninguém que trate da lei, não se entrega assim


def test_uma_parte_que_ninguem_trata_vai_numa_nota_sem_reescrever_o_resto():
    ctx = _ctx()
    a2a_tools.guardar_resposta(ctx, "saldos", "Férias", "Tem 4 dias, por acordo.")
    assert a2a_tools.entregar_respostas(["saldos"], ctx, ["salário"])["status"] == "error"
    # Uma nota só serve para o que ficou registado como sem dono: recusa-se uma vez.
    outro = _com(_ctx(), [("saldos", "Férias", "Tem 4 dias.")])
    assert [a2a_tools.entregar_respostas(["saldos"], outro, [], "É só informação.")["status"] for _ in range(2)] == ["error", "ok"]
    assert not a2a_tools.ficou_registado(ctx)
    a2a_tools.marcar_sem_dono(ctx)
    assert a2a_tools.ficou_registado(ctx)
    assert a2a_tools.entregar_respostas(["saldos"], ctx, ["salário"], "Nenhuma área trata do salário.")["status"] == "ok"
    assert a2a_tools.resposta_a_entregar(ctx) == "Tem 4 dias, por acordo."
    assert a2a_tools.nota_a_entregar(ctx) == "Nenhuma área trata do salário."
    # Nunca se recusa sem fim.
    ctx = _ctx()
    a2a_tools.guardar_resposta(ctx, "saldos", "Férias", "Tem 4 dias.")
    assert [a2a_tools.entregar_respostas(["saldos"], ctx, ["x"])["status"] for _ in range(2)] == ["error", "ok"]


async def test_chamadas_em_paralelo_ficam_cada_uma_com_o_seu_resultado():
    from google.genai import types

    class Paralelo(BaseLlm):
        model: str = "paralelo"

        async def generate_content_async(self, llm_request, stream=False):
            if any(p.function_response for p in llm_request.contents[-1].parts):
                yield _text("fim")
                return
            r = _call("ver", {"n": 1})
            r.content.parts += _call("ver", {"n": 2}).content.parts
            yield r

    def ver(n: int) -> dict:
        """Vê."""
        return {"status": f"s{n}"}

    from google.adk.agents import LlmAgent

    agente = LlmAgent(name="a", model=Paralelo(), tools=[ver])
    r = await conversar(Runner(app_name="t", agent=agente, session_service=InMemorySessionService()), "?", "s", "u")
    assert [(f["args"]["n"], f["status"]) for f in r["ferramentas"]] == [(1, "s1"), (2, "s2")]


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
        await asyncio.sleep(0.01)
        if len(enviados) == 1:
            raise RuntimeError("em baixo")
        return "Tem 4 dias.", "ctx"

    monkeypatch.setattr(chat, "areas_em_producao", areas_em_producao)
    monkeypatch.setattr(chat.registry_client, "get_card", get_card)
    monkeypatch.setattr(chat, "enviar", enviar)
    ctx = _ctx()
    ctx.user_content = types.Content(role="user", parts=[types.Part(text="Quantos dias tenho e posso guardá-los?")])
    perguntar = chat._ferramenta_perguntar(chat.get_event_logger("t"), "t", chat.STAGE_PRODUCAO)
    a, b = await asyncio.gather(perguntar("Férias", "saldo", ctx), perguntar("Jurídico", "guardar dias", ctx))
    assert a["status"] == b["status"] == "error" and [n for n, _ in enviados] == ["Férias"]
    assert "Quantos dias tenho e posso guardá-los?" in enviados[0][1] and not a2a_tools.resposta_a_entregar(ctx)
    # A primeira falhou: pode então perguntar a outra, e a resposta dela segue tal e qual.
    assert (await perguntar("Jurídico", "guardar dias", ctx))["status"] == "ok"
    assert a2a_tools.resposta_a_entregar(ctx) == "Tem 4 dias."
    assert (await perguntar("Férias", "saldo", ctx))["status"] == "error" and len(enviados) == 2


class RececaoQueResume(BaseLlm):
    """A receção pergunta à área; se ainda for chamada depois disso, resume mal."""

    model: str = "rececao"

    async def generate_content_async(self, llm_request, stream=False):
        feitas = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        if not feitas:
            yield _call("perguntar_area", {"area": "Jurídico", "pedido": "?"})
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



def _com(ctx, por_area):
    for nome, area, texto in por_area:
        a2a_tools.guardar_resposta(ctx, nome, area, texto)
    return ctx


SALDO, LEI = ("saldos", "Férias", "Tem 4 dias."), ("p_juridico", "Jurídico", "Até 30 de abril, por acordo.")


def test_se_o_principal_reescreve_seguem_as_respostas_como_vieram():
    ctx = _com(_ctx(), [SALDO, LEI])
    assert a2a_tools.entregar_em_vez_de("Tem 4 dias. Confirme com a chefia.", ctx)
    assert a2a_tools.resposta_a_entregar(ctx) == "**Férias**\n\nTem 4 dias.\n\n**Jurídico**\n\nAté 30 de abril, por acordo."


def test_fica_o_texto_do_principal_quando_diz_o_que_nao_esta_nas_respostas():
    assert not a2a_tools.entregar_em_vez_de("Olá.", _ctx())  # ninguém respondeu
    assert not a2a_tools.entregar_em_vez_de("Tem 4 dias. Que dias quer marcar?", _com(_ctx(), [SALDO]))
    ctx = _com(_ctx(), [SALDO])
    a2a_tools.marcar_por_dizer(ctx)  # um agente falhou, ou registou um pedido sem dono
    assert not a2a_tools.entregar_em_vez_de("Tem 4 dias. Do salário não trata nenhuma área.", ctx)
    assert a2a_tools.entregar_em_vez_de("Junto as duas.", _com(_ctx(), [LEI, (*LEI[:2], "Outra.")]))


def test_quem_recebe_so_uma_parte_nao_comenta_o_resto():
    from types import SimpleNamespace

    ctx = _com(_ctx(), [LEI])
    ctx.run_config = SimpleNamespace(custom_metadata={"a2a_metadata": {"parte": "1", "caller": "principal_ferias"}})
    a2a_tools.marcar_por_dizer(ctx)
    assert a2a_tools.entregar_em_vez_de("Até 30 de abril. Não consegui o saldo.", ctx)
    assert a2a_tools.entregar_respostas(["p_juridico"], ctx, ["saldo"], "Falta o saldo.")["status"] == "ok"
    assert a2a_tools.nota_a_entregar(ctx) == ""


async def test_o_principal_que_escreve_por_si_entrega_as_respostas(rede, monkeypatch, tmp_path):  # noqa: F811
    class Escreve(Passa):
        async def generate_content_async(self, llm_request, stream=False):
            async for r in super().generate_content_async(llm_request, stream):
                chamada = r.content.parts[0].function_call
                yield _text("Resumo meu, com conselhos.") if chamada and chamada.name == "entregar_respostas" else r

    monkeypatch.setattr("test_entrega.Passa", Escreve)
    os_dois = ["saldos_ferias", "principal_juridico"]
    r, *_ = await pedir(rede, monkeypatch, tmp_path, os_dois, os_dois)
    assert r["resposta"] == f"**Férias**\n\n{RESPOSTAS['saldos_ferias']}\n\n**Jurídico**\n\n{RESPOSTAS['principal_juridico']}"
    # Só o principal de outra área é que fica a saber que recebe uma parte.
    assert rede.partes == {"saldos_ferias": "", "principal_juridico": "1"}


def test_a_lingua_ve_se_na_pergunta():
    from fleet.lingua import da_pergunta

    assert da_pergunta("How many holiday days do I have left, and can I carry them over to next year?") == "English"
    assert da_pergunta("Quantos dias de férias me restam e posso passá-los para o ano seguinte?") == "Portuguese"
    assert da_pergunta("¿Cuántos días de vacaciones tengo y puedo pasarlos al año siguiente?") == "Spanish"
    assert da_pergunta("Combien de jours de congés me reste-t-il et puis-je les reporter à l'année prochaine ?") == "French"
    assert da_pergunta("ok") == da_pergunta("") == da_pergunta("Ana Silva, férias 2026") == ""


async def test_a_primeira_mensagem_segue_como_a_pessoa_a_escreveu(monkeypatch, tmp_path):
    from fleet import chat

    class Traduz(RececaoQueResume):
        async def generate_content_async(self, llm_request, stream=False):
            yield _call("perguntar_area", {"area": "Jurídico", "pedido": "Posso passar dias? Confirma as regras.", "language": "Portuguese"})

    enviados = []

    async def areas_em_producao():
        return [{"area": "Jurídico", "principal": "principal_juridico", "trata": [], "palavras_chave": []}]

    async def get_card(nome, stage):
        return {**card(), "name": nome}

    async def enviar(card_json, request):
        enviados.append((request.message.parts[0].text, _meta(request)["lingua"]))
        return "Yes.", "ctx"

    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setattr(chat, "areas_em_producao", areas_em_producao)
    monkeypatch.setattr(chat.registry_client, "get_card", get_card)
    monkeypatch.setattr(chat, "enviar", enviar)
    c = chat.Chat(model=Traduz())
    await c.pedido("ana@empresa.pt", "Ana", "Can I carry my days over to next year?", "c1")
    texto, lingua = enviados[0]
    assert texto.endswith("\nCan I carry my days over to next year?") and "Confirma" not in texto and lingua == "English"
    # Depois disso, a área precisa do que já se disse na conversa, que só a receção sabe.
    await c.pedido("ana@empresa.pt", "Ana", "And how many can I carry over?", "c1")
    assert "Confirma as regras" in enviados[1][0] and enviados[1][0].endswith("And how many can I carry over?")

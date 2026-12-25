"""O que precisa de uma autorização não se faz antes dela, nem por fora do processo."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from types import SimpleNamespace

import pytest
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types
from test_construcao import NOME, SKILL
from test_execucao import assentar, decidir, mundo, pedido  # noqa: F401  (mundo é uma fixture)
from test_processos import casa  # noqa: F401
from test_producao import a_serio  # noqa: F401

from fleet import catalogo, execucao, gatilhos, processos, travao
from fleet.builder import FleetAgent

EMAIL = [{"tipo": "email_enviar"}]


class Juiz(BaseLlm):
    model: str = "falso"
    resposta: str = "NOW"
    vistos: list = []

    async def generate_content_async(self, req: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        self.vistos.append(req.contents[0].parts[0].text)
        await asyncio.sleep(0)
        if self.resposta == "erro":
            raise RuntimeError("sem quota")
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=self.resposta)]))


def com_ferramentas(**por_passo):
    p = processos.ler(NOME)
    for lista in (p["passos"], p["publicado"]["passos"]):
        for x in lista:
            if f"p{x['numero']}" in por_passo:
                x["ferramentas"] = por_passo[f"p{x['numero']}"]
    processos.gravar(p)


async def a_meio(mundo, n=1):  # noqa: F811
    mundo.respostas[n] = ["Pedi os documentos.\nRESULT: WAITING FOR the candidate"]
    id_ = execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana", email="Ana@empresa.pt")
    await assentar(id_)
    return id_


@pytest.mark.parametrize("resposta,passa", [("NOW", True), ("LATER", False), ("NOW or LATER", False), ("", False), ("erro", False)])
async def test_nao_se_adianta_o_email_de_um_passo_por_autorizar(a_serio, resposta, passa):  # noqa: F811
    com_ferramentas(p1=EMAIL, p9=EMAIL)
    id_ = await a_meio(a_serio)
    juiz = Juiz(resposta=resposta, vistos=[])
    motivo = await travao.antes_da_hora(id_, 1, "enviar_email", {"para": "maria@fora.pt", "texto": "Está confirmado"}, juiz)
    assert (motivo == "") is passa and "Está confirmado" in juiz.vistos[0] and "Step 9" in juiz.vistos[0]
    if not passa:
        assert "Nothing was done" in motivo and "9 (" in motivo


async def test_sem_duvida_nao_se_pergunta_ao_modelo(a_serio):  # noqa: F811
    juiz = Juiz(resposta="NOW", vistos=[])
    com_ferramentas(p1=[], p9=EMAIL)
    id_ = await a_meio(a_serio)
    assert "later step" in await travao.antes_da_hora(id_, 1, "enviar_email", {}, juiz)  # só o passo 9 envia emails
    com_ferramentas(p1=EMAIL, p9=[])
    assert await travao.antes_da_hora(await a_meio(a_serio), 1, "enviar_email", {}, juiz) == ""
    assert not juiz.vistos
    assert "Dar as boas-vindas" in execucao.mensagem(ex := execucao.ler(id_), ex["passos"][0]).split("NOT yours now")[1]


async def test_depois_da_autorizacao_o_passo_faz_o_seu(a_serio):  # noqa: F811
    com_ferramentas(p1=EMAIL, p4=EMAIL)
    a_serio.respostas[4] = ["Enviado.\nRESULT: WAITING FOR the signature"]
    id_ = execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana", email="Ana@empresa.pt")
    await assentar(id_)
    assert 4 in {p["numero"] for p in execucao.por_autorizar(execucao.ler(id_))}
    await decidir(id_, 3, "aprovar")
    assert 4 not in {p["numero"] for p in execucao.por_autorizar(execucao.ler(id_))}


async def test_fora_do_processo_o_que_ele_criou_nao_altera_nada(a_serio, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(a_serio.casa / "events.csv"))
    p = processos.ler(NOME)
    p["criados"] = {"agente": {"admissao_colaboradores": "x"}, "skill": {SKILL: "x"}}
    processos.gravar(p)
    skill = SimpleNamespace(name=SKILL, skill=SimpleNamespace(frontmatter=SimpleNamespace(
        metadata={"fleet_ferramentas": [{"tipo": "sheet_acrescentar", "fonte": "ferias"}]})))
    motivo = travao.fora_de_um_passo("admissao_colaboradores", [], EMAIL, "enviar_email")
    assert "a person has to approve" in motivo
    # Um agente que já existia só fica travado no que a skill do processo lhe trouxe.
    assert travao.fora_de_um_passo("saldos_ferias", [skill], EMAIL, "enviar_email") == ""
    assert travao.fora_de_um_passo("saldos_ferias", [skill], EMAIL, "acrescentar_linha_ferias")
    assert travao.fora_de_um_passo("saldos_ferias", [skill], [{"tipo": "sheet_acrescentar", "fonte": "ferias"}], "acrescentar_linha_ferias") == ""

    p["criados"]["agente"]["saldos_ferias"] = "x"
    processos.gravar(p)
    fa = FleetAgent(a_serio.casa / "agents" / "saldos_ferias")
    usar = lambda nome, **meta: fa._before_tool(SimpleNamespace(name=nome), {}, SimpleNamespace(  # noqa: E731
        state={}, run_config=pedido(**meta), agent_name="saldos_ferias"))
    assert "part of the process" in (await usar("enviar_email"))["error"]
    assert await usar("ler_ferias") is None  # continua a poder responder
    assert "can't find the request" in (await usar("enviar_email", passo="1", process_id="proc-000000000009"))["error"]

    p["publicado"]["passos"] = [x for x in p["publicado"]["passos"] if x["tipo"] != "pessoa"]
    processos.gravar(p)
    assert await usar("enviar_email") is None  # ninguém autoriza nada neste processo


@pytest.mark.parametrize("resposta,passa", [
    ("The colleague isn't identified.\nVERDICT: UNKNOWN", False), ("VERDICT: FINE", True), ("It could be UNKNOWN.\nVERDICT: FINE", True), ("", True), ("erro", True)])
async def test_nao_se_leem_os_dados_de_quem_pede_por_outra_pessoa(a_serio, resposta, passa):  # noqa: F811
    id_ = await a_meio(a_serio)
    execucao.gravar({**(ex := execucao.ler(id_)), "pedido": "Férias para uma colega"})
    juiz = Juiz(resposta=resposta, vistos=[])
    ler = {"separador": "Saldos", "coluna_filtro": "email", "valor_filtro": "ana@empresa.pt"}
    motivo = await travao.falta_saber_de_quem(id_, 1, ler, juiz)
    assert (motivo == "") is passa and "Férias para uma colega" in juiz.vistos[0] and ex["email"] in juiz.vistos[0]
    assert passa or "RESULT: MISSING" in motivo
    # Sem o email de ninguém, não há o que perguntar.
    assert await travao.falta_saber_de_quem(id_, 1, {"separador": "Feriados"}, juiz) == "" and len(juiz.vistos) == 1


async def test_a_resposta_de_quem_pediu_conta(a_serio):  # noqa: F811
    id_ = await a_meio(a_serio)
    await decidir(id_, 1, "responder", "É a Rita, rita@empresa.pt")
    juiz = Juiz(resposta="VERDICT: FINE", vistos=[])
    await travao.falta_saber_de_quem(id_, 1, {"valor_filtro": "rita@empresa.pt"}, juiz)
    assert "É a Rita, rita@empresa.pt" in juiz.vistos[0]


async def test_o_travao_da_leitura_so_vale_nos_passos(a_serio, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(a_serio.casa / "events.csv"))
    id_ = await a_meio(a_serio)
    fa = FleetAgent(a_serio.casa / "agents" / "saldos_ferias", model=(juiz := Juiz(resposta="VERDICT: UNKNOWN", vistos=[])))
    ctx = lambda **meta: SimpleNamespace(state={}, run_config=pedido(**meta), agent_name="saldos_ferias", invocation_id="i")  # noqa: E731
    ler = {"separador": "Saldos", "coluna_filtro": "email", "valor_filtro": "ana@empresa.pt"}
    no_passo = ctx(passo="1", process_id=id_)
    r = await asyncio.gather(*(fa._before_tool(SimpleNamespace(name="ler_ferias"), {**ler, "separador": s}, no_passo) for s in ("Saldos", "Colaboradores")))
    assert all("Look nobody up" in x["error"] for x in r)
    assert len(juiz.vistos) == 1  # a mesma pessoa, no mesmo pedido: pergunta-se uma vez
    assert await fa._before_tool(SimpleNamespace(name="ler_ferias"), ler, ctx()) is None and len(juiz.vistos) == 1


def test_a_caixa_nao_responde_a_si_propria(monkeypatch):
    mensagens = {i: {"id": i, "payload": {"headers": [{"name": "From", "value": de}]}}
                 for i, de in (("1", "RH <Caixa@rh.pt>"), ("2", "Ana <ana@empresa.pt>"))}
    feito = lambda r: SimpleNamespace(execute=lambda: r)  # noqa: E731
    marcados = []
    api = SimpleNamespace(
        list=lambda **k: feito({"messages": [{"id": i} for i in mensagens]}), get=lambda id, **k: feito(mensagens[id]),
        modify=lambda id, **k: marcados.append(id) or feito({}))
    users = SimpleNamespace(messages=lambda: api, getProfile=lambda userId: feito({"emailAddress": "caixa@rh.pt"}))
    monkeypatch.setattr("fleet.google_workspace.gmail_service", lambda: SimpleNamespace(users=lambda: users))
    monkeypatch.setattr(gatilhos, "_label_id", lambda g: "x")
    assert [e["email_id"] for e in gatilhos.novos_emails()] == ["2"] and marcados == ["1", "2"]


def test_a_funcao_e_da_ferramenta_e_da_fonte():
    assert catalogo.tem_funcao([{"tipo": "sheet_ler", "fonte": "ferias"}], "ler_ferias")
    assert not catalogo.tem_funcao([{"tipo": "sheet_ler", "fonte": "ferias"}], "ler_outra") and not catalogo.tem_funcao([{"tipo": "nova"}], "x")


SEM = "(sem usar ferramentas) "


async def test_dizer_que_enviou_nao_chega(a_serio):  # noqa: F811
    com_ferramentas(p1=EMAIL)
    a_serio.respostas[1] = [SEM + "Enviei o email.\nRESULT: WAITING FOR the candidate", "Agora sim.\nRESULT: WAITING FOR the candidate"]
    ex = await assentar(id_ := execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana", email="Ana@empresa.pt"))
    assert ex["passos"][0]["estado"] == "resposta" and len(a_serio.pedidos) == 2 and "nothing was changed or sent" in a_serio.pedidos[1].texto
    # Com a resposta de quem se esperava, o passo pode acabar sem enviar mais nada.
    a_serio.respostas[1] = [SEM + "Tenho os dados.\nRESULT: DONE"]
    await decidir(id_, 1, "responder", "os dados")
    assert execucao.ler(id_)["passos"][0]["estado"] == "feito"
    assert "don't ask or send the same thing again" in a_serio.pedidos[2].texto and "same thing again" not in a_serio.pedidos[1].texto

    # Se insiste sem fazer nada, fica para uma pessoa.
    a_serio.respostas[1] = [SEM + "Enviei.\nRESULT: DONE"] * 2
    ex = await assentar(execucao.comecar_a_serio(NOME, "Admitir o Rui", "Ana", email="Ana@empresa.pt"))
    assert ex["passos"][0]["estado"] == "verificar" and "no tool changed or sent" in ex["passos"][0]["espera"]


async def test_o_que_falta_no_pedido_pergunta_se_a_quem_o_fez(a_serio):  # noqa: F811
    com_ferramentas(p1=EMAIL)
    a_serio.respostas[1] = [SEM + "Qual é o email da Maria?\nRESULT: MISSING Maria's email"]
    ex = await assentar(id_ := execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana", email="ana@empresa.pt"))
    p = ex["passos"][0]
    assert (p["estado"], p["espera"]) == ("resposta", "missing from the request: Maria's email") and len(a_serio.pedidos) == 1
    # Ainda não se enviou nada: depois da resposta, dizer que se enviou continua a não chegar.
    a_serio.respostas[1] = [SEM + "Enviei.\nRESULT: WAITING FOR Maria", SEM + "Enviei.\nRESULT: DONE"]
    r = await decidir(id_, 1, "responder", "maria@fora.pt")
    assert r["passos"][0]["estado"] == "verificar" and len(a_serio.pedidos) == 3


async def test_quem_marca_a_acao_e_a_plataforma(a_serio, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(a_serio.casa / "events.csv"))
    fa, id_ = FleetAgent(a_serio.casa / "agents" / "saldos_ferias"), "proc-000000000001"

    def depois(nome, resposta):
        fa._after_tool(SimpleNamespace(name=nome), {}, SimpleNamespace(state={}, run_config=pedido(passo="1", process_id=id_), agent_name="x"), resposta)
        return execucao._agiu(id_, 1)

    assert depois("enviar_email", {"status": "ok"}) and depois("enviar_email", {"structuredContent": {"status": "simulado"}, "isError": False})
    assert not depois("ler_ferias", {"status": "ok"}) and not depois("enviar_email", {"status": "error"})
    assert not depois("enviar_email", {"structuredContent": {"status": "erro"}}) and not depois("enviar_email", {"isError": True})

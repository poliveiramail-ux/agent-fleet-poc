"""O protocolo A2A entre agentes: desistir, recusar, perguntar e o que vai no pedido (fleet/protocolo.py)."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest
import uvicorn
from google.adk.models import BaseLlm, LlmResponse
from google.genai import types
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from fleet import protocolo
from fleet.agent_card import build_card, build_card_dict
from fleet.builder import FleetAgent
from fleet.config import AgentConfig
from fleet.plataforma import _Server
from fleet.process import EXTENSAO, metadado
from fleet.protocolo import Desistiu, enviar, pedido_a2a

from test_criador_ciclo import free_port


def texto(t):
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=t)]))


def chama(nome, **args):
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=nome, args=args))]))


class Servidores:
    def __init__(self):
        self.a_correr = []

    async def abrir(self, app, porta):
        s = _Server(uvicorn.Config(app, host="127.0.0.1", port=porta, log_level="error"))
        t = asyncio.create_task(s.serve())
        while not s.started:
            await asyncio.sleep(0.02)
        self.a_correr.append((s, t))
        return s, t


@pytest.fixture
async def servidores():
    s = Servidores()
    yield s
    for srv, t in reversed(s.a_correr):
        srv.should_exit = True
        srv.force_exit = True
        await t


def cartao(porta, nome="agente", **extra):
    return {**build_card_dict(AgentConfig(name=nome, description="d", server={"public_url": f"http://127.0.0.1:{porta}/"}), []), **extra}


async def agente(servidores, tmp_path, modelo, nome="agente", mudar=None):
    porta = free_port()
    d = tmp_path / nome
    d.mkdir()
    (d / "agent.yaml").write_text(f"name: {nome}\ndescription: Ajuda\ninstruction: Ajuda.\ncan_call_agents: false\n"
                                  f"server:\n  host: 127.0.0.1\n  port: {porta}\n", encoding="utf-8")
    fa = FleetAgent(d, model=modelo)
    if mudar:
        mudar(fa)
    srv = await servidores.abrir(fa.a2a_app(register=False), porta)
    return fa.card_dict, fa, srv


async def ate(condicao, segundos=5):
    fim = time.monotonic() + segundos
    while not condicao() and time.monotonic() < fim:
        await asyncio.sleep(0.02)
    return condicao()


# --- desistir ---------------------------------------------------------------------
class Lento(BaseLlm):
    model: str = "lento"
    registo: dict = {}

    async def generate_content_async(self, llm_request, stream=False):
        self.registo["comecou"] = True
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            self.registo["cancelado"] = True
            raise
        self.registo["acabou"] = True
        yield texto("tarde")


async def test_quem_desiste_cancela_o_pedido_e_os_que_ele_fez(servidores, tmp_path):
    lento, meio = Lento(), {}
    fundo = lento.registo
    card_fundo, *_ = await agente(servidores, tmp_path, lento, "fundo")

    async def pergunta_ao_fundo() -> dict:
        """Asks the other agent."""
        meio["pediu"] = True
        try:
            return {"r": (await enviar(card_fundo, pedido_a2a("x", {}))).texto}
        except asyncio.CancelledError:
            meio["cancelado"] = True
            raise

    class Meio(BaseLlm):
        model: str = "meio"

        async def generate_content_async(self, llm_request, stream=False):
            yield chama("pergunta_ao_fundo")

    card_meio, *_ = await agente(servidores, tmp_path, Meio(), "meio", lambda fa: fa.agent.tools.append(pergunta_ao_fundo))
    espera = asyncio.create_task(enviar(card_meio, pedido_a2a("faz", {})))
    assert await ate(lambda: fundo.get("comecou"))
    espera.cancel()
    with pytest.raises(asyncio.CancelledError):
        await espera
    assert await ate(lambda: fundo.get("cancelado")), (fundo, meio)
    assert meio["cancelado"] and "acabou" not in fundo


async def test_ao_fim_do_tempo_diz_que_cancelou(servidores, tmp_path, monkeypatch):
    lento = Lento()
    card, *_ = await agente(servidores, tmp_path, lento)
    monkeypatch.setattr(protocolo, "CALL_TIMEOUT", 0.6)
    with pytest.raises(Desistiu, match="was cancelled"):
        await enviar(card, pedido_a2a("faz", {}))
    assert await ate(lambda: lento.registo.get("cancelado"))


async def test_sem_id_da_tarefa_diz_que_pode_acabar(servidores, monkeypatch):
    async def nunca(request):
        await asyncio.sleep(3)
        return JSONResponse({})

    porta = free_port()
    await servidores.abrir(Starlette(routes=[Route("/", nunca, methods=["POST"])]), porta)
    monkeypatch.setattr(protocolo, "CALL_TIMEOUT", 0.3)
    with pytest.raises(Desistiu, match="may still finish"):
        await enviar(cartao(porta, capabilities={}), pedido_a2a("faz", {}))


# --- agentes de fora ----------------------------------------------------------------
@pytest.fixture
async def de_fora(servidores):
    """Um agente de fora, sem respostas por partes: acaba no estado que a mensagem diz."""
    recebidos = []

    async def responder(request):
        corpo = await request.json()
        recebidos.append((dict(request.headers), corpo["params"]))
        estado, *partes = corpo["params"]["message"]["parts"][0]["text"].split("|")
        tarefa = {"id": "t1", "contextId": "c1", "status": {"state": f"TASK_STATE_{estado}", "message": {
            "messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": "o motivo"}]}}}
        if partes:
            tarefa["artifacts"] = [{"artifactId": "a", "parts": [{"text": partes[0]}]}]
        return JSONResponse({"jsonrpc": "2.0", "id": corpo["id"], "result": {"task": tarefa}})

    porta = free_port()
    await servidores.abrir(Starlette(routes=[Route("/", responder, methods=["POST"])]), porta)
    return porta, recebidos


@pytest.mark.parametrize("estado, diz", [("FAILED", "could not finish"), ("REJECTED", "refused"), ("CANCELED", "cancelled"),
                                         ("AUTH_REQUIRED", "authorisation")])
async def test_um_pedido_que_nao_foi_feito_e_uma_falha(de_fora, estado, diz):
    with pytest.raises(RuntimeError, match=f"{diz}.*o motivo"):
        await enviar(cartao(de_fora[0], capabilities={}), pedido_a2a(estado, {}))


async def test_a_pergunta_e_a_resposta_so_no_estado_chegam(de_fora):
    card = cartao(de_fora[0], capabilities={})
    assert (await enviar(card, pedido_a2a("INPUT_REQUIRED", {})))[:3] == ("o motivo", "c1", "t1")
    assert (await enviar(card, pedido_a2a("COMPLETED", {})))[:3] == ("o motivo", "c1", "")
    assert (await enviar(card, pedido_a2a("COMPLETED|a resposta", {})))[:3] == ("a resposta", "c1", "")


async def test_os_dados_da_plataforma_so_seguem_para_quem_os_declara(de_fora):
    porta, recebidos = de_fora
    pedido = pedido_a2a("COMPLETED", {"pessoa": "Ana <ana@empresa.pt>"})
    await enviar(cartao(porta, capabilities={}), pedido)
    await enviar(cartao(porta, capabilities={"extensions": [{"uri": EXTENSAO}]}), pedido)
    (h1, fora), (h2, nosso) = recebidos
    assert "ana@empresa.pt" not in str(fora) and "a2a-extensions" not in h1
    assert nosso["metadata"] == {EXTENSAO: {"pessoa": "Ana <ana@empresa.pt>"}}
    assert h2["a2a-extensions"] == EXTENSAO and nosso["message"]["extensions"] == [EXTENSAO]
    # Um agente de fora não sabe simular: num teste, faria a sério.
    with pytest.raises(RuntimeError, match="can't simulate"):
        await enviar(cartao(porta, capabilities={}), pedido_a2a("COMPLETED", {"simular": "1"}))
    assert len(recebidos) == 2


def test_os_dados_leem_se_dentro_e_fora_da_extensao():
    for meta in ({"pessoa": "a@x.pt"}, {EXTENSAO: {"pessoa": "a@x.pt"}}):
        assert metadado(SimpleNamespace(custom_metadata={"a2a_metadata": meta}), "pessoa") == "a@x.pt"


# --- perguntar ----------------------------------------------------------------------
class Pergunta(BaseLlm):
    """Pergunta as datas e, com a resposta, acaba."""

    model: str = "pergunta"
    vistos: list = []
    respondeu: list = []

    async def generate_content_async(self, llm_request, stream=False):
        ditas = [p.text for c in llm_request.contents if c.role == "user" for p in c.parts if p.text]
        self.vistos.append(ditas)
        self.respondeu.append(protocolo.RESPONDEU_INSTRUCAO in str(llm_request.config.system_instruction))
        yield texto(f"Marcado: {ditas[-1]}") if "3 a 7" in ditas[-1] else chama("pedir_informacao", resposta="Que dias queres?")


async def test_uma_pergunta_fica_a_espera_e_a_resposta_continua_a_tarefa(servidores, tmp_path):
    modelo = Pergunta(vistos=[])
    card, fa, srv = await agente(servidores, tmp_path, modelo)
    r = await enviar(card, pedido_a2a("marca férias", {}))
    assert r.texto == "Que dias queres?" and r.pergunta and len(modelo.vistos) == 1  # sem o modelo a escrever outra vez
    fim = await enviar(card, pedido_a2a("de 3 a 7 de agosto", {}, r.context_id, r.pergunta))
    assert fim.texto.endswith("Marcado: de 3 a 7 de agosto") and not fim.pergunta and fim.context_id == r.context_id
    assert "marca férias" in str(modelo.vistos[-1])  # é a mesma conversa
    assert modelo.respondeu == [False, True]
    await enviar(card, pedido_a2a("e outra vez de 3 a 7", {}, r.context_id))
    assert modelo.respondeu[-1] is False  # só a seguir à pergunta


async def test_se_a_tarefa_ja_nao_existe_comeca_outra(servidores, tmp_path):
    card, *_ = await agente(servidores, tmp_path, Pergunta(vistos=[]))
    r = await enviar(card, pedido_a2a("de 3 a 7", {}, "conversa-antiga", "tarefa-que-ja-nao-existe"))
    assert "Marcado" in r.texto and not r.pergunta


@pytest.mark.parametrize("papel", ["especialista", "principal", "rececao"])
def test_a_regra_das_perguntas_vai_com_a_ferramenta(tmp_path, papel):
    d = tmp_path / papel
    d.mkdir()
    (d / "agent.yaml").write_text(f"name: {papel}\ndescription: x\narea: RH\npapel: {papel}\ninstruction: Ajuda.\n", encoding="utf-8")
    agente = FleetAgent(d, model=Lento()).agent
    tem = protocolo.pedir_informacao in agente.tools
    assert tem == (protocolo.PERGUNTA_INSTRUCAO in agente.instruction) == (papel != "rececao")


def test_num_passo_de_um_processo_nao_se_pergunta():
    ctx = SimpleNamespace(state={}, invocation_id="i", run_config=SimpleNamespace(custom_metadata={"a2a_metadata": {"passo": "2"}}))
    assert protocolo.pedir_informacao("Que dias?", ctx)["status"] == "error" and not ctx.state


class Pensa(BaseLlm):
    """Pensa, chama uma ferramenta e responde. Guarda as instruções e o raciocínio que recebe em cada chamada."""

    model: str = "pensa"
    pedidos: list = []

    async def generate_content_async(self, llm_request, stream=False):
        partes = [p for c in llm_request.contents for p in c.parts]
        self.pedidos.append((str(llm_request.config.system_instruction), [p.text for p in partes if p.thought]))
        n = len(self.pedidos)
        r = texto("feito") if partes[-1].function_response else chama("nada")
        r.content.parts.insert(0, types.Part(text=f"penso {n}", thought=True, thought_signature=b"x"))
        yield r


async def test_o_raciocinio_nunca_volta_com_outras_instrucoes(servidores, tmp_path, monkeypatch):
    """O Claude recusa (400) o raciocínio feito com outras instruções; as nossas mudam de pedido para pedido."""
    from fleet import caminhos

    voltas = []

    def nada() -> dict:
        """Does nothing."""
        voltas.append(1)
        return {"ok": True}

    modelo = Pensa(pedidos=[])

    monkeypatch.setattr(FleetAgent, "calls_agents", True)
    # Os caminhos mudam a meio do pedido, e a língua de um pedido para o outro.
    monkeypatch.setattr(caminhos, "instrucao", lambda *a: f"caminhos {len(voltas)}")
    card, *_ = await agente(servidores, tmp_path, modelo, mudar=lambda fa: fa.agent.tools.append(nada))
    r = await enviar(card, pedido_a2a("olá", {"lingua": "Portuguese"}))
    await enviar(card, pedido_a2a("hello", {"lingua": "English"}, r.context_id))
    (s1, p1), (s2, p2), (s3, p3), (s4, p4) = modelo.pedidos
    assert s1 == s2 != s3 == s4 and "caminhos 1" in s3
    assert (p1, p2, p3, p4) == ([], ["penso 1"], [], ["penso 3"])


class Teimoso(BaseLlm):
    """Responde ou pergunta em português, mesmo quando a língua é outra, e sabe traduzir."""

    model: str = "teimoso"
    pergunta: bool = False

    async def generate_content_async(self, llm_request, stream=False):
        if "<answer>" in llm_request.contents[-1].parts[0].text:
            yield texto("What was the reason for the absence of 3 days?")
        elif self.pergunta:
            yield chama("pedir_informacao", resposta="Qual foi o motivo da falta de 3 dias no seu caso?")
        else:
            yield texto("Qual foi o motivo da falta de 3 dias no seu caso?")


@pytest.mark.parametrize("pergunta", [False, True])
async def test_a_resposta_e_a_pergunta_seguem_na_lingua_da_pessoa(servidores, tmp_path, pergunta):
    card, *_ = await agente(servidores, tmp_path, Teimoso(pergunta=pergunta))
    r = await enviar(card, pedido_a2a("hello", {"lingua": "English"}))
    assert r.texto == "What was the reason for the absence of 3 days?" and bool(r.pergunta) == pergunta


# --- o cartão -----------------------------------------------------------------------
def test_a_versao_do_cartao_muda_com_o_agente():
    def v(**mudar):
        return build_card_dict(AgentConfig(**{"name": "agente", "description": "d", "instruction": "i", **mudar}), [])["version"]

    assert v() == v() == v(server={"port": 9999}) == v(owner="Outro") and v().startswith("0.1.0+")
    assert len({v(), v(description="e"), v(instruction="j"), v(capabilities=["x"]), v(model="outro")}) == 5


def test_o_cartao_declara_os_dados_da_plataforma():
    [ext] = build_card(AgentConfig(name="agente", description="d"), []).capabilities.extensions
    assert ext.uri == EXTENSAO and not ext.required

"""As regras de cada agente estão no campo `regras` da definição: a plataforma não lhe junta instruções nem mexe no que ele escreve (Pedro, 2026-12-26)."""

import inspect
from types import SimpleNamespace

import pytest
import yaml
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from test_criador_ciclo import _call, _text

from fleet import a2a_tools, areas, cache_ficheiros, caminhos, pendentes, registry_client, regras, respostas
from fleet.a2a_tools import Resposta
from fleet.agent_card import build_card_dict
from fleet.builder import FleetAgent
from fleet.config import AgentConfig
from fleet.plataforma import conversar
from scripts.passar_regras import nova_definicao


@pytest.fixture
def casa(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    cache_ficheiros.limpar()

    yield tmp_path
    cache_ficheiros.limpar()


def agente(casa, d, modelo=None, stage="producao"):
    pasta = casa / "agents" / d["name"]
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "agent.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    return FleetAgent(pasta, model=modelo, stage=stage)


class Principal(BaseLlm):
    """Pergunta ao especialista e à outra área, regista o que falta e escreve ele a resposta."""

    model: str = "principal"
    visto: list = []

    async def generate_content_async(self, llm_request, stream=False):
        feitas = [p.function_response for c in llm_request.contents for p in c.parts if p.function_response]
        self.visto.append((str(llm_request.config.system_instruction), feitas))
        if not feitas:
            yield _call("especialistas_da_area", {})
        elif len(feitas) == 1:
            yield _call("call_agent", {"agent_name": "saldos", "message": "Quantos dias tenho?"})
        elif len(feitas) == 2:
            yield _call("registar_sem_dono", {"pedido": "pneu", "motivo": "nenhuma área"})
        else:
            yield _text("Tem 4 dias, escrito por mim. Do pneu não temos informação que possamos usar.")


async def test_o_principal_escreve_a_resposta_e_a_plataforma_nao_lhe_toca(casa, monkeypatch):
    saldo = build_card_dict(AgentConfig(name="saldos", description="Saldo de férias", area="Férias", capabilities=["saldo"]), [])

    async def listar(stages):
        return [{"card": saldo, "stage": "producao"}]

    async def get_card(nome, stages):
        return saldo

    async def enviar(card, request):
        return Resposta("Tem 4 dias.\nNOT COVERED: o pneu", "c", "", {})

    monkeypatch.setattr(registry_client, "listar", listar)
    monkeypatch.setattr(registry_client, "get_card", get_card)
    monkeypatch.setattr(a2a_tools, "enviar", enviar)
    modelo = Principal()
    fa = agente(casa, areas.definicao_principal("Férias"), modelo)
    r = await conversar(Runner(app_name="t", agent=fa.agent, session_service=InMemorySessionService()), "Saldo e pneu?", "s", "a2a", {})
    assert r["resposta"] == "Tem 4 dias, escrito por mim. Do pneu não temos informação que possamos usar."
    instrucoes, feitas = modelo.visto[-1]
    assert feitas[1].response == {"status": "ok", "agent": "saldos", "area": "Férias", "response": "Tem 4 dias.", "not_covered": ["o pneu"]}
    assert feitas[2].response == {"status": "ok"} and len(pendentes.listar_locais()) == 1
    # As regras são as da definição, e não há outras.
    assert instrucoes.startswith(fa.config.instruction.strip() + "\n\n" + fa.config.regras.strip()) and regras.PERGUNTAS.strip() in instrucoes
    [chamar] = [t for t in fa.agent.tools if getattr(t, "__name__", "") == "call_agent"]
    assert "language" not in inspect.signature(chamar).parameters and "The person writes in" in instrucoes


async def test_a_linha_not_covered_nao_chega_a_uma_pessoa(casa):
    class Especialista(BaseLlm):
        model: str = "e"

        async def generate_content_async(self, llm_request, stream=False):
            yield _text("Tem 4 dias.\nNOT COVERED: o pneu")

    d = {"name": "saldos", "description": "x", "instruction": "Responde.", "area": "Férias", "can_call_agents": False}
    fa = agente(casa, {**d, "regras": regras.do_agente(d)}, Especialista())
    r = await conversar(Runner(app_name="t", agent=fa.agent, session_service=InMemorySessionService()), "Saldo e pneu?", "s", "a2a", {})
    assert r["resposta"] == "Tem 4 dias."


async def test_a_rececao_e_que_ve_se_um_sim_tem_uma_condicao(monkeypatch):
    ctx = SimpleNamespace(state={}, invocation_id="i", run_config=SimpleNamespace(custom_metadata={}))
    respostas.comecar(ctx, "TES-0000-1: autorizo, mas só três dias")
    eventos = SimpleNamespace(log=lambda *a, **k: None)
    gravar = respostas.ferramenta(True, eventos)
    assert await gravar("TES-0000-1", "yes", "autorizo", ctx) == {"status": "simulado", "referencia": "TES-0000-1"}
    # O que confirma quem respondeu e a quê fica na plataforma.
    assert "copied exactly" in (await gravar("TES-0000-1", "yes", "sim, claro", ctx))["error"]
    assert "didn't say" in (await gravar("TES-0000-2", "", "autorizo", ctx))["error"]
    assert "is not an authorisation" in respostas.INSTRUCAO


def test_passar_as_regras_a_um_agente_que_ja_existe_nao_muda_as_instrucoes_dele():
    d = {"name": "saldos", "instruction": "Mostra saldos.\n", "area": "Férias", "ferramentas": [{"tipo": "email_ler"}], "testes": [{"pergunta": "x"}]}
    novo = nova_definicao(d)
    assert {k: v for k, v in novo.items() if k != "regras"} == d and "THE INBOX" in novo["regras"]
    p = nova_definicao({**d, "papel": "principal", "instruction": "As de antes."})
    assert p["instruction"] == areas.definicao_principal("Férias")["instruction"] and p["testes"] == d["testes"]
    assert "NOT COVERED line" not in p["regras"] and nova_definicao(p) == p


def test_um_agente_visto_numa_mensagem_pode_chamar_se_noutra_da_mesma_conversa():
    estado = {}
    a2a_tools.anotar_listados(SimpleNamespace(state=estado, invocation_id="i1"), ["principal_a"])
    a2a_tools.anotar_listados(SimpleNamespace(state=estado, invocation_id="i2"), ["principal_b"])
    assert set(estado[a2a_tools.LISTADOS_KEY]) == {"principal_a", "principal_b"}


def test_os_caminhos_nao_levam_palavras_de_pedidos_de_outras_pessoas(casa):
    cartao = build_card_dict(AgentConfig(name="lei", description="Explica a lei", area="Jurídico", capabilities=["lei"]), [])
    caminhos.guardar("principal_a", "producao", "lei", "faltas por morte de um familiar", cartao)
    assert "Explica a lei" in caminhos.instrucao("principal_a", "producao")
    assert "familiar" not in caminhos.instrucao("principal_a", "producao")


@pytest.mark.parametrize("papel", ["especialista", "principal", "rececao"])
def test_a_plataforma_nao_junta_nenhuma_regra(casa, papel):
    d = {"name": f"a_{papel}", "description": "x", "area": "RH", "papel": papel, "instruction": "Responde sempre em Português e Inglês."}
    assert agente(casa, d, Principal()).agent.instruction.strip() == d["instruction"]
    assert agente(casa, {**d, "regras": "As minhas."}, Principal()).agent.instruction.strip() == d["instruction"] + "\n\nAs minhas."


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

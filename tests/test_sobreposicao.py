"""Ao criar ou alterar, o criador compara o cartão com o de todos os que existem e não grava sem resolver."""

import json
import time
from types import SimpleNamespace

import pytest
import yaml

from fleet import cache_ficheiros, ciclo, sobreposicao as s
from fleet.criador import construir_ferramentas
from tests.test_criador_ciclo import AGENTE_FALTAS, home  # noqa: F401

SALDOS = {
    "name": "saldos", "description": "Looks up an employee's holiday balance.", "instruction": "REGRA: 22 dias.",
    "capabilities": ["look up holiday balance"], "area": "Férias e ausências",
}
NOVO = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "data_hoje"}])


def _agente(tmp, **d):
    pasta = tmp / "agents" / d["name"]
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "agent.yaml").write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    cache_ficheiros.limpar()


def _skill(tmp, nome, agente, descricao="Works out working days."):
    pasta = tmp / "skills" / nome
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "SKILL.md").write_text("---\n" + yaml.safe_dump({
        "name": nome, "description": descricao, "metadata": {"tags": ["working days"], "fleet_agentes": [agente]},
    }) + "---\nREGRA DA SKILL.\n", encoding="utf-8")
    cache_ficheiros.limpar()


@pytest.fixture
def modelo(monkeypatch):
    """Responde "nada", menos aos cartões que contêm um texto de `relacoes`; guarda o que lhe perguntam."""
    class M:
        relacoes, contradiz, perguntas, saltar = {}, {}, [], set()
        dependencia = {"depende": False, "vai_acabar": False}

    m = M()
    m.relacoes, m.contradiz, m.perguntas, m.saltar = {}, {}, [], set()

    async def pedir(instrucao, texto, esquema, _modelo):
        dados = json.loads(texto)
        m.perguntas.append((esquema.__name__, dados))
        if esquema is s.Dependencia:
            return s.Dependencia(**m.dependencia)
        if esquema is s.Contradicoes:
            return s.Contradicoes(contradicoes=[
                s.Contradicao(numero=e["number"], regra_nova=v, regra_existente="22 dias")
                for e in dados["existing"] for k, v in m.contradiz.items() if k in e["instructions"]])
        return s.Comparacoes(comparacoes=[
            s.Comparacao(numero=e["number"], em_comum="saldo", pergunta="quantos dias tenho?",
                         relacao=next((v for k, v in m.relacoes.items() if k in e["does"]), s.NADA))
            for e in dados["existing"] if e["number"] not in m.saltar])

    monkeypatch.setattr(s, "_pedir_ao_modelo", pedir)
    return m


class Conversa(SimpleNamespace):
    """O que as ferramentas veem de uma conversa do ADK."""

    def __init__(self):
        super().__init__(state={}, session=SimpleNamespace(events=[]))

    def diz(self, quem, texto):
        self.session.events.append(SimpleNamespace(
            author=quem, timestamp=time.time(), content=SimpleNamespace(parts=[SimpleNamespace(text=texto)])))


def _t():
    return {f.__name__: f for f in construir_ferramentas(None)}


async def _verificar(**k):
    return await _t()["verificar_sobreposicao"](**{
        "descricao": "Diz quantos dias de descanso restam", "instrucoes": "REGRA NOVA", "capacidades": ["dias"], **k})


async def test_todos_os_cartoes_sao_comparados_sem_os_nomes(home, modelo):  # noqa: F811
    for i in range(s.CARTOES_POR_PERGUNTA + 5):  # nenhum tem palavras em comum com o novo
        _agente(home[0], name=f"agente_secreto_{i}", description=f"Work {i}")
    _skill(home[0], "skill-secreta", "agente_secreto_0")  # em teste: ainda não está em nenhum cartão
    r = await _verificar()
    assert r["status"] == "ok" and r["comparados"] == s.CARTOES_POR_PERGUNTA + 6 and r["pontos"] == []
    vistos = [e["does"] for tipo, d in modelo.perguntas if tipo == "Comparacoes" for e in d["existing"]]
    assert len(vistos) == len(set(vistos)) == r["comparados"] and "Works out working days." in vistos
    assert "secret" not in str(modelo.perguntas)


async def test_as_instrucoes_dos_outros_so_se_leem_para_ver_contradicoes_no_mesmo_tema(home, modelo):  # noqa: F811
    _agente(home[0], **SALDOS)
    _agente(home[0], name="frota", description="Books cars", instruction="REGRA DA FROTA")
    modelo.relacoes = {"holiday balance": s.TEMA}
    modelo.contradiz = {"22 dias": "25 dias", "FROTA": "x"}
    r = await _verificar()
    assert [e["nome"] for e in r["mesmo_tema_sem_sobreposicao"]] == ["saldos"]
    [p] = r["pontos"]
    assert (p["problema"], p["com"], p["regra_nova"]) == (s.CONTRADICAO, "saldos", "25 dias")
    comparacao, contradicao = modelo.perguntas
    assert "REGRA: 22" not in str(comparacao) and "FROTA" not in str(contradicao)


async def test_a_quem_cada_um_pede_ajuda_nao_e_contradicao(home, modelo, monkeypatch):  # noqa: F811
    _agente(home[0], **SALDOS)
    modelo.relacoes = {"holiday balance": s.TEMA}
    pedir = s._pedir_ao_modelo

    async def com_assuntos(instrucao, texto, esquema, m):
        if esquema is not s.Contradicoes:
            return await pedir(instrucao, texto, esquema, m)
        return s.Contradicoes(contradicoes=[s.Contradicao(numero=1, regra_nova=a, regra_existente="x", assunto=a)
                                            for a in ("ajuda", "limite", "origem_dos_dados", "outra_situacao")])

    monkeypatch.setattr(s, "_pedir_ao_modelo", com_assuntos)
    assert [p["regra_nova"] for p in (await _verificar())["pontos"]] == ["limite"]


@pytest.mark.parametrize("grau", [s.IGUAL, s.PARCIAL, s.AMBIGUO])
async def test_nao_grava_com_uma_sobreposicao_por_decidir(home, modelo, grau):  # noqa: F811
    _agente(home[0], **SALDOS)
    modelo.relacoes = {"holiday balance": grau}
    guardar = _t()["guardar_agente"]
    comp = ciclo.Componente(ciclo.AGENTE, NOVO["nome"])
    conversa = Conversa()
    r = await guardar(**NOVO, tool_context=conversa)
    assert r["status"] == "erro" and "saldos" in r["erros"][0] and "quantos dias tenho?" in r["erros"][0]
    assert not comp.existe
    conversa.diz("model", "O agente saldos já faz isto. Quer manter os dois?")
    conversa.diz("user", "Sim, quero os dois até março, que o antigo acaba.")
    boa = {"com": "saldos", "problema": s.SOBREPOSICAO, "decisao": "Ficam os dois até março", "palavras": "quero os dois até março"}
    # Uma decisão sobre outro problema, ou sem dizer o quê, não serve.
    for d in ({**boa, "problema": s.CONTRADICAO}, {**boa, "decisao": " "}):
        assert (await guardar(**NOVO, decisoes_sobreposicao=[d], tool_context=conversa))["status"] == "erro"
    r = await guardar(**NOVO, decisoes_sobreposicao=[boa], tool_context=conversa, simular=True)
    assert r["status"] == "simulado" and not comp.existe
    r = await guardar(**NOVO, decisoes_sobreposicao=[boa], tool_context=conversa)
    assert r["status"] == "ok"
    antes = (await _verificar(nome=NOVO["nome"]))["decisoes_anteriores"]
    assert "Sim, quero os dois até março, que o antigo acaba." in antes and "Compared with 1" in antes


async def test_uma_alteracao_tambem_e_verificada_mas_nao_contra_si_propria(home, modelo):  # noqa: F811
    guardar = _t()["guardar_agente"]
    assert (await guardar(**NOVO))["status"] == "ok"
    _skill(home[0], "skill-dele", NOVO["nome"])
    _agente(home[0], **SALDOS)
    modelo.perguntas.clear()
    modelo.relacoes = {"justificações": s.IGUAL, "working days": s.IGUAL}  # ele próprio e a skill dele
    assert (await guardar(**NOVO, alterar_existente=True))["status"] == "ok"
    assert [e["does"] for e in modelo.perguntas[0][1]["existing"]] == [SALDOS["description"]]
    assert "REGRA DA SKILL" in str(modelo.perguntas[1])  # as regras da skill dele têm de bater certo
    modelo.relacoes = {"holiday balance": s.PARCIAL}
    s.limpar_cache()
    r = await guardar(**dict(NOVO, descricao="Diz o saldo."), alterar_existente=True)
    assert r["status"] == "erro" and "saldos" in r["erros"][0]
    assert "saldo" not in ciclo.Componente(ciclo.AGENTE, NOVO["nome"]).definicao()["description"]


async def test_skill_compara_com_o_agente_que_a_aprende_e_com_outras_skills(home, modelo):  # noqa: F811
    _agente(home[0], **SALDOS)
    _skill(home[0], "dias-uteis", "saldos")
    skill = dict(nome="contar-dias", descricao="Conta dias.", instrucoes="Conta.", agentes=["saldos"], ferramentas=[],
                 testes=[{"pergunta": "a", "esperado": "b"}], area="Férias e ausências", dono="RH", palavras_chave=["contar dias"],
                 exemplos=["quantos dias são?", "conta de 1 a 5"])
    guardar = _t()["guardar_skill"]
    # Partilhar o tema com o agente que a aprende é natural; repetir o que ele já faz, ou outra skill, não.
    modelo.relacoes = {"holiday balance": s.PARCIAL}
    r = await _verificar(agentes_alvo=["saldos"])
    assert r["pontos"] == []
    assert {e["number"] for n, d in modelo.perguntas if n == "Contradicoes" for e in d["existing"]} == {1, 2}
    s.limpar_cache()
    modelo.relacoes = {"holiday balance": s.IGUAL, "working days": s.PARCIAL}
    r = await guardar(**skill)
    assert r["status"] == "erro" and "with saldos" in r["erros"][0] and "with dias-uteis" in r["erros"][0]


async def test_se_nao_der_para_verificar_nao_se_grava(home, modelo, monkeypatch):  # noqa: F811
    _agente(home[0], **SALDOS)
    modelo.saltar = {1}  # o modelo não fala de um dos cartões, nem à segunda
    r = await _t()["guardar_agente"](**NOVO)
    assert r["status"] == "erro" and "could not be done" in r["erros"][0] and len(modelo.perguntas) == 1

    async def falha(*_a):
        raise RuntimeError("429")

    monkeypatch.setattr(s, "_pedir_ao_modelo", falha)
    s.limpar_cache()
    r = await _verificar()
    assert r["status"] == "erro" and "429" in r["erro"]


async def test_gravar_o_que_ja_foi_verificado_nao_volta_a_perguntar(home, modelo):  # noqa: F811
    _agente(home[0], **SALDOS)
    await _verificar(**{k: NOVO[k] for k in ("descricao", "instrucoes", "capacidades", "exemplos")})
    n = len(modelo.perguntas)
    assert (await _t()["guardar_agente"](**NOVO))["status"] == "ok" and len(modelo.perguntas) == n


async def test_o_cartao_precisa_de_exemplos_de_perguntas(home):  # noqa: F811
    r = await _t()["guardar_agente"](**dict(NOVO, exemplos=["só uma"]))
    assert r["status"] == "erro" and "example questions" in r["erros"][0]
    assert (await _t()["guardar_agente"](**NOVO))["status"] == "ok"
    assert ciclo.Componente(ciclo.AGENTE, NOVO["nome"]).definicao()["exemplos"] == NOVO["exemplos"]


P = {"com": "saldos", "problema": s.SOBREPOSICAO, "decisao": "x"}


@pytest.mark.parametrize("falas, palavras, vale", [
    ([("model", "O saldos já faz isto."), ("user", "Mantém os dois até março")], "mantem os dois ATÉ março", True),
    ([("model", "O saldos já faz isto. Mantemos os dois?"), ("user", "Sim")], "sim", True),
    ([("model", "O saldos já faz isto."), ("user", "sim mas explica melhor")], "sim", False),  # curta demais para citar em parte
    ([("model", "O saldos já faz isto."), ("user", "Quero mesmo um agente novo")], "quero manter os dois", False),  # inventada
    ([("model", "O saldos já faz isto. Ficam os dois até março")], "ficam os dois até março", False),  # disse-o o assistente
    ([("model", "Já existe quem faça isto."), ("user", "Mantém os dois")], "mantém os dois", False),  # não disse com quem
    ([("user", "Mantém os dois"), ("model", "O saldos já faz isto.")], "mantém os dois", False),  # ainda não sabia
    ([("model", "O saldos já faz isto."), ("user", '[Context]{"x": "mantém os dois agora"}\n[The person now says]\nnão sei')],
     "mantém os dois agora", False),  # escreveu-o a plataforma
    ([("model", "O saldos já faz isto."), ("user", "Mantém os dois")], "", False),
])
def test_so_vale_uma_decisao_que_a_pessoa_escreveu(falas, palavras, vale):
    from fleet import decisoes

    c = Conversa()
    c.diz("user", "Mantém os dois até março, sim")  # antes de se saber da sobreposição: nunca conta
    decisoes.mostrar(c, [P])
    for f in falas:
        c.diz(*f)
    validas, erros = decisoes.confirmar([{**P, "palavras": palavras}], c)
    assert bool(validas) == vale and bool(erros) != vale


def test_a_razao_dada_mais_tarde_junta_se_a_decisao():
    from fleet import decisoes

    c = Conversa()
    decisoes.mostrar(c, [P])
    c.diz("model", "O saldos já faz isto.")
    c.diz("user", "Quero o novo na mesma")
    [d], _ = decisoes.confirmar([{**P, "palavras": "quero o novo na mesma"}], c)
    c.diz("user", "É que o antigo acaba em março")
    [d], _ = decisoes.confirmar([{**P, "palavras": "o antigo acaba em março"}], c, [d])
    assert d["mensagem"] == "Quero o novo na mesma / É que o antigo acaba em março"
    for palavras in ("quero o novo na mesma", "o antigo acaba em março", "inventada pelo modelo"):  # não se repete nem se perde
        [outra], erros = decisoes.confirmar([{**P, "palavras": palavras}], c, [d])
        assert outra["mensagem"] == d["mensagem"] and not erros


def test_a_razao_dada_ao_confirmar_o_resumo_fica_no_historico():
    from fleet import decisoes

    c = Conversa()
    decisoes.mostrar(c, [P])
    c.diz("model", "O saldos já faz isto.")
    c.diz("user", "Quero manter os dois")
    c.diz("model", "Resumo. Posso criar?")
    c.diz("user", "Sim, é só até março")
    [d], _ = decisoes.confirmar([{**P, "palavras": "quero manter os dois"}], c, com_a_ultima=True)
    assert d["mensagem"] == "Quero manter os dois / Sim, é só até março"


async def test_numa_conversa_real_do_adk(home, modelo):  # noqa: F811
    """Com o Runner do ADK: a decisão inventada é recusada; a escrita pela pessoa, no turno seguinte, vale."""
    from typing import AsyncGenerator

    from google.adk.models import BaseLlm, LlmRequest, LlmResponse
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    from fleet.criador import criar_criador
    from fleet.plataforma import conversar
    from tests.test_criador_ciclo import _call, _text

    _agente(home[0], **SALDOS)
    modelo.relacoes = {"holiday balance": s.IGUAL}
    decisao = [{**P, "decisao": "os dois", "palavras": "fica com os dois"}]

    class Guiao(BaseLlm):
        model: str = "guiao"

        async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
            resposta = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
            yield _text("O agente saldos já faz isto. " + str(resposta[0].response)) if resposta else _call(
                "guardar_agente", {**NOVO, "decisoes_sobreposicao": decisao})

    runner = Runner(app_name="t", agent=criar_criador(None, Guiao()), session_service=InMemorySessionService())
    r1 = await conversar(runner, "cria e fica com os dois", None, "portal")
    assert "not taken by the person" in r1["resposta"]
    r2 = await conversar(runner, "não sei", r1["sessao"], "portal")
    assert "not taken by the person" in r2["resposta"]
    r3 = await conversar(runner, "pronto, fica com os dois", r1["sessao"], "portal")
    assert r3["ferramentas"][0]["status"] == "ok", r3


@pytest.mark.parametrize("depende, vai_acabar", [(True, True), (True, False), (False, True)])
async def test_avisa_se_o_novo_precisa_do_que_vai_acabar(home, modelo, depende, vai_acabar):  # noqa: F811
    _agente(home[0], **SALDOS)
    modelo.relacoes = {"holiday balance": s.IGUAL}
    modelo.dependencia = {"depende": depende, "vai_acabar": vai_acabar, "para_que": "the holiday balance"}
    guardar, c = _t()["guardar_agente"], Conversa()
    await guardar(**NOVO, simular=True, tool_context=c)
    assert not [p for p in modelo.perguntas if p[0] == "Dependencia"]  # ainda não há decisão
    c.diz("model", "O saldos já faz isto.")
    c.diz("user", "Fica o novo, que o antigo acaba em março")
    decisao = [{**P, "palavras": "fica o novo"}]
    simulado = await guardar(**NOVO, simular=True, tool_context=c, decisoes_sobreposicao=decisao)
    gravado = await guardar(**NOVO, tool_context=c, decisoes_sobreposicao=decisao)
    assert (simulado["status"], gravado["status"]) == ("simulado", "ok")  # avisa, não impede
    [(_, pergunta)] = [p for p in modelo.perguntas if p[0] == "Dependencia"]
    assert pergunta["person_wrote"] == ["Fica o novo, que o antigo acaba em março"] and pergunta["new"]["tools"]
    historico = ciclo.Componente(ciclo.AGENTE, NOVO["nome"]).ler_ciclo()["historico"][-1]["detalhe"]
    for r in (simulado, gravado):
        assert ("avisar_a_pessoa" in r) == (depende and vai_acabar)
        assert all(f"({n})" in aviso for aviso in r.get("avisar_a_pessoa", []) for n in (1, 2, 3))  # as três saídas
    assert ("saldos is going to end" in historico) == (depende and vai_acabar)


async def test_se_nao_der_para_ver_a_dependencia_grava_na_mesma(home, modelo, monkeypatch):  # noqa: F811
    async def falha(*_a):
        raise RuntimeError("429")

    monkeypatch.setattr(s, "_pedir_ao_modelo", falha)
    assert await s.dependencias("x", [], [{**P, "mensagem": "acaba"}], {"saldos": "y"}, "m") == []


async def test_as_instrucoes_nao_nomeiam_outros_agentes(home, modelo):  # noqa: F811
    _agente(home[0], **{**SALDOS, "name": "saldos_ferias"})
    guardar = _t()["guardar_agente"]
    r = await guardar(**{**NOVO, "instrucoes": "Pergunta ao saldos_ferias o saldo."}, simular=True)
    assert r["status"] == "erro" and "saldos_ferias" in " ".join(r["erros"])
    r = await guardar(**{**NOVO, "instrucoes": "Pede o saldo de férias a quem o tiver."}, simular=True)
    assert r["status"] == "simulado"


async def test_a_verificacao_lembra_que_se_podem_manter_os_dois(home, modelo):  # noqa: F811
    _agente(home[0], **SALDOS)
    args = {"descricao": "Diz o saldo.", "instrucoes": "", "capacidades": ["saldo"]}
    assert "nota" not in await _t()["verificar_sobreposicao"](**args)
    modelo.relacoes = {"holiday balance": s.IGUAL}
    assert "keep things as they are" in (await _t()["verificar_sobreposicao"](**{**args, "descricao": "Diz os dias."}))["nota"]

"""Ao criar ou alterar, o criador compara o cartão com o de todos os que existem e não grava sem resolver."""

import json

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

    m = M()
    m.relacoes, m.contradiz, m.perguntas, m.saltar = {}, {}, [], set()

    async def pedir(instrucao, texto, esquema, _modelo):
        dados = json.loads(texto)
        m.perguntas.append((esquema.__name__, dados))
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


@pytest.mark.parametrize("grau", [s.IGUAL, s.PARCIAL, s.AMBIGUO])
async def test_nao_grava_com_uma_sobreposicao_por_decidir(home, modelo, grau):  # noqa: F811
    _agente(home[0], **SALDOS)
    modelo.relacoes = {"holiday balance": grau}
    guardar = _t()["guardar_agente"]
    comp = ciclo.Componente(ciclo.AGENTE, NOVO["nome"])
    r = await guardar(**NOVO)
    assert r["status"] == "erro" and "saldos" in r["erros"][0] and "quantos dias tenho?" in r["erros"][0]
    assert not comp.existe
    # Uma decisão sobre outro problema, ou sem dizer o quê, não serve.
    for d in ({"com": "saldos", "problema": s.CONTRADICAO, "decisao": "fica"}, {"com": "saldos", "problema": s.SOBREPOSICAO, "decisao": " "}):
        assert (await guardar(**NOVO, decisoes_sobreposicao=[d]))["status"] == "erro"
    r = await guardar(**NOVO, decisoes_sobreposicao=[
        {"com": "saldos", "problema": s.SOBREPOSICAO, "decisao": "O Pedro quer os dois até março"}])
    assert r["status"] == "ok"
    antes = (await _verificar(nome=NOVO["nome"]))["decisoes_anteriores"]
    assert "O Pedro quer os dois até março" in antes and "Compared with 1" in antes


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

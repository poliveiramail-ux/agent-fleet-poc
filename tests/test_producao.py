"""Processos, fase 4: as áreas aprovam, entra tudo em produção ao mesmo tempo e os pedidos passam a ser a sério."""

from __future__ import annotations

import httpx
import pytest
from test_construcao import (  # noqa: F401  (modelo e portal são fixtures)
    NOME, NOVOS, SKILL, agente, disponibilizar, fazer, fechar_o_resto, modelo, portal, propor,
)
from test_execucao import assentar, decidir, mundo, passo  # noqa: F401  (mundo é uma fixture)
from test_processos import casa  # noqa: F401  (casa é uma fixture)

from fleet import areas, cache_ficheiros, caminhos, ciclo, construcao, execucao, pendentes, processos
from fleet.plataforma import copias_desejadas

AREAS = {"Recrutamento", "Jurídico laboral", "Processamento salarial", "Férias e ausências", "Informática"}


def certos(c: ciclo.Componente) -> None:
    for i in range(len(c.testes)):
        c.guardar_resposta(i, "ok")
        c.marcar(i, True)


def passar_os_casos(n: int = 0) -> None:
    """Como se alguém tivesse corrido cada caso de teste com os agentes de agora, e estivesse tudo certo."""
    p = processos.ler(NOME)
    for i, c in enumerate(p["casos_de_teste"]):
        execucao.gravar({"id": f"proc-{n + i:012x}", "processo": NOME, "titulo": p["titulo"], "area": p["area"], "stage": "teste", "pedido": "x",
                         "por": "Pedro", "em": f"2026-01-01T00:00:{n + i:02d}", "caso": c, "passos": [], "historico": [], "fim": {"em": "x"},
                         "assinatura": processos.assinatura(p), "versoes": processos.versoes(p),
                         "veredicto": {"certo": True, "por": "Pedro", "em": "", "nota": ""}})


def em_producao():
    return {n for n, stage in copias_desejadas({}) if stage == "producao"}


@pytest.fixture
def pronto(portal, modelo, monkeypatch):  # noqa: F811
    """O processo do exemplo em teste, com tudo certo e à espera das áreas."""
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    disponibilizar(monkeypatch)
    fazer(portal, "/verificar")
    fechar_o_resto(portal)
    fazer(portal, "/teste")
    agente("saldos_ferias").publicar("Pedro")  # o que já existia estava em produção
    areas.manter()
    for c in ciclo.listar():
        certos(c)
    passar_os_casos()
    return portal


def aprovar_todas(portal):  # noqa: F811
    for a in portal.get(f"/api/processos/{NOME}").json()["aprovacoes"]["areas"]:
        p = fazer(portal, "/aprovar", area=a["area"], por=a["quem"][0])
    return p


def test_entra_tudo_em_producao_com_a_ultima_area(pronto):
    a = pronto.get(f"/api/processos/{NOME}").json()["aprovacoes"]
    assert a["falta"] == [] and {x["area"] for x in a["areas"]} == AREAS and not any(x["falta"] for x in a["areas"])
    juridico = next(x for x in a["areas"] if x["area"] == "Jurídico laboral")
    assert {c["nome"] for c in juridico["componentes"]} == {"contratos_trabalho", "principal_juridico_laboral"}
    avisos = [x for x in pendentes.requisitos_em_falta() if x["responsavel"].startswith("Approver of")]
    assert len(avisos) == 5

    assert "Only Rui" in fazer(pronto, "/aprovar", 409, area="Informática", por="Pedro")["detail"]
    for area in sorted(AREAS - {"Informática"}):
        p = fazer(pronto, "/aprovar", area=area)
    assert p["estado"] == "teste" and em_producao() == {"saldos_ferias"}  # à espera da última
    p = fazer(pronto, "/aprovar", area="Informática", por="Rui")
    assert p["estado"] == "producao" and p["publicado"]["por"] == "Pedro, Rui"
    assert em_producao() >= NOVOS | {"saldos_ferias", "principal_informatica"}
    assert ciclo.Componente(ciclo.SKILL, SKILL).estado() == ciclo.PRODUCAO
    assert agente("contas_acessos").ler_ciclo()["aprovado_por"] == "Rui"
    assert {r["agente"] for r in caminhos.referencias("contratos_trabalho", "producao")} == {"registo_salarial", "contas_acessos", "saldos_ferias"}
    assert not [x for x in pendentes.requisitos_em_falta() if x["tipo"] == "processo"]


def test_uma_alteracao_antes_do_fim_anula_as_aprovacoes_e_os_testes(pronto):
    fazer(pronto, "/aprovar", area="Recrutamento")
    f = agente("registo_salarial").ficheiro
    f.write_text(f.read_text(encoding="utf-8").replace("You do the steps", "Tu fazes os passos"), encoding="utf-8")
    cache_ficheiros.limpar()
    a = pronto.get(f"/api/processos/{NOME}").json()["aprovacoes"]
    assert "0 of 3" in a["falta"][0] and not any(x["aprovada"] for x in a["areas"])
    assert "Test cases" in fazer(pronto, "/aprovar", 409, area="Recrutamento")["detail"]


def test_as_perguntas_de_cada_agente_tambem_contam(pronto):
    agente("contratos_trabalho").marcar(0, False, nota="errado")
    a = pronto.get(f"/api/processos/{NOME}").json()["aprovacoes"]
    assert [x["area"] for x in a["areas"] if x["falta"]] == ["Jurídico laboral"]
    assert "marked wrong" in fazer(pronto, "/aprovar", 409, area="Jurídico laboral")["detail"]
    # Outra área pode aprovar antes, mas a última não entra sem isto.
    fazer(pronto, "/aprovar", area="Recrutamento")


def mudar_instrucoes(nome):
    c = agente(nome)
    areas.gravar_definicao(c, {**c.definicao(), "instruction": "Outra maneira de fazer."})
    certos(c)
    return c


def test_mudar_um_agente_obriga_a_passar_outra_vez_os_testes_do_processo(pronto):
    aprovar_todas(pronto)
    c = mudar_instrucoes("saldos_ferias")  # não foi o processo que o criou, mas usa-o
    assert c.estado() == ciclo.PRODUCAO_ALTERADO and "saldos_ferias" in em_producao()
    r = pronto.post("/api/aprovar/agente/saldos_ferias", json={"por": "Pedro"})
    assert r.status_code == 409 and "is in production and uses it" in r.json()["detail"]
    [aviso] = [x for x in pendentes.requisitos_em_falta() if x["tipo"] == "processo"]
    assert aviso["detalhe"].endswith("saldos_ferias") and "0 of 3" in aviso["como"]
    assert processos.estado(processos.ler(NOME)) == processos.PRODUCAO  # a versão aprovada continua a servir
    passar_os_casos(10)
    assert "is in production and uses it" not in " ".join(c.motivos_para_nao_aprovar("Pedro"))
    # Um agente criado com o processo, já em produção, segue a mesma regra e pode ir sozinho.
    c = mudar_instrucoes("contratos_trabalho")
    assert "uses it" in " ".join(c.motivos_para_nao_aprovar("Pedro"))
    passar_os_casos(20)
    assert c.aprovar("Pedro") == ["contratos_trabalho"]


def test_mudar_o_processo_nao_tira_a_versao_aprovada(pronto, modelo):  # noqa: F811
    p = aprovar_todas(pronto)
    passos = [x for x in p["passos"] if x["quem"] != "contas_acessos"]
    passos = [{**x, "depois_de": [n for n in x["depois_de"] if n in {y["numero"] for y in passos}]} for x in passos]
    limpos = [{k: v for k, v in x.items() if k not in ("nivel", "situacao", "skill_novo")} for x in passos]
    for x in limpos:
        x["ferramentas"] = [{k: v for k, v in f.items() if k != "existe"} for f in x["ferramentas"]]
    propor(pronto, modelo, NOME, passos=limpos, agentes=[a for a in p["agentes"] if a["nome"] != "contas_acessos"])
    p = pronto.get(f"/api/processos/{NOME}").json()
    assert p["estado"] == "alterada" and p["publicado"]
    fazer(pronto, "/aceitar")
    assert "contas_acessos" in em_producao()  # a versão aprovada ainda o usa
    fechar_o_resto(pronto)
    fazer(pronto, "/teste")
    for c in ciclo.listar():
        if c.estado() != ciclo.PRODUCAO:
            certos(c)
    passar_os_casos(10)
    p = aprovar_todas(pronto)
    assert p["estado"] == "producao" and "contas_acessos" not in em_producao()


def test_tirar_de_producao_e_apagar(pronto):
    aprovar_todas(pronto)
    assert "Take it out" in pronto.delete(f"/api/processos/{NOME}").json()["detail"]
    assert "Say why" in fazer(pronto, "/tirar", 409)["detail"]
    p = fazer(pronto, "/tirar", motivo="já não se usa")
    assert p["estado"] == "teste" and p["publicado"] is None and em_producao() >= NOVOS
    assert "doesn't take real requests" in fazer(pronto, "/executar", 409, pedido="x", a_serio=True)["detail"]
    # Sem nada de novo, só a área dona volta a aprovar.
    [a] = p["aprovacoes"]["areas"]
    assert a["componentes"] == [] and fazer(pronto, "/aprovar", area=a["area"])["estado"] == "producao"
    fazer(pronto, "/tirar", motivo="fim")
    assert pronto.delete(f"/api/processos/{NOME}").status_code == 200 and em_producao() >= NOVOS


# --- pedidos a sério ------------------------------------------------------------------------
@pytest.fixture
def a_serio(mundo):  # noqa: F811
    """O mesmo processo de test_execucao.py, já aprovado."""
    p = processos.ler(NOME)
    p["publicado"] = {"em": "", "por": "Pedro", "em_teste": p["em_teste"], **{k: p[k] for k in ("titulo", "descricao", "area", "passos")}}
    processos.gravar(p)
    mundo.stages = "producao"
    return mundo


async def ate_ao_diretor():
    id_ = execucao.comecar_a_serio(NOME, "Admitir a Maria", "Pedro", email="Pedro@empresa.pt")
    return id_, await assentar(id_)


async def test_um_pedido_real_nao_simula_e_corre_a_versao_aprovada(a_serio):
    p = processos.ler(NOME)
    p["passos"][0]["titulo"] = "Outro título"  # a proposta mudou depois de aprovada
    processos.gravar(p)
    id_, r = await ate_ao_diretor()
    assert r["stage"] == "producao" and passo(r, 1)["titulo"] != "Outro título"
    assert "simular" not in a_serio.pedidos[0].meta and a_serio.pedidos[0].meta["passo"] == "1"
    assert "adiantar" not in passo(r, 3)["acoes"]
    with pytest.raises(ValueError):
        await decidir(id_, 3, "adiantar")
    [aviso] = execucao.pendentes()
    assert "(test run)" not in aviso["de"]
    await decidir(id_, 3, "aprovar")
    assert (await decidir(id_, 6, "aprovar"))["estado"] == "acabada"


@pytest.mark.parametrize("erro,pedidos", [(RuntimeError("timeout"), 1), ("RESULT: FAILED sem acesso", 1), (httpx.ConnectError("x"), 3)])
async def test_um_passo_que_altera_dados_nao_se_repete_sozinho(a_serio, erro, pedidos):
    a_serio.respostas[8] = [erro] * 3  # acrescenta uma linha à Sheet
    a_serio.respostas[2] = [RuntimeError("caiu")]  # só escreve o contrato: pode repetir
    id_, _ = await ate_ao_diretor()
    r = await decidir(id_, 3, "aprovar")
    assert passo(r, 2)["estado"] == "feito" and passo(r, 8)["estado"] == "falhou"
    assert sum(p.passo == 8 for p in a_serio.pedidos) == pedidos
    assert ("may already be done" in passo(r, 8)["espera"]) == (pedidos == 1)


async def test_depois_de_um_reinicio_ve_se_o_que_altera_dados(a_serio):
    id_, _ = await ate_ao_diretor()
    ex = execucao.ler(id_)
    for n in (2, 8):
        passo(ex, n)["estado"] = "a_correr"
    execucao.gravar(ex)
    execucao.retomar()
    r = await assentar(id_)
    assert passo(r, 8)["estado"] == "falhou" and "restarted" in passo(r, 8)["espera"] and passo(r, 2)["estado"] == "feito"


async def test_o_que_ja_estava_feito_nao_se_faz_duas_vezes(a_serio):
    a_serio.respostas[9] = ["RESULT: FAILED não chegou"] * 2
    id_, _ = await ate_ao_diretor()
    await decidir(id_, 3, "aprovar")
    r = await decidir(id_, 6, "aprovar")
    assert passo(r, 9)["estado"] == "falhou"
    await decidir(id_, 9, "voltar", "o nome está mal escrito", para=2)
    await decidir(id_, 3, "aprovar")
    ultimo = [p for p in a_serio.pedidos if p.passo == 8][-1]
    assert "already done once" in ultimo.texto and "Feito o passo 8." in ultimo.texto


def test_um_processo_por_aprovar_nao_recebe_pedidos(mundo):  # noqa: F811
    with pytest.raises(execucao.NaoPode, match="isn't in production"):
        execucao.comecar_a_serio(NOME, "x", "Pedro", email="Pedro@empresa.pt")

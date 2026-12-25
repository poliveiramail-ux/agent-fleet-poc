"""Processos, fase 2: aceitar a proposta, reunir os requisitos e passar o processo inteiro a teste."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from google.genai import types
from test_processos import (  # noqa: F401  (casa é uma fixture)
    ArquitetoFalso, _muda_passo, _resposta, admissao, casa, completa, dizer, ferramenta,
)

from fleet import aprovadores, caminhos, catalogo, ciclo, construcao, fontes, pendentes, processos, redator
from fleet.plataforma import copias_desejadas

NOME = "admissao_de_um_colaborador"
NOVOS = {"admissao_colaboradores", "contratos_trabalho", "registo_salarial", "contas_acessos"}
SKILL = "saldo-inicial-ferias"


class Modelo(ArquitetoFalso):
    """Assistente e redator: quando lhe pedem uma definição, escreve-a."""

    escritos: list = []
    falha_em: str = ""

    async def generate_content_async(self, llm_request, stream=False):
        texto = " ".join(p.text for p in llm_request.contents[-1].parts if p.text)
        if not texto.startswith('{"write"'):
            async for r in super().generate_content_async(llm_request, stream):
                yield r
            return
        nome = json.loads(texto)["what_it_does"]["nome"]
        self.escritos.append(nome)
        if nome == self.falha_em:
            yield _resposta(types.Part(text="I can't do that."))
            return
        yield _resposta(types.Part(text=json.dumps({
            "instrucoes": f"You do the steps of {nome}, with what is under AGREED FOR THIS PROCESS: at the end.", "testes": [{"pergunta": "Faz isto", "esperado": "Feito"}]})))


@pytest.fixture
def modelo():
    return Modelo(propostas=[], pedidos=[], escritos=[])


@pytest.fixture
def portal(casa, modelo, monkeypatch):  # noqa: F811
    from fastapi.testclient import TestClient

    from fleet.portal import create_app

    monkeypatch.setattr(fontes, "erro_de_acesso", lambda f: "")
    sincronizacoes = []

    async def sincronizar():
        sincronizacoes.append(1)

    plataforma = SimpleNamespace(instancias={}, erros={}, registry_url="", sincronizar=sincronizar)
    cliente = TestClient(create_app(plataforma, modelo))
    cliente.sincronizacoes = sincronizacoes
    return cliente


def agente(nome):
    return ciclo.Componente(ciclo.AGENTE, nome)


def fazer(portal, caminho, estado=200, **corpo):
    r = portal.post(f"/api/processos/{NOME}{caminho}", json={"por": "Pedro", **corpo})
    assert r.status_code == estado, r.text
    return r.json()


def propor(portal, modelo, processo="", **mudar):
    modelo.propostas.append(admissao(**mudar) if "passos" not in mudar else {**admissao(), **mudar})
    r = dizer(portal, "propõe", **({"processo": processo} if processo else {}))
    assert r["processo"] == NOME, r
    return r


def em_teste():
    return {n for n, stage in copias_desejadas({}) if stage == "teste"}


def disponibilizar(monkeypatch):
    """O que as outras pessoas fazem fora do portal: a área nova, as ferramentas e os acessos."""
    lista = aprovadores._ler()
    monkeypatch.setattr(aprovadores, "_ler", lambda: [*lista, {"area": "Informática", "aprovador": "Rui", "suplente": "", "ativo": "sim"}])
    aprovadores.limpar_cache()
    for t in ("pedir_assinatura", "criar_colaborador", "criar_conta"):
        monkeypatch.setitem(catalogo.CATALOGO, t, catalogo.CATALOGO["data_hoje"])


def fechar_o_resto(portal):
    for r in portal.get(f"/api/processos/{NOME}").json()["requisitos"]:
        if r["tipo"] == "definicao":
            fazer(portal, "/requisitos", id=r["id"], acao="definir", prazo="o que a lei disser", se_recusar="Avisa o dono")
        elif r["tipo"] == "outro":
            fazer(portal, "/requisitos", id=r["id"], acao="confirmar", nota="feito")


def test_aceitar_cria_rascunhos_que_nao_correm_e_os_avisos_ficam_no_portal(portal, modelo):
    antes = agente("saldos_ferias").versao()
    propor(portal, modelo)
    assert pendentes.requisitos_em_falta() == []  # uma proposta por aceitar não pede nada a ninguém
    assert fazer(portal, "/aceitar", 409, por=" ")["detail"] == "Enter your name."

    p = fazer(portal, "/aceitar")
    assert p["estado"] == "requisitos" and set(p["existem"]) == NOVOS | {SKILL}
    assert set(modelo.escritos) == NOVOS | {SKILL} and portal.sincronizacoes
    for nome in NOVOS:
        c = agente(nome)
        assert c.estado() == ciclo.RASCUNHO and c.processo == NOME and c.testes and c.dono == "Pedro"
        assert "goes to production as a whole" in " ".join(c.motivos_para_nao_aprovar("Pedro"))
    d = agente("contas_acessos").definicao()
    assert d["area"] == "Informática" and d["ferramentas"] == [] and d["ferramentas_pedidas"][0]["tipo"] == "criar_conta"
    # O agente que já existia não muda; o que lhe falta vem na skill, também em rascunho.
    skill = ciclo.Componente(ciclo.SKILL, SKILL)
    assert agente("saldos_ferias").versao() == antes and skill.estado() == ciclo.RASCUNHO
    assert skill.ferramentas == [{"tipo": "sheet_acrescentar", "fonte": "ferias"}]
    assert em_teste() == {"saldos_ferias"} and copias_desejadas({})[("saldos_ferias", "teste")]["extra"] == []

    avisos = portal.get("/api/pendentes").json()["pendentes"]
    quem = {a["detalhe"]: a["responsavel"] for a in avisos}
    assert quem["Area Informática in the approvers Sheet, with an approver"] == "Platform administrators"
    assert quem["Tool criar_conta: Cria a conta de email"] == "Technical team"
    assert quem["Minuta do contrato"] == "Jurídico laboral"
    assert {a["ligacao"] for a in avisos} == {f"#processos/{NOME}"} and len(avisos) == p["em_falta"]
    assert fazer(portal, "/aceitar", 409)["detail"].endswith("already accepted.")


def test_se_uma_definicao_falhar_nao_se_cria_nada(casa, portal, modelo):  # noqa: F811
    propor(portal, modelo)
    modelo.falha_em = "registo_salarial"
    erro = fazer(portal, "/aceitar", 409)["detail"]
    assert "nothing was created" in erro and "registo_salarial" in erro
    assert modelo.escritos.count("registo_salarial") == 2  # tentou outra vez
    assert not (casa / "skills").exists() and [c.nome for c in ciclo.listar()] == ["saldos_ferias"]
    assert processos.listar()[0]["estado"] == "proposta"


def test_o_processo_inteiro_entra_em_teste_so_com_tudo_pronto(portal, modelo, monkeypatch):
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    assert "Tool criar_conta" in fazer(portal, "/teste", 409)["detail"]
    disponibilizar(monkeypatch)
    p = fazer(portal, "/verificar")
    assert {r["tipo"] for r in p["requisitos"]} == {"definicao", "outro"}  # o resto fechou-se sozinho
    assert em_teste() == {"saldos_ferias"}  # um agente já completo espera pelos outros

    fechar_o_resto(portal)
    p = portal.get(f"/api/processos/{NOME}").json()
    assert p["em_falta"] == 0 and p["estado"] == "requisitos"
    [aviso] = pendentes.requisitos_em_falta()
    assert aviso["detalhe"].startswith("Everything is ready")
    p = fazer(portal, "/teste")
    assert p["estado"] == "teste" and p["em_teste"]["por"] == "Pedro" and pendentes.requisitos_em_falta() == []

    assert em_teste() >= NOVOS | {"saldos_ferias"} and copias_desejadas({})[("saldos_ferias", "teste")]["extra"] == [SKILL]
    d = agente("contas_acessos").definicao()
    assert d["ferramentas"] == [{"tipo": "criar_conta", "fonte": ""}] or d["ferramentas"] == [{"tipo": "criar_conta"}]
    assert "ferramentas_pedidas" not in d
    # O que as pessoas definiram chega às instruções, só a quem precisa.
    assert "AGREED FOR THIS PROCESS:\n- Minuta do contrato: feito" in agente("contratos_trabalho").definicao()["instruction"]
    assert "\nAGREED" not in agente("contas_acessos").definicao()["instruction"]  # um acesso não é uma definição
    # Os novos nascem com referências; o que já existia descobre-as em pedidos, como sempre.
    assert {r["agente"] for r in caminhos.referencias("contratos_trabalho", "teste")} == {"registo_salarial", "contas_acessos", "saldos_ferias"}
    assert caminhos.referencias("saldos_ferias", "teste") == [] and caminhos.referencias("contratos_trabalho", "producao") == []
    assert "never to start their step" in caminhos.instrucao("contratos_trabalho", "teste")
    # Cada um continua sem poder ir sozinho para produção.
    for r in range(len(agente("contas_acessos").testes)):
        agente("contas_acessos").guardar_resposta(r, "ok")
        agente("contas_acessos").marcar(r, True)
    r = portal.post("/api/aprovar/agente/contas_acessos", json={"por": "Rui"})
    assert r.status_code == 409 and "as a whole" in r.json()["detail"]


def test_um_requisito_recusado_espera_por_outra_solucao(portal, modelo):
    propor(portal, modelo)
    p = fazer(portal, "/aceitar")
    req = {r["detalhe"]: r for r in p["requisitos"]}
    acesso = req["Access to Software salarial (criar colaboradores)"]
    ferramenta_ = req["Tool criar_conta: Cria a conta de email"]
    assert "Say why" in fazer(portal, "/requisitos", 409, id=acesso["id"], acao="recusar")["detail"]
    assert "by itself" in fazer(portal, "/requisitos", 409, id=ferramenta_["id"], acao="confirmar")["detail"]
    assert "Open the page again" in fazer(portal, "/requisitos", 409, id="outro", acao="confirmar")["detail"]

    p = fazer(portal, "/requisitos", id=acesso["id"], acao="recusar", nota="não damos escrita")
    r = next(r for r in p["requisitos"] if r["id"] == acesso["id"])
    assert (r["estado"], r["por"], r["nota"]) == ("recusado", "Pedro", "não damos escrita")
    aviso = next(a for a in pendentes.requisitos_em_falta() if a["detalhe"].startswith("Refused"))
    assert aviso["responsavel"] == "Process owner" and "não damos escrita" in aviso["como"]
    dizer(portal, "e agora?", processo=NOME)  # o assistente fica a saber da recusa
    assert "não damos escrita" in modelo.pedidos[-1] and modelo.pedidos[-1].endswith("e agora?")
    assert portal.get(f"/api/processos/{NOME}").json()["conversa"][-2]["texto"] == "e agora?"
    p = fazer(portal, "/requisitos", id=acesso["id"], acao="reabrir")
    assert next(r for r in p["requisitos"] if r["id"] == acesso["id"])["estado"] == "aberto"


def test_uma_fonte_que_nao_abre_e_um_requisito(portal, modelo, monkeypatch):
    monkeypatch.setattr(fontes, "erro_de_acesso", lambda f: "no permission")
    propor(portal, modelo)
    p = fazer(portal, "/aceitar")
    [r] = [r for r in p["requisitos"] if r["tipo"] == "fonte"]
    assert r["detalhe"] == "Access to the data source ferias: no permission" and r["passos"] == [8]
    monkeypatch.setattr(fontes, "erro_de_acesso", lambda f: "")
    portal.post("/api/pendentes/verificar", json={})
    assert not [r for r in portal.get(f"/api/processos/{NOME}").json()["requisitos"] if r["tipo"] == "fonte"]


def test_mudar_depois_de_aceite_pede_outra_aceitacao_e_so_reescreve_o_que_mudou(portal, modelo, monkeypatch):
    disponibilizar(monkeypatch)
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    fechar_o_resto(portal)
    fazer(portal, "/teste")
    modelo.escritos.clear()

    # O acesso aos salários passa a ser feito por uma pessoa: o registo_salarial deixa de ser preciso.
    novo = admissao()
    _muda_passo(5, tipo="pessoa", quem="Técnico de salários", ferramentas=[], sistema="", acesso="",
                prazo="1 dia", se_recusar="Avisa o dono")(novo)
    _muda_passo(7, descricao="Cria a conta e o crachá.")(novo)
    novo["agentes"] = [a for a in novo["agentes"] if a["nome"] != "registo_salarial"]
    propor(portal, modelo, NOME, **novo)
    p = portal.get(f"/api/processos/{NOME}").json()
    assert p["estado"] == "alterada" and [a["detalhe"] for a in pendentes.requisitos_em_falta()] == [
        "The proposal changed and has to be accepted again"]
    assert "contas_acessos" in em_teste()  # até alguém aceitar, fica como estava

    p = fazer(portal, "/aceitar")
    assert p["estado"] == "requisitos" and modelo.escritos == ["contas_acessos"]
    assert agente("registo_salarial").estado() == ciclo.RETIRADO
    assert em_teste() == {"saldos_ferias"}  # o processo inteiro volta a esperar

    # Voltar atrás: o que tinha sido retirado é escrito outra vez.
    propor(portal, modelo, NOME)
    fazer(portal, "/aceitar")
    assert agente("registo_salarial").estado() == ciclo.RASCUNHO


def test_so_mudar_os_prazos_nao_pede_outra_aceitacao(portal, modelo):
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    novo = admissao()
    _muda_passo(6, prazo="5 dias", se_recusar="Avisa")(novo)
    propor(portal, modelo, NOME, **novo)
    p = portal.get(f"/api/processos/{NOME}").json()
    assert p["estado"] == "requisitos" and not [r for r in p["requisitos"] if r["tipo"] == "definicao"]


def test_apagar_o_processo_retira_o_que_ele_criou(portal, modelo):
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    assert portal.delete(f"/api/processos/{NOME}").status_code == 200
    assert {c.nome for c in ciclo.listar() if c.estado() != ciclo.RETIRADO} == {"saldos_ferias"}
    assert pendentes.requisitos_em_falta() == []


def test_um_agente_que_existe_so_ganha_ferramentas_por_uma_skill(casa):  # noqa: F811
    p = admissao(skills=[])
    _muda_passo(8, skill="")(p)
    assert any("Teach it a new skill" in e for e in processos.validar(completa(p)))
    _muda_passo(8, ferramentas=[ferramenta("sheet_ler", "ferias")])(p)  # esta já a tem
    assert processos.validar(completa(p)) == []


def test_o_email_de_um_passo_tambem_vem_na_skill(casa):  # noqa: F811
    p = admissao()
    _muda_passo(8, ferramentas=[ferramenta("sheet_acrescentar", "ferias"), ferramenta("email_enviar")])(p)
    p = completa(p)
    assert processos.validar(p) == []
    existem, faltam = construcao._ferramentas(p, ciclo.SKILL, p["skills"][0])
    assert [f["tipo"] for f in existem] == ["sheet_acrescentar", "email_enviar"] and faltam == []
    # Sem skill, o agente não tinha com que enviar.
    p = admissao(skills=[])
    _muda_passo(8, skill="", ferramentas=[ferramenta("email_enviar")])(p)
    assert any("doesn't have email_enviar" in e for e in processos.validar(completa(p)))


def test_faltam_casos_de_teste_com_recusa(casa):  # noqa: F811
    p = completa(admissao(casos_de_teste=[]))
    assert "Test cases for the whole process, with the expected result" in {r["detalhe"] for r in processos.requisitos(p)}
    p["casos_de_teste"] = [{"situacao": "x", "esperado": "y", "tipo": "normal"}]
    assert "Test cases with a refusal and with someone who doesn't answer" in {r["detalhe"] for r in processos.requisitos(p)}


def test_nascer_nao_mexe_no_que_o_agente_descobriu(casa):  # noqa: F811
    cartao = {"description": "Outro", "skills": []}
    caminhos.guardar("a", "teste", "descoberto", "tema", cartao)
    caminhos.nascer("a", "teste", "p", {"b": ["Passo B"], "c": ["Passo C"]})
    caminhos.nascer("a", "teste", "p", {"c": ["Passo C"]})
    assert {r["agente"] for r in caminhos.referencias("a", "teste")} == {"descoberto", "c"}
    caminhos.confirmar("a", "teste", "c", cartao)
    assert caminhos.referencia("a", "teste", "c")["assinatura"] == caminhos.assinatura(cartao)
    assert construcao.pendentes() == []


def test_o_redator_recebe_os_nomes_reais_das_ferramentas_e_o_que_falta_definir(casa):  # noqa: F811
    p = completa(admissao())
    texto = json.loads(redator.pedido(p, ciclo.SKILL, p["skills"][0]))
    funcoes = [f for t in texto["its_tools"] for f in t["functions"]]
    assert "acrescentar_linha_ferias" in funcoes and "sheet_acrescentar" not in json.dumps(texto)
    contratos = next(a for a in p["agentes"] if a["nome"] == "contratos_trabalho")
    texto = json.loads(redator.pedido(p, ciclo.AGENTE, contratos))
    assert "Minuta do contrato" in texto["agreed_later"]
    contas = next(a for a in p["agentes"] if a["nome"] == "contas_acessos")
    [t] = json.loads(redator.pedido(p, ciclo.AGENTE, contas))["its_tools"]
    assert t["not_available_yet"] and t["functions"] == []


@pytest.mark.parametrize("tipo", [ciclo.AGENTE, ciclo.SKILL])
def test_as_definicoes_acordadas_substituem_as_anteriores(portal, modelo, tipo):
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    c = ciclo.Componente(tipo, "contratos_trabalho" if tipo == ciclo.AGENTE else SKILL)
    inicial = c.ficheiro.read_text(encoding="utf-8")

    def texto():
        return c.ficheiro.read_text(encoding="utf-8")

    construcao._juntar_acordado(c, ["- Minuta: a de março"])
    construcao._juntar_acordado(c, ["- Minuta: a de abril"])
    assert texto().count(construcao.ACORDADO) == 2 and "abril" in texto() and "março" not in texto()
    construcao._juntar_acordado(c, [])
    assert texto() == inicial


def test_o_redator_nao_conhece_o_titulo_da_seccao_acordada():
    # Quando o conhecia, escrevia ele próprio a secção, e o agente ficava com duas.
    assert construcao.ACORDADO not in redator.INSTRUCAO


# --- sobreposições: a mesma verificação do criador, também entre os agentes novos ---
@pytest.fixture
def cartoes_parecidos(monkeypatch):
    """Diz que dois cartões fazem parte do mesmo trabalho quando `pares` o manda; guarda o que lhe perguntam."""
    from fleet import sobreposicao as s

    pares, regras, vistos = [], [], []

    async def pedir(instrucao, texto, esquema, modelo):
        d = json.loads(texto)
        vistos.append((esquema.__name__, d))
        if esquema is s.Dependencia:
            return s.Dependencia(para_que="the records", depende=True, vai_acabar="acabar" in str(d["person_wrote"]))
        if esquema is s.Contradicoes:
            return s.Contradicoes(contradicoes=[
                s.Contradicao(numero=e["number"], regra_nova="5 dias", regra_existente="10 dias")
                for e in d["existing"] for a, b in regras if a in d["new_instructions"] and b in e["instructions"]])
        return s.Comparacoes(comparacoes=[
            s.Comparacao(numero=e["number"], relacao=next((r for a, b, r in pares if a in d["new"]["does"] and b in e["does"]), s.NADA))
            for e in d["existing"]])

    monkeypatch.setattr(s, "_pedir_ao_modelo", pedir)
    return SimpleNamespace(pares=pares, regras=regras, vistos=vistos)


def test_aceitar_compara_os_novos_com_os_que_existem_e_entre_si(portal, modelo, cartoes_parecidos):
    propor(portal, modelo)
    # "Cria contas" (o 4.º agente) repete parte do que faz "Regista colaboradores" (o 3.º), os dois da mesma proposta.
    cartoes_parecidos.pares.append(("Cria contas", "Regista colaboradores", "parcial"))
    detalhe = fazer(portal, "/aceitar", 409)["detail"]
    assert "contas_acessos would do part of the work of registo_salarial" in detalhe
    assert modelo.escritos == [] and not any(agente(n).existe for n in NOVOS)  # parou antes de escrever
    assert processos.ler(NOME)["recusado"]
    # O cartão pode esconder trabalho: os passos que cada um faz vão junto.
    assert all(d["new"]["instructions"].startswith("- ") for n, d in cartoes_parecidos.vistos if n == "Comparacoes")
    # Cada par de novos só se vê uma vez, e o agente que já existia é sempre comparado.
    vistos = [(d["new"]["does"], e["does"]) for _, d in cartoes_parecidos.vistos for e in d["existing"]]
    novos = [a["descricao"] for a in admissao()["agentes"]]
    entre_si = [frozenset(v) for v in vistos if set(v) <= set(novos)]
    assert len(entre_si) == len(set(entre_si)) == 6
    assert all(any(v[0] == n and v[1] not in novos for v in vistos) for n in novos)

    # Uma decisão que a pessoa não escreveu não se guarda. A que ela escreve, depois de a página lho explicar, fica na proposta.
    d = {"de": "contas_acessos", "com": "registo_salarial", "problema": "sobreposicao", "decisao": "São sistemas diferentes"}
    modelo.propostas.append(admissao(decisoes_sobreposicao=[{**d, "palavras": "decidiu manter os dois"}]))
    assert "not taken by the person" in dizer(portal, "propõe", processo=NOME)["resposta"]
    assert not processos.ler(NOME)["decisoes_sobreposicao"]
    modelo.propostas.append(admissao(decisoes_sobreposicao=[{**d, "palavras": "são sistemas diferentes"}]))
    dizer(portal, "propõe na mesma, são sistemas diferentes", processo=NOME)
    [guardada] = processos.ler(NOME)["decisoes_sobreposicao"]
    assert guardada["mensagem"] == "propõe na mesma, são sistemas diferentes"
    propor(portal, modelo, NOME)  # uma versão nova que não fala dela mantém-na
    assert processos.ler(NOME)["decisoes_sobreposicao"] == [guardada]
    fazer(portal, "/aceitar")
    assert all(agente(n).existe for n in NOVOS) and "recusado" not in processos.ler(NOME)
    assert any("são sistemas diferentes" in h["detalhe"] for h in agente("contas_acessos").ler_ciclo()["historico"])


def test_o_que_a_versao_nova_deixou_de_usar_nao_impede_de_aceitar(portal, modelo, cartoes_parecidos):
    propor(portal, modelo)
    fazer(portal, "/aceitar")
    # Um agente novo faz o que fazia a skill, que sai da proposta e é retirada quando esta for aceite.
    novo = admissao(skills=[])
    _muda_passo(8, quem="abertura_saldos", skill="")(novo)
    novo["agentes"].append({"nome": "abertura_saldos", "descricao": "Regista o saldo inicial.",
                            "capacidades": ["saldo inicial"], "porque_novo": "Nenhum o faz."})
    _muda_passo(8, ferramentas=[])(novo)
    propor(portal, modelo, NOME, **novo)
    cartoes_parecidos.pares.append(("Regista o saldo inicial", "Abre o saldo", "igual"))
    fazer(portal, "/aceitar")
    assert agente("abertura_saldos").existe and ciclo.Componente(ciclo.SKILL, SKILL).estado() == ciclo.RETIRADO


def test_aceitar_tambem_ve_se_as_regras_dos_novos_se_contradizem(portal, modelo, cartoes_parecidos):
    propor(portal, modelo)
    cartoes_parecidos.pares.append(("Prepara contratos", "Acompanha", "tema"))
    cartoes_parecidos.regras.append(("steps of contratos_trabalho", "steps of admissao_colaboradores"))
    detalhe = fazer(portal, "/aceitar", 409)["detail"]
    assert "contratos_trabalho and admissao_colaboradores have rules that contradict each other: '5 dias' and '10 dias'" in detalhe
    assert not any(agente(n).existe for n in NOVOS)
    # As comparações dos cartões não se repetem depois de escrever as instruções.
    comparados = [json.dumps(d) for n, d in cartoes_parecidos.vistos if n == "Comparacoes"]
    assert len(comparados) == len(set(comparados))


def test_sem_verificacao_nao_se_cria_nada(portal, modelo, monkeypatch):
    from fleet import sobreposicao

    async def falha(*_a):
        raise RuntimeError("429")

    propor(portal, modelo)
    monkeypatch.setattr(sobreposicao, "_pedir_ao_modelo", falha)
    assert "could not be done" in fazer(portal, "/aceitar", 409)["detail"]
    assert not any(agente(n).existe for n in NOVOS)


async def test_o_assistente_dos_processos_ve_as_sobreposicoes(portal, modelo, cartoes_parecidos):
    from fleet import arquiteto

    [verificar] = [t for t in arquiteto.criar_arquiteto(modelo).tools if t.__name__ == "verificar_sobreposicoes"]
    assert (await verificar(SimpleNamespace(state={})))["status"] == "erro"
    propor(portal, modelo)
    cartoes_parecidos.pares.append(("Cria contas", "Prepara contratos", "ambiguo"))
    r = await verificar(SimpleNamespace(state={arquiteto.PROCESSO_KEY: NOME}))
    assert [(x["de"], x["com"], x["grau"]) for x in r["pontos"]] == [("contas_acessos", "contratos_trabalho", "ambiguo")]


async def test_o_processo_avisa_se_um_agente_novo_precisa_do_que_vai_acabar(portal, modelo, cartoes_parecidos):
    propor(portal, modelo)
    p = processos.ler(NOME)
    assert await construcao.dependencias(p) == []
    d = {"de": "contas_acessos", "com": "saldos_ferias", "problema": "sobreposicao", "decisao": "x", "mensagem": "fica, o antigo vai acabar"}
    [aviso] = await construcao.dependencias({**p, "decisoes_sobreposicao": [d]})
    assert aviso.startswith("contas_acessos: ") and "saldos_ferias is going to end" in aviso and "the records" in aviso
    assert await construcao.dependencias({**p, "decisoes_sobreposicao": [{**d, "mensagem": "quero os dois"}]}) == []

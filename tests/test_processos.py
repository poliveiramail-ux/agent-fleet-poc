"""Processos, fase 1: descrever em conversa, ver a proposta e guardá-la, sem criar agentes."""

from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace
from typing import AsyncGenerator

import pytest
import yaml
from fastapi.testclient import TestClient
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types

from fleet import aprovadores, arquiteto, cartoes, permissoes, processos


def passo(numero, titulo, tipo, area, quem, depois_de=(), **resto):
    return {"numero": numero, "titulo": titulo, "tipo": tipo, "area": area, "quem": quem,
            "depois_de": list(depois_de), "descricao": f"{titulo}.", **resto}


def ferramenta(tipo, fonte="", descricao=""):
    return {"tipo": tipo, "fonte": fonte, "descricao": descricao}


# O exemplo do desenho: a admissão de um colaborador.
ADMISSAO = {
    "titulo": "Admissão de um colaborador",
    "descricao": "Do candidato escolhido ao primeiro dia de trabalho.",
    "area": "Recrutamento",
    "passos": [
        passo(1, "Recolher documentos", "agente", "Recrutamento", "admissao_colaboradores",
              espera_por="o candidato entregar os documentos"),
        passo(2, "Preparar contrato", "agente", "Jurídico laboral", "contratos_trabalho", [1]),
        passo(3, "Autorizar admissão", "pessoa", "Recrutamento", "Diretor de RH", [2],
              prazo="2 dias úteis", se_recusar="Volta ao contrato", se_recusar_volta_a=2),
        passo(4, "Recolher assinaturas", "sistema", "Jurídico laboral", "contratos_trabalho", [3],
              sistema="Assinatura digital", acesso="enviar documentos", se_falhar="repetir",
              ferramentas=[ferramenta("pedir_assinatura", descricao="Envia um documento para assinar")]),
        passo(5, "Registar nos salários", "sistema", "Processamento salarial", "registo_salarial", [4],
              sistema="Software salarial", acesso="criar colaboradores",
              ferramentas=[ferramenta("criar_colaborador", descricao="Cria a ficha do colaborador")]),
        passo(6, "Comunicar à Segurança Social", "pessoa", "Processamento salarial", "Técnico de salários", [5]),
        passo(7, "Criar conta e acessos", "sistema", "Informática", "contas_acessos", [4],
              sistema="Google Workspace", acesso="criar contas",
              ferramentas=[ferramenta("criar_conta", descricao="Cria a conta de email")]),
        passo(8, "Abrir saldo de férias", "agente", "Férias e ausências", "saldos_ferias", [4],
              skill="saldo-inicial-ferias", ferramentas=[ferramenta("sheet_acrescentar", "ferias")]),
        passo(9, "Dar as boas-vindas", "agente", "Recrutamento", "admissao_colaboradores", [6, 7, 8]),
    ],
    "agentes": [
        {"nome": "admissao_colaboradores", "descricao": "Acompanha o candidato até ao primeiro dia."},
        {"nome": "contratos_trabalho", "descricao": "Prepara contratos e recolhe as assinaturas."},
        {"nome": "registo_salarial", "descricao": "Regista colaboradores no software salarial."},
        {"nome": "contas_acessos", "descricao": "Cria contas e acessos."},
    ],
    "skills": [{"nome": "saldo-inicial-ferias", "agente": "saldos_ferias", "descricao": "Abre o saldo do primeiro ano."}],
    "requisitos": [{"detalhe": "Minuta do contrato", "responsavel": "Jurídico laboral", "passos": [2]}],
    "casos_de_teste": [
        {"situacao": "Candidato entrega tudo", "esperado": "Chega ao fim", "tipo": "normal"},
        {"situacao": "O Diretor recusa", "esperado": "Volta ao contrato", "tipo": "recusa"},
        {"situacao": "O Diretor não responde", "esperado": "Aviso ao dono", "tipo": "sem_resposta"},
    ],
    "suposicoes": ["O Diretor de RH autoriza todas as admissões."],
}


for _a in ADMISSAO["agentes"]:
    _a.update(capacidades=[_a["descricao"]], porque_novo="Nenhum agente existente faz isto.")


def admissao(**mudar):
    return {**copy.deepcopy(ADMISSAO), **mudar}


def completa(proposta):
    """Como guardar_proposta a prepara: todos os campos preenchidos."""
    return {**proposta, "passos": arquiteto._dicts(proposta["passos"], arquiteto.Passo),
            "agentes": arquiteto._dicts(proposta["agentes"], arquiteto.AgenteNovo)}


def _resposta(*partes) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=list(partes)))


class ArquitetoFalso(BaseLlm):
    """Só conversa, até lhe dizerem "propõe": aí guarda a próxima proposta da lista."""

    model: str = "arquiteto-falso"
    propostas: list = []
    pedidos: list = []

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        ultimo = llm_request.contents[-1]
        texto = " ".join(p.text for p in ultimo.parts if p.text)
        respostas = [p.function_response.response for p in ultimo.parts if p.function_response]
        if respostas:
            yield _resposta(types.Part(text=f"{respostas[0]['status']} {respostas[0].get('erros', '')}"))
            return
        self.pedidos.append(texto)
        texto = texto.split("[The person now says]")[-1]  # sem a conversa anterior
        if "avaria" in texto:
            raise RuntimeError("model down")
        if "propõe" in texto:
            args = {**self.propostas.pop(0), "alteracao": "nova versão"}
            yield _resposta(types.Part(function_call=types.FunctionCall(name="guardar_proposta", args=args)))
        else:
            yield _resposta(types.Part(text="Quem autoriza?"))


@pytest.fixture
def casa(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FERIAS_SHEET_ID", "sheet-falsa")
    (tmp_path / "fontes.yaml").write_text("fontes:\n  ferias:\n    tipo: sheet\n    id: ${FERIAS_SHEET_ID}\n", encoding="utf-8")
    d = tmp_path / "agents" / "saldos_ferias"
    d.mkdir(parents=True)
    (d / "agent.yaml").write_text(yaml.safe_dump({
        "name": "saldos_ferias", "description": "Saldos de férias",
        "capabilities": ["consultar dias de férias", "saldo de férias"], "area": "Férias e ausências",
        "ferramentas": [{"tipo": "sheet_ler", "fonte": "ferias"}]}, allow_unicode=True), encoding="utf-8")
    monkeypatch.setattr(aprovadores, "_ler", lambda: [
        {"area": a, "aprovador": "Pedro", "suplente": "", "ativo": "sim"}
        for a in ("Recrutamento", "Jurídico laboral", "Processamento salarial", "Férias e ausências")])
    aprovadores.limpar_cache()
    permissoes.limpar_cache()
    yield tmp_path
    aprovadores.limpar_cache()
    permissoes.limpar_cache()


def abrir_portal(modelo):
    from fleet.portal import create_app

    return TestClient(create_app(SimpleNamespace(instancias={}, erros={}, registry_url=""), modelo))


@pytest.fixture
def modelo():
    return ArquitetoFalso(propostas=[], pedidos=[])


def dizer(portal, texto, **onde):
    r = portal.post("/api/processos/conversa", json={"texto": texto, **onde})
    assert r.status_code == 200, r.text
    return r.json()


def componentes(casa):
    return sorted(str(f.relative_to(casa)) for p in ("agents", "skills") for f in (casa / p).rglob("*") if f.is_file())


def test_da_conversa_a_proposta_guardada_sem_criar_nada(casa, modelo):
    antes = componentes(casa)
    portal = abrir_portal(modelo)
    r = dizer(portal, "Quero tratar a admissão")
    assert r["processo"] == "" and portal.get("/api/processos").json() == {"processos": []}

    modelo.propostas.append(admissao())
    r = dizer(portal, "o Diretor de RH; propõe", sessao=r["sessao"])
    assert r["processo"] == "admissao_de_um_colaborador", r["resposta"]
    resumo = portal.get("/api/processos").json()["processos"][0]
    assert resumo["passos"] == 9 and len(resumo["areas"]) == 5 and resumo["estado"] == "proposta"

    p = portal.get(f"/api/processos/{r['processo']}").json()
    # a conversa anterior à primeira proposta também fica guardada
    assert [m["texto"] for m in p["conversa"]][:3] == ["Quero tratar a admissão", "Quem autoriza?", "o Diretor de RH; propõe"]
    assert componentes(casa) == antes
    assert not (casa / "pendentes.csv").exists()


def test_o_que_o_portal_mostra_do_exemplo(casa):
    processos.guardar(completa(admissao()))
    p = processos.para_portal("admissao_de_um_colaborador")
    situacao = {x["numero"]: x["situacao"].get("agente") for x in p["passos"]}
    assert situacao[1] == "novo" and situacao[3] is None and situacao[8] == "muda"  # ganha uma ferramenta
    assert [x["nivel"] for x in p["passos"]] == [0, 1, 2, 3, 4, 5, 4, 4, 6]
    assert [a["area"] for a in p["areas"] if a["nova"]] == ["Informática"]
    assert "principal_informatica" in {a["principal_novo"] for a in p["areas"]}
    assert p["referencias"] == {
        "admissao_colaboradores": ["contratos_trabalho"],
        "contratos_trabalho": ["registo_salarial", "contas_acessos", "saldos_ferias"],
        "registo_salarial": ["admissao_colaboradores"],
        "contas_acessos": ["admissao_colaboradores"],
    }
    req = {r["detalhe"]: r for r in p["requisitos"]}
    assert req["Area Informática in the approvers Sheet, with an approver"]["responsavel"] == "Platform administrators"
    assert req["Tool criar_conta: Cria a conta de email"]["passos"] == [7]
    assert "Access to Software salarial (criar colaboradores)" in req and "Minuta do contrato" in req
    assert req["Define the deadline and what happens if refused or not answered"]["passos"] == [6]


def _com_agente(**campos):
    """O exemplo, com um agente novo no passo 8 em vez do saldos_ferias."""
    p = admissao(skills=[])
    novo = {"capacidades": ["abrir processos"], "porque_novo": "Nenhum o faz.", **campos}
    p["passos"][7].update(quem=novo["nome"], skill="", ferramentas=[])
    p["agentes"].append(novo)
    return p


@pytest.mark.parametrize("novo,similares", [
    # faz o mesmo, com um nome que não tem nada a ver
    ({"nome": "descanso_anual", "descricao": "Trata do descanso.", "capacidades": ["consultar dias de férias disponíveis"]},
     ["saldos_ferias"]),
    # nome quase igual, mas faz outra coisa
    ({"nome": "ferias_saldos", "descricao": "Reserva viagens de grupo."}, []),
    # palavras todas diferentes: conta a comparação feita pelo assistente
    ({"nome": "ausencias", "descricao": "Contabiliza folgas.", "mais_parecido": "saldos_ferias"}, ["saldos_ferias"]),
])
def test_agentes_parecidos_pelo_que_fazem_e_nao_pelo_nome(casa, novo, similares):
    r = arquiteto.guardar_proposta(**_com_agente(**novo), alteracao="", tool_context=SimpleNamespace(state={}))
    assert r["status"] == "ok", r
    assert [x["nome"] for x in r.get("agentes_parecidos", {}).get(novo["nome"], [])] == similares


def test_um_agente_novo_tem_de_ser_comparado_com_os_que_existem(casa):
    p = _com_agente(nome="ausencias", descricao="Folgas.", capacidades=[], porque_novo="", mais_parecido="inventado")
    erros = " ".join(processos.validar(completa(p)))
    assert "capacidades" in erros and "porque_novo" in erros and "must be an agent that exists" in erros


def test_um_processo_guardado_antes_desta_comparacao_continua_a_abrir(casa):
    p = completa(admissao())
    for a in p["agentes"]:
        for campo in ("capacidades", "mais_parecido", "porque_novo"):
            a.pop(campo)
    processos.guardar(p)
    assert processos.para_portal("admissao_de_um_colaborador")["agentes"]


def test_le_o_cartao_do_registo_e_o_gerado_quando_la_nao_esta(casa, monkeypatch):
    skill = casa / "skills" / "marcar-ferias"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: marcar-ferias\ndescription: Marca dias\nmetadata:\n  fleet_agentes: [saldos_ferias]\n---\nMarca.\n",
        encoding="utf-8")
    pedidos = []

    async def sem_registo(nome, stages):
        pedidos.append((nome, stages))
        raise RuntimeError("offline")

    monkeypatch.setattr(cartoes.registry_client, "get_card", sem_registo)
    [gerado] = asyncio.run(arquiteto.ver_cartoes())["cartoes"]
    assert pedidos == [("saldos_ferias", "teste")] and gerado["origem"] == "definition"
    assert gerado["capacidades"] == ["consultar dias de férias", "saldo de férias"]  # sem a etiqueta interna
    assert gerado["area"] == "Férias e ausências" and [s["nome"] for s in gerado["skills"]] == ["marcar-ferias"]

    async def registo(nome, stages):
        return {"name": nome, "description": "Do registo", "skills": [{"name": nome, "tags": ["folgas", "fleet-interno"]}]}

    monkeypatch.setattr(cartoes.registry_client, "get_card", registo)
    [lido] = asyncio.run(arquiteto.ver_cartoes())["cartoes"]
    assert (lido["origem"], lido["descricao"], lido["capacidades"]) == ("registry", "Do registo", ["folgas"])


def test_sem_lista_de_areas_diz_que_nao_sabe(casa, monkeypatch):
    processos.guardar(completa(admissao()))

    def falha():
        raise RuntimeError("no access")

    monkeypatch.setattr(aprovadores, "_ler", falha)
    aprovadores.limpar_cache()
    p = processos.para_portal("admissao_de_um_colaborador")
    assert p["erro_areas"] and {a["nova"] for a in p["areas"]} == {None}


def _muda_passo(numero, /, **campos):
    def aplicar(p):
        next(x for x in p["passos"] if x["numero"] == numero).update(campos)
    return aplicar


@pytest.mark.parametrize("estragar,erro", [
    (_muda_passo(1, depois_de=[9]), "go round in a circle"),
    (_muda_passo(2, depois_de=[42]), "points to step 42"),
    (_muda_passo(2, numero=1), "same number"),
    (_muda_passo(8, quem="nao_existe"), "'nao_existe' does not exist"),
    (_muda_passo(8, area="Recrutamento"), "belongs to the area Férias e ausências"),
    (_muda_passo(9, area="Informática"), "An agent has one area"),
    (_muda_passo(7, ferramentas=[ferramenta("criar_conta")]), "describe what it should do"),
    (_muda_passo(7, sistema=""), "needs the system"),
    (_muda_passo(8, skill="outra-coisa"), "Add it to skills"),
    (_muda_passo(7, ferramentas=[ferramenta("sheet_ler", "ferias")]), "ferias"),  # a Sheet tem outro dono
    (lambda p: p["agentes"].append({"nome": "saldos_ferias", "descricao": "x"}), "already exists"),
    (lambda p: p["agentes"].append({"nome": "principal_compras", "descricao": "x"}), "main agents on its own"),
    (lambda p: p["agentes"].append({"nome": "sobra", "descricao": "x"}), "No step uses the new agent sobra"),
    (lambda p: p.update(passos=[]), "no steps"),
])
def test_uma_proposta_incoerente_nao_e_guardada(casa, estragar, erro):
    assert processos.validar(completa(admissao())) == []
    p = admissao()
    estragar(p)
    estado = SimpleNamespace(state={})
    r = arquiteto.guardar_proposta(**p, alteracao="", tool_context=estado)
    assert r["status"] == "erro" and any(erro in e for e in r["erros"]), r
    assert not processos.listar() and estado.state == {}


def test_continuar_depois_de_o_portal_reiniciar(casa, modelo):
    modelo.propostas += [admissao(), admissao(titulo="Admissão", descricao="Versão dois.")]
    nome = dizer(abrir_portal(modelo), "propõe")["processo"]

    portal = abrir_portal(modelo)  # outra vez do zero: as sessões perderam-se
    r = dizer(portal, "muda e propõe", processo=nome)
    assert r["processo"] == nome
    assert "Recolher assinaturas" in modelo.pedidos[-1] and "[The person now says]\nmuda e propõe" in modelo.pedidos[-1]
    p = portal.get(f"/api/processos/{nome}").json()
    assert p["descricao"] == "Versão dois." and len(p["historico"]) == 2 and len(processos.listar()) == 1
    assert p["conversa"][-2]["texto"] == "muda e propõe"  # só o que a pessoa escreveu, sem o contexto

    dizer(portal, "e agora?", processo=nome)
    assert modelo.pedidos[-1] == "e agora?"  # a mesma sessão não recebe o contexto outra vez


def test_dois_processos_com_o_mesmo_titulo_nao_se_substituem(casa, modelo):
    modelo.propostas += [admissao(), admissao(descricao="Outro.")]
    portal = abrir_portal(modelo)
    dizer(portal, "propõe")
    r = dizer(portal, "propõe")  # conversa nova
    assert r["processo"] == "" and "already saved" in r["resposta"]
    assert processos.ler("admissao_de_um_colaborador")["descricao"] == ADMISSAO["descricao"]


def test_apagar_e_nomes_que_nao_existem(casa, modelo):
    modelo.propostas.append(admissao())
    portal = abrir_portal(modelo)
    nome = dizer(portal, "propõe")["processo"]
    assert portal.delete(f"/api/processos/{nome}").status_code == 200
    for r in (portal.get(f"/api/processos/{nome}"), portal.delete(f"/api/processos/{nome}"),
              portal.post("/api/processos/conversa", json={"texto": "olá", "processo": nome}),
              portal.get("/api/processos/..%2Ffontes"), portal.get("/api/processos/..")):
        assert r.status_code == 404
    assert (casa / "fontes.yaml").exists()


def test_depois_de_uma_falha_do_modelo_a_conversa_continua(casa, modelo):
    modelo.propostas.append(admissao())
    portal = abrir_portal(modelo)
    nome = dizer(portal, "propõe")["processo"]
    with pytest.raises(RuntimeError):
        portal.post("/api/processos/conversa", json={"texto": "avaria", "processo": nome})
    assert dizer(portal, "olá", processo=nome)["resposta"] == "Quem autoriza?"
    assert json.dumps(processos.ler(nome)["conversa"]).count("avaria") == 0


def test_o_assistente_nao_tem_como_criar_agentes(casa):
    nomes = {t.__name__ for t in arquiteto.criar_arquiteto("gemini-3.5-flash").tools}
    assert {n for n in nomes if n.startswith("guardar_")} == {"guardar_proposta"}
    assert "ver_cartoes" in nomes and "procurar_agentes_parecidos" not in nomes


@pytest.mark.parametrize("codigo,mensagem,ajuda", [
    (403, "There are issues with your billing account", "billing of the Google Cloud project"),
    (429, "Resource exhausted", "Try again in a few minutes"),
    (503, "Overloaded", "problem at Google"),
    (400, "Invalid argument", "platform administrators"),
])
def test_quando_o_gemini_recusa_o_portal_diz_porque(casa, codigo, mensagem, ajuda):
    from google.genai.errors import ClientError

    class Recusa(ArquitetoFalso):
        async def generate_content_async(self, llm_request, stream=False):
            raise ClientError(codigo, {"error": {"code": codigo, "message": mensagem, "status": "X"}})
            yield

    r = abrir_portal(Recusa()).post("/api/processos/conversa", json={"texto": "olá"})
    assert r.status_code == 502 and ajuda in r.json()["detail"] and mensagem in r.json()["detail"]

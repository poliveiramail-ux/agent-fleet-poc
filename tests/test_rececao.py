"""A receção da caixa de email: criada pela plataforma, testada e aprovada como os outros, e só então dona da caixa."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import AsyncGenerator

import pytest
import yaml
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from test_criador_ciclo import AgenteFalso, _call, _text, free_port

from fleet import a2a_tools, aprovadores, areas, cache_ficheiros, cartoes, catalogo, ciclo, gatilhos, recursos, registry_client
from fleet.agent_card import TAG_RECECAO
from fleet.builder import FleetAgent
from fleet.criador import construir_ferramentas
from fleet.relacoes_mapa import mapa, workflow

NOME = "rececao_caixa_rh"
GATILHO = [{"tipo": "email_novo"}]


def agente(nome, area, **mais):
    d = {"name": nome, "description": f"Trata de {area}", "area": area, "capabilities": [area],
         "testes": [{"pergunta": f"Pergunta de {area}?", "esperado": "resposta"}], **mais}
    c = ciclo.Componente(ciclo.AGENTE, nome)
    c.dir.mkdir(parents=True)
    c.ficheiro.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
    cache_ficheiros.limpar()
    c.registar("guardado", por="Pedro")
    return c


@pytest.fixture
def lista(tmp_path, monkeypatch):
    """Uma casa com a área Jurídico em produção; o especialista dela vigia a caixa, como no protótipo."""
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    (tmp_path / "fontes.yaml").write_text(yaml.safe_dump({"fontes": {"caixa_rh": {
        "tipo": "gmail", "descricao": "Caixa do RH", "area_rececao": "Receção de pedidos"}}}), encoding="utf-8")
    linhas = [{"area": a, "aprovador": "Pedro"} for a in ("Jurídico", "Receção de pedidos")]
    monkeypatch.setattr(aprovadores, "areas", lambda: linhas)
    monkeypatch.setattr(aprovadores, "autorizados", lambda area: ["Pedro"])
    monkeypatch.setattr(aprovadores, "emails", lambda area: [])
    agente("duvidas", "Jurídico", gatilhos=GATILHO).publicar("Pedro")
    areas.criar_principal("Jurídico", "Pedro", ciclo.Componente(ciclo.AGENTE, "duvidas")).publicar("Pedro")
    return linhas


def rececao():
    return ciclo.Componente(ciclo.AGENTE, NOME)


def test_a_plataforma_cria_a_e_so_e_dona_depois_de_aprovada(lista):
    assert any(NOME in m for m in areas.manter())
    r = rececao()
    assert r.estado() == ciclo.TESTE and r.area == "Receção de pedidos" and areas.manter() == []
    assert areas.principal_da_area("Receção de pedidos") is None  # não é especialista: não pede um principal
    assert [t["pergunta"] for t in r.testes][0] == "Pergunta de Jurídico?" and len(r.testes) == 6
    assert recursos.dono_da_fonte("caixa_rh") == "duvidas"  # em teste ainda não vigia

    assert "Tests right" in " ".join(r.motivos_para_nao_aprovar("Pedro"))
    for i in range(len(r.testes)):
        r.guardar_resposta(i, "ok")
        r.marcar(i, True, "Pedro")
    assert r.aprovar("Pedro") == [NOME]
    assert recursos.dono_da_fonte("caixa_rh") == NOME
    erros, _ = recursos.verificar("duvidas", [], gatilho_email=True)
    assert f"already watched by agent {NOME}" in erros[0]  # ao ser alterado, tem de largar a caixa

    r.retirar("Pedro")
    assert areas.manter() == [] and r.estado() == ciclo.RETIRADO  # não volta sozinha
    assert recursos.dono_da_fonte("caixa_rh") == "duvidas"


def test_enquanto_nao_e_aprovada_acompanha_os_agentes_em_producao(lista):
    areas.manter()
    assert "no sender" in rececao().testes[0]["esperado"]  # nenhuma pergunta tem um endereço, e não se inventa um
    d = ciclo.Componente(ciclo.AGENTE, "duvidas")
    d.ficheiro.write_text(d.ficheiro.read_text(encoding="utf-8").replace("Pergunta de Jurídico?", "Sou a ana@x.pt. E então?"), encoding="utf-8")
    cache_ficheiros.limpar()
    d.publicar("Pedro")
    assert any("updated from the template" in m for m in areas.manter()) and areas.manter() == []
    t = rececao().testes[0]
    assert t["pergunta"].startswith("Email from ana@x.pt\n") and "no sender" not in t["esperado"]

    rececao().publicar("Pedro")
    versao = rececao().versao()
    d.ficheiro.write_text(d.ficheiro.read_text(encoding="utf-8").replace("E então?", "Outra?"), encoding="utf-8")
    cache_ficheiros.limpar()
    d.publicar("Pedro")
    areas.manter()
    assert rececao().versao() == versao  # aprovada, já não muda sozinha


def test_sem_endereco_nas_perguntas_usa_o_do_aprovador(lista):
    lista[1]["email"] = "Pedro@x.pt"
    areas.manter()
    assert all(t["pergunta"].startswith("Email from pedro@x.pt\n") and t["email"] == "pedro@x.pt" for t in rececao().testes)


def test_sem_a_area_fica_em_rascunho(lista):
    linha = lista.pop()
    areas.manter()
    assert rececao().estado() == ciclo.RASCUNHO
    lista.append(linha)
    areas.manter()
    assert rececao().estado() == ciclo.TESTE


def test_sem_areas_em_producao_nao_se_cria(lista):
    areas.principal_da_area("Jurídico").retirar("Pedro")
    areas.manter()
    assert not rececao().existe


def test_o_criador_nao_a_altera(lista):
    areas.manter()
    t = {f.__name__: f for f in construir_ferramentas(None)}
    r = asyncio.run(t["guardar_agente"](NOME, "x", "x", [], [], [], "Receção de pedidos", "Pedro", alterar_existente=True))
    assert any("is a reception" in e for e in r["erros"])


def test_so_encaminha_e_ninguem_a_encontra(lista, monkeypatch):
    areas.manter()
    fa = FleetAgent(rececao().dir, stage="teste")
    assert {f.__name__ for f in fa.agent.tools} == {"call_agent", "entregar_respostas", "areas_da_organizacao", "registar_sem_dono", "enviar_para_triagem", "gravar_resposta"}
    card = fa.card_dict
    assert TAG_RECECAO in card["skills"][0]["tags"]
    assert not a2a_tools.visivel(card, "Jurídico") and not a2a_tools.visivel(card, "Receção de pedidos")
    assert NOME not in [c["nome"] for c in cartoes.gerados()]

    async def listar(stages):
        return [{"card": card, "stage": "producao"}]

    monkeypatch.setattr(registry_client, "listar", listar)
    assert asyncio.run(cartoes.especialistas_da_area("Receção de pedidos", "producao")) == []
    assert asyncio.run(cartoes.areas_com_principal("producao")) == []


def test_as_relacoes_mostram_por_onde_entra_o_email(lista):
    areas.manter()
    r, p = rececao(), areas.principal_da_area("Jurídico")
    assert {"de": f"agente:{NOME}", "para": f"agente:{p.nome}", "rotulo": "passes requests", "natureza": "declarada"} in mapa(r)["ligacoes"]
    [w] = workflow(p)
    entrada = next(e for e in w["entradas"] if e["nome"] == NOME)
    assert entrada["via_email"] and entrada["sub"] == "Email reception" and not w["aviso"]


def inst(papel, intervalo=60, gatilhos_=True):
    g = [{"tipo": "email_novo", "intervalo_segundos": intervalo}] if gatilhos_ else []
    return SimpleNamespace(fleet_agent=SimpleNamespace(config=SimpleNamespace(papel=papel, gatilhos=g)))


def test_so_um_agente_vigia_a_caixa():
    plat = SimpleNamespace(instancias={("a", "producao"): inst("especialista"), ("b", "producao"): inst("principal", gatilhos_=False),
                                       ("z", "teste"): inst("rececao")})
    assert gatilhos.vigia(plat) == ("a", 60)  # a receção ainda está em teste
    plat.instancias[("z", "producao")] = inst("rececao", 30)
    assert gatilhos.vigia(plat) == ("z", 30)
    del plat.instancias[("a", "producao")]
    assert gatilhos.vigia(plat) == ("z", 30)
    assert gatilhos.vigia(SimpleNamespace(instancias={})) is None


class Encaminha(BaseLlm):
    """Faz de receção ou de principal: vê a lista e passa o pedido ao primeiro."""

    model: str = "encaminha"
    lista: str
    chave: str
    campo: str

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        fr = [p.function_response for p in llm_request.contents[-1].parts if p.function_response]
        if not fr:
            yield _call(self.lista, {})
        elif fr[0].name == self.lista:
            yield _call("call_agent", {"agent_name": fr[0].response[self.chave][0][self.campo], "message": "Que faltas são justificadas?"})
        elif fr[0].name == "call_agent" and self.lista == "areas_da_organizacao":
            assert fr[0].response["status"] == "ok"
            yield _call("entregar_respostas", {"agentes": [fr[0].response["agent"]]})
        else:
            yield _text(str(fr[0].response.get("response") or fr[0].response))


def fabrica(nome, stage):
    if nome == NOME:
        return Encaminha(lista="areas_da_organizacao", chave="areas", campo="principal")
    if nome.startswith("principal_"):
        return Encaminha(lista="especialistas_da_area", chave="especialistas", campo="nome")
    return AgenteFalso()


async def test_um_email_vai_pela_rececao_ao_principal_e_a_resposta_segue(lista, monkeypatch):
    from fleet.plataforma import Plataforma

    areas.manter()
    rececao().publicar("Pedro")
    enviados = []
    monkeypatch.setattr(catalogo, "responder_no_gmail", lambda id_, texto, simular=False: enviados.append((id_, texto)) or {
        "status": "ok", "para": "Ana <ana@x.pt>", "assunto": "Re: Faltas"})
    plat = Plataforma(host="127.0.0.1", registry_port=free_port(), portal_port=free_port(), base_port=free_port(), model_factory=fabrica)
    await plat.iniciar(portal=False, gatilhos=False)
    try:
        assert gatilhos.vigia(plat)[0] == NOME  # o especialista ainda tem o gatilho, mas já não vigia
        email = {"email_id": "m1", "de": "Ana <Ana@x.pt>", "assunto": "Faltas", "data": "", "texto": "Que faltas são justificadas?"}
        out = await gatilhos.entregar(plat, NOME, email)
        assert out["envio"]["status"] == "ok" and enviados[0][0] == "m1" and enviados[0][1] == out["resposta"]
        assert "artigo 249" in out["resposta"]  # a receção não a escreveu: seguiu a da área, tal como veio
        for i in plat.instancias.values():
            i.fleet_agent.events.flush()
        eventos = (ciclo.agents_dir().parent / "events.csv").read_text(encoding="utf-8")
        do_pedido = [linha for linha in eventos.splitlines() if out["process_id"] in linha]
        assert any(f"via agent {NOME}" in x and "principal_juridico" in x for x in do_pedido)
        assert any("via agent principal_juridico" in x and "duvidas" in x for x in do_pedido)
        assert any("via email inbox: Email from Ana <ana@x.pt>" in x for x in do_pedido)
        assert any("email_respondido" in x and NOME in x for x in do_pedido)

        with pytest.raises(ValueError):  # sem email não se sabe quem é a pessoa
            await gatilhos.entregar(plat, NOME, {**email, "de": "Ana"})
        assert len(enviados) == 1
    finally:
        await plat.parar()

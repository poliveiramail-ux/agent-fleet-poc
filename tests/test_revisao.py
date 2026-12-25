"""O principal revê a resposta da sua área: tira as frases sobre temas das outras áreas e não mexe no resto."""

from __future__ import annotations

import pytest
from google.adk.models import BaseLlm

from fleet import a2a_tools, revisao

from test_caminhos import rede  # noqa: F401
from test_criador_ciclo import _text, home  # noqa: F401

FERIAS = """Em 2026 o seu saldo é de **4 dias**:

- Dias de direito: 22
- Dias aprovados: 20

Passar dias não é coberto pela minha resposta. Para 2027 tem um saldo de 22."""
LEI = "Segundo o art. 240.º, podem ser gozadas até 30 de abril. Não sei quantos dias tem."
POR_AREA = {"Férias": [FERIAS], "Jurídico": [LEI]}
TODAS = [{"area": "Férias", "trata": ["Saldos de cada pessoa"], "nao_trata": ["regras da lei sobre férias"]},
         {"area": "Jurídico", "trata": ["O que diz o Código do Trabalho"], "nao_trata": []}]


class Revisor(BaseLlm):
    model: str = "revisor"
    diz: str = ""
    pedidos: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.pedidos.append(llm_request)
        if self.diz == "erro":
            raise RuntimeError("em baixo")
        yield _text(self.diz)


async def rever(diz, por_area=POR_AREA, nota="", modelo=None):
    return await revisao.rever(modelo or Revisor(diz=diz, pedidos=[]), None, "Férias", TODAS, "Quantos dias tenho?", por_area, nota)


async def test_cada_principal_so_mexe_na_resposta_da_sua_area():
    modelo = Revisor(diz="A.\nDELETE: 4", pedidos=[])
    ficam, _ = await rever("", modelo=modelo)
    assert ficam == {"Férias": [FERIAS.replace("Passar dias não é coberto pela minha resposta. ", "")], "Jurídico": [LEI]}
    # Revê com o âmbito dos cartões, e vê o que as outras áreas já responderam sem o poder apagar.
    texto = modelo.pedidos[0].contents[0].parts[0].text
    assert "It does NOT handle: regras da lei sobre férias" in texto and "O que diz o Código do Trabalho" in texto
    assert "4. Passar dias não é coberto" in texto and LEI in texto and "6. " not in texto


async def test_a_nota_tambem_se_reve():
    assert await rever("DELETE: 6", nota="As regras internas não têm resposta.") == (POR_AREA, "")


async def test_uma_area_que_so_falou_do_que_nao_e_dela_sai():
    ficam, _ = await rever("DELETE: 1", {"Férias": ["Não respondo a isso."], "Jurídico": [LEI]})
    assert ficam == {"Jurídico": [LEI]}
    so_ela = {"Férias": [FERIAS]}
    assert (await rever("DELETE: 1, 2, 3, 4", so_ela))[0] == so_ela  # nunca fica a pessoa sem resposta


@pytest.mark.parametrize("diz", ["DELETE: none", "erro", "", "não sei", "DELETE: 3 e talvez 4"])
async def test_em_caso_de_erro_nada_muda(diz):
    assert await rever(diz) == (POR_AREA, "")


async def test_o_principal_reve_antes_de_entregar(rede, monkeypatch, tmp_path):  # noqa: F811
    from fleet import cartoes
    from test_entrega import RESPOSTAS, Passa, pedir

    revistas = []

    class PassaEReve(Passa):
        async def generate_content_async(self, llm_request, stream=False):
            texto = "".join(p.text or "" for p in llm_request.contents[-1].parts)
            if "DELETE:" in texto:
                revistas.append(texto)
                yield _text("DELETE: 2")
                return
            async for r in super().generate_content_async(llm_request, stream):
                yield r

    async def todas(stages):
        return TODAS

    monkeypatch.setattr("test_entrega.Passa", PassaEReve)
    monkeypatch.setattr(cartoes, "areas_com_principal", todas)
    monkeypatch.setitem(RESPOSTAS, "saldos_ferias", "Tem 4 dias. Não sei se os pode guardar.")
    os_dois = ["saldos_ferias", "principal_juridico"]
    r, *_ = await pedir(rede, monkeypatch, tmp_path, os_dois, os_dois)
    assert len(revistas) == 1 and r["resposta"] == f"**Férias**\n\nTem 4 dias.\n\n**Jurídico**\n\n{RESPOSTAS['principal_juridico']}"


def test_um_titulo_que_ficou_sem_nada_sai_e_as_frases_partem_bem():
    texto = "**Férias**\n\nNão sei responder.\n\n**Jurídico**\n\nAté 30 de abril."
    assert revisao.apagar(texto, {2}) == "**Jurídico**\n\nAté 30 de abril."
    # "art. 249.º" e "n.º 2" não acabam a frase.
    assert revisao.numerar("Ver o art. 249.º, n.º 2 do Código. Sim.") == ["Ver o art. 249.º, n.º 2 do Código.", "Sim."]
    assert revisao.apagar(FERIAS, set()) == FERIAS


def test_not_covered_none_nao_e_uma_parte_em_falta():
    for nada in ("none", "None.", "**none**", "nothing", "N/A", "nenhuma", "none of it"):
        assert a2a_tools.separar_por_cobrir(f"Tem 4 dias.\nNOT COVERED: {nada}") == ("Tem 4 dias.", []), nada
    assert a2a_tools.separar_por_cobrir("Ok.\nNOT COVERED: nothing about salary was found")[1]


def test_o_ambito_vai_no_cartao_mas_nao_na_pesquisa(home, tmp_path):  # noqa: F811
    from a2a.client.card_resolver import parse_agent_card
    from google.protobuf.json_format import MessageToDict

    from fleet import caminhos
    from fleet.agent_card import apresentacao, fora_do_ambito
    from fleet.builder import FleetAgent
    from test_criador_ciclo import AgenteFalso

    d = tmp_path / "saldos"
    d.mkdir()
    (d / "agent.yaml").write_text(
        "name: saldos\ndescription: Saldos\narea: Férias\nfora_do_ambito: [o que diz a lei]\ninstruction: Diz o saldo.\n", encoding="utf-8")
    agente = FleetAgent(d, model=AgenteFalso())
    from fleet.agent_card import build_card_dict

    cartao = build_card_dict(agente.config, [])
    assert fora_do_ambito(cartao) == fora_do_ambito(MessageToDict(parse_agent_card(cartao))) == ["o que diz a lei"]
    assert "lei" not in " ".join(apresentacao(cartao))
    assert "OUT OF YOUR SCOPE" in agente.agent.instruction and "- o que diz a lei" in agente.agent.instruction
    sem = {**cartao, "capabilities": {"streaming": True}}
    assert fora_do_ambito(sem) == [] and caminhos.assinatura(sem) != caminhos.assinatura(cartao)

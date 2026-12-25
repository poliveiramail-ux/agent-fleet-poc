"""O principal revê a resposta da sua área: tira as frases sobre temas das outras áreas e não mexe no resto."""

from __future__ import annotations

import pytest
from google.adk.models import BaseLlm

from fleet import a2a_tools, revisao

from test_caminhos import rede  # noqa: F401
from test_criador_ciclo import _text

FERIAS = """Em 2026 o seu saldo é de **4 dias**:

- Dias de direito: 22
- Dias aprovados: 20

Passar dias não é coberto pela minha resposta. Para 2027 tem um saldo de 22."""
TODAS = [{"area": "Férias", "trata": ["Saldos de cada pessoa"], "exemplos": ["Quantos dias tenho?"]},
         {"area": "Jurídico", "trata": ["O que diz o Código do Trabalho"]}]


class Revisor(BaseLlm):
    model: str = "revisor"
    diz: str = ""
    pedidos: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.pedidos.append(llm_request)
        if self.diz == "erro":
            raise RuntimeError("em baixo")
        yield _text(self.diz)


async def rever(diz, texto=FERIAS, modelo=None):
    return await revisao.rever(modelo or Revisor(diz=diz, pedidos=[]), None, "Férias", TODAS, "Quantos dias tenho?", texto)


async def test_o_principal_tira_o_que_nao_e_da_sua_area():
    modelo = Revisor(diz="A.\nDELETE: 4", pedidos=[])
    assert await rever("", modelo=modelo) == FERIAS.replace("Passar dias não é coberto pela minha resposta. ", "")
    # Revê com o âmbito que os cartões dão.
    texto = modelo.pedidos[0].contents[0].parts[0].text
    assert '- Férias: Saldos de cada pessoa\n  e.g. "Quantos dias tenho?"' in texto and "O que diz o Código do Trabalho" in texto
    assert "4. Passar dias não é coberto" in texto


async def test_a_frase_que_pede_o_que_falta_nunca_sai():
    texto = "Posso preparar a lista. Para isso preciso do seu email. O contrato é com o Jurídico."

    async def ver(diz, espera=True):
        modelo = Revisor(diz=diz, pedidos=[])
        r = await revisao.rever(modelo, None, "Férias", TODAS, "Prepara a lista", texto, espera)
        dito = modelo.pedidos[0].contents[0].parts[0].text
        assert ("ASKS:" in dito) == ("- every sentence that says what is missing" in dito) == espera
        return r

    assert await ver("ASKS: 2\nDELETE: 2, 3") == "Posso preparar a lista. Para isso preciso do seu email."
    assert await ver("DELETE: 2, 3") == texto  # não disse quais pedem: na dúvida, fica tudo
    assert await ver("DELETE: 3", espera=False) == "Posso preparar a lista. Para isso preciso do seu email."


async def test_o_que_nao_faz_falta_pode_sair_todo():
    async def nota(diz):
        return await revisao.rever_nota(Revisor(diz=diz, pedidos=[]), None, "Férias", "Quantos dias tenho?", "O salário não tem resposta.")

    assert await nota("VERDICT: DELETE") == ""
    for diz in ("VERDICT: KEEP", "erro", "não sei"):
        assert await nota(diz) == "O salário não tem resposta."
    assert await rever("DELETE: 1, 2", "Não sei. Contacte os RH.") == ""  # o principal pergunta então a outra área


async def test_a_nota_nao_diz_que_ficou_registado_o_que_nao_ficou():
    async def nota(diz, registado=False):
        modelo = Revisor(diz=diz, pedidos=[])
        r = await revisao.rever_nota(modelo, None, "Jurídico", "E depois do prazo?", "Nenhuma área trata disto; ficou registado.",
                                     "Pode gozar até 30 de abril.", registado)
        return r, modelo.pedidos[0].contents[0].parts[0].text

    r, texto = await nota("NOTE: As fontes não dizem o que acontece depois.\nVERDICT: REWRITE")
    assert r == "As fontes não dizem o que acontece depois."
    assert "nothing was logged" in texto and "até 30 de abril" in texto
    r, texto = await nota("VERDICT: KEEP", registado=True)  # aí a nota é verdade: não se reescreve
    assert r.startswith("Nenhuma área") and "REWRITE" not in texto
    assert (await nota("VERDICT: REWRITE"))[0].startswith("Nenhuma área")  # sem frase nova, fica a que havia


async def test_de_duas_respostas_do_mesmo_agente_ficam_as_que_chegam():
    duas = ["Até 30 de abril.", "Por acordo, até 30 de abril."]

    async def escolher(diz):
        return await revisao.escolher(Revisor(diz=diz, pedidos=[]), None, "Jurídico", "Até quando?", duas)

    assert await escolher("A 2 diz tudo.\nGIVE: 2") == ["Por acordo, até 30 de abril."]
    for diz in ("GIVE: 1, 2", "erro", "não sei", "GIVE: 7"):  # na dúvida, vão todas
        assert await escolher(diz) == duas


async def test_so_se_regista_sem_dono_o_que_e_mesmo_de_ninguem():
    async def falta(diz, pergunta="Posso passar férias?", respostas=("Pode, até 30 de abril.",)):
        modelo = Revisor(diz=diz, pedidos=[])
        r = await revisao.o_que_falta(modelo, None, "Férias", TODAS, pergunta, "regras da empresa",
                                      list(respostas))
        if modelo.pedidos and respostas:  # vê também o que já foi respondido e o que cada área faz
            texto = modelo.pedidos[0].contents[0].parts[0].text
            assert "até 30 de abril" in texto and "- Férias: Saldos de cada pessoa" in texto
        return r

    assert await falta("VERDICT: ANSWERED") == await falta("VERDICT: NOT_ASKED") == revisao.RESPONDIDO
    assert await falta("VERDICT: HANDLED") == revisao.SEM_INFORMACAO
    for diz in ("VERDICT: NOBODY", "erro", "não sei"):  # na dúvida, o pedido não se perde
        assert await falta(diz) == revisao.SEM_DONO
    assert await falta("VERDICT: NOT_ASKED", respostas=()) == revisao.SEM_DONO  # nada foi respondido
    assert await falta("VERDICT: ANSWERED", pergunta="") == revisao.SEM_DONO


@pytest.mark.parametrize("diz", ["DELETE: none", "erro", "", "não sei", "DELETE: 3 e talvez 4"])
async def test_em_caso_de_erro_nada_muda(diz):
    assert await rever(diz) == FERIAS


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
    assert revisao.numerar("**2. Passar dias** Até abril.") == ["**2. Passar dias** Até abril."]
    assert revisao.apagar(FERIAS, set()) == FERIAS


def test_not_covered_none_nao_e_uma_parte_em_falta():
    for nada in ("none", "None.", "**none**", "nothing", "N/A", "nenhuma", "none of it"):
        assert a2a_tools.separar_por_cobrir(f"Tem 4 dias.\nNOT COVERED: {nada}") == ("Tem 4 dias.", []), nada
    assert a2a_tools.separar_por_cobrir("Ok.\nNOT COVERED: nothing about salary was found")[1]


async def test_se_nada_e_da_area_o_principal_pergunta_a_outra(rede, monkeypatch, tmp_path):  # noqa: F811
    from fleet import revisao as r
    from test_entrega import pedir

    async def nada(*_):
        return ""

    async def todas(stages):
        return TODAS

    monkeypatch.setattr("fleet.cartoes.areas_com_principal", todas)
    monkeypatch.setattr(r, "rever", nada)
    _, modelo, _ = await pedir(rede, monkeypatch, tmp_path, ["saldos_ferias"], ["saldos_ferias"])
    dito = modelo.pedidos[2].contents[-1].parts[0].function_response.response
    assert dito["response"] == "" and dito["not_covered"] == ["?"]


def test_os_exemplos_vao_no_cartao():
    from a2a.client.card_resolver import parse_agent_card

    from fleet.agent_card import apresentacao, build_card_dict
    from fleet.cartoes import _resumo
    from fleet.config import AgentConfig

    cartao = build_card_dict(AgentConfig(name="saldos", description="Consulta o saldo", exemplos=["Quantos dias tenho?"]), [])
    assert list(parse_agent_card(cartao).skills[0].examples) == ["Quantos dias tenho?"] == _resumo(cartao, "", "registry")["exemplos"]
    assert "Quantos dias tenho?" in apresentacao(cartao)

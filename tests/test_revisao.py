"""A última leitura da resposta: só apaga frases, e nunca as que têm valores ou artigos da lei."""

from __future__ import annotations

import pytest
from google.adk.models import BaseLlm

from fleet import a2a_tools, revisao

from test_criador_ciclo import _text

RESPOSTA = """**Férias e ausências**

Em 2026 o seu saldo é de **4 dias**:

- Dias de direito: 22
- Dias aprovados: 20

A sua pergunta sobre passar dias para o ano seguinte não é coberta pela minha resposta. Para 2027 tem um saldo de 22.

**Jurídico laboral**

Sim. Segundo o art. 240.º do Código do Trabalho, podem ser gozadas até 30 de abril, por acordo.

Não encontrámos resposta sobre as regras internas da empresa."""


class Revisor(BaseLlm):
    model: str = "revisor"
    diz: str = ""
    pedidos: list = []

    async def generate_content_async(self, llm_request, stream=False):
        self.pedidos.append(llm_request)
        if self.diz == "erro":
            raise RuntimeError("em baixo")
        yield _text(self.diz)


def _n(inicio: str) -> int:
    return next(i for i, f in enumerate(revisao.numerar(RESPOSTA), 1) if f.startswith(inicio))


async def test_so_saem_as_frases_a_mais():
    a, b = _n("A sua pergunta"), _n("Não encontrámos")
    r = await revisao.rever(Revisor(diz=f"A e B.\nDELETE: {a}, {b}"), None, "Quantos dias tenho e posso passá-los?", RESPOSTA)
    assert r == RESPOSTA.replace("A sua pergunta sobre passar dias para o ano seguinte não é coberta pela minha resposta. ", "").replace(
        "\n\nNão encontrámos resposta sobre as regras internas da empresa.", "")


async def test_valores_artigos_e_titulos_nunca_saem():
    nums = [_n("Em 2026"), _n("- Dias de direito"), _n("Segundo o art."), _n("**Férias")]
    assert await revisao.rever(Revisor(diz="DELETE: " + ", ".join(map(str, nums))), None, "?", RESPOSTA) == RESPOSTA


@pytest.mark.parametrize("diz", ["DELETE: none", "erro", "", "não sei", "DELETE: 1, 2, 3, 4, 5, 6, 7, 8, 9", "DELETE: 3 e talvez 4"])
async def test_na_duvida_nada_muda(diz):
    assert await revisao.rever(Revisor(diz=diz), None, "?", RESPOSTA) == RESPOSTA


def test_um_titulo_que_ficou_sem_nada_sai_e_as_frases_partem_bem():
    texto = "**Férias**\n\nNão sei responder.\n\n**Jurídico**\n\nAté 30 de abril."
    assert revisao.apagar(texto, {2}) == "**Jurídico**\n\nAté 30 de abril."
    # Um ano não conta como valor; "art. 240.º" e "n.º 2" não acabam a frase.
    assert revisao.apagar("Tem 4 dias. I can't say whether your 2026 days can move.", {2}) == "Tem 4 dias."
    assert revisao.numerar("Ver o art. 249.º, n.º 2 do Código. Sim.") == ["Ver o art. 249.º, n.º 2 do Código.", "Sim."]
    assert revisao.apagar(RESPOSTA, set()) == RESPOSTA


def test_not_covered_none_nao_e_uma_parte_em_falta():
    for nada in ("none", "None.", "**none**", "nothing", "N/A", "nenhuma", "none of it"):
        assert a2a_tools.separar_por_cobrir(f"Tem 4 dias.\nNOT COVERED: {nada}") == ("Tem 4 dias.", []), nada
    assert a2a_tools.separar_por_cobrir("Ok.\nNOT COVERED: nothing about salary was found")[1]

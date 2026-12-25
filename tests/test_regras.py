"""O texto das regras de cada agente: chega a quem escreve as instruções e aos modelos dos agentes que a plataforma cria."""

import re

import pytest

from fleet import areas, chat, criador, redator, regras


@pytest.mark.parametrize("instrucao", [criador.INSTRUCAO, redator.INSTRUCAO])
def test_quem_escreve_agentes_tem_as_regras_e_a_excecao(instrucao):
    assert regras.FECHADO in instrucao and regras.LER_EQUIPA in instrucao
    assert not re.search(r"\{\w+\}", instrucao)  # o ADK trocava-o por um valor da sessão


def test_a_excecao_so_muda_a_consulta():
    for bloco in (regras.FECHADO, regras.EQUIPA):
        assert regras.ESCREVER in bloco and regras.TEMAS in bloco
    assert regras.LER not in regras.EQUIPA and regras.LER_EQUIPA not in regras.FECHADO


@pytest.mark.parametrize("instrucao", [areas.INSTRUCAO_PRINCIPAL.format(area="X"), areas.INSTRUCAO_RECECAO.format(descricao="X"), chat.INSTRUCAO])
def test_quem_encaminha_nao_passa_alteracoes_para_outra_pessoa_nem_fala_da_plataforma(instrucao):
    assert "Adding or changing data is only for" in instrucao and "Never answer questions about the platform" in instrucao

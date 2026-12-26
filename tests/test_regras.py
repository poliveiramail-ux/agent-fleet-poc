"""O texto das regras de cada agente: chega a quem escreve as instruções e aos modelos dos agentes que a plataforma cria."""

import re

import pytest

from fleet import areas, builder, chat, criador, redator, regras


@pytest.mark.parametrize("instrucao", [criador.INSTRUCAO, redator.INSTRUCAO])
def test_quem_escreve_agentes_tem_as_regras_e_a_excecao(instrucao):
    assert regras.bloco() in instrucao and regras.LER_EQUIPA in instrucao and regras.ESCREVER_OUTROS in instrucao
    assert not re.search(r"\{\w+\}", instrucao)  # o ADK trocava-o por um valor da sessão


def test_cada_excecao_so_muda_a_sua_regra():
    assert regras.ESCREVER in regras.bloco(ler=regras.LER_EQUIPA) and regras.LER not in regras.bloco(ler=regras.LER_EQUIPA)
    assert regras.LER in regras.bloco(regras.ESCREVER_OUTROS) and regras.ESCREVER not in regras.bloco(regras.ESCREVER_OUTROS)


@pytest.mark.parametrize("instrucao", [areas.INSTRUCAO_PRINCIPAL.format(area="X"), areas.INSTRUCAO_RECECAO.format(descricao="X"), chat.INSTRUCAO])
def test_quem_encaminha_deixa_a_decisao_ao_especialista_e_nao_fala_da_plataforma(instrucao):
    assert "you don't decide. Pass it on as it is" in instrucao and "Never answer questions about the platform" in instrucao


@pytest.mark.parametrize("instrucao", [
    areas.INSTRUCAO_PRINCIPAL, areas.INSTRUCAO_RECECAO, chat.INSTRUCAO, builder.PRINCIPAL_INSTRUCTION])
def test_a_pessoa_nao_ouve_falar_do_registo(instrucao):
    """Sem resposta, diz-se só que não há informação para responder; o registo é interno (Pedro, 2026-12-26)."""
    texto = " ".join(instrucao.split())
    assert "registar_sem_dono" in texto and "information you can use to answer" in texto and "Never say that it was logged" in texto
    assert "and that the request was logged" not in texto and "and that it was logged" not in texto

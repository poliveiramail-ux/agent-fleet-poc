"""A língua de uma mensagem, vista pela plataforma só para escrever as datas nessa língua."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fleet import lingua
from fleet.process import LINGUA_KEY, que_segue


def pedido(**meta):
    return SimpleNamespace(custom_metadata={"a2a_metadata": meta})


def test_a_lingua_da_primeira_pergunta_segue_nas_chamadas():
    assert que_segue(pedido(lingua="English"), False, True) == {LINGUA_KEY: "English"}


def test_a_lingua_ve_se_na_pergunta():
    da_pergunta = lingua.da_pergunta
    assert da_pergunta("How many holiday days do I have left, and can I carry them over to next year?") == "English"
    assert da_pergunta("Quantos dias de férias me restam e posso passá-los para o ano seguinte?") == "Portuguese"
    assert da_pergunta("¿Cuántos días de vacaciones tengo y puedo pasarlos al año siguiente?") == "Spanish"
    assert da_pergunta("Combien de jours de congés me reste-t-il et puis-je les reporter à l'année prochaine ?") == "French"
    assert da_pergunta("ok") == da_pergunta("") == da_pergunta("Ana Silva, férias 2026") == ""


@pytest.mark.parametrize(("texto", "esperada"), [
    ("Email from marta@x.pt\nSubject: Request\n\nTES-0000-1: yes, I authorise it.", "English"),
    ("Email from marta@x.pt\nSubject: Request\n\nO que está à espera da minha resposta?", "Portuguese"),
    ("Subject: Re: férias\n\nYes, I authorise it.\n\nOn Monday, HR wrote:\n> Autoriza as férias da Ana de 2 a 6? O saldo é suficiente.", "English"),
    ("Email from m@x.pt\nSubject: Re: [TES-0000-1] Autoriza as férias da Ana de 2 a 6 de agosto?\n\nYes, please go ahead.\n\n> Autoriza?", "English"),
    ("Email from m@x.pt\nSubject: Re: [TES-0000-1] Do you authorise the days?\n\nSim.", "Portuguese"),
    ("Subject: Re: Autoriza as férias da Ana?\n\nNo.", None),
    ("Email from m@x.pt\nSubject: How many days do I have?\n\n", "English"),
    ("Ok, please", None),
    ("TES-0000-1", None),
])
def test_uma_mensagem_de_uma_pessoa_leva_a_lingua_dela(texto, esperada):
    assert (lingua.com_lingua({"x": "1"}, texto)).get(LINGUA_KEY) == esperada
    assert lingua.com_lingua({LINGUA_KEY: "French"}, texto) == {LINGUA_KEY: "French"}

"""Em que língua a pessoa escreveu, para as datas que a plataforma preenche (fleet/espera.py) irem nessa língua.

Responder na língua da pergunta é com cada agente: a regra está na definição dele (fleet/regras.py). Aqui nada lhe é dito nem traduzido.
"""

from __future__ import annotations

import re
from .process import LINGUA_KEY

# Palavras pequenas que quase só existem numa destas línguas.
_SINAIS = {nome: set(palavras.split()) for nome, palavras in {
    "Portuguese": "não um uma os as do da dos das em no na nos nas quantos quantas posso tenho são meu minha meus minhas dias férias ano passar é ao até eu você o sim isso está obrigado obrigada",
    "English": "the is are do does how many can i my what have to and for next year days holiday when of if am would yes it this you your not no please thanks go",
    "Spanish": "el los las del cuántos cuántas puedo tengo mi mis días vacaciones año qué cómo y una es en al hasta yo sí está no gracias",
    "French": "le les des du combien puis je mon mes jours congés année quel quelle est et une au vers ai pour jusqu oui ce vous non merci",
}.items()}


def da_pergunta(texto: str, minimo: int = 3) -> str:
    """A língua em que está escrita uma pergunta, ou "" se não for claro. minimo: quantos sinais chegam."""
    palavras = re.findall(r"[^\W\d_]+", texto.lower())
    pontos = sorted(((sum(p in sinais for p in palavras), nome) for nome, sinais in _SINAIS.items()), reverse=True)
    (melhor, nome), (segundo, _) = pontos[:2]
    return nome if melhor >= minimo and melhor >= 2 * segundo else ""


def com_lingua(meta: dict[str, str] | None, texto: str) -> dict[str, str] | None:
    """Os metadados de uma mensagem que uma pessoa escreveu, com a língua dela, se for clara e ainda lá não estiver.

    Num email conta só o que a pessoa escreveu: o assunto de uma resposta, e o email anterior copiado por baixo, são de quem
    perguntou e podem estar noutra língua. Aí chega uma palavra ("Yes."), porque a conversa não diz mais nada sobre a língua."""
    from .respostas import sem_citado

    texto = sem_citado(texto)
    if email := re.match(r"(?:Email from [^\n]*\n)?Subject:([^\n]*)\n(.*)", texto, re.S):
        texto = email[2].strip() or email[1]
    if (meta or {}).get(LINGUA_KEY) or not (da_pessoa := da_pergunta(texto, 1 if email else 3)):
        return meta
    return {**(meta or {}), LINGUA_KEY: da_pessoa}

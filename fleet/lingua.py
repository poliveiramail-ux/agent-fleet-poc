"""A língua das respostas: sempre a da pergunta, por email ou no chat, e só essa (Pedro, 2026-12-24).

É uma regra da plataforma, para todos os agentes: vai no fim das instruções de cada um e vale mais do que o que lá
estiver escrito. A língua da pergunta segue nos metadados A2A (LINGUA_KEY em fleet/process.py), porque um agente pode
passar o pedido por outras palavras, ou noutra língua, a quem o vai responder.
"""

from __future__ import annotations

from .process import lingua_valida

INSTRUCAO = """
LANGUAGE. This rule of the platform wins over every other instruction you have, including one to answer in a
given language or in two languages:
- Reply only in the language the person wrote their question in, from the first word to the last: titles, notes
  and disclaimers too. Don't add a translation or a summary in another language, unless the person asked for it.
- Where your instructions ask for two versions, or for a translation below, write one version only: never the same
  text, note or disclaimer twice.
- Your instructions, documents, tools and other agents may be in another language: that doesn't change yours.
- When you pass a request to another agent, keep the person's own words, without translating them, even if that
  agent works in another language, and say in "language" which language they wrote in. Never ask for the answer
  in another language, or in more than one.
- If another agent's answer is in another language, or in more than one, don't hand it over as it is: write it
  yourself, only in the person's language, with nothing else changed.
Fixed words that the platform asks for (such as RESULT: DONE or NOT COVERED:) stay as they are.
"""


def do_pedido(lingua: str) -> str:
    """O que a plataforma junta às instruções de um agente quando sabe em que língua a pessoa escreveu."""
    nome = lingua_valida(lingua)
    return (f"The person wrote their question in {nome}. Reply only in {nome}, in a single version, "
            "even if this request reached you in another language."
            if nome else "")

"""Só vale uma decisão que a pessoa tenha mesmo escrito.

Manter uma sobreposição ou uma contradição é escolha da pessoa, e quem a passa às ferramentas é um modelo, que
pode inventá-la. Por isso a plataforma confirma na conversa: o ponto foi encontrado, a seguir o assistente falou
dele à pessoa, e só depois ela escreveu as palavras que o assistente cita. Fica guardada a mensagem dela.
"""

from __future__ import annotations

import re
import time
from typing import Any

from .texto import normalize

MOSTRADOS = "sobreposicoes_mostradas"  # estado da conversa: quando cada ponto foi encontrado
DA_PESSOA = re.compile(r"\[The person (?:now )?says\]\n")  # o que vem antes é contexto da plataforma (fleet/arquiteto.py)
MIN_PALAVRAS = 3  # uma citação mais curta tem de ser a mensagem inteira: "sim" está dentro de muita coisa


def _chave(p: dict[str, Any]) -> str:
    return "|".join((str(p.get("de") or ""), str(p.get("com") or ""), str(p.get("problema") or "")))


def _simples(texto: str) -> str:
    return " ".join(re.findall(r"[\w-]+", normalize(texto)))


def _falas(ctx: Any) -> list[tuple[float, bool, str]]:
    """(quando, se foi a pessoa, texto) de cada mensagem da conversa."""
    out = []
    for e in ctx.session.events:
        texto = " ".join(p.text for p in (e.content.parts if e.content else None) or [] if p.text and not getattr(p, "thought", False))
        if texto:
            pessoa = e.author == "user"
            out.append((e.timestamp, pessoa, DA_PESSOA.split(texto)[-1] if pessoa else texto))
    return out


def mostrar(ctx: Any, pontos: list[dict[str, Any]]) -> None:
    """Regista que o assistente ficou a saber destes pontos."""
    if ctx is not None and pontos:
        agora = time.time()
        ctx.state[MOSTRADOS] = {**{_chave(p): agora for p in pontos}, **(ctx.state.get(MOSTRADOS) or {})}


def esquecer(ctx: Any) -> None:
    """Depois de gravar: uma decisão sobre um agente não serve para o seguinte."""
    if ctx is not None:
        ctx.state[MOSTRADOS] = {}


def _mensagem(d: dict[str, Any], ctx: Any, na_pagina: dict[str, float]) -> str:
    """A mensagem em que a pessoa decidiu, ou vazio."""
    citacao = _simples(str(d.get("palavras") or ""))
    if ctx is None or not citacao:
        return ""
    falas = _falas(ctx)
    desde = [na_pagina[_chave(d)]] if _chave(d) in na_pagina else []  # a página já lho explicou
    if mostrado := (ctx.state.get(MOSTRADOS) or {}).get(_chave(d)):
        desde += [quando for quando, pessoa, texto in falas
                  if not pessoa and quando >= mostrado and _simples(str(d["com"])) in _simples(texto)][:1]
    if not desde:
        return ""
    for quando, pessoa, texto in falas:
        dito = _simples(texto)
        if pessoa and quando >= min(desde) and (
                dito == citacao or (len(citacao.split()) >= MIN_PALAVRAS and f" {citacao} " in f" {dito} ")):
            return texto.strip()
    return ""


def confirmar(decisoes: list[dict[str, Any]], ctx: Any, anteriores: list[dict[str, Any]] | None = None,
              na_pagina: dict[str, float] | None = None, com_a_ultima: bool = False) -> tuple[list[dict[str, Any]], list[str]]:
    """(as decisões que a pessoa tomou, com a mensagem dela; o que dizer ao assistente sobre as outras).

    anteriores: as que já foram confirmadas e guardadas. na_pagina: quando a página explicou um ponto à pessoa.
    com_a_ultima: junta a última mensagem dela, com que confirmou o resumo: é muitas vezes aí que dá a razão.
    """
    guardadas = {_chave(d): d for d in anteriores or [] if d.get("mensagem")}
    validas, erros = [], []
    for d in decisoes:
        guardada = guardadas.get(_chave(d))
        if mensagem := _mensagem(d, ctx, na_pagina or {}):
            if guardada and mensagem not in guardada["mensagem"]:  # deu a razão, ou outra, mais tarde
                mensagem = f"{guardada['mensagem']} / {mensagem}"
            elif guardada:
                mensagem = guardada["mensagem"]
            ultima = [texto.strip() for _, pessoa, texto in _falas(ctx) if pessoa][-1]
            if com_a_ultima and ultima not in mensagem:
                mensagem = f"{mensagem} / {ultima}"
            validas.append({**d, "mensagem": mensagem})
        elif guardada:
            validas.append(guardada)
        else:
            erros.append(
                f"The decision about '{d.get('com')}' ({d.get('problema')}) was not taken by the person. Explain this point to them, "
                f"naming {d.get('com')}, ask what they want and wait for the answer. Then copy their exact words into palavras. Never write a decision for them.")
    return validas, erros


def chaves(pontos: list[dict[str, Any]], quando: float) -> dict[str, float]:
    return {_chave(p): quando for p in pontos}

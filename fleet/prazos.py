"""Prazos dos passos de um processo, escritos em texto livre ("2 dias úteis", "48 horas", "1 week").

Não há nenhum relógio a correr: quem lê a lista de pendentes calcula o que já passou. Os avisos aparecem no
portal, por esta ordem, e nenhum decide por ninguém:

  lembrete     a metade do prazo, a quem tem de responder
  substituto   no fim do prazo, também ao suplente da área
  dono         metade do prazo depois disso, também ao dono do processo

Um prazo que não se consegue ler com certeza ("o prazo legal", "dia 5") só se mostra, sem avisos.
Os dias úteis são de segunda a sexta, em Lisboa; os feriados não são descontados.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .texto import normalize

LISBOA = ZoneInfo("Europe/Lisbon")
LEMBRETE, SUBSTITUTO, DONO = "lembrete", "substituto", "dono"
AVISOS = ((LEMBRETE, 0.5), (SUBSTITUTO, 1.0), (DONO, 1.5))  # fração do prazo em que cada um aparece

NUMEROS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
           "nove": 9, "dez": 10, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10}
_N = r"(?<![\w.,/-])(\d{1,3}|" + "|".join(NUMEROS) + r")\s*"
DURACAO = re.compile(
    _N + r"(?:(dias?\s+ute?is|dia\s+util|(?:working|business)\s+days?)|(minutos?|minutes?|min)|(horas?|hours?|h)"
    r"|(dias?|days?)|(semanas?|weeks?))\b")
ANTES = re.compile(r"\b(antes|before|anteced\w+)\b")
UNIDADES = ("util", "minuto", "hora", "dia", "semana")
CORRIDO = {"minuto": timedelta(minutes=1), "hora": timedelta(hours=1), "dia": timedelta(days=1), "semana": timedelta(weeks=1)}


def duracao(texto: str) -> tuple[int, str] | None:
    """(quantos, unidade), ou None se o texto não tiver uma, e uma só, duração que se leia."""
    achados = set()
    if ANTES.search(normalize(texto or "")):
        return None  # conta para trás a partir de outra data, que a plataforma não conhece
    for m in DURACAO.finditer(normalize(texto or "")):
        n = NUMEROS.get(m.group(1)) or int(m.group(1))
        achados.add((n, next(u for u, g in zip(UNIDADES, m.groups()[1:]) if g)))
    if len(achados) != 1:
        return None
    n, unidade = achados.pop()
    return (n, unidade) if n else None


def _somar_uteis(inicio: datetime, falta: timedelta) -> datetime:
    d = inicio.astimezone(LISBOA)
    while True:
        meia_noite = (d + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if d.weekday() < 5:
            if falta <= meia_noite - d:
                return d + falta
            falta -= meia_noite - d
        d = meia_noite


def momento(desde: datetime, texto: str, fracao: float = 1.0) -> datetime | None:
    """Quando passa esta fração do prazo, contado a partir de desde."""
    lido = duracao(texto)
    if not lido:
        return None
    n, unidade = lido
    if unidade == "util":
        return _somar_uteis(desde, timedelta(days=n) * fracao)
    return desde + CORRIDO[unidade] * n * fracao


def avisos(desde: datetime, texto: str) -> list[tuple[str, datetime]]:
    return [(nome, momento(desde, texto, f)) for nome, f in AVISOS] if duracao(texto) else []

"""Aprovadores autorizados por área, lidos da Google Sheet Aprovadores.

A Sheet (RH-Agentes/Dados/Aprovadores, criada por scripts/preparar_aprovadores.py)
tem um separador Areas com as colunas: area, descricao, aprovador, email,
suplente, ativo. O id vem de APROVADORES_SHEET_ID no .env.

O criador pergunta a área e grava o aprovador que a Sheet tem para ela. Na
aprovação volta-se a ler a Sheet: se o aprovador da área mudou entretanto, vale
o que lá está agora.
"""

from __future__ import annotations

import os
import time
from typing import Any

from .texto import normalize

CACHE_SECONDS = 60
_cache: dict[str, Any] = {"em": 0.0, "areas": None}


class AprovadoresIndisponiveis(RuntimeError):
    pass


def _ler() -> list[dict[str, str]]:
    sheet_id = os.environ.get("APROVADORES_SHEET_ID", "")
    if not sheet_id:
        raise AprovadoresIndisponiveis(
            "The approvers list is not configured (APROVADORES_SHEET_ID is missing from .env; "
            "create it with python scripts/preparar_aprovadores.py)."
        )
    from .google_workspace import open_spreadsheet

    sh = open_spreadsheet(sheet_id)
    try:
        ws = sh.worksheet("Areas")
    except Exception:  # noqa: BLE001
        ws = sh.sheet1
    return [{k: str(v).strip() for k, v in r.items()} for r in ws.get_all_records()]


def areas(force: bool = False) -> list[dict[str, str]]:
    """Áreas ativas, com aprovador e suplente."""
    if force or _cache["areas"] is None or time.time() - _cache["em"] > CACHE_SECONDS:
        linhas = _ler()
        _cache.update(em=time.time(), areas=[
            r for r in linhas
            if r.get("area") and normalize(r.get("ativo", "sim")) not in ("nao", "n", "false", "0")
        ])
    return list(_cache["areas"])


def limpar_cache() -> None:
    _cache.update(em=0.0, areas=None)


def da_area(area: str) -> dict[str, str] | None:
    alvo = normalize(area).strip()
    for r in areas():
        if normalize(r["area"]).strip() == alvo:
            return r
    return None


def autorizados(area: str) -> list[str]:
    r = da_area(area)
    if not r:
        return []
    return [n for n in (r.get("aprovador", ""), r.get("suplente", "")) if n]


def emails(area: str) -> list[str]:
    """Emails da linha da área (coluna email), em minúsculas."""
    r = da_area(area)
    return [e.strip().lower() for e in (r or {}).get("email", "").replace(";", ",").split(",") if e.strip()]


def corresponde(por: str, nomes: list[str], mails: list[str]) -> bool:
    """O que a pessoa escreveu é um dos nomes autorizados, ou o email da área?

    Aceita o nome (sem distinguir maiúsculas e acentos), o email, ou "Nome <email>".
    """
    import re

    texto = (por or "").strip()
    if not texto:
        return False
    escritos = {e.lower() for e in re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", texto)}
    if escritos & set(mails):
        return True
    sem_email = re.sub(r"[<(]?[\w.+-]+@[\w-]+(?:\.[\w-]+)+[>)]?", "", texto).strip()
    n = normalize(sem_email).strip()
    return bool(n) and any(normalize(a).strip() == n for a in nomes)


def pode_aprovar(area: str, nome: str) -> bool:
    return corresponde(nome, autorizados(area), emails(area))

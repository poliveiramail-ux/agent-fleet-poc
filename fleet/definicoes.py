"""Definições da plataforma que se mudam no portal (menu Administration), sem editar o .env.

Ficam em definicoes.json, na pasta da plataforma (FLEET_HOME), que os contentores
partilham: o portal escreve e o executor e o servidor MCP leem. O que está aqui vale
mais do que o .env; sem o ficheiro, vale o .env.

    {"aprovadores_sheet_id": "...", "pedidos_sheet_id": "...", "historico": [{"em", "por", "de", "para"}]}
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from . import cache_ficheiros
from .paths import home


# Os ids do Google têm 44 caracteres; o mínimo evita aceitar restos de um URL.
_ID = re.compile(r"[A-Za-z0-9_-]{20,}")
_ID_NO_URL = re.compile(r"/d/([A-Za-z0-9_-]{20,})")


def _ficheiro() -> Path:
    return home() / "definicoes.json"


def ler() -> dict[str, Any]:
    def do_disco() -> dict[str, Any]:
        try:
            dados = json.loads(_ficheiro().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        if not isinstance(dados, dict):
            raise ValueError("definicoes.json must contain a JSON object")
        return dados

    return cache_ficheiros.memo(("definicoes", str(_ficheiro())), do_disco)


def aprovadores_sheet_id() -> str:
    """Id da Sheet de aprovadores: o que foi posto no portal ou, sem isso, o do .env."""
    return ler().get("aprovadores_sheet_id") or os.environ.get("APROVADORES_SHEET_ID", "")


def pedidos_sheet_id() -> str:
    """Id da Sheet dos pedidos à espera (fleet/espera.py), posto por scripts/preparar_pedidos.py. "" se não houver."""
    return ler().get("pedidos_sheet_id") or os.environ.get("PEDIDOS_SHEET_ID", "")


def origem_aprovadores() -> str:
    """De onde vem o id: "portal", "env" ou "" (não configurado)."""
    if ler().get("aprovadores_sheet_id"):
        return "portal"
    return "env" if os.environ.get("APROVADORES_SHEET_ID") else ""


def id_da_sheet(texto: str) -> str:
    """Id de uma Google Sheet a partir do link ou do próprio id."""
    texto = (texto or "").strip()
    if m := _ID_NO_URL.search(texto):
        return m.group(1)
    if _ID.fullmatch(texto):
        return texto
    raise ValueError("That is not a Google Sheet link. Open the Sheet and copy the address from the browser.")


def url_da_sheet(sheet_id: str) -> str:
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}/edit" if sheet_id else ""


def mudar_aprovadores(sheet_id: str, por: str) -> None:
    from .ciclo import agora

    dados = ler()
    historico = [*dados.get("historico", []),
                 {"em": agora(), "por": por, "de": aprovadores_sheet_id(), "para": sheet_id}]
    _gravar({**dados, "aprovadores_sheet_id": sheet_id, "historico": historico})


def mudar_pedidos(sheet_id: str) -> None:
    _gravar({**ler(), "pedidos_sheet_id": sheet_id})


def _gravar(novo: dict[str, Any]) -> None:
    # Escreve ao lado e troca, para os outros contentores nunca lerem meio ficheiro.
    temporario = _ficheiro().with_suffix(".json.tmp")
    temporario.write_text(json.dumps(novo, ensure_ascii=False, indent=2), encoding="utf-8")
    temporario.replace(_ficheiro())
    cache_ficheiros.limpar()

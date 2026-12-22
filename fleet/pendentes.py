"""Pendentes: o que a plataforma não consegue resolver sozinha e precisa de uma pessoa.

Ficam no separador "Pendentes" da Sheet de aprovadores (ver fleet/definicoes.py), que os
administradores da plataforma e os aprovadores veem. Se a Sheet não estiver
configurada ou acessível, ficam em pendentes.csv na pasta da plataforma.

Colunas: em | tipo | area | agente | detalhe | estado | processo

Tipos:
  area_em_falta   um agente foi criado para uma área que não está na lista de
                  aprovadores (ou não tem aprovador). Fica em rascunho até um
                  administrador acrescentar a área.
  sem_dono        um pedido que nenhuma área trata. Nunca se cria um agente sozinho
                  por causa disto: o aprovador da área que o recebeu decide.
  triagem         um pedido em que o agente principal não tem a certeza de que área é
                  dono. Fica para uma pessoa encaminhar.
  ferramenta_em_falta   um agente precisa de uma ferramenta que não está no catálogo:
                  pedido para a equipa técnica (o agente fica em rascunho).
  permissao_em_falta    a área ainda não tem autorizada uma ferramenta do catálogo: o
                  aprovador da área confirma no separador Ferramentas.
"""

from __future__ import annotations

import csv
import logging
import os
from pathlib import Path
from typing import Any

from . import definicoes
from .ciclo import agora
from .paths import home

logger = logging.getLogger(__name__)

SEPARADOR = "Pendentes"
COLUNAS = ["em", "tipo", "area", "agente", "detalhe", "estado", "processo"]
ABERTO = "aberto"
AREA_EM_FALTA, SEM_DONO, TRIAGEM = "area_em_falta", "sem_dono", "triagem"
FERRAMENTA_EM_FALTA, PERMISSAO_EM_FALTA = "ferramenta_em_falta", "permissao_em_falta"


def _ficheiro() -> Path:
    return Path(os.environ.get("FLEET_PENDENTES_FILE", home() / "pendentes.csv"))


def _separador():
    sheet_id = definicoes.aprovadores_sheet_id()
    if not sheet_id:
        return None
    from .google_workspace import open_spreadsheet

    sh = open_spreadsheet(sheet_id)
    try:
        return sh.worksheet(SEPARADOR)
    except Exception:  # noqa: BLE001
        ws = sh.add_worksheet(title=SEPARADOR, rows=200, cols=len(COLUNAS))
        ws.append_row(COLUNAS)
        return ws


def registar(tipo: str, area: str = "", agente: str = "", detalhe: str = "", processo: str = "") -> dict[str, str]:
    """Acrescenta um pendente (na Sheet ou, se não der, no CSV local). Devolve a linha e onde ficou."""
    linha = {"em": agora(), "tipo": tipo, "area": area, "agente": agente, "detalhe": detalhe,
             "estado": ABERTO, "processo": processo}
    try:
        ws = _separador()
        if ws is not None:
            ws.append_row([linha[c] for c in COLUNAS], value_input_option="RAW")
            return {**linha, "onde": "approvers Sheet, Pendentes tab"}
    except Exception as e:  # noqa: BLE001
        logger.warning("Pending item did not reach the Sheet (%s); kept in the local file", e)
    path = _ficheiro()
    novo = not path.is_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUNAS)
        if novo:
            w.writeheader()
        w.writerow(linha)
    return {**linha, "onde": str(path.name)}


def listar_locais() -> list[dict[str, Any]]:
    path = _ficheiro()
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))

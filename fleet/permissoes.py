"""Que ferramentas cada área pode usar, confirmadas pelo aprovador da área.

Separador "Ferramentas" da Sheet de aprovadores (ver fleet/definicoes.py):

    area | ferramenta | fonte | confirmado_por

Uma linha autoriza a área a usar a ferramenta (tipo do catálogo, ex.: sheet_ler) com
essa fonte; fonte vazia = qualquer fonte (ou uma ferramenta que não usa fontes). Só
vale com confirmado_por preenchido (o aprovador da área que confirmou). As ferramentas
são postas no catálogo pela equipa técnica; as permissões são de cada área.

Sem o separador (ou sem a Sheet), o protótipo não restringe e avisa no registo:
`permitida` devolve None. Crie-o com scripts/preparar_aprovadores.py --ferramentas.
Se a Sheet existe mas não se consegue ler (limite do Google, rede), valem as últimas
permissões lidas; se ainda não se leu nenhuma, recusa-se tudo menos as ferramentas livres.

Ferramentas livres, para todas as áreas: data_hoje e agentes_chamar.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from . import definicoes
from .texto import normalize

logger = logging.getLogger(__name__)

SEPARADOR = "Ferramentas"
COLUNAS = ["area", "ferramenta", "fonte", "confirmado_por"]
LIVRES = {"data_hoje", "agentes_chamar"}
CACHE_SECONDS = 60
REPETIR_SECONDS = 15  # depois de uma leitura falhada
_cache: dict[str, Any] = {"em": 0.0, "linhas": None, "lido": False, "sheet": None, "falhou": False}
# A última leitura que correu bem: fica mesmo depois de limpar_cache().
_ultima: dict[str, Any] = {"sheet": None, "linhas": None}
_a_renovar = threading.Lock()


def _ler() -> list[dict[str, str]] | None:
    """Linhas do separador, ou None se não houver separador (sem restrições)."""
    sheet_id = definicoes.aprovadores_sheet_id()
    if not sheet_id:
        return None
    from .google_workspace import open_spreadsheet

    import gspread

    sh = open_spreadsheet(sheet_id)
    try:
        ws = sh.worksheet(SEPARADOR)
    except gspread.WorksheetNotFound:
        return None
    return [{k: str(v).strip() for k, v in r.items()} for r in ws.get_all_records()]


def _renovar() -> None:
    sheet_id = definicoes.aprovadores_sheet_id()
    try:
        lidas, falhou = _ler(), False
        _ultima.update(sheet=sheet_id, linhas=lidas)
    except Exception as e:  # noqa: BLE001
        conhecidas = _ultima["sheet"] == sheet_id
        lidas, falhou = (_ultima["linhas"] if conhecidas else []), True
        logger.warning("Could not read the tool permissions (%s): %s", e,
                       "using the last ones read" if conhecidas else "refusing every tool that needs one")
    _cache.update(linhas=lidas, falhou=falhou, em=time.time(), lido=True, sheet=sheet_id)


def _renovar_em_fundo() -> None:
    if not _a_renovar.acquire(blocking=False):
        return

    def correr():
        try:
            _renovar()
        finally:
            _a_renovar.release()

    threading.Thread(target=correr, daemon=True, name="permissoes").start()


def linhas() -> list[dict[str, str]] | None:
    """Linhas da Sheet (~1 s a ler): a primeira vez lê já; depois, passado CACHE_SECONDS,
    devolve as que tem e lê as novas em segundo plano."""
    if not _cache["lido"] or _cache["sheet"] != definicoes.aprovadores_sheet_id():
        _renovar()
    elif time.time() - _cache["em"] > (REPETIR_SECONDS if _cache["falhou"] else CACHE_SECONDS):
        _renovar_em_fundo()
    return _cache["linhas"]


def limpar_cache() -> None:
    _cache.update(em=0.0, linhas=None, lido=False, sheet=None, falhou=False)


def permitida(area: str, tipo: str, fonte: str = "") -> bool | None:
    """True/False; None quando não há lista de permissões (o protótipo não restringe). Se não se consegue ler, False."""
    if tipo in LIVRES:
        return True
    tabela = linhas()
    if tabela is None:
        return None
    a = normalize(area).strip()
    for r in tabela:
        if normalize(r.get("area", "")).strip() != a or r.get("ferramenta", "") != tipo:
            continue
        if r.get("fonte", "") not in ("", fonte):
            continue
        if r.get("confirmado_por", ""):
            return True
    return False


def por_ler() -> bool:
    """A Sheet não se conseguiu ler e não há permissões anteriores: recusa-se tudo, sem culpa da área."""
    return bool(_cache["falhou"]) and not _cache["linhas"]


def explicar(area: str, falta: list[dict[str, str]]) -> str:
    lista = ", ".join(f"{x['tipo']}" + (f" ({x['fonte']})" if x["fonte"] else "") for x in falta)
    if por_ler():
        return f"The tool permissions couldn't be read, so the {area} area can't use these for now: {lista}. Try again in a minute."
    return f"The {area} area is not yet authorised to use: {lista}. The area approver has to confirm."


def em_falta(area: str, ferramentas: list[dict[str, Any]]) -> list[dict[str, str]]:
    """As ferramentas que a área ainda não tem autorizadas."""
    out = []
    for f in ferramentas:
        if permitida(area, f.get("tipo", ""), f.get("fonte", "")) is False:
            out.append({"tipo": f.get("tipo", ""), "fonte": f.get("fonte", "")})
    return out

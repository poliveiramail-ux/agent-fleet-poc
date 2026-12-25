"""Pendentes: o que a plataforma não consegue resolver sozinha e precisa de uma pessoa.

Os avisos ficam no próprio portal, no menu Pending (requisitos_em_falta), e não por email
(Pedro, 2026-12-23). Essa lista é calculada do estado de cada agente, por isso um requisito
sai dela assim que se resolve. O resto deste módulo guarda o registo do que foi pedido:

Ficam no separador "Pendentes" da Sheet de aprovadores (ver fleet/definicoes.py), que os
administradores da plataforma e os aprovadores veem. Se a Sheet não estiver
configurada ou acessível, ficam na pasta pendentes/ da plataforma, e o executor
volta a enviá-los para a Sheet (enviar_guardados).

Colunas: em | tipo | area | agente | detalhe | estado | processo

Tipos:
  area_em_falta   um agente foi criado para uma área que não está na lista de
                  aprovadores (ou não tem aprovador). Fica em rascunho até um
                  administrador acrescentar a área.
  sem_dono        um pedido que nenhuma área trata. Nunca se cria um agente sozinho
                  por causa disto: uma pessoa vê-os no menu Pending do portal e decide se vale a
                  pena criar um agente ou uma skill (Pedro, 2026-12-25).
  triagem         um pedido em que o agente principal não tem a certeza de que área é
                  dono. Fica para uma pessoa encaminhar.
  ferramenta_em_falta   um agente precisa de uma ferramenta que não está no catálogo:
                  pedido para a equipa técnica (o agente fica em rascunho).
  permissao_em_falta    a área ainda não tem autorizada uma ferramenta do catálogo: o
                  aprovador da área confirma no separador Ferramentas.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from . import definicoes
from .ciclo import agora
from .paths import home

logger = logging.getLogger(__name__)

SEPARADOR = "Pendentes"
COLUNAS = ["em", "tipo", "area", "agente", "detalhe", "estado", "processo"]
ABERTO, FECHADO = "aberto", "fechado"
AREA_EM_FALTA, SEM_DONO, TRIAGEM = "area_em_falta", "sem_dono", "triagem"
FERRAMENTA_EM_FALTA, PERMISSAO_EM_FALTA = "ferramenta_em_falta", "permissao_em_falta"


def _pasta() -> Path:
    return Path(os.environ.get("FLEET_PENDENTES_DIR", home() / "pendentes"))


def _separador():
    sheet_id = definicoes.aprovadores_sheet_id()
    if not sheet_id:
        return None
    import gspread

    from .google_workspace import open_spreadsheet

    sh = open_spreadsheet(sheet_id)
    try:
        return sh.worksheet(SEPARADOR)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SEPARADOR, rows=200, cols=len(COLUNAS))
        ws.append_row(COLUNAS)
        return ws


def registar(tipo: str, area: str = "", agente: str = "", detalhe: str = "", processo: str = "") -> dict[str, str]:
    """Acrescenta um pendente (na Sheet ou, se não der, na pasta local). Devolve a linha e onde ficou."""
    linha = {"em": agora(), "tipo": tipo, "area": area, "agente": agente, "detalhe": detalhe,
             "estado": ABERTO, "processo": processo}
    try:
        ws = _separador()
        if ws is not None:
            ws.append_row([linha[c] for c in COLUNAS], value_input_option="RAW")
            return {**linha, "onde": "approvers Sheet, Pendentes tab"}
    except Exception as e:  # noqa: BLE001
        logger.warning("Pending item did not reach the Sheet (%s); kept locally", e)
    _guardar(linha)
    return {**linha, "onde": _pasta().name}


def _guardar(linha: dict[str, Any]) -> None:
    """Um ficheiro por pendente: o portal e o executor escrevem ao mesmo tempo, e num só ficheiro perdiam-se linhas."""
    pasta = _pasta()
    pasta.mkdir(parents=True, exist_ok=True)
    nome = f"{time.time_ns()}-{uuid.uuid4().hex[:8]}"
    tmp = pasta / f"{nome}.tmp"
    tmp.write_text(json.dumps(linha, ensure_ascii=False), encoding="utf-8")
    tmp.replace(pasta / f"{nome}.json")


# Um envio interrompido (a plataforma parou a meio) recupera-se ao fim deste tempo, em segundos.
ENVIO_PARADO = 600


def enviar_guardados() -> int:
    """Envia para a Sheet os pendentes que ficaram guardados aqui. Devolve quantos seguiram; se não der, ficam para depois.

    Cada ficheiro muda de nome antes do envio: assim dois processos não enviam o mesmo."""
    pasta = _pasta()
    for parado in pasta.glob("*.a-enviar"):
        with contextlib.suppress(OSError):
            if time.time() - parado.stat().st_mtime > ENVIO_PARADO:
                parado.replace(parado.with_suffix(".json"))
    if not definicoes.aprovadores_sheet_id():
        return 0
    meus = []
    for f in sorted(pasta.glob("*.json")):
        with contextlib.suppress(OSError):  # outro processo levou-o primeiro
            os.utime(f)  # conta a partir de agora para ENVIO_PARADO
            meus.append(f.rename(f.with_suffix(".a-enviar")))
    if not meus:
        return 0
    try:
        linhas = [json.loads(f.read_text(encoding="utf-8")) for f in meus]
        _separador().append_rows([[linha.get(c) or "" for c in COLUNAS] for linha in linhas], value_input_option="RAW")
    except Exception as e:  # noqa: BLE001
        logger.warning("%d pending item(s) still didn't reach the Sheet: %s", len(meus), e)
        for f in meus:
            f.replace(f.with_suffix(".json"))
        return 0
    for f in meus:
        f.unlink()
    return len(meus)


RESPONSAVEL = {
    AREA_EM_FALTA: ("Platform administrators", "Add the area, with an approver, to the approvers Sheet (Areas tab)."),
    FERRAMENTA_EM_FALTA: ("Technical team", "Add the tool to the catalogue."),
    PERMISSAO_EM_FALTA: ("", "Confirm the tool in the approvers Sheet (Ferramentas tab)."),
}


def aprovador_de(area: str) -> str:
    """Quem responde pela área, com o nome quando a lista de aprovadores se consegue ler."""
    from . import aprovadores

    try:
        nomes = aprovadores.autorizados(area)
    except Exception:  # noqa: BLE001
        nomes = []
    return f"Approver of {area}" + (f" ({' or '.join(nomes)})" if nomes else "")


def requisitos_em_falta() -> list[dict[str, str]]:
    """O que espera por uma pessoa, do mais antigo para o mais recente: o que falta a cada agente, skill ou processo
    para entrar em teste, e os passos parados dos processos que estão a correr."""
    from . import ciclo, construcao, execucao, processos

    out = construcao.pendentes() + execucao.pendentes()
    for c in ciclo.listar():
        if c.estado() == ciclo.RETIRADO:
            continue
        for p in c.pendencias():
            if p.get("tipo") == processos.PENDENCIA:
                continue  # os requisitos do processo já estão na lista
            quem, como = RESPONSAVEL.get(p.get("tipo", ""), ("", ""))
            out.append({
                "tipo": p.get("tipo", ""), "detalhe": p.get("detalhe") or p.get("tipo", ""), "area": c.area,
                "responsavel": quem or aprovador_de(c.area), "como": como, "desde": p.get("em", ""),
                "de": c.nome, "ligacao": f"#{c.tipo}/{c.nome}",
            })
    return sorted(out, key=lambda x: x["desde"])


# O portal volta a pedir a lista muitas vezes, e a Google limita as leituras por minuto.
LER_A_CADA = 60
_lidos: dict[str, Any] = {"em": 0.0, "sheet": None, "linhas": []}


def _da_sheet() -> list[dict[str, Any]]:
    sheet_id = definicoes.aprovadores_sheet_id()
    if not sheet_id:
        return []
    if _lidos["sheet"] != sheet_id or time.time() - _lidos["em"] > LER_A_CADA:
        linhas = _separador().get_all_records(numericise_ignore=["all"])
        _lidos.update(em=time.time(), sheet=sheet_id, linhas=linhas)
    return _lidos["linhas"]


def sem_dono() -> list[dict[str, Any]]:
    """Os pedidos que nenhuma área trata e que ainda ninguém analisou, do mais recente para o mais antigo."""
    abertos = [{c: str(linha.get(c) or "") for c in COLUNAS} for linha in [*_da_sheet(), *listar_locais()]
               if linha.get("tipo") == SEM_DONO and str(linha.get("estado") or ABERTO).strip().lower() == ABERTO]
    return sorted(abertos, key=lambda x: x["em"], reverse=True)


def fechar(em: str, processo: str, detalhe: str) -> None:
    """Alguém analisou este pedido sem dono. LookupError se não estiver (ainda) onde se guardam."""
    def e_este(linha: dict[str, Any]) -> bool:
        return (linha.get("tipo") == SEM_DONO and (str(linha.get("em")), str(linha.get("processo") or ""), str(linha.get("detalhe") or ""))
                == (em, processo, detalhe))

    if not definicoes.aprovadores_sheet_id():
        meus = [(f, linha) for f, linha in _locais() if e_este(linha)]
        if not meus:
            raise LookupError("That request is no longer in the list.")
        for f, linha in meus:
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({**linha, "estado": FECHADO}, ensure_ascii=False), encoding="utf-8")
            tmp.replace(f)
        return
    ws = _separador()
    linhas = ws.get_all_records(numericise_ignore=["all"])
    numeros = [i for i, linha in enumerate(linhas, 2) if e_este(linha)]  # a linha 1 é o cabeçalho
    if not numeros:
        raise LookupError("That request isn't in the approvers Sheet yet. Try again in a minute.")
    coluna = ws.row_values(1).index("estado") + 1
    for n in numeros:
        ws.update_cell(n, coluna, FECHADO)
    _lidos["em"] = 0.0


def _locais() -> list[tuple[Path, dict[str, Any]]]:
    out = []
    for f in sorted([*_pasta().glob("*.json"), *_pasta().glob("*.a-enviar")], key=lambda f: f.name):
        with contextlib.suppress(OSError):  # seguiu entretanto para a Sheet
            out.append((f, json.loads(f.read_text(encoding="utf-8"))))
    return out


def listar_locais() -> list[dict[str, Any]]:
    return [linha for _, linha in _locais()]

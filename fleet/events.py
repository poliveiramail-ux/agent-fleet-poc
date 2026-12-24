"""Registo de eventos de negócio de cada processo (Google Sheet ou ficheiro CSV local).

Cada linha: data/hora (UTC), process id, trace id, agente, evento, detalhe.
Na fase de PoC o destino é a Sheet RH-Agentes/Dados/Registo-Processos, no Drive da
conta pmai.demo.mail@gmail.com. Como é uma conta Gmail pessoal, o acesso é por
OAuth dessa conta (consentimento feito uma vez com `python -m fleet.google_auth`),
e não por service account.

Configuração (variáveis de ambiente):
  FLEET_EVENTS_BACKEND   local (omissão) | sheet | none
  FLEET_EVENTS_FILE      CSV do modo local (omissão: process-events.csv)
  FLEET_EVENTS_SHEET_ID  id da Google Sheet (parte do URL entre /d/ e /edit)
  FLEET_EVENTS_WORKSHEET nome do separador (omissão: o primeiro)
  FLEET_GOOGLE_TOKEN     token OAuth gerado por fleet.google_auth
                         (omissão: ~/.config/agent-fleet/google-token.json)

Escrever um evento nunca falha nem atrasa o agente: a escrita corre numa thread
à parte e os erros só aparecem no log. Na Sheet, os eventos que se juntam entretanto
vão numa só escrita, e o que o Google recusar por excesso de pedidos volta a ser tentado.
"""

from __future__ import annotations

import csv
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .process import current_process_id
from .telemetry import current_trace_id

logger = logging.getLogger(__name__)

IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[ .-]?[A-Z0-9]{4}){2,7}(?:[ .-]?[A-Z0-9]{1,3})?\b")
NISS = re.compile(r"\b[12]\d{10}\b")
NIF = re.compile(r"\b(?:PT)?([1235689]\d{2})[ .]?(\d{3})[ .]?(\d{3})\b")


def sem_dados_pessoais(texto: str) -> str:
    """Tira do que se regista os números de contribuinte, de segurança social e de conta.

    O NIF tem um dígito de controlo, por isso quase nenhum outro número de 9 algarismos (um telefone, por exemplo) é tapado.
    """
    def nif(m: re.Match[str]) -> str:
        n = [int(c) for c in "".join(m.groups())]
        resto = sum(d * (9 - i) for i, d in enumerate(n[:8])) % 11
        return "[NIF]" if n[8] == (0 if resto < 2 else 11 - resto) else m.group(0)

    return NIF.sub(nif, NISS.sub("[NISS]", IBAN.sub("[IBAN]", texto)))

HEADER = ["timestamp", "process_id", "trace_id", "agente", "evento", "detalhe"]


class EscritaNaSheet:
    """Uma só fila para todos os agentes do contentor: o limite do Google é por minuto e por conta, não por agente."""

    INTERVALO = 2.0  # segundos, no mínimo, entre duas escritas
    ESPERAS = (10, 20, 40, 60, 60, 60)  # segundos antes de cada nova tentativa

    def __init__(self) -> None:
        self._linhas: list[list[str]] = []
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="events-sheet")
        self._worksheet = None
        self._ultima = 0.0

    def juntar(self, linha: list[str]) -> None:
        with self._lock:
            self._linhas.append(linha)
        self._executor.submit(self._escrever)

    def _escrever(self) -> None:
        with self._lock:
            if not self._linhas:
                return  # já foram com uma escrita anterior
        time.sleep(max(0.0, self._ultima + self.INTERVALO - time.monotonic()))
        with self._lock:
            lote, self._linhas = self._linhas, []
        for espera in (*self.ESPERAS, None):
            try:
                self._enviar(lote)
                return
            except Exception as e:  # noqa: BLE001 - o registo nunca pode derrubar o agente
                codigo = getattr(e, "code", 0) or 0
                if espera is None or not (codigo == 429 or codigo >= 500):
                    logger.exception("Falha ao registar %s eventos", len(lote))
                    return
                logger.warning("Event log: Google answered %s; %s events wait %s s", codigo, len(lote), espera)
                time.sleep(espera)
            finally:
                self._ultima = time.monotonic()

    def _enviar(self, lote: list[list[str]]) -> None:
        if self._worksheet is None:
            ws = open_worksheet()
            if not ws.row_values(1):
                ws.append_row(HEADER)
            self._worksheet = ws
        self._worksheet.append_rows(lote, value_input_option="RAW")


_sheet = EscritaNaSheet()


# Cada agente escreve na sua thread, mas o ficheiro local é o mesmo: sem isto, duas escritas
# ao mesmo tempo podem estragar ou apagar linhas.
_ficheiro_lock = threading.Lock()


class EventLogger:
    def __init__(self, agent_name: str):
        self.agent_name = agent_name
        self.backend = os.environ.get("FLEET_EVENTS_BACKEND", "local").lower()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="events")

    # --- API pública -----------------------------------------------------
    def log(
        self,
        event: str,
        detail: str = "",
        *,
        process_id: str | None = None,
        tool_context: Any = None,
    ) -> None:
        if self.backend == "none":
            return
        row = [
            datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            process_id or current_process_id(tool_context) or "",
            current_trace_id(),
            self.agent_name,
            event,
            sem_dados_pessoais(detail)[:2000],
        ]
        if self.backend == "sheet":
            _sheet.juntar(row)
        else:
            # O ficheiro é o do momento do evento, não o do momento em que a thread o escreve.
            path = Path(os.environ.get("FLEET_EVENTS_FILE", "process-events.csv"))
            self._executor.submit(self._write_safe, row, path)

    def flush(self, timeout: float = 10) -> None:
        """Espera que os eventos pendentes sejam escritos no ficheiro local. Os da Sheet não fazem ninguém esperar."""
        self._executor.submit(lambda: None).result(timeout=timeout)

    # --- escrita -----------------------------------------------------------
    def _write_safe(self, row: list[str], path: Path) -> None:
        try:
            self._write_csv(row, path)
        except Exception:  # noqa: BLE001 - o registo nunca pode derrubar o agente
            logger.exception("Falha ao registar evento %s", row[4])

    def _write_csv(self, row: list[str], path: Path) -> None:
        with _ficheiro_lock:
            new_file = not path.exists()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                if new_file:
                    writer.writerow(HEADER)
                writer.writerow(row)


def open_worksheet():
    """Abre o separador da Sheet de registo com o token OAuth guardado."""
    from .google_workspace import open_spreadsheet

    sheet_id = os.environ.get("FLEET_EVENTS_SHEET_ID")
    if not sheet_id:
        raise RuntimeError("FLEET_EVENTS_SHEET_ID is not set")
    spreadsheet = open_spreadsheet(sheet_id)
    name = os.environ.get("FLEET_EVENTS_WORKSHEET")
    return spreadsheet.worksheet(name) if name else spreadsheet.sheet1


_loggers: dict[str, EventLogger] = {}


def get_event_logger(agent_name: str) -> EventLogger:
    if agent_name not in _loggers:
        _loggers[agent_name] = EventLogger(agent_name)
    return _loggers[agent_name]


def log_event(tool_context: Any, event: str, detail: str = "") -> None:
    """Para usar dentro de uma ferramenta: regista um evento no processo atual.

    Exemplo:
        def submeter_pedido(dias: int, tool_context: ToolContext) -> dict:
            ...
            log_event(tool_context, "pedido_submetido", f"{dias} dias")
    """
    get_event_logger(tool_context.agent_name).log(event, detail, tool_context=tool_context)

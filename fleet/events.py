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
à parte e os erros só aparecem no log.
"""

from __future__ import annotations

import csv
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .process import current_process_id
from .telemetry import current_trace_id

logger = logging.getLogger(__name__)

HEADER = ["timestamp", "process_id", "trace_id", "agente", "evento", "detalhe"]
SHEETS_SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
DEFAULT_TOKEN = Path.home() / ".config" / "agent-fleet" / "google-token.json"


class EventLogger:
    def __init__(self, agent_name: str):
        self.agent_name = agent_name
        self.backend = os.environ.get("FLEET_EVENTS_BACKEND", "local").lower()
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="events")
        self._worksheet = None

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
            datetime.now(timezone.utc).isoformat(timespec="seconds"),
            process_id or current_process_id(tool_context) or "",
            current_trace_id(),
            self.agent_name,
            event,
            detail[:2000],
        ]
        self._executor.submit(self._write_safe, row)

    def flush(self, timeout: float = 10) -> None:
        """Espera que os eventos pendentes sejam escritos (usado nos testes e ao sair)."""
        self._executor.submit(lambda: None).result(timeout=timeout)

    # --- escrita -----------------------------------------------------------
    def _write_safe(self, row: list[str]) -> None:
        try:
            if self.backend == "sheet":
                self._write_sheet(row)
            else:
                self._write_csv(row)
        except Exception:  # noqa: BLE001 - o registo nunca pode derrubar o agente
            logger.exception("Falha ao registar evento %s", row[4])

    def _write_csv(self, row: list[str]) -> None:
        path = Path(os.environ.get("FLEET_EVENTS_FILE", "process-events.csv"))
        new_file = not path.exists()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            if new_file:
                writer.writerow(HEADER)
            writer.writerow(row)

    def _write_sheet(self, row: list[str]) -> None:
        if self._worksheet is None:
            self._worksheet = open_worksheet()
            if not self._worksheet.row_values(1):
                self._worksheet.append_row(HEADER)
        self._worksheet.append_row(row, value_input_option="RAW")


def open_worksheet():
    """Abre o separador da Sheet de registo com o token OAuth guardado."""
    import gspread
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    sheet_id = os.environ.get("FLEET_EVENTS_SHEET_ID")
    if not sheet_id:
        raise RuntimeError("FLEET_EVENTS_SHEET_ID não está definido")
    token_path = Path(os.environ.get("FLEET_GOOGLE_TOKEN", DEFAULT_TOKEN)).expanduser()
    if not token_path.is_file():
        raise RuntimeError(
            f"Token OAuth em falta ({token_path}). Corra: python -m fleet.google_auth"
        )
    creds = Credentials.from_authorized_user_file(str(token_path), SHEETS_SCOPES)
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    spreadsheet = gspread.authorize(creds).open_by_key(sheet_id)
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

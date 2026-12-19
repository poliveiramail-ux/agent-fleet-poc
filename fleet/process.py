"""Identificador de processo (process id) que acompanha um pedido entre agentes.

Um processo de negócio (ex.: um pedido de férias que chega por email) recebe um
process id no primeiro agente que o trata. Esse id viaja nos metadados de cada
mensagem A2A, fica no estado da sessão de cada agente e é escrito em cada evento
do registo de processos e em cada span de tracing. Assim, filtrar por process id
mostra o percurso completo, em todos os agentes.
"""

from __future__ import annotations

import uuid
from typing import Any

from opentelemetry import trace

# Chave usada nos metadados A2A e no estado da sessão ADK.
PROCESS_ID_KEY = "process_id"
# Atributo dos spans OpenTelemetry.
PROCESS_ID_ATTRIBUTE = "fleet.process_id"


def new_process_id() -> str:
    return f"proc-{uuid.uuid4().hex[:12]}"


def process_id_from_a2a_metadata(run_config: Any) -> str | None:
    """Lê o process id que veio nos metadados da mensagem A2A recebida."""
    if run_config is None:
        return None
    custom = getattr(run_config, "custom_metadata", None) or {}
    a2a_meta = custom.get("a2a_metadata") or {}
    value = a2a_meta.get(PROCESS_ID_KEY)
    return str(value) if value else None


def ensure_process_id(callback_context: Any) -> None:
    """before_agent_callback: garante que a sessão tem um process id.

    Ordem: o que já está na sessão > o que veio por A2A > um novo.
    """
    state = callback_context.state
    pid = state.get(PROCESS_ID_KEY) or process_id_from_a2a_metadata(
        callback_context.run_config
    )
    if not pid:
        pid = new_process_id()
    if state.get(PROCESS_ID_KEY) != pid:
        state[PROCESS_ID_KEY] = pid
    trace.get_current_span().set_attribute(PROCESS_ID_ATTRIBUTE, pid)
    return None


def current_process_id(tool_context: Any) -> str | None:
    """Process id da sessão atual, a partir de um ToolContext ou CallbackContext."""
    if tool_context is None:
        return None
    return tool_context.state.get(PROCESS_ID_KEY)

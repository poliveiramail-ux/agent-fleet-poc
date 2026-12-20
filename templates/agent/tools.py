"""This agent's own tools.

Each tool is a Python function with type hints and a docstring: ADK uses the
docstring to explain to the model when and how to use it. List them in agent.yaml,
under `tools:`, as "tools.py:function_name".

To log a process step in the event log, take `tool_context` and call
log_event (the process id and trace id are filled in automatically).
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from google.adk.tools import ToolContext

from fleet import log_event


def hora_atual(tool_context: ToolContext, fuso_horario: str = "Europe/Lisbon") -> dict:
    """Returns the current date and time.

    Args:
        fuso_horario: IANA time zone, for example "Europe/Lisbon".

    Returns:
        The current date and time in that time zone.
    """
    agora = datetime.now(ZoneInfo(fuso_horario))
    log_event(tool_context, "hora_consultada", fuso_horario)
    return {"fuso_horario": fuso_horario, "agora": agora.isoformat(timespec="minutes")}

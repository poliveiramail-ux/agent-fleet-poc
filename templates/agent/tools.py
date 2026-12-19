"""Ferramentas próprias deste agente.

Cada ferramenta é uma função Python com type hints e docstring: o ADK usa a
docstring para explicar ao modelo quando e como a usar. Liste-as em agent.yaml,
em `tools:`, como "tools.py:nome_da_funcao".

Para registar um passo do processo na folha de registo, receba `tool_context`
e chame log_event (o process id e o trace id são preenchidos sozinhos).
"""

from datetime import datetime
from zoneinfo import ZoneInfo

from google.adk.tools import ToolContext

from fleet import log_event


def hora_atual(tool_context: ToolContext, fuso_horario: str = "Europe/Lisbon") -> dict:
    """Devolve a data e hora atuais.

    Args:
        fuso_horario: fuso horário IANA, por exemplo "Europe/Lisbon".

    Returns:
        A data e hora atuais nesse fuso horário.
    """
    agora = datetime.now(ZoneInfo(fuso_horario))
    log_event(tool_context, "hora_consultada", fuso_horario)
    return {"fuso_horario": fuso_horario, "agora": agora.isoformat(timespec="minutes")}

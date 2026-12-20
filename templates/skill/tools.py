"""This skill's tools.

Each function listed in `metadata.adk_additional_tools` in SKILL.md becomes
available to the agent when it loads the skill. Use type hints and a clear
docstring: it is what the model sees.

Function names must be unique across the skills and tools of one agent;
prefer specific names (converter_moeda, not converter).
"""

from google.adk.tools import ToolContext

from fleet import log_event

# Fixed rates for the example only. A real skill would call an API or a Sheet.
TAXAS_PARA_EUR = {"EUR": 1.0, "USD": 0.92, "GBP": 1.17, "BRL": 0.17}


def converter_moeda(valor: float, de: str, para: str, tool_context: ToolContext) -> dict:
    """Converts an amount between two currencies.

    Args:
        valor: the amount to convert.
        de: ISO code of the source currency (e.g. "USD").
        para: ISO code of the target currency (e.g. "EUR").

    Returns:
        The converted amount, or an error if the currency is not supported.
    """
    de, para = de.upper(), para.upper()
    if de not in TAXAS_PARA_EUR or para not in TAXAS_PARA_EUR:
        return {"status": "error", "suportadas": sorted(TAXAS_PARA_EUR)}
    resultado = valor * TAXAS_PARA_EUR[de] / TAXAS_PARA_EUR[para]
    log_event(tool_context, "moeda_convertida", f"{valor} {de} -> {resultado:.2f} {para}")
    return {"status": "ok", "valor": round(resultado, 2), "moeda": para}

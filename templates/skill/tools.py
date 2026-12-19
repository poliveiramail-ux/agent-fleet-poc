"""Ferramentas desta skill.

Cada função listada em `metadata.adk_additional_tools` no SKILL.md fica
disponível para o agente quando ele carrega a skill. Use type hints e uma
docstring clara: é o que o modelo vê.

Os nomes das funções têm de ser únicos entre as skills e ferramentas de um mesmo
agente; prefira nomes específicos (converter_moeda, e não converter).
"""

from google.adk.tools import ToolContext

from fleet import log_event

# Taxas fixas só para exemplo. Uma skill real chamaria uma API ou uma Sheet.
TAXAS_PARA_EUR = {"EUR": 1.0, "USD": 0.92, "GBP": 1.17, "BRL": 0.17}


def converter_moeda(valor: float, de: str, para: str, tool_context: ToolContext) -> dict:
    """Converte um valor entre duas moedas.

    Args:
        valor: o montante a converter.
        de: código ISO da moeda de origem (ex.: "USD").
        para: código ISO da moeda de destino (ex.: "EUR").

    Returns:
        O valor convertido, ou um erro se a moeda não for suportada.
    """
    de, para = de.upper(), para.upper()
    if de not in TAXAS_PARA_EUR or para not in TAXAS_PARA_EUR:
        return {"status": "error", "suportadas": sorted(TAXAS_PARA_EUR)}
    resultado = valor * TAXAS_PARA_EUR[de] / TAXAS_PARA_EUR[para]
    log_event(tool_context, "moeda_convertida", f"{valor} {de} -> {resultado:.2f} {para}")
    return {"status": "ok", "valor": round(resultado, 2), "moeda": para}

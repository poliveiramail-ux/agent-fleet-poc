"""Tracing OpenTelemetry com o contexto de trace propagado nas chamadas A2A.

- Pedidos A2A recebidos: o middleware ASGI lê o cabeçalho W3C `traceparent` e
  continua o trace de quem chamou.
- Pedidos A2A enviados: o httpx é instrumentado e injeta `traceparent`.
- O ADK já cria spans próprios (agente, chamada ao modelo, ferramentas), que
  ficam debaixo destes.

Destino dos spans, pela variável FLEET_TRACE_EXPORTER:
  none     (omissão) não exporta, mas propaga o contexto
  console  imprime os spans no terminal (útil localmente)
  gcp      Cloud Trace do projeto GCP das credenciais (Agentes-POC)
  otlp     coletor OTLP em OTEL_EXPORTER_OTLP_ENDPOINT (ex.: Jaeger local)

O service.name é o do processo (fleet-portal, fleet-executor...), porque vários agentes
partilham o mesmo; o agente vê-se no nome do span (invoke_agent <nome>). Um agente que
corre sozinho no seu processo dá-lhe o nome. FLEET_SERVICE_NAME muda-o.
"""

from __future__ import annotations

import logging
import os

from opentelemetry import trace
from opentelemetry.instrumentation.asgi import OpenTelemetryMiddleware
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter

logger = logging.getLogger(__name__)
_configured = False
_processo = ""


def nomear_processo(nome: str) -> None:
    """Nome de serviço de um processo com vários agentes (chamar antes de os construir)."""
    global _processo
    _processo = nome


def nome_do_servico(agente: str) -> str:
    return os.environ.get("FLEET_SERVICE_NAME") or _processo or agente


def setup_tracing(agente: str) -> None:
    """Configura o tracing uma vez por processo."""
    global _configured
    if _configured:
        return
    _configured = True

    exporter = os.environ.get("FLEET_TRACE_EXPORTER", "none").lower()
    attributes = {"service.name": nome_do_servico(agente)}
    if exporter == "gcp":
        # O Cloud Trace (telemetry.googleapis.com) rejeita spans sem o projeto no recurso.
        project = os.environ.get("GOOGLE_CLOUD_PROJECT")
        if not project:
            import google.auth

            _, project = google.auth.default()
        if project:
            attributes["gcp.project_id"] = project
    provider = TracerProvider(resource=Resource.create(attributes))

    if exporter == "console":
        provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))
    elif exporter == "gcp":
        from google.adk.telemetry.google_cloud import get_gcp_exporters

        for processor in get_gcp_exporters(enable_cloud_tracing=True).span_processors:
            provider.add_span_processor(processor)
    elif exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    elif exporter != "none":
        logger.warning("FLEET_TRACE_EXPORTER desconhecido: %s (ignorado)", exporter)

    trace.set_tracer_provider(provider)
    HTTPXClientInstrumentor().instrument()


def instrument_app(app):
    """Envolve a app ASGI para continuar o trace recebido no cabeçalho traceparent."""
    return OpenTelemetryMiddleware(app)


def current_trace_id() -> str:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else ""

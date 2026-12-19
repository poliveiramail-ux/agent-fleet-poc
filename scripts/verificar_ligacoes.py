"""Verifica, uma a uma, as ligações reais que os agentes usam.

    set -a; source .env; set +a
    python scripts/verificar_ligacoes.py            # tudo
    python scripts/verificar_ligacoes.py gemini     # só uma (gemini, claude, claude-api, sheet, trace)

Sem argumentos, "claude" (Model Garden) só corre se FLEET_CLAUDE_MODEL estiver
definido, e "claude-api" só se ANTHROPIC_API_KEY estiver definido.

Cada verificação diz OK ou FALHOU, com a causa provável e o que fazer.
Gasta apenas uma chamada curta a cada modelo e escreve uma linha de teste na Sheet.
"""

from __future__ import annotations

import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

RESULTS: list[tuple[str, bool, str]] = []


def check(name):
    def wrap(fn):
        def run():
            try:
                detail = fn()
                RESULTS.append((name, True, detail or ""))
            except Exception as e:  # noqa: BLE001
                RESULTS.append((name, False, f"{type(e).__name__}: {e}"))
                if os.environ.get("VERBOSE"):
                    traceback.print_exc()
        run.check_name = name
        return run
    return wrap


@check("credenciais")
def credenciais() -> str:
    import google.auth

    _, project = google.auth.default()
    env_project = os.environ.get("GOOGLE_CLOUD_PROJECT")
    if not env_project:
        raise RuntimeError("GOOGLE_CLOUD_PROJECT não está definido (ver .env.example)")
    return f"ADC ok; projeto das credenciais={project}, GOOGLE_CLOUD_PROJECT={env_project}"


@check("gemini")
def gemini() -> str:
    from google import genai

    model = os.environ.get("FLEET_GEMINI_MODEL", "gemini-3.5-flash")
    client = genai.Client(
        vertexai=True,
        project=os.environ["GOOGLE_CLOUD_PROJECT"],
        location=os.environ.get("GOOGLE_CLOUD_LOCATION", "global"),
    )
    r = client.models.generate_content(model=model, contents="Responde só: OK")
    return f"{model} respondeu: {(r.text or '').strip()[:40]}"


@check("claude")
def claude() -> str:
    from anthropic import AnthropicVertex

    model = os.environ.get("FLEET_CLAUDE_MODEL", "claude-sonnet-5-5")
    client = AnthropicVertex(
        project_id=os.environ["GOOGLE_CLOUD_PROJECT"],
        region=os.environ.get("FLEET_CLAUDE_LOCATION", os.environ.get("GOOGLE_CLOUD_LOCATION", "global")),
    )
    r = client.messages.create(
        model=model, max_tokens=20, messages=[{"role": "user", "content": "Responde só: OK"}]
    )
    return f"{model} respondeu: {r.content[0].text.strip()[:40]}"


@check("claude-api")
def claude_api() -> str:
    from anthropic import Anthropic

    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY não está definido no .env")
    model = os.environ.get("FLEET_ANTHROPIC_MODEL", "claude-sonnet-5-5")
    r = Anthropic().messages.create(
        model=model, max_tokens=20, messages=[{"role": "user", "content": "Responde só: OK"}]
    )
    return f"{model} respondeu: {r.content[0].text.strip()[:40]}"


@check("sheet")
def sheet() -> str:
    from datetime import datetime, timezone

    from fleet.events import HEADER, open_worksheet

    ws = open_worksheet()
    if not ws.row_values(1):
        ws.append_row(HEADER)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ws.append_row([now, "proc-verificacao", "", "verificar_ligacoes", "verificacao", "linha de teste"])
    return f"linha de teste escrita em '{ws.spreadsheet.title}' / '{ws.title}'"


@check("trace")
def cloud_trace() -> str:
    import google.auth
    from google.auth.transport.requests import AuthorizedSession
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult

    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    exporter = OTLPSpanExporter(
        session=AuthorizedSession(credentials),
        endpoint="https://telemetry.googleapis.com/v1/traces",
    )

    finished = []

    class Collect(SpanExporter):
        def export(self, spans):
            finished.extend(spans)
            return SpanExportResult.SUCCESS

    from opentelemetry.sdk.trace.export import SimpleSpanProcessor

    provider = TracerProvider(
        resource=Resource.create(
            {"service.name": "verificar_ligacoes", "gcp.project_id": project}
        )
    )
    provider.add_span_processor(SimpleSpanProcessor(Collect()))
    with provider.get_tracer("verificacao").start_as_current_span("verificacao") as span:
        span.set_attribute("fleet.process_id", "proc-verificacao")
        trace_id = format(span.get_span_context().trace_id, "032x")
    # Envio síncrono, para saber se o Cloud Trace aceitou mesmo o span.
    if exporter.export(finished) != SpanExportResult.SUCCESS:
        raise RuntimeError("o Cloud Trace recusou o span (ver o aviso acima)")
    return (
        f"span aceite; procure-o em "
        f"https://console.cloud.google.com/traces/explorer?project={project} (trace {trace_id})"
    )


HINTS = {
    "credenciais": "Corra: gcloud auth application-default login",
    "gemini": "Confirme GOOGLE_CLOUD_PROJECT, a API aiplatform ativa e o nome do modelo (FLEET_GEMINI_MODEL).",
    "claude": "Ative o modelo no Model Garden e confirme o id (FLEET_CLAUDE_MODEL) e a região (FLEET_CLAUDE_LOCATION).",
    "claude-api": "Ponha ANTHROPIC_API_KEY no .env (chave de console.anthropic.com, com créditos) e confirme FLEET_ANTHROPIC_MODEL.",
    "sheet": "Confirme FLEET_EVENTS_SHEET_ID e o token: python -m fleet.google_auth --client-secret client_secret.json",
    "trace": "Ative as APIs cloudtrace.googleapis.com e telemetry.googleapis.com; a conta precisa de escrever traces (dono do projeto, ou roles/telemetry.tracesWriter).",
}

CHECKS = [credenciais, gemini, claude, claude_api, sheet, cloud_trace]
# Verificações que só correm se a configuração delas existir.
OPTIONAL = {"claude": "FLEET_CLAUDE_MODEL", "claude-api": "ANTHROPIC_API_KEY"}


def main() -> int:
    wanted = set(sys.argv[1:])
    for fn in CHECKS:
        if fn.check_name in wanted:
            fn()
        elif not wanted:
            env = OPTIONAL.get(fn.check_name)
            if env is None or os.environ.get(env):
                fn()
    failed = 0
    for name, ok, detail in RESULTS:
        print(f"{'OK     ' if ok else 'FALHOU '} {name:12} {detail}")
        if not ok:
            failed += 1
            print(f"        -> {HINTS[name]}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Verifica, uma a uma, as ligações reais que os agentes usam.

    set -a; source .env; set +a
    python scripts/verificar_ligacoes.py            # tudo
    python scripts/verificar_ligacoes.py gemini     # só uma (gemini, claude, sheet, trace)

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
    from google.adk.telemetry.google_cloud import get_gcp_exporters
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    processors = get_gcp_exporters(enable_cloud_tracing=True).span_processors
    if not processors:
        raise RuntimeError("não foi possível criar o exportador (projeto não identificado?)")
    provider = TracerProvider(resource=Resource.create({"service.name": "verificar_ligacoes"}))
    for p in processors:
        provider.add_span_processor(p)
    with provider.get_tracer("verificacao").start_as_current_span("verificacao") as span:
        span.set_attribute("fleet.process_id", "proc-verificacao")
        trace_id = format(span.get_span_context().trace_id, "032x")
    if not provider.force_flush(timeout_millis=15000):
        raise RuntimeError("o envio do span não terminou em 15 s")
    project = os.environ["GOOGLE_CLOUD_PROJECT"]
    return (
        f"span enviado; procure-o em "
        f"https://console.cloud.google.com/traces/explorer?project={project} (trace {trace_id})"
    )


HINTS = {
    "credenciais": "Corra: gcloud auth application-default login",
    "gemini": "Confirme GOOGLE_CLOUD_PROJECT, a API aiplatform ativa e o nome do modelo (FLEET_GEMINI_MODEL).",
    "claude": "Ative o modelo no Model Garden e confirme o id (FLEET_CLAUDE_MODEL) e a região (FLEET_CLAUDE_LOCATION).",
    "sheet": "Confirme FLEET_EVENTS_SHEET_ID e o token: python -m fleet.google_auth --client-secret client_secret.json",
    "trace": "Ative as APIs cloudtrace.googleapis.com e telemetry.googleapis.com; a conta precisa de escrever traces (dono do projeto, ou roles/telemetry.tracesWriter).",
}

CHECKS = [credenciais, gemini, claude, sheet, cloud_trace]


def main() -> int:
    wanted = set(sys.argv[1:])
    for fn in CHECKS:
        if not wanted or fn.check_name in wanted:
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

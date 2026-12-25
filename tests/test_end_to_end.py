"""Teste ponta a ponta, sem modelo real nem GCP.

Arranca o registo e dois agentes feitos a partir do template (com um modelo
falso no lugar do Gemini). O agente A descobre o B no registo e chama-o por A2A.
Verifica que o process id e o trace id são os mesmos nos eventos dos dois agentes.
"""

from __future__ import annotations

import asyncio
import csv
import shutil
import socket
import threading
import time
from pathlib import Path
from typing import AsyncGenerator

import httpx
import pytest
import uvicorn
import yaml
from a2a.client import ClientConfig, create_client
from a2a.helpers.proto_helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageRequest
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types
from google.protobuf.struct_pb2 import Struct

REPO = Path(__file__).resolve().parent.parent


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class CallerModel(BaseLlm):
    """Modelo falso do agente A: procura quem sabe, chama-o e devolve a resposta dele."""

    model: str = "falso-a"

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        last = llm_request.contents[-1]
        responses = [p.function_response for p in last.parts if p.function_response]
        if not responses:
            call = types.FunctionCall(name="find_agents", args={"capability": "currency"})
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=call)]))
            return
        if responses[0].name == "call_agent":
            text = f"O agente B disse: {responses[0].response.get('response')}"
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))
            return
        call = types.FunctionCall(
            name="call_agent", args={"agent_name": responses[0].response["agents"][0]["name"], "message": "Olá B, que horas são?"}
        )
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=call)]))


class AnswerModel(BaseLlm):
    """Modelo falso do agente B: responde sempre o mesmo."""

    model: str = "falso-b"

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        yield LlmResponse(
            content=types.Content(role="model", parts=[types.Part(text="São horas de testar.")])
        )


def make_agent(tmp: Path, name: str, port: int, skills: list[str]) -> Path:
    agent_dir = tmp / name
    shutil.copytree(REPO / "templates" / "agent", agent_dir)
    cfg = yaml.safe_load((agent_dir / "agent.yaml").read_text())
    cfg.update(name=name, skills=skills, server={"host": "127.0.0.1", "port": port})
    (agent_dir / "agent.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))
    if skills:
        shutil.copytree(REPO / "templates" / "skill", agent_dir / "skills" / "skill-exemplo")
    return agent_dir


def serve(app, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    server.thread = thread  # para o fixture esperar que pare
    for _ in range(100):
        if server.started:
            return server
        time.sleep(0.05)
    raise RuntimeError(f"servidor na porta {port} não arrancou")


@pytest.fixture
def fleet(tmp_path, monkeypatch):
    reg_port, a_port, b_port = free_port(), free_port(), free_port()
    events_file = tmp_path / "events.csv"
    monkeypatch.setenv("FLEET_REGISTRY_URL", f"http://127.0.0.1:{reg_port}")
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(events_file))

    from fleet import FleetAgent
    from registry.app import app as registry_app

    servers = [serve(registry_app, reg_port)]
    agent_a = FleetAgent(make_agent(tmp_path, "agente_a", a_port, []), model=CallerModel())
    agent_b = FleetAgent(make_agent(tmp_path, "agente_b", b_port, ["skill-exemplo"]), model=AnswerModel())
    servers += [serve(agent_a.a2a_app(), a_port), serve(agent_b.a2a_app(), b_port)]

    # Espera que os dois agentes se registem sozinhos.
    for _ in range(100):
        names = {e["card"]["name"] for e in httpx.get(f"http://127.0.0.1:{reg_port}/agents").json()}
        if {"agente_a", "agente_b"} <= names:
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("os agentes não se registaram")

    yield {"reg_port": reg_port, "a_port": a_port, "events": events_file, "agents": (agent_a, agent_b)}
    # Pára primeiro os agentes (retiram-se do registo) e depois o registo.
    for s in reversed(servers):
        s.should_exit = True
        s.thread.join(timeout=10)
    from registry import app as registry_module

    registry_module._agents.clear()


def test_registry_search_finds_skill_tags(fleet):
    results = httpx.get(
        f"http://127.0.0.1:{fleet['reg_port']}/agents/search", params={"q": "currency"}
    ).json()
    assert [r["card"]["name"] for r in results] == ["agente_b"]
    skills = {s["name"] for s in results[0]["card"]["skills"]}
    assert skills == {"agente_b", "skill-exemplo"}


def test_agent_card_served_at_well_known(fleet):
    card = httpx.get(f"http://127.0.0.1:{fleet['a_port']}/.well-known/agent-card.json").json()
    assert card["name"] == "agente_a"
    assert card["supportedInterfaces"][0]["url"] == f"http://127.0.0.1:{fleet['a_port']}/"


def test_a_calls_b_and_process_and_trace_ids_propagate(fleet):
    async def ask_a() -> str:
        card = httpx.get(f"http://127.0.0.1:{fleet['a_port']}/.well-known/agent-card.json").json()
        from a2a.client.card_resolver import parse_agent_card

        from fleet import chave

        client = await create_client(parse_agent_card(card), client_config=ClientConfig(
            streaming=False, httpx_client=httpx.AsyncClient(headers=chave.cabecalhos_para(card))))
        meta = Struct()
        meta.update({"process_id": "proc-teste"})
        request = SendMessageRequest(
            message=new_text_message("Pergunta ao B as horas", role=Role.ROLE_USER), metadata=meta
        )
        texts = []
        async with client:
            async for response in client.send_message(request):
                if t := get_stream_response_text(response):
                    texts.append(t)
        return "\n".join(texts)

    answer = asyncio.run(ask_a())
    assert "São horas de testar." in answer

    for agent in fleet["agents"]:
        agent.events.flush()
    with fleet["events"].open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    by_event = {(r["agente"], r["evento"]) for r in rows}
    assert ("agente_a", "pedido_recebido") in by_event
    assert ("agente_a", "chamada_agente") in by_event
    assert ("agente_b", "pedido_recebido") in by_event
    assert ("agente_a", "resposta_agente") in by_event

    # O mesmo process id em todos os eventos, dos dois agentes.
    assert {r["process_id"] for r in rows} == {"proc-teste"}
    # E o mesmo trace: o traceparent atravessou a chamada A2A.
    trace_ids = {r["trace_id"] for r in rows}
    assert len(trace_ids) == 1 and "" not in trace_ids

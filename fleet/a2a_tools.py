"""Ferramentas para um agente descobrir e chamar outros agentes por A2A.

São dinâmicas: o agente procura no registo no momento do pedido, por isso passa a
usar agentes novos sem qualquer alteração ao seu código.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from a2a.client import ClientConfig, create_client
from a2a.client.card_resolver import parse_agent_card
from a2a.helpers.proto_helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageRequest
from google.adk.tools import ToolContext
from google.protobuf.struct_pb2 import Struct

from . import registry_client, relacoes
from .agent_card import area_do_cartao, e_interno, e_principal
from .events import get_event_logger
from .process import PROCESS_ID_KEY, current_process_id
from .texto import normalize

CALL_TIMEOUT = float(os.environ.get("FLEET_A2A_TIMEOUT", "120"))
# Metadado A2A com o nome de quem chama (para o mapa de relações do portal).
CALLER_KEY = "caller"
PRODUCAO = "producao"


def _summary(entry: dict[str, Any]) -> dict[str, Any]:
    card = entry["card"]
    return {
        "name": card["name"],
        "description": card.get("description", ""),
        "skills": [
            {"name": s.get("name"), "description": s.get("description"), "tags": s.get("tags", [])}
            for s in card.get("skills", [])
        ],
    }


def visivel(card: dict[str, Any], area: str) -> bool:
    """Um agente de quem chama na área `area` consegue ver este?

    Principais e agentes sem área veem-se de todo o lado; os especialistas de uma
    área (etiqueta fleet-interno) só dentro dela.
    """
    if not e_interno(card) or e_principal(card):
        return True
    return bool(area.strip()) and normalize(area_do_cartao(card)).strip() == normalize(area).strip()


def make_a2a_tools(stage: str = PRODUCAO, area: str = ""):
    """find_agents e call_agent para um agente numa fase.

    Em produção só se veem agentes de produção. Numa cópia de teste veem-se
    também os agentes em teste (preferidos aos de produção com o mesmo nome).
    area: a área de quem chama. Fora da área só se veem os agentes principais.
    """
    stages = PRODUCAO if stage == PRODUCAO else f"{stage},{PRODUCAO}"

    async def find_agents(capability: str, tool_context: ToolContext) -> dict[str, Any]:
        """Procura no registo agentes que tenham uma capacidade.

        Args:
            capability: palavra-chave ou frase curta que descreve o que é preciso
                (ex.: "férias", "código do trabalho").

        Returns:
            Lista de agentes encontrados, com nome, descrição e skills.
        """
        try:
            results = await registry_client.search(capability, stages)
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "error": f"Registo indisponível: {e}"}
        me = tool_context.agent_name
        agents = [_summary(r) for r in results if r["card"]["name"] != me and visivel(r["card"], area)]
        return {"status": "ok", "agents": agents}

    async def call_agent(agent_name: str, message: str, tool_context: ToolContext) -> dict[str, Any]:
        """Envia um pedido a outro agente (por A2A) e devolve a resposta dele.

        Use find_agents antes, para saber que agentes existem.

        Args:
            agent_name: nome do agente, tal como devolvido por find_agents.
            message: o pedido, em linguagem natural e com todo o contexto necessário.

        Returns:
            A resposta em texto do outro agente.
        """
        me = tool_context.agent_name
        events = get_event_logger(me if stage == PRODUCAO else f"{me}@{stage}")
        card_json = await registry_client.get_card(agent_name, stages)
        if card_json is None:
            return {"status": "error", "error": f"Agente '{agent_name}' não está no registo"}
        if not visivel(card_json, area):
            dono = area_do_cartao(card_json)
            return {"status": "error", "error": (
                f"'{agent_name}' é um especialista interno da área {dono}. "
                f"Fale com o agente principal dessa área (procure-o com find_agents \"{dono}\")."
            )}

        process_id = current_process_id(tool_context)
        context_key = f"a2a_context:{agent_name}"
        msg = new_text_message(
            message, role=Role.ROLE_USER, context_id=tool_context.state.get(context_key)
        )
        metadata = Struct()
        meta: dict[str, Any] = {CALLER_KEY: me}
        if process_id:
            meta[PROCESS_ID_KEY] = process_id
        metadata.update(meta)
        msg.metadata.update(meta)
        relacoes.registar(me, agent_name, stage, message)
        request = SendMessageRequest(message=msg, metadata=metadata)

        events.log("chamada_agente", f"{agent_name}: {message}", process_id=process_id)
        texts: list[str] = []
        context_id = None
        try:
            # O agente chamado pode demorar (modelo + ferramentas): os 5 s por omissão
            # do httpx não chegam. FLEET_A2A_TIMEOUT (omissão 120 s).
            http = httpx.AsyncClient(timeout=httpx.Timeout(CALL_TIMEOUT, connect=10.0))
            client = await create_client(
                parse_agent_card(card_json),
                client_config=ClientConfig(streaming=False, httpx_client=http),
            )
            async with http, client:
                async for response in client.send_message(request):
                    if response.HasField("task"):
                        context_id = response.task.context_id or context_id
                    elif response.HasField("message"):
                        context_id = response.message.context_id or context_id
                    text = get_stream_response_text(response)
                    if text:
                        texts.append(text)
        except Exception as e:  # noqa: BLE001
            events.log("erro_chamada_agente", f"{agent_name}: {e}", process_id=process_id)
            return {"status": "error", "error": f"Falha ao chamar '{agent_name}': {e}"}

        if context_id:
            # Próximas chamadas ao mesmo agente continuam a mesma conversa.
            tool_context.state[context_key] = context_id
        answer = "\n".join(texts)
        events.log("resposta_agente", f"{agent_name}: {answer}", process_id=process_id)
        return {"status": "ok", "agent": agent_name, "response": answer}

    return find_agents, call_agent


find_agents, call_agent = make_a2a_tools(PRODUCAO)

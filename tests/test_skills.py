"""A skill do template carrega e as suas ferramentas ficam disponíveis ao agente."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import AsyncGenerator

import yaml
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.adk.runners import InMemoryRunner
from google.genai import types

REPO = Path(__file__).resolve().parent.parent


class SkillUserModel(BaseLlm):
    """Modelo falso: carrega a skill, usa a ferramenta dela e responde com o resultado."""

    model: str = "falso"
    seen_tools: list[set[str]] = []

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        self.seen_tools.append(set(llm_request.tools_dict))
        last = llm_request.contents[-1]
        fr = [p.function_response for p in last.parts if p.function_response]
        if not fr:
            call = types.FunctionCall(name="load_skill", args={"skill_name": "skill-exemplo"})
        elif fr[0].name == "load_skill":
            call = types.FunctionCall(
                name="converter_moeda", args={"valor": 100, "de": "EUR", "para": "USD"}
            )
        else:
            text = f"resultado: {fr[0].response}"
            yield LlmResponse(content=types.Content(role="model", parts=[types.Part(text=text)]))
            return
        yield LlmResponse(content=types.Content(role="model", parts=[types.Part(function_call=call)]))


async def test_skill_tools_available_after_load(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    agent_dir = tmp_path / "agente_skill"
    shutil.copytree(REPO / "templates" / "agent", agent_dir)
    shutil.copytree(REPO / "templates" / "skill", agent_dir / "skills" / "skill-exemplo")
    cfg = yaml.safe_load((agent_dir / "agent.yaml").read_text())
    cfg.update(name="agente_skill", skills=["skill-exemplo"], can_call_agents=False)
    (agent_dir / "agent.yaml").write_text(yaml.safe_dump(cfg, allow_unicode=True))

    from fleet import FleetAgent

    model = SkillUserModel()
    fleet_agent = FleetAgent(agent_dir, model=model)
    runner = InMemoryRunner(agent=fleet_agent.agent, app_name="teste")
    session = await runner.session_service.create_session(app_name="teste", user_id="u")
    final = ""
    async for event in runner.run_async(
        user_id="u",
        session_id=session.id,
        new_message=types.Content(role="user", parts=[types.Part(text="100 EUR em USD?")]),
    ):
        if event.content and event.content.parts and event.content.parts[0].text:
            final = event.content.parts[0].text

    assert "converter_moeda" not in model.seen_tools[0]  # só aparece depois de carregar a skill
    assert "converter_moeda" in model.seen_tools[1]
    assert "'status': 'ok'" in final
    session = await runner.session_service.get_session(
        app_name="teste", user_id="u", session_id=session.id
    )
    assert session.state["process_id"].startswith("proc-")

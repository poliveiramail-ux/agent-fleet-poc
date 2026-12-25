"""A skill do template carrega e as ferramentas das skills ficam disponíveis ao agente."""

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


async def test_as_ferramentas_da_skill_nao_mudam_a_meio_do_pedido(tmp_path, monkeypatch):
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

    # Se a lista mudasse depois de carregar a skill, o Claude recusava o raciocínio já feito.
    assert "converter_moeda" in model.seen_tools[0] and len(model.seen_tools) == 3
    assert model.seen_tools[0] == model.seen_tools[1] == model.seen_tools[2]
    assert "'status': 'ok'" in final
    session = await runner.session_service.get_session(
        app_name="teste", user_id="u", session_id=session.id
    )
    assert session.state["process_id"].startswith("proc-")


async def test_as_ferramentas_do_catalogo_de_uma_skill_juntam_se_as_do_agente(tmp_path, monkeypatch):
    from fleet import FleetAgent, mcp_workspace

    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    monkeypatch.delenv("FLEET_MCP_URL", raising=False)
    d = tmp_path / "agente_skill"
    (d / "skills" / "avisar").mkdir(parents=True)
    (d / "agent.yaml").write_text(yaml.safe_dump({
        "name": "agente_skill", "description": "x", "instruction": "x", "skills": ["avisar"],
        "ferramentas": [{"tipo": "data_hoje"}]}), encoding="utf-8")
    (d / "skills" / "avisar" / "SKILL.md").write_text(
        "---\nname: avisar\ndescription: Avisa {quem} pede\nmetadata:\n  fleet_ferramentas: [{tipo: data_hoje}, {tipo: email_enviar}]\n---\nx\n",
        encoding="utf-8")

    a = FleetAgent(d, model=SkillUserModel())
    nomes = [t.name for t in await a.agent.canonical_tools()]
    assert "enviar_email" in nomes and len(nomes) == len(set(nomes))  # a que os dois têm entra uma vez

    # As instruções do agente podem ser mais antigas do que a skill: a que ele tem é dita ao modelo, com o que faz.
    assert "- avisar: Avisa (quem) pede" in a.agent.instruction and "older than a skill" in a.agent.instruction

    # Com o servidor MCP também passam por ele, onde estão as permissões de cada área.
    monkeypatch.setenv("FLEET_MCP_URL", "http://mcp.invalid/mcp")
    pedidas = []
    monkeypatch.setattr(mcp_workspace, "nomes_para", lambda cfgs: pedidas.append([c["tipo"] for c in cfgs]) or [])
    FleetAgent(d, model=SkillUserModel())
    assert pedidas == [["data_hoje", "email_enviar"]]

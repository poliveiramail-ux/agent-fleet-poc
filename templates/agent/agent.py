"""Agent entry point. You normally don't need to change this file.

    python agent.py          starts the agent over A2A (port from agent.yaml)
    adk web --port 8080 agents   (at the repo root) opens the ADK test UI
"""

from pathlib import Path

from fleet import FleetAgent, run

AGENT_DIR = Path(__file__).parent

# Used by `adk web` / `adk run`.
root_agent = FleetAgent(AGENT_DIR).agent

if __name__ == "__main__":
    run(AGENT_DIR)

"""Ponto de entrada do agente. Normalmente não precisa de alterar este ficheiro.

    python agent.py          arranca o agente por A2A (porta de agent.yaml)
    adk web --port 8080 agents   (na raiz) abre a interface de testes do ADK
"""

from pathlib import Path

from fleet import FleetAgent, run

AGENT_DIR = Path(__file__).parent

# Usado pelo `adk web` / `adk run`.
root_agent = FleetAgent(AGENT_DIR).agent

if __name__ == "__main__":
    run(AGENT_DIR)

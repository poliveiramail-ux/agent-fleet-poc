"""Biblioteca comum da plataforma Agent Fleet.

Tudo o que é igual em todos os agentes (Agent Card, registo A2A, tracing,
process id, registo de eventos, skills) vive aqui, para que cada agente seja
só um agent.yaml, instruções e as suas ferramentas.
"""

from .builder import FleetAgent, run
from .events import log_event

__all__ = ["FleetAgent", "run", "log_event"]

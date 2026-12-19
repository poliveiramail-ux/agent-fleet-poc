"""Leitura e validação do ficheiro de configuração de um agente (agent.yaml)."""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator

# Nomes de agentes em snake_case: o ADK (e o `adk web`) exige identificadores Python.
AGENT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,62}$")
# Nomes de skills em kebab-case, como pede a norma Agent Skills.
SKILL_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")


class ServerConfig(BaseModel):
    host: str = "localhost"
    port: int = 8001
    # URL pelo qual os outros agentes chegam a este. Por omissão http://host:port/.
    public_url: str | None = None

    @property
    def url(self) -> str:
        return self.public_url or f"http://{self.host}:{self.port}/"


class AgentConfig(BaseModel):
    """Conteúdo de agent.yaml. Ver templates/agent/agent.yaml para um exemplo comentado."""

    name: str
    description: str
    version: str = "0.1.0"
    owner: str = ""
    # Modelo: "gemini-..." (Gemini), "claude-..." (Claude via Model Garden da Agent Platform)
    # ou "anthropic/claude-..." (Claude pela API da Anthropic, com ANTHROPIC_API_KEY).
    model: str = "gemini-3.5-flash"
    instruction: str = ""
    # Palavras-chave pelas quais outros agentes descobrem este no registo.
    capabilities: list[str] = Field(default_factory=list)
    # Nomes das skills a incluir (pastas dentro de skills/).
    skills: list[str] = Field(default_factory=list)
    # Ferramentas locais do agente, no formato "ficheiro.py:funcao".
    tools: list[str] = Field(default_factory=list)
    # Se true, o agente recebe as ferramentas find_agents e call_agent (A2A).
    can_call_agents: bool = True
    server: ServerConfig = Field(default_factory=ServerConfig)

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        if not AGENT_NAME_PATTERN.match(v):
            raise ValueError(
                "name deve ter só minúsculas, dígitos e _ (ex.: pedidos_ferias)"
            )
        return v



def load_config(path: str | Path) -> AgentConfig:
    """Lê agent.yaml. Variáveis de ambiente ${VAR} no ficheiro são substituídas."""
    text = Path(path).read_text(encoding="utf-8")
    text = os.path.expandvars(text)
    data = yaml.safe_load(text) or {}
    cfg = AgentConfig.model_validate(data)
    # Permite mudar porta/URL sem editar o ficheiro (útil ao correr várias cópias).
    if port := os.environ.get("AGENT_PORT"):
        cfg.server.port = int(port)
    if url := os.environ.get("AGENT_PUBLIC_URL"):
        cfg.server.public_url = url
    return cfg

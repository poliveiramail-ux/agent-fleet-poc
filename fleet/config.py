"""Leitura e validação do ficheiro de configuração de um agente (agent.yaml)."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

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


class CasoTeste(BaseModel):
    """Pergunta de teste e o que se espera da resposta (avaliado por uma pessoa)."""

    pergunta: str
    esperado: str = ""
    # Pergunta que mistura esta área com outra (testa o encaminhamento entre áreas).
    entre_areas: bool = False
    # Quem faz a pergunta: segue com ela como num pedido real (fleet/identidade.py).
    email: str = ""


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
    # As regras comuns a todos os agentes, escritas por extenso (fleet/regras.py, comuns). Quem as tem segue só o que está na sua
    # definição: a plataforma não lhe junta instruções nem lhe diz o que responder. Vazio: um agente anterior a 2026-12-26.
    regras: str = ""
    # Palavras-chave pelas quais outros agentes descobrem este no registo.
    capabilities: list[str] = Field(default_factory=list)
    # Duas ou três perguntas a que responde, como uma pessoa as faria: vão no cartão A2A e mostram o que faz.
    exemplos: list[str] = Field(default_factory=list)
    # Nomes das skills a incluir (pastas dentro de skills/).
    skills: list[str] = Field(default_factory=list)
    # Ferramentas locais do agente, no formato "ficheiro.py:funcao".
    tools: list[str] = Field(default_factory=list)
    # Ferramentas prontas do catálogo (fleet/catalogo.py), sem Python:
    #   - tipo: sheet_ler
    #     fonte: ferias          (nome em fontes.yaml)
    ferramentas: list[dict[str, Any]] = Field(default_factory=list)
    # Se true, o agente recebe as ferramentas find_agents e call_agent (A2A).
    can_call_agents: bool = True
    # Quem aprova a passagem a produção (nome da pessoa) e as perguntas de teste.
    area: str = ""  # área da organização; o aprovador vem da lista de aprovadores
    aprovador: str = ""
    # "especialista" (omissão), "principal": o ponto de entrada da área, ou "rececao": quem recebe o que
    # chega por um canal (a caixa de email ou o chat) e passa cada pedido ao principal da área certa (fleet/areas.py).
    # Fora da área só se encontram principais.
    papel: str = "especialista"
    # Sem efeito: ligações escritas na criação, de versões anteriores. Um agente descobre
    # quem o ajuda por pesquisa, em pedidos concretos (fleet/caminhos.py).
    depende_de: list[str] = Field(default_factory=list)
    testes: list[CasoTeste] = Field(default_factory=list)
    # O que faz o agente trabalhar sozinho em produção, ex.: [{tipo: email_novo}]. {tipo: chat}: recebe o chat.
    gatilhos: list[dict[str, Any]] = Field(default_factory=list)
    # Quanto tempo se espera pela resposta a uma pergunta que este agente fez a alguém (fleet/espera.py), ex.: "3 working days".
    prazo_resposta: str = "5 working days"
    # Só numa receção: trata também as respostas às perguntas que esperam por quem escreve (fleet/respostas.py).
    recebe_respostas: bool = False
    # Raciocínio do Gemini antes de responder: minimal | low | medium | high | auto.
    # Vazio: a omissão da plataforma (fleet/builder.py, raciocinio_de).
    raciocinio: str = ""
    # Só num principal, e preenchido pela plataforma: os processos em produção da área (fleet/entradas.py).
    processos: list[dict[str, str]] = Field(default_factory=list)
    server: ServerConfig = Field(default_factory=ServerConfig)

    @property
    def encaminha(self) -> bool:
        """Só passa pedidos a outros agentes; não os resolve."""
        return self.papel in ("principal", "rececao")

    @property
    def rececao_do_chat(self) -> bool:
        return self.papel == "rececao" and any(g.get("tipo") == "chat" for g in self.gatilhos)

    @field_validator("name")
    @classmethod
    def _check_name(cls, v: str) -> str:
        if not AGENT_NAME_PATTERN.match(v):
            raise ValueError(
                "name must have only lowercase letters, digits and _ (e.g. holiday_requests)"
            )
        return v



def load_config(path: str | Path) -> AgentConfig:
    """Lê agent.yaml. Variáveis de ambiente ${VAR} no ficheiro são substituídas."""
    return parse_config(Path(path).read_text(encoding="utf-8"))


def parse_config(text: str) -> AgentConfig:
    text = os.path.expandvars(text)
    data = yaml.safe_load(text) or {}
    cfg = AgentConfig.model_validate(data)
    # Permite mudar porta/URL sem editar o ficheiro (útil ao correr várias cópias).
    if port := os.environ.get("AGENT_PORT"):
        cfg.server.port = int(port)
    if url := os.environ.get("AGENT_PUBLIC_URL"):
        cfg.server.public_url = url
    return cfg

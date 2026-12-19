"""Pastas da plataforma.

FLEET_HOME aponta para a raiz onde vivem agents/, skills/, publicado/ e fontes.yaml
(omissão: a raiz deste repositório). Os testes usam uma pasta temporária.
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def home() -> Path:
    return Path(os.environ.get("FLEET_HOME", REPO_ROOT)).resolve()


def agents_dir() -> Path:
    return home() / "agents"


def skills_dir() -> Path:
    return home() / "skills"


def published_dir(kind: str) -> Path:
    """Cópia aprovada (em produção) de cada agente ou skill: publicado/agents, publicado/skills."""
    return home() / "publicado" / kind


def load_dotenv_file() -> None:
    """Lê o .env da raiz (funciona igual no Windows, sem `source`)."""
    try:
        from dotenv import load_dotenv
    except ImportError:  # pragma: no cover
        return
    for candidate in (Path.cwd() / ".env", home() / ".env"):
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            return

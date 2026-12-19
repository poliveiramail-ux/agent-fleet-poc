"""Carrega skills (pastas com SKILL.md + tools.py opcional) para um agente ADK.

Formato de uma skill (norma Agent Skills, suportada nativamente pelo ADK):

    skills/<nome>/
      SKILL.md     frontmatter (name, description, metadata) + instruções
      tools.py     funções Python que a skill disponibiliza (opcional)
      references/  documentos de apoio (opcional)

As funções de tools.py só ficam visíveis ao modelo depois de ele carregar a skill
(load_skill); a lista está em metadata.adk_additional_tools no SKILL.md.

Uma skill feita sem código usa ferramentas do catálogo (fleet/catalogo.py) em
metadata.fleet_ferramentas, no mesmo formato do agent.yaml; os nomes dessas
funções são acrescentados sozinhos a adk_additional_tools.
"""

from __future__ import annotations

import importlib.util
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from google.adk.skills import Skill, load_skill_from_dir

from .paths import REPO_ROOT, skills_dir


@dataclass
class LoadedSkill:
    skill: Skill
    path: Path
    tools: list[Callable[..., Any]] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.skill.name

    @property
    def description(self) -> str:
        return self.skill.description

    @property
    def tags(self) -> list[str]:
        return list(self.skill.frontmatter.metadata.get("tags", []))

    @property
    def examples(self) -> list[str]:
        return list(self.skill.frontmatter.metadata.get("examples", []))


def skill_search_path(agent_dir: Path) -> list[Path]:
    """Onde procurar skills: primeiro na pasta do agente, depois na pasta partilhada."""
    paths = [agent_dir / "skills"]
    extra = os.environ.get("FLEET_SKILLS_PATH")
    if extra:
        paths += [Path(p) for p in extra.split(os.pathsep) if p]
    paths.append(skills_dir())
    if skills_dir() != REPO_ROOT / "skills":
        paths.append(REPO_ROOT / "skills")
    return paths


def find_skill_dir(name: str, agent_dir: Path, search_path: list[Path] | None = None) -> Path:
    paths = search_path if search_path is not None else skill_search_path(agent_dir)
    for base in paths:
        candidate = base / name
        if (candidate / "SKILL.md").is_file():
            return candidate
    searched = ", ".join(str(p) for p in paths)
    raise FileNotFoundError(f"Skill '{name}' não encontrada em: {searched}")


def load_module(path: Path, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Não foi possível importar {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_skill(
    name: str,
    agent_dir: Path,
    ctx: Any = None,
    search_path: list[Path] | None = None,
) -> LoadedSkill:
    """Carrega uma skill. ctx (catalogo.Contexto) diz em que fase correm as ferramentas do catálogo."""
    from . import catalogo

    skill_dir = find_skill_dir(name, agent_dir, search_path)
    skill = load_skill_from_dir(skill_dir)
    metadata = skill.frontmatter.metadata
    wanted = list(metadata.get("adk_additional_tools", []) or [])
    tools: list[Callable[..., Any]] = []
    catalog_cfgs = metadata.get("fleet_ferramentas") or []
    if catalog_cfgs:
        ctx = ctx or catalogo.Contexto(agent_name=agent_dir.name)
        catalog_tools = catalogo.construir(catalog_cfgs, ctx)
        tools += catalog_tools
        metadata["adk_additional_tools"] = list(
            dict.fromkeys([*wanted, *(t.__name__ for t in catalog_tools)])
        )
    tools_file = skill_dir / "tools.py"
    if wanted:
        if not tools_file.is_file():
            raise FileNotFoundError(
                f"A skill '{name}' declara adk_additional_tools mas não tem tools.py"
            )
        module = load_module(tools_file, f"fleet_skill_{name.replace('-', '_')}")
        for tool_name in wanted:
            fn = getattr(module, tool_name, None)
            if not callable(fn):
                raise AttributeError(
                    f"A skill '{name}' declara a ferramenta '{tool_name}', "
                    f"mas tools.py não tem essa função"
                )
            tools.append(fn)
    return LoadedSkill(skill=skill, path=skill_dir, tools=tools)


def load_local_tools(specs: list[str], agent_dir: Path) -> list[Callable[..., Any]]:
    """Ferramentas próprias do agente, em agent.yaml como "tools.py:funcao"."""
    tools: list[Callable[..., Any]] = []
    modules: dict[str, Any] = {}
    for spec in specs:
        file_part, _, fn_name = spec.partition(":")
        if not fn_name:
            raise ValueError(f"Ferramenta '{spec}' deve ter o formato ficheiro.py:funcao")
        path = (agent_dir / file_part).resolve()
        if path not in modules:
            modules[path] = load_module(
                path, f"fleet_agent_{agent_dir.name.replace('-', '_')}_{path.stem}"
            )
        fn = getattr(modules[path], fn_name, None)
        if not callable(fn):
            raise AttributeError(f"{file_part} não tem a função '{fn_name}'")
        tools.append(fn)
    return tools

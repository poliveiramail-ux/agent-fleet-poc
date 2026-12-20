"""Cria um agente ou uma skill novos a partir dos templates.

    python -m fleet.new agent <nome>    cria agents/<nome>/   (nome_com_underscores)
    python -m fleet.new skill <nome>    cria skills/<nome>/   (nome-com-hifens)
"""

from __future__ import annotations

import argparse
import shutil
import sys

from .config import AGENT_NAME_PATTERN, SKILL_NAME_PATTERN
from .skills import REPO_ROOT

TEMPLATES = {
    "agent": (REPO_ROOT / "templates" / "agent", REPO_ROOT / "agents", "agente_exemplo"),
    "skill": (REPO_ROOT / "templates" / "skill", REPO_ROOT / "skills", "skill-exemplo"),
}
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".txt", ".example"}


def create(kind: str, name: str) -> None:
    if kind == "agent" and not AGENT_NAME_PATTERN.match(name):
        sys.exit("Agent name: lowercase letters, digits and _ (e.g. holiday_requests).")
    if kind == "skill" and not SKILL_NAME_PATTERN.match(name):
        sys.exit("Skill name: lowercase letters, digits and hyphens (e.g. convert-currency).")
    template, parent, placeholder = TEMPLATES[kind]
    target = parent / name
    if target.exists():
        sys.exit(f"{target} already exists.")
    shutil.copytree(template, target, ignore=shutil.ignore_patterns("__pycache__", "README.md"))
    for path in target.rglob("*"):
        if path.is_file() and (path.suffix in TEXT_SUFFIXES or path.name.startswith(".env")):
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace(placeholder, name), encoding="utf-8")
    print(f"Criado {target.relative_to(REPO_ROOT)}/")
    if kind == "agent":
        print("Next step: edit agent.yaml (description, model, instructions, port).")
    else:
        print("Next step: edit SKILL.md and tools.py, and include the skill in an agent.yaml.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Creates an agent or skill from the templates")
    parser.add_argument("kind", choices=sorted(TEMPLATES))
    parser.add_argument("name")
    args = parser.parse_args()
    create(args.kind, args.name)


if __name__ == "__main__":
    main()

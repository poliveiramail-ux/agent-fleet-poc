"""Gives agents that already exist the common rules in their own definition (the `regras` field, fleet/regras.py).

    python scripts/passar_regras.py saldos_ferias duvidas_codigo_trabalho principal_ferias_e_ausencias
    python scripts/passar_regras.py --ver saldos_ferias          # only shows what would change

Until an agent has that field, the platform adds the rules to its instructions and writes part of its answers, as before 2026-12-26.
Each agent stays as a NEW VERSION IN TESTING: production doesn't change until it passes its tests and the area approves it.
A specialist keeps its own instructions, word for word. A main agent also gets the current template's (fleet/areas.py), because it
now writes the final reply. The receptions get theirs by themselves, also in testing (areas.manter).
"""

from __future__ import annotations

import argparse
import copy
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fleet import areas, ciclo, regras


def nova_definicao(d: dict[str, Any]) -> dict[str, Any]:
    novo = {**copy.deepcopy(d), "regras": regras.do_agente(d)}
    if d.get("papel") == areas.PRINCIPAL:
        novo["instruction"] = areas.definicao_principal(d["area"])["instruction"]
    return novo


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("agentes", nargs="+")
    p.add_argument("--ver", action="store_true", help="only show what would change")
    args = p.parse_args()
    componentes = [ciclo.Componente(ciclo.AGENTE, nome) for nome in args.agentes]
    if erradas := [c.nome for c in componentes if not c.ficheiro.exists() or areas.e_rececao(c)]:
        print(f"Nothing was changed: not an agent, or a reception: {', '.join(erradas)}")
        return 1
    for c in componentes:
        d = c.definicao()
        novo = nova_definicao(d)
        campos = [k for k in novo if novo[k] != d.get(k)]
        if campos and not args.ver:
            areas.gravar_definicao(c, novo)
            c.registar("guardado", por="plataforma", detalhe="common rules moved into the agent's definition")
        print(f"{c.nome}: {', '.join(campos) or 'nothing to change'}{f' (version {c.versao()}, {c.estado()})' if campos and not args.ver else ''}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

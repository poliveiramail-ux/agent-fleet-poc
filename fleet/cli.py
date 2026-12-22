"""The `fleet` command.

    fleet arrancar     starts the portal (http://localhost:8080) and all agents, in one process
    fleet portal       only the portal, the creator and the test copies ("portal" container)
    fleet executor     all production agents in a single service, each at its own
                       A2A address ("executor" container; can have several replicas)
    fleet mcp          fleet-workspace MCP server with the catalogue tools
                       ("mcp" container; agents use it with FLEET_MCP_URL)
    fleet procurar <text>              searches the registry for production agents
    fleet chamar <agent> <question>    asks a production agent a question (A2A)
    fleet estado       lists agents and skills with their state (teste, producao...)
    fleet novo agent <name> | fleet novo skill <name>
                       creates from the templates (technical path, with Python)
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv else "ajuda"
    if cmd in ("arrancar", "portal", "executor"):
        from .telemetry import nomear_processo

        nomear_processo("fleet" if cmd == "arrancar" else f"fleet-{cmd}")
    if cmd == "arrancar":
        from .plataforma import main as arrancar

        arrancar(argv)
    elif cmd == "portal":
        from .plataforma import main as arrancar

        arrancar(argv, modo="portal")
    elif cmd in ("procurar", "chamar"):
        from .chamar import main as chamar

        chamar(cmd, argv)
    elif cmd == "mcp":
        from .mcp_workspace import main as mcp

        mcp(argv)
    elif cmd == "executor":
        from .executor import main as executor

        executor(argv)
    elif cmd == "estado":
        from . import ciclo
        from .paths import load_dotenv_file

        load_dotenv_file()
        comps = ciclo.listar()
        if not comps:
            print("There are no agents or skills yet. Create them in the portal (fleet arrancar).")
        for c in comps:
            r = c.resumo()
            testes = r["testes"]
            certos = sum(1 for t in testes if t["ok"] is True)
            print(f"{c.tipo:7} {c.nome:30} {r['estado']:25} tests right {certos}/{len(testes)}")
    elif cmd == "novo":
        from .new import create

        if len(argv) != 2:
            sys.exit("Usage: fleet novo agent|skill <name>")
        create(argv[0], argv[1])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()

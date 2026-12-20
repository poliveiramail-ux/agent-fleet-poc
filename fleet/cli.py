"""Comando `fleet`.

    fleet arrancar     arranca o portal (http://localhost:8080) e todos os agentes, num processo
    fleet portal       só o portal, o criador e as cópias de teste (contentor "portal")
    fleet executor     todos os agentes em produção num só serviço, cada um no seu
                       endereço A2A (contentor "executor"; pode ter várias réplicas)
    fleet mcp          servidor MCP fleet-workspace com as ferramentas do catálogo
                       (contentor "mcp"; os agentes usam-no com FLEET_MCP_URL)
    fleet procurar <texto>             procura agentes em produção no registo
    fleet chamar <agente> <pergunta>   faz uma pergunta a um agente em produção (A2A)
    fleet estado       lista agentes e skills com o estado (teste, producao...)
    fleet novo agent <nome> | fleet novo skill <nome>
                       cria a partir dos templates (caminho técnico, com Python)
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> None:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv.pop(0) if argv else "ajuda"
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
            print("Ainda não há agentes nem skills. Crie-os no portal (fleet arrancar).")
        for c in comps:
            r = c.resumo()
            testes = r["testes"]
            certos = sum(1 for t in testes if t["ok"] is True)
            print(f"{c.tipo:7} {c.nome:30} {r['estado']:25} testes certos {certos}/{len(testes)}")
    elif cmd == "novo":
        from .new import create

        if len(argv) != 2:
            sys.exit("Uso: fleet novo agent|skill <nome>")
        create(argv[0], argv[1])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()

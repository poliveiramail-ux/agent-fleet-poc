"""Comando `fleet`.

    fleet arrancar     arranca o registo, o portal (http://localhost:8080) e todos os agentes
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

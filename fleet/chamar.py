"""Procurar e chamar agentes em produção a partir da linha de comandos (para testar).

    fleet procurar férias
    fleet chamar duvidas_codigo_trabalho "Quantos dias de férias tenho por ano?"

Em contentores, corra dentro da rede deles (os endereços são http://executor:8200/...):
    docker compose exec portal fleet chamar duvidas_codigo_trabalho "..."
"""

from __future__ import annotations

import asyncio
import json
import sys

from . import chave, registry_client


async def procurar(texto: str) -> None:
    resultados = await registry_client.search(texto)
    if not resultados:
        print("No agent found.")
    for r in resultados:
        card = r["card"]
        url = card.get("supportedInterfaces", [{}])[0].get("url", "")
        print(f"{card['name']:30} {url}\n    {card.get('description', '')}")


async def chamar(nome: str, texto: str) -> None:
    import httpx
    from a2a.client import ClientConfig, create_client
    from a2a.client.card_resolver import parse_agent_card
    from a2a.helpers.proto_helpers import get_stream_response_text, new_text_message
    from a2a.types import Role, SendMessageRequest

    card = await registry_client.get_card(nome)
    if card is None:
        sys.exit(f"The agent {nome} is not in the registry (in production).")
    print(f"Calling {nome} at {card['supportedInterfaces'][0]['url']} ...\n")
    # Um agente pode demorar minutos (modelo + ferramentas): o limite de 5 s do httpx não chega.
    http = httpx.AsyncClient(timeout=httpx.Timeout(300.0, connect=10.0), headers=chave.cabecalhos_para(card))
    client = await create_client(
        parse_agent_card(card), client_config=ClientConfig(streaming=False, httpx_client=http)
    )
    async with http, client:
        request = SendMessageRequest(message=new_text_message(texto, role=Role.ROLE_USER))
        async for resp in client.send_message(request):
            if t := get_stream_response_text(resp):
                print(t)


def main(cmd: str, argv: list[str]) -> None:
    from .paths import load_dotenv_file

    load_dotenv_file()
    if cmd == "procurar" and argv:
        asyncio.run(procurar(" ".join(argv)))
    elif cmd == "chamar" and len(argv) >= 2:
        asyncio.run(chamar(argv[0], " ".join(argv[1:])))
    else:
        print(__doc__)


if __name__ == "__main__":  # pragma: no cover
    main(sys.argv[1], sys.argv[2:])

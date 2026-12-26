"""Servidor MCP "fleet-workspace": as ferramentas do catálogo servidas por MCP.

    fleet mcp --porta 8300            (no docker-compose: serviço "mcp")

Cada ferramenta do catálogo (fleet/catalogo.py), para cada fonte de dados de
fontes.yaml com que funciona, é uma ferramenta MCP com o mesmo nome que o agente já
conhece (ex.: ler_ferias, acrescentar_linha_ferias, procurar_base_conhecimento).

Os agentes ligam-se com o McpToolset do ADK quando FLEET_MCP_URL está definido
(senão usam o catálogo no próprio processo, como antes) e dizem quem são em
cabeçalhos HTTP:

    X-Fleet-Agente   nome do agente           X-Fleet-Area      área dele (codificada como num URL)
    X-Fleet-Fase     producao | teste         X-Fleet-Processo  número do processo
    X-Fleet-Passo    o passo, quando o agente está a fazer um passo de um processo
    X-Fleet-Pessoa   quem fez o pedido        X-Fleet-Consulta, X-Fleet-Simular   ver fleet/process.py
    X-Fleet-Canal, X-Fleet-Lingua             por onde e em que língua
    X-Fleet-Prazo    quanto tempo o agente espera por uma resposta
    X-Fleet-Regras-Proprias   o agente tem as regras na sua definição: as ferramentas dizem-lhe só o que aconteceu

O servidor confirma em cada chamada que a área tem a ferramenta autorizada
(fleet/permissoes.py) e, na fase de teste, simula as ações que alteram dados.
Só aceita pedidos com a chave da plataforma (fleet/chave.py). A chave prova que o pedido vem da
plataforma, não de que agente: todos usam a mesma.

No arranque, o servidor regista-se no Agent Registry como servidor MCP, com a lista
de ferramentas.
"""

from __future__ import annotations

import inspect
import json
import logging
import os
import typing
from dataclasses import dataclass, field
from types import SimpleNamespace
from urllib.parse import unquote
from typing import Any

from . import catalogo, chave, espera, permissoes
from .fontes import carregar_fontes
from .process import DO_PEDIDO, REGRAS_KEY

logger = logging.getLogger(__name__)

NOME = "fleet-workspace"
H_AGENTE, H_AREA, H_FASE = "x-fleet-agente", "x-fleet-area", "x-fleet-fase"
H_PROCESSO, H_PRAZO = "x-fleet-processo", "x-fleet-prazo"
H_DO_PEDIDO = {f"x-fleet-{k.replace('_', '-')}": k for k in (*DO_PEDIDO, REGRAS_KEY)}


@dataclass
class Entrada:
    nome: str
    cfg: dict[str, Any]
    descricao: str
    altera: bool
    funcao: Any = field(repr=False, default=None)


def _cfgs_possiveis() -> list[dict[str, Any]]:
    fontes = carregar_fontes()
    out: list[dict[str, Any]] = []
    for tipo, t in catalogo.CATALOGO.items():
        if tipo == "agentes_chamar":
            continue
        if t.tipo_fonte is None:
            out.append({"tipo": tipo})
            continue
        if tipo == "dias_uteis":
            out.append({"tipo": tipo})
        out += [{"tipo": tipo, "fonte": f.nome} for f in fontes.values() if f.tipo == t.tipo_fonte]
    return out


def _nome(cfg: dict[str, Any], fn_nome: str) -> str:
    # calcular_dias_uteis existe sem fonte e com cada Sheet de feriados: o nome distingue-as.
    if cfg["tipo"] == "dias_uteis" and cfg.get("fonte"):
        return f"{fn_nome}_{cfg['fonte']}"
    return fn_nome


def catalogo_mcp() -> dict[str, Entrada]:
    """Nome da ferramenta MCP -> entrada do catálogo (tipo e fonte)."""
    out: dict[str, Entrada] = {}
    ctx = catalogo.Contexto(agent_name=NOME)
    for cfg in _cfgs_possiveis():
        try:
            fns = catalogo.CATALOGO[cfg["tipo"]].build(cfg, ctx)
        except Exception as e:  # noqa: BLE001
            logger.warning("Tool %s not available: %s", cfg, e)
            continue
        for fn in fns:
            nome = _nome(cfg, fn.__name__)
            out[nome] = Entrada(nome, cfg, inspect.getdoc(fn) or "", catalogo.CATALOGO[cfg["tipo"]].altera, fn)
    return out


def nomes_para(cfgs: list[dict[str, Any]]) -> list[str]:
    """Nomes das ferramentas MCP que correspondem às ferramentas de um agent.yaml."""
    pedidos = {(c.get("tipo"), c.get("fonte") or "") for c in cfgs}
    return [n for n, e in catalogo_mcp().items() if (e.cfg["tipo"], e.cfg.get("fonte", "")) in pedidos]


async def toolspec() -> dict[str, Any]:
    """Lista de ferramentas no formato MCP (a mesma do tools/list), para o Agent Registry.

    O Agent Registry exige o inputSchema (JSON Schema dos parâmetros) de cada ferramenta.
    """
    ferramentas = await criar_servidor().list_tools()
    out = []
    for t in ferramentas:
        d = t.model_dump(by_alias=True, exclude_none=True, mode="json")
        out.append({
            "name": d["name"],
            "description": d.get("description", "")[:1000],
            "inputSchema": d.get("inputSchema") or {"type": "object", "properties": {}},
            **({"annotations": d["annotations"]} if d.get("annotations") else {}),
        })
    return {"tools": out}


# --- servidor ----------------------------------------------------------------------
def _chamar_factory(entrada: Entrada):
    """Função MCP com os parâmetros da ferramenta do catálogo, mais o Context do MCP."""
    from mcp.server.mcpserver import Context

    original = entrada.funcao
    hints = typing.get_type_hints(original)
    params = [
        p.replace(annotation=hints.get(p.name, Any))
        for p in inspect.signature(original).parameters.values()
        if p.name != "tool_context"
    ]
    params.sort(key=lambda p: p.default is not inspect.Parameter.empty)

    async def chamar(ctx: Context, **kwargs: Any) -> dict[str, Any]:
        h = {k.lower(): v for k, v in (ctx.headers or {}).items()}
        agente, area = h.get(H_AGENTE, "desconhecido"), unquote(h.get(H_AREA, ""))
        fase = h.get(H_FASE, catalogo.STAGE_PRODUCAO)
        if permissoes.permitida(area, entrada.cfg["tipo"], entrada.cfg.get("fonte", "")) is False:
            if permissoes.por_ler():
                return {"status": "erro", "erro": "The tool permissions couldn't be read, so nothing was done. Try again in a minute."}
            return {"status": "erro", "erro": (
                f"The area '{area or '(no area)'}' is not authorised to use {entrada.nome}. "
                "The area approver has to confirm it (Ferramentas tab of the approvers list)."
            )}
        contexto = catalogo.Contexto(agent_name=agente, stage=fase, area=area, prazo=unquote(h.get(H_PRAZO, "")))
        fns = {_nome(entrada.cfg, f.__name__): f for f in catalogo.CATALOGO[entrada.cfg["tipo"]].build(entrada.cfg, contexto)}
        fn = fns[entrada.nome]
        if "tool_context" in inspect.signature(fn).parameters:
            estado = {"process_id": h.get(H_PROCESSO, ""), **{k: unquote(h.get(c, "")) for c, k in H_DO_PEDIDO.items()}}
            kwargs["tool_context"] = SimpleNamespace(state=estado, agent_name=agente)
        r = fn(**kwargs)
        return await r if inspect.isawaitable(r) else r

    chamar.__name__ = entrada.nome
    chamar.__doc__ = entrada.descricao
    ctx_param = inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context)
    chamar.__signature__ = inspect.Signature(
        [p.replace(kind=inspect.Parameter.KEYWORD_ONLY) for p in params] + [ctx_param],
        return_annotation=dict[str, Any],
    )
    chamar.__annotations__ = {**{p.name: p.annotation for p in params}, "ctx": Context, "return": dict[str, Any]}
    return chamar


def criar_servidor():
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations
    from starlette.responses import JSONResponse

    servidor = MCPServer(
        NOME,
        instructions="Agent Fleet platform tools: Google Sheets, Drive and Gmail, per data source.",
    )
    entradas = catalogo_mcp()
    for e in entradas.values():
        servidor.add_tool(
            _chamar_factory(e), name=e.nome, description=e.descricao,
            annotations=ToolAnnotations(readOnlyHint=not e.altera, destructiveHint=e.altera),
        )

    servidor.custom_route(espera.ROTA, methods=["POST"])(espera.rota)  # só aqui se escreve na Sheet dos pedidos

    @servidor.custom_route("/health", methods=["GET"])
    async def health(_request):
        return JSONResponse({"servidor": NOME, "ferramentas": sorted(entradas)})

    return servidor


def app(host: str = "127.0.0.1"):
    """App ASGI (Starlette) com o MCP em /mcp."""
    seguranca = None
    if host not in ("127.0.0.1", "localhost"):
        # Dentro do docker-compose os agentes chegam por "mcp:8300": a proteção contra
        # DNS rebinding (pensada para servidores em localhost no browser) recusaria.
        from mcp.server.transport_security import TransportSecuritySettings

        seguranca = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    return chave.proteger(criar_servidor().streamable_http_app(host=host, transport_security=seguranca))


async def registar_no_agent_registry(url: str) -> bool:
    from . import registry_client

    if registry_client.backend() != registry_client.AGENT_REGISTRY:
        return False
    from . import agent_registry

    return await agent_registry.register_mcp_server(
        NOME, url, "Agent Fleet platform tools (Sheets, Drive, Gmail), per data source.",
        json.dumps(await toolspec(), ensure_ascii=False),
    )


def main(argv: list[str] | None = None) -> None:
    import argparse
    import asyncio

    import uvicorn

    from .paths import load_dotenv_file

    parser = argparse.ArgumentParser(description="MCP server with the catalogue tools")
    parser.add_argument("--host", default=os.environ.get("FLEET_HOST", "localhost"))
    parser.add_argument("--porta", type=int, default=8300)
    parser.add_argument("--host-publico", default=os.environ.get("FLEET_PUBLIC_HOST"),
                        help="name by which agents reach the server (e.g. mcp)")
    args = parser.parse_args(argv)
    load_dotenv_file()
    espera.sou_quem_escreve()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    url = f"http://{args.host_publico or args.host}:{args.porta}/mcp"
    if asyncio.run(registar_no_agent_registry(url)):
        print(f"Registered in Agent Registry as an MCP server: {url}")
    print(f"MCP server {NOME} at {url}")
    uvicorn.run(app(args.host), host=args.host, port=args.porta, log_level="warning")

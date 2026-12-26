"""Executor partilhado: todos os agentes em produção num só serviço.

    fleet executor --host 0.0.0.0 --porta 8200 --host-publico executor

Cada agente tem o seu endereço A2A, http://<host-publico>:<porta>/agentes/<nome>/,
e o seu cartão no registo (Agent Registry). O executor só constrói um agente
quando ele é chamado pela primeira vez e mantém em memória os usados mais
recentemente (FLEET_EXECUTOR_MAX_CARREGADOS, omissão 50). Por isso aguenta
centenas de agentes sem um contentor por agente.

De tempos a tempos (FLEET_EXECUTOR_SINCRONIZAR, omissão 10 s) relê o ciclo de vida:
regista no registo os agentes aprovados entretanto no portal, atualiza os que
mudaram e retira os que foram retirados.

Várias réplicas: podem correr várias cópias deste serviço atrás do mesmo nome
(ex.: Kubernetes). Todas registam o mesmo cartão, o que não faz mal (só se
escreve quando o cartão muda). Os gatilhos (caixa de email) devem correr numa só
réplica: nas outras, FLEET_GATILHOS=0. As conversas ficam na memória de cada
réplica; com várias réplicas é preciso guardar as sessões numa base de dados
(fica para depois do protótipo).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService

from . import chave, lingua, pendentes, registry_client
from .agent_card import build_card
from .builder import FleetAgent
from .catalogo import STAGE_PRODUCAO
from .protocolo import app_a2a
from .plataforma import conversar, copias_desejadas
from .telemetry import instrument_app

logger = logging.getLogger(__name__)

PREFIXO = "/agentes/"
# Os pendentes que não chegaram à Sheet (o limite da Google é por minuto) voltam a seguir de tempos a tempos, em segundos.
ENVIAR_PENDENTES_A_CADA = 60
# AGENT_PUBLIC_URL é lido ao construir: uma construção de cada vez.
_construir_lock = threading.Lock()


@dataclass
class Carregado:
    """Um agente construído e pronto a responder (mesma forma que plataforma.Instancia)."""

    nome: str
    stage: str
    assinatura: str
    fleet_agent: FleetAgent
    asgi: Any
    runner: Runner
    stack: contextlib.AsyncExitStack
    url: str
    usado_em: float = field(default_factory=time.monotonic)


class Executor:
    def __init__(
        self,
        public_host: str = "localhost",
        port: int = 8200,
        max_carregados: int | None = None,
        sincronizar_a_cada: float | None = None,
        gatilhos: bool | None = None,
        model_factory=None,
    ):
        self.public_host = public_host
        self.port = port
        self.max_carregados = max_carregados or int(os.environ.get("FLEET_EXECUTOR_MAX_CARREGADOS", "50"))
        self.sincronizar_a_cada = (
            sincronizar_a_cada
            if sincronizar_a_cada is not None
            else float(os.environ.get("FLEET_EXECUTOR_SINCRONIZAR", "10"))
        )
        self.gatilhos = gatilhos if gatilhos is not None else os.environ.get("FLEET_GATILHOS", "1") != "0"
        self.model_factory = model_factory
        # Definições em produção (nome -> spec de plataforma.copias_desejadas).
        self.specs: dict[str, dict[str, Any]] = {}
        self.registados: dict[str, str] = {}  # nome -> assinatura registada
        self.carregados: OrderedDict[str, Carregado] = OrderedDict()
        self.erros: dict[str, str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._sync_lock = asyncio.Lock()
        self._tarefas: list[asyncio.Task] = []

    # --- endereços --------------------------------------------------------------
    def url(self, nome: str) -> str:
        return f"http://{self.public_host}:{self.port}{PREFIXO}{nome}/"

    @property
    def instancias(self) -> dict[tuple[str, str], Carregado]:
        """Agentes carregados, no formato que fleet.gatilhos espera."""
        return {(c.nome, c.stage): c for c in self.carregados.values()}

    def _fixo(self, nome: str) -> bool:
        """Agentes com gatilhos ficam sempre carregados (são eles que vão buscar trabalho)."""
        c = self.carregados.get(nome)
        return bool(self.gatilhos and c and c.fleet_agent.config.gatilhos)

    # --- construir e descarregar ----------------------------------------------
    def _construir(self, nome: str, spec: dict[str, Any]) -> FleetAgent:
        with _construir_lock:
            return self._construir_sem_lock(nome, spec)

    def _construir_sem_lock(self, nome: str, spec: dict[str, Any]) -> FleetAgent:
        os.environ["AGENT_PUBLIC_URL"] = self.url(nome)
        try:
            model = self.model_factory(nome, STAGE_PRODUCAO) if self.model_factory else None
            return FleetAgent(
                spec["dir"], model=model, stage=STAGE_PRODUCAO,
                skills_path=spec["skills_path"], extra_skills=spec["extra"],
            )
        finally:
            os.environ.pop("AGENT_PUBLIC_URL", None)

    async def _ativar(self, nome: str, spec: dict[str, Any], fa: FleetAgent) -> Carregado:
        app = app_a2a(fa.agent, build_card(fa.config, fa.skills_do_cartao))
        stack = contextlib.AsyncExitStack()
        # A app A2A do ADK monta as rotas no arranque (lifespan): corre-o aqui.
        await stack.enter_async_context(app.router.lifespan_context(app))
        runner = Runner(
            app_name=f"{nome}_{STAGE_PRODUCAO}", agent=fa.agent, session_service=InMemorySessionService()
        )
        c = Carregado(nome, STAGE_PRODUCAO, spec["assinatura"], fa, instrument_app(app), runner, stack, self.url(nome))
        self.carregados[nome] = c
        self._limitar()
        logger.info("Agent %s loaded (%d in memory)", nome, len(self.carregados))
        return c

    def _limitar(self) -> None:
        for nome in list(self.carregados):
            if len(self.carregados) <= self.max_carregados:
                break
            if not self._fixo(nome):
                asyncio.create_task(self._descarregar(nome))

    async def _descarregar(self, nome: str) -> None:
        c = self.carregados.pop(nome, None)
        if c:
            c.fleet_agent.events.flush()
            with contextlib.suppress(Exception):
                await c.stack.aclose()

    async def carregar(self, nome: str) -> Carregado:
        c = self.carregados.get(nome)
        if c:
            self.carregados.move_to_end(nome)
            c.usado_em = time.monotonic()
            return c
        lock = self._locks.setdefault(nome, asyncio.Lock())
        async with lock:
            if nome in self.carregados:
                return self.carregados[nome]
            spec = self.specs.get(nome)
            if spec is None:
                raise LookupError(f"The agent {nome} is not in production")
            fa = await asyncio.to_thread(self._construir, nome, spec)
            return await self._ativar(nome, spec, fa)

    # --- sincronizar com o ciclo de vida -----------------------------------------
    async def sincronizar(self) -> None:
        async with self._sync_lock:
            erros: dict[tuple[str, str], str] = {}
            novos = {
                nome: spec for (nome, stage), spec in copias_desejadas(erros).items()
                if stage == STAGE_PRODUCAO
            }
            for nome in [n for n in self.specs if n not in novos]:
                logger.info("Agent %s left production", nome)
                await self._descarregar(nome)
                await registry_client.unregister(nome)
                self.registados.pop(nome, None)
            self.specs = novos
            for nome, spec in novos.items():
                if self.registados.get(nome) == spec["assinatura"]:
                    continue
                antigo = self.carregados.get(nome)
                if antigo and antigo.assinatura != spec["assinatura"]:
                    await self._descarregar(nome)
                try:
                    fa = await asyncio.to_thread(self._construir, nome, spec)
                except Exception as e:  # noqa: BLE001
                    logger.exception("Could not build %s", nome)
                    self.erros[nome] = str(e)
                    continue
                if await registry_client.register(fa.card_dict, stage=STAGE_PRODUCAO):
                    self.registados[nome] = spec["assinatura"]
                    self.erros.pop(nome, None)
                # Agentes com gatilhos ficam já carregados; os outros só quando chamados.
                if self.gatilhos and fa.config.gatilhos and nome not in self.carregados:
                    await self._ativar(nome, spec, fa)

    async def _ciclo(self) -> None:
        enviado = 0.0
        while True:
            await asyncio.sleep(self.sincronizar_a_cada)
            try:
                await self.sincronizar()
            except Exception:  # noqa: BLE001
                logger.exception("Falha ao sincronizar")
            if time.monotonic() - enviado > ENVIAR_PENDENTES_A_CADA:
                enviado = time.monotonic()
                try:
                    await asyncio.to_thread(pendentes.enviar_guardados)
                except Exception:  # noqa: BLE001
                    logger.exception("Falha ao enviar os pendentes guardados")

    async def iniciar(self) -> None:
        await self.sincronizar()
        if self.sincronizar_a_cada > 0:
            self._tarefas.append(asyncio.create_task(self._ciclo()))
        if self.gatilhos:
            from .gatilhos import ciclo_gatilhos

            self._tarefas.append(asyncio.create_task(ciclo_gatilhos(self)))

    async def parar(self) -> None:
        for t in self._tarefas:
            t.cancel()
        for nome in list(self.carregados):
            await self._descarregar(nome)

    # --- usado pelos gatilhos ----------------------------------------------------
    async def perguntar(
        self, nome: str, stage: str, texto: str, sessao: str | None = None, user_id: str = "executor",
        meta: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        c = await self.carregar(nome)
        return await conversar(c.runner, texto, sessao, user_id, lingua.com_lingua(meta, texto))

    # --- ASGI --------------------------------------------------------------------
    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(receive, send)
            return
        if scope["type"] != "http":
            return
        if not chave.autorizado(scope):  # antes de carregar o agente, ou de dizer se ele existe
            await chave.recusar(send)
            return
        path: str = scope["path"]
        if path in ("/", "/health"):
            await _json(send, 200, {
                "agentes": sorted(self.specs),
                "carregados": list(self.carregados),
                "erros": self.erros,
            })
            return
        if not path.startswith(PREFIXO):
            await _json(send, 404, {"erro": "caminho desconhecido"})
            return
        nome, _, resto = path[len(PREFIXO):].partition("/")
        try:
            c = await self.carregar(nome)
        except LookupError as e:
            await _json(send, 404, {"erro": str(e)})
            return
        prefixo = f"{PREFIXO}{nome}"
        sub = dict(scope)
        sub["path"] = "/" + resto
        sub["raw_path"] = sub["path"].encode()
        sub["root_path"] = scope.get("root_path", "") + prefixo
        await c.asgi(sub, receive, send)

    async def _lifespan(self, receive, send) -> None:
        while True:
            msg = await receive()
            if msg["type"] == "lifespan.startup":
                try:
                    await self.iniciar()
                except Exception as e:  # noqa: BLE001
                    logger.exception("The executor did not start")
                    await send({"type": "lifespan.startup.failed", "message": str(e)})
                    return
                await send({"type": "lifespan.startup.complete"})
            elif msg["type"] == "lifespan.shutdown":
                await self.parar()
                await send({"type": "lifespan.shutdown.complete"})
                return


async def _json(send, status: int, body: dict[str, Any]) -> None:
    import json

    data = json.dumps(body, ensure_ascii=False).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json; charset=utf-8")]})
    await send({"type": "http.response.body", "body": data})


def main(argv: list[str] | None = None) -> None:
    import argparse

    import uvicorn

    from .paths import load_dotenv_file

    parser = argparse.ArgumentParser(description="Runs all production agents")
    parser.add_argument("--host", default=os.environ.get("FLEET_HOST", "localhost"))
    parser.add_argument("--porta", type=int, default=int(os.environ.get("FLEET_EXECUTOR_PORT", "8200")))
    parser.add_argument("--host-publico", default=os.environ.get("FLEET_PUBLIC_HOST", "localhost"),
                        help="name by which others reach the executor (e.g. executor)")
    args = parser.parse_args(argv)
    load_dotenv_file()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    executor = Executor(public_host=args.host_publico, port=args.porta)
    print(f"Executor at http://{args.host_publico}:{args.porta}{PREFIXO}<agent>/  |  registry: "
          f"{registry_client.registry_url()}")
    uvicorn.run(executor, host=args.host, port=args.porta, log_level="warning")


if __name__ == "__main__":
    main()

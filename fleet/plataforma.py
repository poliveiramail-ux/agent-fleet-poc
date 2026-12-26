"""A plataforma inteira num só processo: registo A2A, portal e todos os agentes.

    fleet arrancar            (ou: python -m fleet arrancar)

Para cada agente em agents/ corre, conforme o ciclo de vida (fleet/ciclo.py):
  - a cópia de produção (a versão aprovada, em publicado/), se estiver em produção;
  - a cópia de teste (a versão atual), se estiver em teste, tiver alterações por
    aprovar, ou se alguma skill dele estiver em teste. Com requisitos em falta, não corre.
As portas são escolhidas sozinhas. Quando o criador guarda um agente ou alguém
aprova ou retira um, a plataforma volta a sincronizar e arranca ou pára cópias.

Em contentores (docker-compose.yml) a plataforma divide-se em dois serviços:
    fleet portal      portal, criador e cópias de teste (sandbox)  -> este módulo
    fleet executor    todos os agentes em produção e os gatilhos   -> fleet/executor.py
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import uvicorn
from google.adk.agents.run_config import RunConfig
from google.adk.models import BaseLlm
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from . import ciclo, lingua, registry_client
from .a2a_tools import separar_por_cobrir
from .builder import FleetAgent
from .catalogo import STAGE_PRODUCAO, STAGE_TESTE
from .paths import published_dir, skills_dir

logger = logging.getLogger(__name__)

# Para os testes: devolve o modelo a usar para (agente, fase), ou None para o do agent.yaml.
ModelFactory = Callable[[str, str], "BaseLlm | str | None"]


def _juntar_especialistas(copias: dict[tuple[str, str], dict[str, Any]]) -> None:
    """O cartão de um principal leva as capacidades e as skills dos especialistas da área: a
    assinatura dele muda quando um entra, sai ou muda, e quando se lhe junta ou altera uma skill. O de produção
    leva também os processos da área."""
    from . import areas, processos

    publicados = processos.publicados()
    for (nome, stage), copia in copias.items():
        comp = ciclo.Componente(ciclo.AGENTE, nome)
        if areas.e_principal(comp):
            deles = [f"{e}={c['assinatura']}" for e, c in copias_da_area(comp.area, stage, copias).items()]
            seus = [str(p) for p in publicados if stage == STAGE_PRODUCAO and areas.mesma_area(p["area"], comp.area)]
            copia["assinatura"] = "|".join([copia["assinatura"], *deles, *seus])


def copias_da_area(area: str, stage: str, copias: dict[tuple[str, str], dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """A cópia de cada especialista da área que um principal dessa fase vê (em teste, a de teste primeiro)."""
    from . import areas

    out = {}
    for e in areas.especialistas(area, incluir_teste=stage != STAGE_PRODUCAO):
        copia = copias.get((e.nome, stage)) or copias.get((e.nome, STAGE_PRODUCAO))
        if copia:
            out[e.nome] = copia
    return out


def copia_atual(comp: ciclo.Componente) -> dict[str, Any]:
    """A versão atual de um agente, com as skills dele que não estão retiradas nem à espera de requisitos."""
    def serve(nome: str) -> bool:
        skill = ciclo.Componente(ciclo.SKILL, nome)
        return not skill.existe or not (skill.pendencias() or skill.estado() == ciclo.RETIRADO)

    ligadas = [s for s in comp.skills_ligadas() if serve(s)]
    extra = [s for s in ligadas if s not in comp.skills]
    versoes = [comp.versao()] + [
        ciclo.Componente(ciclo.SKILL, s).versao() for s in ligadas if ciclo.Componente(ciclo.SKILL, s).existe
    ]
    return {
        "dir": comp.dir,
        "skills_path": [comp.dir / "skills", skills_dir()],
        "extra": extra,
        "assinatura": "|".join([*versoes, *extra]),
    }


def copias_desejadas(erros: dict[tuple[str, str], str]) -> dict[tuple[str, str], dict[str, Any]]:
    """Que cópias (agente, fase) devem estar a correr, segundo o ciclo de vida."""
    from . import areas

    out: dict[tuple[str, str], dict[str, Any]] = {}
    for comp in ciclo.listar(ciclo.AGENTE):
        try:
            estado = comp.estado()
            if estado == ciclo.RETIRADO:
                continue
            if estado in (ciclo.PRODUCAO, ciclo.PRODUCAO_ALTERADO):
                extra = ciclo.skills_publicadas_para(comp.nome)
                versoes = [comp.ler_ciclo().get("versao_publicada")]
                versoes += [ciclo.Componente(ciclo.SKILL, s).ler_ciclo().get("versao_publicada") for s in extra]
                out[(comp.nome, STAGE_PRODUCAO)] = {
                    "dir": comp.dir_publicado,
                    "skills_path": [comp.dir_publicado / "skills", published_dir("skills")],
                    "extra": extra,
                    "assinatura": "|".join(str(v) for v in [*versoes, *extra]),
                }
            copia = copia_atual(comp)
            if comp.em_teste:
                out[(comp.nome, STAGE_TESTE)] = copia
            elif estado == ciclo.PRODUCAO and any(
                ciclo.Componente(ciclo.SKILL, s).em_teste for s in comp.skills_ligadas()
                if ciclo.Componente(ciclo.SKILL, s).existe
            ):
                out[(comp.nome, STAGE_TESTE)] = copia
        except Exception as e:  # noqa: BLE001
            erros[(comp.nome, STAGE_TESTE)] = f"Invalid definition: {e}"
    # Um principal só entra em teste com algum especialista da área: sem nenhum, não tem a quem encaminhar.
    for nome, stage in list(out):
        comp = ciclo.Componente(ciclo.AGENTE, nome)
        if stage == STAGE_TESTE and areas.e_principal(comp) and not copias_da_area(comp.area, stage, out):
            del out[(nome, stage)]
    _juntar_especialistas(out)
    return out


class _Server(uvicorn.Server):
    """Servidor uvicorn que não mexe nos sinais (são vários no mesmo processo)."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def free_port(host: str, start: int, taken: set[int]) -> int:
    port = start
    while True:
        if port not in taken:
            with socket.socket() as s:
                try:
                    s.bind((host, port))
                    return port
                except OSError:
                    pass
        port += 1


@dataclass
class Instancia:
    nome: str
    stage: str
    assinatura: str
    fleet_agent: FleetAgent
    port: int
    server: _Server
    task: asyncio.Task
    runner: Runner
    sessoes: set[str] = field(default_factory=set)

    @property
    def url(self) -> str:
        return self.fleet_agent.config.server.url


class Plataforma:
    def __init__(
        self,
        host: str = "localhost",
        registry_port: int = 8000,
        portal_port: int = 8080,
        base_port: int = 8101,
        model_factory: ModelFactory | None = None,
        criador_model: Any = None,
        fases: tuple[str, ...] = (STAGE_PRODUCAO, STAGE_TESTE),
        public_host: str | None = None,
    ):
        self.host = host
        self.registry_port = registry_port
        self.portal_port = portal_port
        self.base_port = base_port
        self.model_factory = model_factory
        self.criador_model = criador_model
        # Que cópias este processo corre (ver docstring do módulo).
        self.fases = tuple(fases)
        # Nome pelo qual os outros contentores chegam aos agentes deste (ex.: "portal").
        self.public_host = public_host
        self.instancias: dict[tuple[str, str], Instancia] = {}
        self.erros: dict[tuple[str, str], str] = {}
        self._lock = asyncio.Lock()
        self._registo_limpo = False
        self._servers: list[tuple[_Server, asyncio.Task]] = []
        self._gatilhos: asyncio.Task | None = None
        self._entradas: asyncio.Task | None = None

    # --- arranque ----------------------------------------------------------
    @property
    def registo_local(self) -> bool:
        return registry_client.backend() == registry_client.LOCAL

    @property
    def registry_url(self) -> str:
        if not self.registo_local:
            return registry_client.registry_url()
        return f"http://{self.host}:{self.registry_port}"

    @property
    def portal_url(self) -> str:
        return f"http://{self.host}:{self.portal_port}"

    async def _serve(self, app, port: int) -> tuple[_Server, asyncio.Task]:
        server = _Server(uvicorn.Config(app, host=self.host, port=port, log_level="warning"))
        task = asyncio.create_task(server.serve())
        for _ in range(200):
            if server.started or task.done():
                break
            await asyncio.sleep(0.05)
        if task.done() and task.exception():
            raise task.exception()
        return server, task

    async def iniciar(self, portal: bool = True, gatilhos: bool = True) -> None:
        if self.registo_local:
            os.environ["FLEET_REGISTRY_URL"] = self.registry_url
            from registry.app import app as registry_app

            self._servers.append(await self._serve(registry_app, self.registry_port))
        if portal:
            from .portal import create_app

            self._servers.append(await self._serve(create_app(self), self.portal_port))
        await self.sincronizar()
        if STAGE_TESTE in self.fases:
            from . import entradas, execucao

            execucao.retomar()
            self._entradas = asyncio.create_task(entradas.ciclo_entradas())
        if gatilhos and STAGE_PRODUCAO in self.fases:
            from .gatilhos import ciclo_gatilhos

            self._gatilhos = asyncio.create_task(ciclo_gatilhos(self))

    async def parar(self) -> None:
        for tarefa in (self._gatilhos, self._entradas):
            if tarefa:
                tarefa.cancel()
        for key in list(self.instancias):
            await self._parar_instancia(key)
        for server, task in reversed(self._servers):
            server.should_exit = True
            with contextlib.suppress(Exception):
                await asyncio.wait_for(task, 10)
        self._servers.clear()

    # --- o que deve estar a correr -------------------------------------------
    def desejado(self) -> dict[tuple[str, str], dict[str, Any]]:
        return {k: v for k, v in copias_desejadas(self.erros).items() if k[1] in self.fases}


    async def sincronizar(self) -> None:
        """Arranca, reinicia ou pára cópias para ficarem como o ciclo de vida diz."""
        async with self._lock:
            if STAGE_TESTE in self.fases:
                # Só o portal mexe nas definições (o executor só as lê).
                from . import areas

                for m in await asyncio.to_thread(areas.manter):
                    logger.info("Areas: %s", m)
            desejado = self.desejado()
            for key in list(self.instancias):
                if key not in desejado or desejado[key]["assinatura"] != self.instancias[key].assinatura:
                    await self._parar_instancia(key)
            if STAGE_TESTE in self.fases and not self._registo_limpo:
                self._registo_limpo = await self._limpar_registo(desejado)
            for key, spec in desejado.items():
                if key not in self.instancias:
                    await self._iniciar_instancia(key, spec)

    async def _limpar_registo(self, desejado: dict[tuple[str, str], dict[str, Any]]) -> bool:
        """Tira do registo as cópias de teste que lá ficaram de um arranque anterior e já não correm."""
        try:
            registados = {e["card"]["name"] for e in await registry_client.listar(STAGE_TESTE)}
        except Exception as e:  # noqa: BLE001
            logger.warning("Old test copies not checked (registry unavailable): %s", e)
            return False
        for c in ciclo.listar(ciclo.AGENTE):
            if c.nome in registados and (c.nome, STAGE_TESTE) not in desejado:
                logger.info("Agent %s no longer has a test copy: taken off the registry", c.nome)
                await registry_client.unregister(c.nome, self.registry_url, STAGE_TESTE)
        return True

    async def _iniciar_instancia(self, key: tuple[str, str], spec: dict[str, Any]) -> None:
        nome, stage = key
        taken = {i.port for i in self.instancias.values()} | {self.registry_port, self.portal_port}
        port = free_port(self.host, self.base_port, taken)
        try:
            os.environ["AGENT_PORT"] = str(port)
            if self.public_host:
                os.environ["AGENT_PUBLIC_URL"] = f"http://{self.public_host}:{port}/"
            model = self.model_factory(nome, stage) if self.model_factory else None
            fa = FleetAgent(
                spec["dir"], model=model, stage=stage,
                skills_path=spec["skills_path"], extra_skills=spec["extra"],
            )
        except Exception as e:  # noqa: BLE001
            logger.exception("Could not create %s (%s)", nome, stage)
            self.erros[key] = str(e)
            return
        finally:
            os.environ.pop("AGENT_PORT", None)
            if self.public_host:
                os.environ.pop("AGENT_PUBLIC_URL", None)
        try:
            server, task = await self._serve(fa.a2a_app(), port)
        except Exception as e:  # noqa: BLE001
            self.erros[key] = f"Did not start on port {port}: {e}"
            return
        self.erros.pop(key, None)
        runner = Runner(
            app_name=f"{nome}_{stage}", agent=fa.agent, session_service=InMemorySessionService()
        )
        self.instancias[key] = Instancia(nome, stage, spec["assinatura"], fa, port, server, task, runner)
        logger.info("Agent %s (%s) running at %s", nome, stage, fa.config.server.url)

    async def _parar_instancia(self, key: tuple[str, str]) -> None:
        inst = self.instancias.pop(key, None)
        if inst is None:
            return
        inst.server.should_exit = True
        with contextlib.suppress(Exception):
            await asyncio.wait_for(inst.task, 10)
        logger.info("Agent %s (%s) stopped", inst.nome, inst.stage)

    # --- conversar com uma cópia (sandbox do portal, gatilhos) --------------
    async def perguntar(
        self, nome: str, stage: str, texto: str, sessao: str | None = None, user_id: str = "portal",
        meta: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        inst = self.instancias.get((nome, stage))
        if inst is None:
            raise LookupError(f"The agent {nome} is not running in {stage}")
        return await conversar(inst.runner, texto, sessao, user_id, lingua.com_lingua(meta, texto))


async def conversar(
    runner: Runner, texto: str, sessao: str | None, user_id: str, meta: dict[str, str] | None = None
) -> dict[str, Any]:
    """Envia uma mensagem a um agente ADK e devolve a resposta e as ferramentas usadas.

    meta: o que iria nos metadados A2A se o pedido viesse de outro agente (ex.: quem o fez).
    """
    service = runner.session_service
    sessao = sessao or uuid.uuid4().hex
    existing = await service.get_session(app_name=runner.app_name, user_id=user_id, session_id=sessao)
    if existing is None:
        await service.create_session(app_name=runner.app_name, user_id=user_id, session_id=sessao)
    ferramentas: list[dict[str, Any]] = []
    ids: list[str | None] = []
    textos: list[str] = []
    async for event in runner.run_async(
        user_id=user_id,
        session_id=sessao,
        new_message=types.Content(role="user", parts=[types.Part(text=texto)]),
        run_config=RunConfig(custom_metadata={"a2a_metadata": meta}) if meta else None,
    ):
        if not event.content or not event.content.parts:
            continue
        for part in event.content.parts:
            if part.function_call:
                ferramentas.append({"nome": part.function_call.name, "args": dict(part.function_call.args or {})})
                ids.append(part.function_call.id)
            elif part.function_response:
                resp = part.function_response.response or {}
                # Pelo id: chamadas em paralelo à mesma ferramenta só se distinguem assim.
                for f, chamada in zip(ferramentas, ids):
                    if f["nome"] == part.function_response.name and chamada == part.function_response.id and "resultado" not in f:
                        f["resultado"] = resp
                        f["status"] = resp.get("status") if isinstance(resp, dict) else None
                        break
            elif part.text and not getattr(part, "thought", False) and event.author != "user":
                if event.is_final_response():
                    textos.append(part.text)
    session = await service.get_session(app_name=runner.app_name, user_id=user_id, session_id=sessao)
    return {
        "sessao": sessao,
        # Aqui quem lê é uma pessoa: a linha NOT COVERED é uma mensagem para outro agente.
        "resposta": separar_por_cobrir("\n".join(textos))[0],
        "ferramentas": ferramentas,
        "process_id": session.state.get("process_id") if session else None,
    }


async def correr(plataforma: Plataforma) -> None:
    await plataforma.iniciar()
    print(f"\nPortal:  {plataforma.portal_url}")
    print(f"Registry: {plataforma.registry_url}")
    for (nome, stage), inst in sorted(plataforma.instancias.items()):
        print(f"  {nome} ({stage}) at {inst.url}")
    for (nome, stage), erro in plataforma.erros.items():
        print(f"  ERROR in {nome} ({stage}): {erro}")
    print("\nCtrl+C to stop.\n")
    try:
        while True:
            await asyncio.sleep(3600)
    finally:
        await plataforma.parar()


def main(argv: list[str] | None = None, modo: str = "tudo") -> None:
    """modo: "tudo" (fleet arrancar: tudo num processo) ou "portal" (fleet portal: só o
    portal, o criador e as cópias de teste; a produção corre no fleet executor)."""
    import argparse

    from .paths import load_dotenv_file

    parser = argparse.ArgumentParser(description="Starts the portal and the agents")
    parser.add_argument("--host", default=os.environ.get("FLEET_HOST", "localhost"),
                        help="address to listen on (0.0.0.0 inside a container)")
    parser.add_argument("--host-publico", default=os.environ.get("FLEET_PUBLIC_HOST"),
                        help="name by which others reach the test copies (e.g. portal)")
    parser.add_argument("--registo", type=int, default=8000, help="local registry port")
    parser.add_argument("--portal", type=int, default=8080, help="portal port")
    parser.add_argument("--porta-agentes", type=int, default=8101, help="first port for the copies")
    args = parser.parse_args(argv)
    load_dotenv_file()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    plataforma = Plataforma(
        host=args.host,
        registry_port=args.registo,
        portal_port=args.portal,
        base_port=args.porta_agentes,
        fases=(STAGE_TESTE,) if modo == "portal" else (STAGE_PRODUCAO, STAGE_TESTE),
        public_host=args.host_publico,
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(correr(plataforma))


if __name__ == "__main__":
    main()

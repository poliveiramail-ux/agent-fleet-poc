"""Portal web: lista de agentes e skills, conversa com o criador, testes e aprovação.

Corre dentro da plataforma (fleet arrancar), em http://localhost:8080.
Nesta fase não há login: quem aprova escreve o nome, que tem de ser o do aprovador
definido no agente ou skill, e fica registado no histórico (ciclo.json).

O chat dos colaboradores (/chat e /api/chat/*, ver fleet/chat.py) é servido pela
mesma app, mas só fala com os agentes em produção e não usa as outras rotas.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from pydantic import BaseModel

from . import (
    aprovadores, cache_ficheiros, caminhos, catalogo, ciclo, construcao, definicoes, execucao, monitor, pendentes, permissoes,
    processos, espera,
)
from .arquiteto import PROCESSO_KEY, criar_arquiteto, retomar, situacao
from .catalogo import STAGE_PRODUCAO, STAGE_TESTE
from .criador import criar_criador
from .fontes import carregar_fontes
from .plataforma import conversar
from .process import PESSOA_KEY
from .relacoes_mapa import fluxo, mapa, workflow

if TYPE_CHECKING:
    from .plataforma import Plataforma

STATIC = Path(__file__).parent / "portal_static"


class Mensagem(BaseModel):
    texto: str
    sessao: str | None = None


class MensagemProcesso(Mensagem):
    processo: str = ""


logger = logging.getLogger(__name__)


class PedidoSemDono(BaseModel):
    em: str
    processo: str = ""
    detalhe: str = ""


class RespostaPergunta(BaseModel):
    por: str  # o email de quem responde
    decisao: str = ""  # espera.AUTORIZADO ou RECUSADO, numa autorização
    resposta: str = ""


class MensagemChat(BaseModel):
    pessoa: str
    nome: str = ""
    texto: str
    conversa: str | None = None


class Marcacao(BaseModel):
    indice: int
    ok: bool
    por: str = ""
    nota: str = ""


class Correr(BaseModel):
    indice: int | None = None


class Decisao(BaseModel):
    por: str
    motivo: str = ""


class RespostaRequisito(BaseModel):
    id: str
    acao: str  # confirmar | recusar | reabrir | definir
    por: str
    nota: str = ""
    prazo: str = ""
    se_recusar: str = ""


class Aprovacao(BaseModel):
    area: str
    por: str


class NovaExecucao(BaseModel):
    por: str
    pedido: str
    email: str = ""  # num pedido real, quem o faz: as pessoas reconhecem-se pelo email
    caso: int | None = None
    falhar: int = 0  # o passo em que se simula uma falha
    vezes: str = "uma"  # ver execucao.FALHA_SIMULADA
    a_serio: bool = False  # um pedido real, com a versão aprovada: escreve e envia mesmo


class DecisaoPasso(BaseModel):
    acao: str  # ver execucao.ACOES
    por: str
    nota: str = ""
    versao: str = ""
    para: int = 0


class DecisaoDesfazer(BaseModel):
    estado: str  # execucao.DESFEITO ou MANTIDO
    por: str
    nota: str = ""


class Veredicto(BaseModel):
    certo: bool
    por: str
    nota: str = ""


class SheetAprovadores(BaseModel):
    sheet: str
    por: str = ""


class DecisaoCaminho(BaseModel):
    para: str
    decisao: str = ""
    por: str = ""


class Ligacao(BaseModel):
    de: str
    por: str


def _ferramentas_resumo(ferramentas: list[dict[str, Any]]) -> list[str]:
    return [f"{f['nome']}" + (" (simulated)" if f.get("status") == "simulado" else "") for f in ferramentas]


def create_app(plataforma: Plataforma, criador_model: Any = None) -> FastAPI:
    app = FastAPI(title="Agent Fleet — Portal")

    @app.middleware("http")
    async def _definicoes_frescas(request, call_next):
        # Um pedido que não é GET pode alterar definições (criador, testes, aprovações):
        # a cache de ficheiros (fleet/cache_ficheiros.py) é limpa antes e depois dele.
        if request.method == "GET":
            return await call_next(request)
        cache_ficheiros.limpar()
        try:
            return await call_next(request)
        finally:
            cache_ficheiros.limpar()
    criador_runner = Runner(
        app_name="criador",
        agent=criar_criador(plataforma, criador_model or getattr(plataforma, "criador_model", None)),
        session_service=InMemorySessionService(),
    )

    arquiteto_runner = Runner(
        app_name="arquiteto",
        agent=criar_arquiteto(criador_model or getattr(plataforma, "criador_model", None)),
        session_service=InMemorySessionService(),
    )

    def componente(tipo: str, nome: str) -> ciclo.Componente:
        if tipo not in (ciclo.AGENTE, ciclo.SKILL):
            raise HTTPException(404, "type must be agente or skill")
        comp = ciclo.Componente(tipo, nome)
        if not comp.existe:
            raise HTTPException(404, f"There is no {tipo} '{nome}'")
        return comp

    def instancias(nome: str) -> dict[str, Any]:
        out = {}
        for stage in (STAGE_PRODUCAO, STAGE_TESTE):
            inst = plataforma.instancias.get((nome, stage))
            out[stage] = inst.url if inst else None
            if (nome, stage) in plataforma.erros:
                out[f"erro_{stage}"] = plataforma.erros[(nome, stage)]
        return out

    def resumo(comp: ciclo.Componente) -> dict[str, Any]:
        r = comp.resumo()
        alvo = comp.nome if comp.tipo == ciclo.AGENTE else comp.agente_de_teste
        r["instancias"] = instancias(alvo) if alvo else {}
        return r

    @app.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (STATIC / "index.html").read_text(encoding="utf-8")

    # --- chat dos colaboradores: só agentes em produção --------------------------
    chat_estado: dict[str, Any] = {}

    def chat() -> Any:
        if "chat" not in chat_estado:
            from .chat import NOME, Chat

            fabrica = getattr(plataforma, "model_factory", None)
            chat_estado["chat"] = Chat(fabrica(NOME, STAGE_PRODUCAO) if fabrica else None)
        return chat_estado["chat"]

    @app.get("/chat", response_class=HTMLResponse)
    def pagina_chat() -> str:
        return (STATIC / "chat.html").read_text(encoding="utf-8")

    @app.get("/api/chat/conversas")
    def chat_conversas(pessoa: str) -> dict[str, Any]:
        from .chat import listar_conversas

        try:
            return {"conversas": listar_conversas(pessoa)}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.get("/api/chat/conversas/{conversa}")
    def chat_conversa(conversa: str, pessoa: str) -> dict[str, Any]:
        from .chat import obter_conversa

        try:
            conv = obter_conversa(pessoa, conversa)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        if conv is None:
            raise HTTPException(404, "Conversation not found.")
        return {k: v for k, v in conv.items() if k != "a2a"}  # a ligação à receção é interna

    @app.post("/api/chat/mensagem")
    async def chat_mensagem(m: MensagemChat) -> dict[str, Any]:
        from .chat import SemResposta

        try:
            return await chat().mensagem(m.pessoa, m.nome, m.texto, m.conversa)
        except SemResposta as e:
            logger.warning("Chat: no answer: %s", e)
            raise HTTPException(502, "No agent answered, so there is no reply to show. If your message asked for something to be done, it may "
                                "or may not have been done. Try again in a moment.") from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    @app.get("/api/chat/perguntas")
    def chat_perguntas(pessoa: str) -> dict[str, Any]:
        """As perguntas dos agentes que esperam por esta pessoa."""
        try:
            abertas = espera.pedir("de", email=pessoa, referencias=[])["abertas"]
        except (espera.Indisponivel, espera.NaoPode) as e:
            raise HTTPException(502, str(e)) from e
        return {"perguntas": [{k: x[k] for k in ("referencia", "tipo", "pergunta", "sabe_se", "limite")} for x in abertas if not x.get("teste")]}

    @app.get("/api/estado")
    def estado() -> dict[str, Any]:
        return {
            "componentes": [resumo(c) for c in ciclo.listar()],
            "fontes": [f.resumo() for f in carregar_fontes().values()],
            "catalogo": [t.resumo() for t in catalogo.CATALOGO.values()],
            "registo": plataforma.registry_url,
        }

    @app.get("/api/componente/{tipo}/{nome}")
    def detalhe(tipo: str, nome: str) -> dict[str, Any]:
        comp = componente(tipo, nome)
        return {
            **resumo(comp),
            "definicao": comp.ficheiro.read_text(encoding="utf-8"),
            "relacoes": mapa(comp),
            "fluxo": fluxo(comp),
            "workflow": workflow(comp),
            "caminhos": caminhos.para_portal(nome) if tipo == ciclo.AGENTE else [],
        }

    @app.get("/api/relacoes/{tipo}/{nome}")
    def relacoes(tipo: str, nome: str) -> dict[str, Any]:
        return mapa(componente(tipo, nome))

    @app.post("/api/criador")
    async def falar_criador(msg: Mensagem) -> dict[str, Any]:
        return await conversar(criador_runner, msg.texto, msg.sessao, "portal")

    # --- processos: descrever, propor, aceitar, reunir requisitos e passar a teste ------
    sessoes_processo: dict[str, str] = {}  # processo -> sessão do assistente que o tem em contexto
    por_guardar: dict[str, list[dict[str, str]]] = {}  # sessão -> conversa antes da primeira proposta
    trincos: dict[str, asyncio.Lock] = {}  # uma mensagem de cada vez por sessão

    @app.get("/api/processos")
    def ver_processos() -> dict[str, Any]:
        return {"processos": processos.listar()}

    def processo_para_portal(nome: str) -> dict[str, Any]:
        return {**processos.para_portal(nome), "aprovacoes": construcao.aprovacoes(nome)}

    @app.get("/api/processos/{nome}")
    def ver_processo(nome: str) -> dict[str, Any]:
        try:
            return processo_para_portal(nome)
        except LookupError as e:
            raise HTTPException(404, str(e)) from e

    @app.delete("/api/processos/{nome}")
    async def apagar_processo(nome: str) -> dict[str, Any]:
        criou = await mudar_processo(nome, lambda: bool(processos.ler(nome).get("criados")))
        await mudar_processo(nome, lambda: construcao.apagar(nome))
        sessoes_processo.pop(nome, None)
        if criou:
            await plataforma.sincronizar()
        return {"status": "ok"}

    async def mudar_processo(nome: str, fazer: Any) -> Any:
        """Uma alteração de cada vez por processo, também com a conversa. Os motivos chegam a quem pediu."""
        async with trincos.setdefault(nome, asyncio.Lock()):
            try:
                r = await asyncio.to_thread(fazer)
                return await r if asyncio.iscoroutine(r) else r
            except LookupError as e:
                raise HTTPException(404, str(e)) from e
            except construcao.NaoPode as e:
                raise HTTPException(409, str(e)) from e
            except ValueError as e:
                raise HTTPException(400, str(e)) from e

    @app.post("/api/processos/{nome}/aceitar")
    async def aceitar_processo(nome: str, d: Decisao) -> dict[str, Any]:
        modelo = criador_model or getattr(plataforma, "criador_model", None)
        await mudar_processo(nome, lambda: construcao.aceitar(nome, d.por, modelo))
        await plataforma.sincronizar()  # se já estava em teste, pára até ter tudo outra vez
        return await asyncio.to_thread(processo_para_portal, nome)

    @app.post("/api/processos/{nome}/requisitos")
    async def responder_requisito(nome: str, r: RespostaRequisito) -> dict[str, Any]:
        await mudar_processo(nome, lambda: construcao.definir(nome, r.id, r.por, r.prazo, r.se_recusar)
                             if r.acao == "definir" else construcao.responder(nome, r.id, r.acao, r.por, r.nota))
        return await asyncio.to_thread(processo_para_portal, nome)

    @app.post("/api/processos/{nome}/verificar")
    async def verificar_processo(nome: str) -> dict[str, Any]:
        aprovadores.limpar_cache()
        permissoes.limpar_cache()
        await mudar_processo(nome, lambda: construcao.verificar_fontes(nome))
        return await asyncio.to_thread(processo_para_portal, nome)

    @app.post("/api/processos/{nome}/teste")
    async def processo_para_teste(nome: str, d: Decisao) -> dict[str, Any]:
        await mudar_processo(nome, lambda: construcao.passar_a_teste(nome, d.por))
        await plataforma.sincronizar()
        return await asyncio.to_thread(processo_para_portal, nome)

    @app.post("/api/processos/{nome}/aprovar")
    async def aprovar_processo(nome: str, a: Aprovacao) -> dict[str, Any]:
        if await mudar_processo(nome, lambda: construcao.aprovar(nome, a.area, a.por)):
            await plataforma.sincronizar()
        return await asyncio.to_thread(processo_para_portal, nome)

    @app.post("/api/processos/{nome}/tirar")
    async def tirar_processo(nome: str, d: Decisao) -> dict[str, Any]:
        await mudar_processo(nome, lambda: construcao.tirar_de_producao(nome, d.por, d.motivo))
        return await asyncio.to_thread(processo_para_portal, nome)

    # --- execuções: correr um processo, em teste ou a sério --------------------------------------
    def executar(fazer: Any) -> Any:
        # No event loop e sem threads: o estado de uma execução só muda num sítio de cada vez.
        try:
            return fazer()
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        except execucao.NaoPode as e:
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e

    @app.post("/api/processos/{nome}/executar")
    async def executar_processo(nome: str, n: NovaExecucao) -> dict[str, Any]:
        if n.a_serio:
            return {"id": executar(lambda: execucao.comecar_a_serio(nome, n.pedido, n.por, email=n.email))}
        return {"id": executar(lambda: execucao.comecar(nome, n.pedido, n.por, n.caso, n.falhar, n.vezes))}

    @app.get("/api/processos/{nome}/execucoes")
    async def ver_execucoes(nome: str) -> dict[str, Any]:
        return {"execucoes": [execucao.resumo(e) for e in execucao.todas(nome)],
                "casos": executar(lambda: execucao.casos(processos.ler(nome)))}

    @app.get("/api/execucoes/{id_}")
    async def ver_execucao(id_: str) -> dict[str, Any]:
        return executar(lambda: execucao.para_portal(id_))

    @app.post("/api/execucoes/{id_}/passos/{numero}")
    async def decidir_passo(id_: str, numero: int, d: DecisaoPasso) -> dict[str, Any]:
        executar(lambda: execucao.decidir(id_, numero, d.acao, d.por, d.nota, d.versao, d.para))
        return execucao.para_portal(id_)

    @app.post("/api/execucoes/{id_}/parar")
    async def parar_execucao(id_: str, d: Decisao) -> dict[str, Any]:
        executar(lambda: execucao.parar(id_, d.por, d.motivo))
        return execucao.para_portal(id_)

    @app.post("/api/execucoes/{id_}/desfazer/{numero}")
    async def desfazer_passo(id_: str, numero: int, d: DecisaoDesfazer) -> dict[str, Any]:
        executar(lambda: execucao.desfazer(id_, numero, d.estado, d.por, d.nota))
        return execucao.para_portal(id_)

    @app.post("/api/execucoes/{id_}/emails/{indice}/visto")
    async def email_visto(id_: str, indice: int, d: Decisao) -> dict[str, Any]:
        executar(lambda: execucao.ver_email(id_, indice, d.por))
        return execucao.para_portal(id_)

    @app.post("/api/execucoes/{id_}/veredicto")
    async def avaliar_execucao(id_: str, v: Veredicto) -> dict[str, Any]:
        executar(lambda: execucao.avaliar(id_, v.certo, v.por, v.nota))
        return execucao.para_portal(id_)

    @app.post("/api/processos/conversa")
    async def falar_arquiteto(msg: MensagemProcesso) -> dict[str, Any]:
        servico, texto = arquiteto_runner.session_service, msg.texto
        if msg.processo and not processos.existe(msg.processo):
            raise HTTPException(404, f"There is no process '{msg.processo}'.")
        nova = msg.sessao or uuid.uuid4().hex
        async with trincos.setdefault(msg.processo or nova, asyncio.Lock()):
            sessao = sessoes_processo.get(msg.processo, "") if msg.processo else nova
            if not sessao:  # guardado antes de o portal reiniciar: o assistente recebe o que lá está
                sessao = uuid.uuid4().hex
                texto = retomar(msg.processo) + texto
                await servico.create_session(app_name="arquiteto", user_id="portal", session_id=sessao,
                                             state={PROCESSO_KEY: msg.processo})
            if msg.processo:
                texto = situacao(msg.processo) + texto
            try:
                r = await conversar(arquiteto_runner, texto, sessao, "portal")
            except Exception:
                # A sessão pode ter ficado a meio: na próxima mensagem recomeça do que está guardado.
                if msg.processo:
                    sessoes_processo.pop(msg.processo, None)
                raise
            falas = por_guardar.pop(sessao, []) + [{"quem": "eu", "texto": msg.texto}]
            if r["resposta"]:
                falas.append({"quem": "ele", "texto": r["resposta"]})
            atual = await servico.get_session(app_name="arquiteto", user_id="portal", session_id=sessao)
            nome = (atual.state.get(PROCESSO_KEY) if atual else "") or ""
            if nome and processos.existe(nome):
                sessoes_processo[nome] = sessao
                processos.juntar_conversa(nome, falas)
            else:
                nome, por_guardar[sessao] = "", falas
        return {**r, "processo": nome}

    # --- pendentes: os avisos do que falta, no próprio portal ------------------------
    @app.get("/api/pendentes")
    def ver_pendentes() -> dict[str, Any]:
        return {"pendentes": pendentes.requisitos_em_falta(),
                "sheet": definicoes.url_da_sheet(definicoes.aprovadores_sheet_id())}

    @app.get("/api/pendentes/sem-dono")
    def ver_sem_dono() -> dict[str, Any]:
        """Pedidos que nenhuma área trata: uma pessoa vê se vale a pena criar um agente ou uma skill."""
        try:
            return {"pedidos": pendentes.sem_dono()}
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not read the requests no area handles: %s", e)
            raise HTTPException(502, "The approvers Sheet can't be read right now. Try again in a minute.") from e

    @app.post("/api/pendentes/sem-dono/fechar")
    def fechar_sem_dono(p: PedidoSemDono) -> dict[str, Any]:
        try:
            pendentes.fechar(p.em, p.processo, p.detalhe)
        except LookupError as e:
            raise HTTPException(404, str(e)) from e
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not close a request no area handles: %s", e)
            raise HTTPException(502, "The approvers Sheet can't be changed right now. Try again in a minute.") from e
        return {"status": "ok"}

    @app.get("/api/perguntas")
    def ver_perguntas() -> dict[str, Any]:
        """O que os agentes perguntaram a alguém: o que espera por resposta e o que já foi respondido."""
        try:
            return {"perguntas": espera.para_portal(), "sheet": definicoes.url_da_sheet(definicoes.pedidos_sheet_id())}
        except espera.Indisponivel as e:
            raise HTTPException(502, f"{e} Nothing was changed or cancelled. Try again in a minute.") from e

    @app.post("/api/perguntas/{referencia}")
    def responder_pergunta(referencia: str, r: RespostaPergunta) -> dict[str, Any]:
        try:
            return espera.pedir("responder", referencia=referencia, por=r.por, decisao=r.decisao, resposta=r.resposta, por_onde="portal")
        except espera.NaoPode as e:
            raise HTTPException(409, str(e)) from e
        except espera.Indisponivel as e:
            raise HTTPException(502, f"{e} The answer was not recorded. Try again in a minute.") from e

    @app.post("/api/pendentes/verificar")
    async def verificar_pendentes() -> dict[str, Any]:
        """Volta a ler as listas: o que já está resolvido sai, e o que ficou completo entra em teste."""
        aprovadores.limpar_cache()
        permissoes.limpar_cache()
        for p in processos.listar():
            if p["estado"] == processos.REQUISITOS:
                await mudar_processo(p["nome"], lambda nome=p["nome"]: construcao.verificar_fontes(nome))
        await plataforma.sincronizar()
        cache_ficheiros.limpar()
        return await asyncio.to_thread(ver_pendentes)

    def agente_de_teste(comp: ciclo.Componente) -> str:
        # Antes de tudo: o agente que aprende um skill em rascunho corre, mas sem ele.
        if falta := [x["detalhe"] for x in comp.pendencias()]:
            raise HTTPException(409, f"{comp.nome} doesn't run until its requirements are met: {' '.join(falta)}")
        alvo = comp.agente_de_teste
        if not alvo or (alvo, STAGE_TESTE) not in plataforma.instancias:
            erro = plataforma.erros.get((alvo or "", STAGE_TESTE), "")
            raise HTTPException(409, f"No test copy is running for {alvo or comp.nome}. {erro}".strip())
        return alvo

    @app.post("/api/sandbox/{tipo}/{nome}")
    async def sandbox(tipo: str, nome: str, msg: Mensagem) -> dict[str, Any]:
        alvo = agente_de_teste(componente(tipo, nome))
        return await plataforma.perguntar(alvo, STAGE_TESTE, msg.texto, msg.sessao, user_id="sandbox")

    @app.post("/api/testes/{tipo}/{nome}/correr")
    async def correr_testes(tipo: str, nome: str, pedido: Correr) -> dict[str, Any]:
        comp = componente(tipo, nome)
        alvo = agente_de_teste(comp)
        indices = [pedido.indice] if pedido.indice is not None else range(len(comp.testes))
        detalhes = []
        for i in indices:
            t = comp.testes[i]
            r = await plataforma.perguntar(alvo, STAGE_TESTE, t["pergunta"], None, user_id="testes",
                                           meta={PESSOA_KEY: t["email"]} if t.get("email") else None)
            comp.guardar_resposta(i, r["resposta"], _ferramentas_resumo(r["ferramentas"]))
            detalhes.append({"indice": i, **r})
        return {"componente": resumo(comp), "execucoes": detalhes}

    @app.post("/api/testes/{tipo}/{nome}/marcar")
    def marcar(tipo: str, nome: str, m: Marcacao) -> dict[str, Any]:
        comp = componente(tipo, nome)
        try:
            comp.marcar(m.indice, m.ok, m.por, m.nota)
        except (ValueError, IndexError) as e:
            raise HTTPException(409, str(e)) from e
        return resumo(comp)

    @app.post("/api/aprovar/{tipo}/{nome}")
    async def aprovar(tipo: str, nome: str, d: Decisao) -> dict[str, Any]:
        comp = componente(tipo, nome)
        try:
            comp.aprovar(d.por)
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        await plataforma.sincronizar()
        return resumo(comp)

    @app.post("/api/ligacoes/{para}/aprovar")
    def aprovar_ligacao(para: str, lig: Ligacao) -> dict[str, Any]:
        """O aprovador da área do agente chamado aceita uma ligação observada nos testes."""
        comp = componente(ciclo.AGENTE, para)
        try:
            comp.aprovar_ligacao(lig.de, lig.por)
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        return {"status": "ok", "aprovadas": comp.ligacoes_aprovadas()}

    @app.post("/api/caminhos/{nome}")
    def decidir_caminho(nome: str, d: DecisaoCaminho) -> dict[str, Any]:
        """O dono de um agente diz se um caminho que ele descobriu fica como preferencial."""
        comp = componente(ciclo.AGENTE, nome)
        if d.para not in {c["para"] for c in caminhos.para_portal(nome)}:
            raise HTTPException(404, f"{nome} has not discovered {d.para}.")
        try:
            comp.decidir_caminho(d.para, d.decisao, d.por)
        except PermissionError as e:
            raise HTTPException(409, str(e)) from e
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"status": "ok", "caminhos": caminhos.para_portal(nome)}

    @app.get("/api/retirar/{tipo}/{nome}")
    async def antes_de_retirar(tipo: str, nome: str) -> dict[str, Any]:
        componente(tipo, nome)
        return {"processos": await asyncio.to_thread(processos.que_usam, tipo, nome)}

    @app.post("/api/retirar/{tipo}/{nome}")
    async def retirar(tipo: str, nome: str, d: Decisao) -> dict[str, Any]:
        comp = componente(tipo, nome)
        if not d.por.strip():
            raise HTTPException(409, "Enter your name.")
        comp.retirar(d.por, d.motivo)
        await plataforma.sincronizar()
        return resumo(comp)

    # --- administração ------------------------------------------------------------
    # Sem login, qualquer pessoa que abra o portal chega aqui: fica registado o nome
    # que escreveu, como nas aprovações. Com login, estas rotas passam a ser só dos
    # administradores.
    def administracao() -> dict[str, Any]:
        sheet_id = definicoes.aprovadores_sheet_id()
        r: dict[str, Any] = {
            "url": definicoes.url_da_sheet(sheet_id),
            "origem": definicoes.origem_aprovadores(),
            "areas": [],
            "erro": "",
        }
        try:
            r["areas"] = [
                {k: a.get(k, "") for k in ("area", "descricao", "aprovador", "suplente", "email")}
                for a in aprovadores.areas(force=True)
            ]
        except Exception as e:  # noqa: BLE001
            r["erro"] = str(e) or type(e).__name__
        historico = [
            {"em": h["em"], "por": h["por"], "de": definicoes.url_da_sheet(h["de"]),
             "para": definicoes.url_da_sheet(h["para"])}
            for h in reversed(definicoes.ler().get("historico", []))
        ]
        return {"aprovadores": r, "historico": historico}

    @app.get("/api/admin")
    def ver_administracao() -> dict[str, Any]:
        return administracao()

    @app.post("/api/admin/aprovadores")
    async def mudar_sheet_aprovadores(m: SheetAprovadores) -> dict[str, Any]:
        """Troca a Sheet de aprovadores, só se ela abrir e tiver uma lista que sirva."""
        por = m.por.strip()
        if not por:
            raise HTTPException(400, "Enter your name.")
        try:
            sheet_id = definicoes.id_da_sheet(m.sheet)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        try:
            linhas = await asyncio.to_thread(aprovadores.ler_sheet, sheet_id)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(
                400, "Could not open that Sheet, so nothing was changed. Check that it is shared with the "
                f"platform's Google account. ({type(e).__name__}: {e})") from e
        if not any(a.get("aprovador") for a in aprovadores.ativas(linhas)):
            raise HTTPException(
                400, "That Sheet has no active area with an approver, so nothing was changed. It needs a tab "
                "called Areas with the columns area, descricao, aprovador, email, suplente and ativo.")
        definicoes.mudar_aprovadores(sheet_id, por)
        aprovadores.limpar_cache()
        permissoes.limpar_cache()
        await plataforma.sincronizar()  # rascunhos à espera de uma área podem já a ter
        return await asyncio.to_thread(administracao)

    @app.get("/api/monitor")
    def monitorizacao(stage: str | None = None) -> dict[str, Any]:
        try:
            eventos = monitor.ler_eventos()
        except Exception as e:  # noqa: BLE001
            raise HTTPException(503, f"Could not read the event log: {e}") from e
        return monitor.resumo(eventos, stage or None)

    @app.get("/api/monitor/{process_id}")
    def percurso(process_id: str) -> dict[str, Any]:
        try:
            eventos = monitor.ler_eventos(force=True)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(503, f"Could not read the event log: {e}") from e
        r = monitor.percurso(eventos, process_id)
        if not r["eventos"]:
            raise HTTPException(404, f"There are no events for process {process_id}")
        return r

    return app

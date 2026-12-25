"""Chat dos colaboradores: perguntas e pedidos aos agentes em PRODUÇÃO.

Servido pelo mesmo contentor do portal, mas noutro endereço (/chat) e só com as
rotas /api/chat/*. Não mostra nada da criação: nem rascunhos, nem cópias de
teste, nem aprovações, nem monitorização.

Como funciona:
  - A pessoa identifica-se pelo email; o nome é só para a tratar (protótipo: sem login; mais tarde, o
    login da organização). Cada pessoa só vê as suas conversas, guardadas em
    FLEET_HOME/conversas/ (um ficheiro por pessoa).
  - Cada mensagem vai à receção do chat (agente "rececao_chat", que corre aqui e
    não está no registo). A receção não responde a nada: vê no registo, pelos
    cartões A2A, as áreas que têm agente principal em produção e passa o pedido, por A2A, ao principal da área
    certa, com o nome e o email de quem pede. O principal encaminha para os
    especialistas e para outras áreas, como faz com o email.
  - Cada mensagem é um processo novo (process id), que segue pelo A2A. Na
    Monitorização aparece com a entrada "chat".
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm, LlmResponse
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.adk.tools import ToolContext
from google.genai import types

from . import areas, cartoes, lingua, registry_client
from .a2a_tools import CALLER_KEY, entregar_respostas, enviar, guardar_resposta, pedido_a2a, resposta_a_entregar
from .builder import LAST_ANSWER_KEY, config_raciocinio, resolve_model
from .catalogo import STAGE_PRODUCAO
from .events import get_event_logger
from .identidade import email_de
from .paths import home
from .process import CANAL_KEY, LINGUA_KEY, PESSOA_KEY, PROCESS_ID_KEY, current_process_id, ensure_process_id, lingua_valida
from .texto import normalize

logger = logging.getLogger(__name__)

NOME = "rececao_chat"
CANAL = "chat"
PESSOA_NOME, PESSOA_EMAIL = "chat_pessoa_nome", "chat_pessoa_email"

INSTRUCAO = """
You are the reception of the {canal}. Employees ask questions and make requests here.
You do NOT answer anything yourself, not even from what you know by heart: the areas answer.

How you work:
1. Use areas_disponiveis to see which areas exist and what each one handles.
2. Pass the request with perguntar_area to the area that OWNS it (the area of the action or
   the data, not the employee's own area). Write the request in full: the area does not see
   this conversation, so include what the employee said earlier in the conversation when it matters.
   People are identified by email, never by name. The platform adds the email of the employee you are
   talking to: don't ask for it or comment on it. If the request is about another person and gives only
   a name, ask for that person's work email.
3. If the request mixes subjects from several areas, however many, send it whole to the area that owns the main
   action: that area's main agent asks the other areas itself, and its answer has every part. Do not split it, and don't
   ask a second area for a part you already have, or the employee gets it twice. Only if a part still has no answer,
   ask the area that owns it for just that part.
4. If you can't tell which area owns it, ask the employee ONE short question.
5. If no area handles the subject, say so plainly and list what the areas do handle.
   Never make up an answer.
6. When the area has answered, finish with entregar_resposta: the employee gets the area's answer word for word.
   Don't write it again yourself, because rewriting loses conditions and figures. When you do write
   (rules 4 and 5, or an area that can't be reached), do not talk about agents, tools, tests or the platform.
""".strip() + "\n" + lingua.INSTRUCAO


# --- áreas em produção ---------------------------------------------------------------
async def areas_em_producao() -> list[dict[str, Any]]:
    """Áreas com agente principal em produção e o que tratam, pelos cartões A2A que estão no registo."""
    return await cartoes.areas_com_principal(STAGE_PRODUCAO)


def _principal(area: str, disponiveis: list[dict[str, Any]]) -> str | None:
    for a in disponiveis:
        if areas.mesma_area(a["area"], area) or a["principal"] == area:
            return a["principal"]
    return None


# --- conversas de cada pessoa ----------------------------------------------------------
_lock = threading.Lock()


def chave_pessoa(pessoa: str) -> str:
    """Identificador da pessoa: o email em minúsculas. O nome não serve (fleet/identidade.py)."""
    chave = email_de(pessoa)
    if not chave:
        raise ValueError("Enter your work email: people are identified by email, not by name.")
    return chave


def _ficheiro(pessoa: str) -> Path:
    chave = chave_pessoa(pessoa)
    legivel = re.sub(r"[^a-z0-9]+", "-", normalize(chave)).strip("-")[:40] or "pessoa"
    resumo = hashlib.sha256(chave.encode()).hexdigest()[:10]
    return home() / "conversas" / f"{legivel}-{resumo}.json"


def _ler(pessoa: str) -> dict[str, Any]:
    path = _ficheiro(pessoa)
    if not path.is_file():
        return {"pessoa": chave_pessoa(pessoa), "conversas": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _gravar(pessoa: str, dados: dict[str, Any]) -> None:
    path = _ficheiro(pessoa)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def listar_conversas(pessoa: str) -> list[dict[str, Any]]:
    with _lock:
        dados = _ler(pessoa)
    lista = [
        {"id": c["id"], "titulo": c["titulo"], "atualizada": c["atualizada"], "mensagens": len(c["mensagens"])}
        for c in dados["conversas"]
    ]
    return sorted(lista, key=lambda c: c["atualizada"], reverse=True)


def obter_conversa(pessoa: str, conversa_id: str) -> dict[str, Any] | None:
    with _lock:
        dados = _ler(pessoa)
    return next((c for c in dados["conversas"] if c["id"] == conversa_id), None)


def _acrescentar(pessoa: str, conversa_id: str | None, titulo: str, mensagens: list[dict[str, Any]]) -> dict[str, Any]:
    with _lock:
        dados = _ler(pessoa)
        conv = next((c for c in dados["conversas"] if c["id"] == conversa_id), None) if conversa_id else None
        if conv is None:
            conv = {"id": conversa_id or uuid.uuid4().hex[:16], "titulo": titulo[:80], "criada": _agora(),
                    "atualizada": _agora(), "mensagens": []}
            dados["conversas"].append(conv)
        conv["mensagens"].extend(mensagens)
        conv["atualizada"] = _agora()
        _gravar(pessoa, dados)
        return conv


# --- receção ---------------------------------------------------------------------------
def _ocupada(tool_context: ToolContext) -> str:
    """Chave da área que está a tratar deste pedido."""
    return f"temp:fleet_ocupada:{tool_context.invocation_id}"


def _perguntadas(tool_context: ToolContext) -> str:
    """Chave das áreas a que a receção já perguntou neste pedido."""
    return f"temp:fleet_perguntadas:{tool_context.invocation_id}"


class Chat:
    """A receção do chat (agente ADK) e as conversas guardadas."""

    def __init__(self, model: str | BaseLlm | None = None, nome: str = NOME, canal: str = CANAL,
                 descricao_canal: str = "employee chat"):
        if model is None:
            from .criador import DEFAULT_MODEL

            model = os.environ.get("FLEET_CHAT_MODEL") or os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL)
        self.nome, self.canal, self.descricao_canal = nome, canal, descricao_canal
        self.events = get_event_logger(nome)
        self.agent = LlmAgent(
            name=nome,
            description=f"Reception of the {descricao_canal}: passes each request to the right area.",
            model=resolve_model(model),
            instruction=INSTRUCAO.replace("{canal}", descricao_canal),
            tools=[self._ferramenta_areas(), self._ferramenta_perguntar(), self._ferramenta_entregar()],
            generate_content_config=config_raciocinio(model, encaminha=True),
            before_agent_callback=self._antes,
            before_model_callback=self._antes_modelo,
            after_model_callback=self._depois_modelo,
            after_tool_callback=self._depois_ferramenta,
            after_agent_callback=self._depois,
        )
        self.runner = Runner(app_name=nome, agent=self.agent, session_service=InMemorySessionService())

    # --- ferramentas da receção ---
    @staticmethod
    def _ferramenta_areas():
        async def areas_disponiveis() -> dict[str, Any]:
            """Lists the areas that can take requests: their name, what they handle and keywords.

            Returns:
                The areas you can pass requests to with perguntar_area.
            """
            try:
                lista = await areas_em_producao()
            except Exception as e:  # noqa: BLE001
                return {"status": "error", "error": f"The areas can't be reached right now: {e}"}
            return {"status": "ok", "areas": [{k: a[k] for k in ("area", "trata", "palavras_chave")} for a in lista]}

        return areas_disponiveis

    def _ferramenta_perguntar(self):
        events, nome_rececao, descricao_canal, canal = self.events, self.nome, self.descricao_canal, self.canal

        async def perguntar_area(area: str, pedido: str, tool_context: ToolContext, language: str = "") -> dict[str, Any]:
            """Passes the employee's request to an area and returns the area's answer.

            Args:
                area: area name, as returned by areas_disponiveis.
                pedido: the full request, with the context needed (the area doesn't see the chat). Keep the
                    employee's own words, in the language they wrote them in: never translate them.
                language: always give it: the language the employee wrote the question in, in English (e.g. "Portuguese").

            Returns:
                The area's answer.
            """
            # Uma área de cada vez: o principal dela pede o resto às outras. Duas ao mesmo tempo repetiam a resposta.
            estado, chave, ocupada = tool_context.state, _perguntadas(tool_context), _ocupada(tool_context)
            if tratada := estado.get(ocupada):
                return {"status": "error", "error": (
                    f"The {tratada} area already has the employee's whole message and asks the other areas itself. "
                    "Don't ask another one: when it answers, finish with entregar_resposta.")}
            estado[ocupada] = area
            r = await _perguntar(area, pedido, tool_context, language)
            estado[chave] = [*(estado.get(chave) or []), area]
            if r["status"] != "ok":
                estado[ocupada] = ""  # falhou: pode-se perguntar a outra
            return r

        async def _perguntar(area: str, pedido: str, tool_context: ToolContext, language: str) -> dict[str, Any]:
            try:
                disponiveis = await areas_em_producao()
            except Exception as e:  # noqa: BLE001
                return {"status": "error", "error": f"The areas can't be reached right now: {e}"}
            principal = _principal(area, disponiveis)
            if principal is None:
                nomes = ", ".join(a["area"] for a in disponiveis) or "none"
                return {"status": "error", "error": f"There is no area '{area}'. Areas: {nomes}"}
            card = await registry_client.get_card(principal, STAGE_PRODUCAO)
            if card is None:
                return {"status": "error", "error": f"The {area} area is not available right now."}
            nome = tool_context.state.get(PESSOA_NOME, "")
            email = tool_context.state.get(PESSOA_EMAIL, "")
            quem = f"{nome} <{email}>" if nome else email
            mensagem = f"Request from the employee {quem}, through the {descricao_canal}:\n{pedido}"
            # A mensagem tal como foi escrita: a receção podia deixar uma parte de fora.
            conteudo = getattr(tool_context, "user_content", None)
            original = " ".join(p.text for p in (conteudo.parts if conteudo else None) or [] if p.text).strip()
            if original and original not in pedido:
                mensagem += f"\n\nThe employee's message, as they wrote it:\n{original}"
            process_id = current_process_id(tool_context)
            meta: dict[str, Any] = {CALLER_KEY: nome_rececao, PESSOA_KEY: quem, CANAL_KEY: canal}
            if da_pessoa := lingua_valida(language):
                meta[LINGUA_KEY] = da_pessoa
            if process_id:
                meta[PROCESS_ID_KEY] = process_id
            chave = f"a2a_context:{principal}"
            events.log("chamada_agente", f"{principal}: {mensagem}", process_id=process_id)
            try:
                resposta, context_id = await enviar(card, pedido_a2a(mensagem, meta, tool_context.state.get(chave)))
            except Exception as e:  # noqa: BLE001
                events.log("erro_chamada_agente", f"{principal}: {e}", process_id=process_id)
                return {"status": "error", "error": f"The {area} area did not answer: {e}"}
            if context_id:
                tool_context.state[chave] = context_id  # a conversa com a área continua
            events.log("resposta_agente", f"{principal}: {resposta}", process_id=process_id)
            guardar_resposta(tool_context, area, area, resposta)
            return {"status": "ok", "area": area, "response": resposta}

        return perguntar_area

    @staticmethod
    def _ferramenta_entregar():
        def entregar_resposta(areas: list[str], tool_context: ToolContext,
                              partes_sem_resposta: list[str] | None = None) -> dict[str, Any]:
            """Ends the request: the employee gets the answers of these areas, word for word.

            Use it as soon as perguntar_area has answered. Don't write the reply yourself then.

            Args:
                areas: the areas you asked, named as in perguntar_area. Usually one, even when its answer
                    includes parts from other areas: it asked them itself.
                partes_sem_resposta: always check it: the parts of the request that these answers don't cover.
                    An empty list when every part is answered.

            Returns:
                status. After ok there is nothing left to do.
            """
            # A área a que se perguntou pode já trazer a parte de outras: não se volta a perguntar a essas.
            # Uma a que se perguntou e que falhou fica na lista: entregar_respostas recusa e diz qual é.
            perguntadas = tool_context.state.get(_perguntadas(tool_context)) or []
            r = entregar_respostas([a for a in areas if a in perguntadas] or areas, tool_context, partes_sem_resposta)
            if r["status"] != "ok":
                tool_context.state[_ocupada(tool_context)] = ""  # falta uma parte: já se pode perguntar a outra área
            return r

        return entregar_resposta

    # --- registo de eventos (como os outros agentes, com a entrada "chat") ---
    def _antes(self, callback_context):
        ensure_process_id(callback_context)
        callback_context.state[LAST_ANSWER_KEY] = ""
        content = callback_context.user_content
        texto = " ".join(p.text for p in content.parts if p.text) if content and content.parts else ""
        self.events.log("pedido_recebido", f"via {self.canal}: {texto}", tool_context=callback_context)

    @staticmethod
    def _antes_modelo(callback_context, llm_request):
        """Se a resposta da área já foi entregue, é ela a resposta: não se chama o modelo."""
        if pronta := resposta_a_entregar(callback_context):
            callback_context.state[LAST_ANSWER_KEY] = pronta
            return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=pronta)]))
        return None

    @staticmethod
    def _depois_modelo(callback_context, llm_response):
        content = getattr(llm_response, "content", None)
        if content and content.parts:
            texto = " ".join(p.text for p in content.parts if p.text and not getattr(p, "thought", False))
            if texto.strip():
                callback_context.state[LAST_ANSWER_KEY] = texto.strip()

    def _depois_ferramenta(self, tool, args, tool_context, tool_response):
        status = tool_response.get("status", "ok") if isinstance(tool_response, dict) else "ok"
        resumo = ", ".join(f"{k}={str(v)[:60]}" for k, v in (args or {}).items())
        self.events.log("ferramenta", f"{tool.name} [{status}] {resumo}", tool_context=tool_context)

    def _depois(self, callback_context):
        self.events.log("resposta_enviada", callback_context.state.get(LAST_ANSWER_KEY, ""), tool_context=callback_context)

    # --- uma mensagem de uma pessoa ---
    async def pedido(self, pessoa: str, nome: str, texto: str, conversa_id: str) -> dict[str, Any]:
        """Passa um pedido pela receção, sem guardar conversa. Devolve a resposta, as
        ferramentas usadas, o process id, as áreas que responderam e o erro, se houve."""
        from .plataforma import conversar

        chave = chave_pessoa(pessoa)
        # A sessão ADK é a conversa, e é só desta pessoa (user_id).
        service = self.runner.session_service
        if await service.get_session(app_name=self.nome, user_id=chave, session_id=conversa_id) is None:
            await service.create_session(
                app_name=self.nome, user_id=chave, session_id=conversa_id,
                state={PESSOA_NOME: (nome or "").strip(), PESSOA_EMAIL: chave},
            )
        try:
            r = await conversar(self.runner, texto, conversa_id, chave)
        except Exception as e:  # noqa: BLE001
            logger.exception("%s: the reception failed", self.nome)
            r = {"resposta": "", "ferramentas": [], "process_id": None, "erro": str(e)}
        finally:
            self.events.flush()
        r["areas"] = [a for a in dict.fromkeys(
            f["args"].get("area", "") for f in r["ferramentas"]
            if f["nome"] == "perguntar_area" and f.get("status") == "ok"
        ) if a]
        return r

    async def mensagem(self, pessoa: str, nome: str, texto: str, conversa_id: str | None = None) -> dict[str, Any]:
        chave = chave_pessoa(pessoa)
        texto = texto.strip()
        if not texto:
            raise ValueError("Write a message.")
        if conversa_id and obter_conversa(chave, conversa_id) is None:
            raise LookupError("Conversation not found.")
        conversa_id = conversa_id or uuid.uuid4().hex[:16]
        enviada = {"de": "eu", "texto": texto, "em": _agora()}
        r = await self.pedido(chave, nome, texto, conversa_id)
        resposta = r["resposta"] or "Sorry, I couldn't get an answer right now. Please try again in a moment."
        recebida = {"de": "agente", "texto": resposta, "em": _agora(), "process_id": r.get("process_id"),
                    "areas": r["areas"]}
        if r.get("erro"):
            recebida["erro"] = True
        conv = _acrescentar(chave, conversa_id, texto, [enviada, recebida])
        return {"conversa": {k: conv[k] for k in ("id", "titulo", "atualizada")}, "mensagem": recebida}

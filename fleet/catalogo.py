"""Catalogue of ready-made tools: what an agent or skill can do without writing Python.

In agent.yaml (or in SKILL.md, under metadata.fleet_ferramentas) each tool is
just a type and, when needed, the data source from fontes.yaml:

    ferramentas:
      - tipo: sheet_ler
        fonte: ferias
      - tipo: kb_procurar
        fonte: base_conhecimento
      - tipo: email_responder

Test phase: tools that change something (write to a Sheet, send or reply
to emails) do NOT run when the agent runs in testing. They return what they
would have done, with status "simulado", and the event is logged as
acao_simulada. Read tools use the real data.
"""

from __future__ import annotations

import base64
import logging
import math
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from functools import lru_cache
from typing import Any, Callable

from google.adk.tools import ToolContext

from . import acesso, entradas, identidade
from .events import get_event_logger
from .fontes import Fonte, obter_fonte
from .process import orienta
from .texto import normalize, tokens

logger = logging.getLogger(__name__)

STAGE_PRODUCAO = "producao"
STAGE_TESTE = "teste"


@dataclass
class Contexto:
    """Com que agente e em que fase as ferramentas vão correr."""

    agent_name: str
    stage: str = STAGE_PRODUCAO
    area: str = ""
    prazo: str = ""  # quanto tempo se espera por uma resposta (AgentConfig.prazo_resposta)

    @property
    def simular(self) -> bool:
        return self.stage == STAGE_TESTE

    @property
    def logger_name(self) -> str:
        return self.agent_name if self.stage == STAGE_PRODUCAO else f"{self.agent_name}@{self.stage}"

    def log(self, tool_context: Any, evento: str, detalhe: str = "") -> None:
        get_event_logger(self.logger_name).log(evento, detalhe, tool_context=tool_context)

    def simulado(self, tool_context: Any, acao: str, dados: dict[str, Any]) -> dict[str, Any]:
        self.log(tool_context, "acao_simulada", f"{acao}: {dados}")
        return {
            "status": "simulado",
            "mensagem": (
                "This is a test: the action was NOT carried out, nothing was written and nobody was notified. "
                "Carry on as if it had worked, but say clearly in your answer that it was only simulated, "
                "and what would have been done."
            ),
            "acao": acao,
            "dados": dados,
        }


@dataclass
class TipoFerramenta:
    tipo: str
    titulo: str
    descricao: str
    build: Callable[[dict[str, Any], Contexto], list[Callable[..., Any]]]
    tipo_fonte: str | None = None  # sheet | pasta_drive | gmail
    altera: bool = False  # True: simulada na fase de teste
    funcoes: list[str] = field(default_factory=list)  # nomes que o modelo vê ({fonte} é trocado)

    def resumo(self) -> dict[str, Any]:
        return {
            "tipo": self.tipo,
            "titulo": self.titulo,
            "descricao": self.descricao,
            "precisa_de_fonte": self.tipo_fonte,
            "altera_dados": self.altera,
        }


def _named(fn: Callable[..., Any], name: str, doc: str) -> Callable[..., Any]:
    fn.__name__ = name
    fn.__qualname__ = name
    fn.__doc__ = doc
    return fn


def _fonte(cfg: dict[str, Any], tipo: str) -> Fonte:
    nome = cfg.get("fonte")
    if not nome:
        raise ValueError(f"The tool {cfg.get('tipo')} needs a 'fonte' (a source of type {tipo})")
    fonte = obter_fonte(nome, tipo)
    return fonte


def _fonte_id(fonte: Fonte) -> str:
    if not fonte.configurada:
        raise RuntimeError(
            f"The source '{fonte.nome}' has no id configured (the variable is missing from .env)."
        )
    return fonte.id


# --- Google Sheets -------------------------------------------------------------
@lru_cache(maxsize=16)
def _spreadsheet(sheet_id: str):
    from .google_workspace import open_spreadsheet

    return open_spreadsheet(sheet_id)


def _worksheet(sheet_id: str, separador: str):
    import gspread

    sh = _spreadsheet(sheet_id)
    try:
        return sh.worksheet(separador)
    except gspread.WorksheetNotFound as e:
        nomes = [w.title for w in sh.worksheets()]
        raise ValueError(f"Tab '{separador}' does not exist. Tabs: {nomes}") from e


RESPONSAVEIS_SEGUNDOS = 60
_responsaveis_cache: dict[str, tuple[float, dict[str, set[str]]]] = {}


def ler_responsaveis(sheet_id: str) -> dict[str, set[str]]:
    """Quem é o responsável de cada pessoa, em todos os separadores da Sheet. Falha se não o conseguir ler."""
    lido = _responsaveis_cache.get(sheet_id)
    if lido and time.time() - lido[0] < RESPONSAVEIS_SEGUNDOS:
        return lido[1]
    out: dict[str, set[str]] = {}
    for ws in _spreadsheet(sheet_id).worksheets():
        if any(acesso.coluna_do_responsavel(c) for c in ws.row_values(1)):
            for pessoa, chefes in acesso.responsaveis_em(ws.get_all_records()).items():
                out.setdefault(pessoa, set()).update(chefes)
    _responsaveis_cache[sheet_id] = (time.time(), out)
    return out


def _responsaveis(sheet_id: str) -> dict[str, set[str]]:
    """O mesmo, para decidir quem pode ver o quê: sem o conseguir ler, ninguém é responsável de ninguém."""
    try:
        return ler_responsaveis(sheet_id)
    except Exception as e:  # noqa: BLE001
        logger.warning("Can't read who manages whom: %s", e)
        return {}


def _acesso(fonte: Fonte, ctx: Contexto, tool_context: Any) -> acesso.Acesso:
    return acesso.do_pedido(tool_context.state, ctx.simular, lambda: _responsaveis(_fonte_id(fonte)))


def _same(a: Any, b: Any) -> bool:
    return normalize(str(a)).strip() == normalize(str(b)).strip()


def _build_sheet_ler(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    fonte = _fonte(cfg, "sheet")

    def fn(
        separador: str,
        tool_context: ToolContext,
        coluna_filtro: str = "",
        valor_filtro: str = "",
    ) -> dict[str, Any]:
        try:
            ws = _worksheet(_fonte_id(fonte), separador)
            linhas = ws.get_all_records()
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        cabecalho = list(linhas[0]) if linhas else []
        por_email = bool(coluna_filtro) and identidade.coluna_de_email(coluna_filtro)
        pode = _acesso(fonte, ctx, tool_context)
        if coluna_filtro:
            if erro := identidade.erro_de_procura(cabecalho, coluna_filtro, valor_filtro, tool_context.state):
                return {"status": "erro", "erro": erro}
        if erro := pode.erro_ao_ler(cabecalho, coluna_filtro, valor_filtro):
            ctx.log(tool_context, "acesso_recusado", f"{fonte.nome}/{separador}")
            return {"status": "erro", "erro": erro}
        linhas, aviso = pode.filtrar(linhas, cabecalho)
        if coluna_filtro:
            valor = (por_email and identidade.email_de(valor_filtro)) or valor_filtro
            linhas = [r for r in linhas if _same(r.get(coluna_filtro, ""), valor)]
        if not por_email:
            linhas = identidade.sem_nomes(linhas, cabecalho)
        ctx.log(tool_context, "sheet_lida", f"{fonte.nome}/{separador} ({len(linhas)} rows)")
        return {"status": "ok", "separador": separador, "linhas": linhas[:200], "total": len(linhas),
                **({"aviso": aviso} if aviso and coluna_filtro != acesso.coluna_do_dono(cabecalho) else {})}

    doc = f"""Reads rows from the Google Sheet '{fonte.nome}': {fonte.descricao}

    Args:
        separador: name of the tab to read.
        coluna_filtro: optional, name of a column to filter on.
        valor_filtro: value that column must have (ignores case and accents).

    For a person's rows, filter on the email column with that person's email: filtering on a name is refused.

    Returns:
        The rows as column -> value dictionaries (at most 200). People's names only come when you filter
        by email; otherwise the email says whose row it is. Rows about people are only those of whoever is
        asking and of the people they are the manager of.
    """
    return [_named(fn, f"ler_{fonte.nome}", doc)]


def _build_sheet_acrescentar(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    fonte = _fonte(cfg, "sheet")

    def fn(separador: str, valores: dict[str, Any], tool_context: ToolContext) -> dict[str, Any]:
        dados = {"fonte": fonte.nome, "separador": separador, "valores": valores}
        try:
            ws = _worksheet(_fonte_id(fonte), separador)
            cabecalho = ws.row_values(1)
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        desconhecidas = [k for k in valores if k not in cabecalho]
        if desconhecidas:
            return {"status": "erro", "erro": f"Unknown columns: {desconhecidas}. Columns: {cabecalho}"}
        emails = [c for c in cabecalho if identidade.coluna_de_email(c)]
        if emails and any(valores.get(c) for c in identidade.colunas_de_nome(cabecalho)) and not any(
                identidade.email_de(valores.get(c)) for c in emails):
            return {"status": "erro", "erro": (
                f"People are identified by email, never by name: fill in '{emails[0]}' too."
                + orienta(tool_context.state, "If you don't have it, ask for it."))}
        if erro := _acesso(fonte, ctx, tool_context).erro_ao_escrever(cabecalho, None, valores):
            return {"status": "erro", "erro": erro}
        if ctx.simular:
            return ctx.simulado(tool_context, f"acrescentar_linha_{fonte.nome}", dados)
        ws.append_row([valores.get(c, "") for c in cabecalho], value_input_option="USER_ENTERED")
        ctx.log(tool_context, "linha_acrescentada", f"{fonte.nome}/{separador}: {valores}")
        return {"status": "ok", **dados}

    doc = f"""Adds a row at the end of a tab of the Google Sheet '{fonte.nome}': {fonte.descricao}

    Args:
        separador: name of the tab.
        valores: dictionary column_name -> value. The names must be those of the header
            (read the tab first if you don't know the columns). Only values you were given, read with a
            tool or worked out from those. Leave out any other column, such as an id, a date or a time
            nobody gave you: never make a value up. Say in your answer which columns stayed empty.

    Returns:
        status ok, or status simulado in the test phase.
    """
    return [_named(fn, f"acrescentar_linha_{fonte.nome}", doc)]


def _build_sheet_atualizar(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    fonte = _fonte(cfg, "sheet")

    def fn(
        separador: str,
        coluna_chave: str,
        valor_chave: str,
        alteracoes: dict[str, Any],
        tool_context: ToolContext,
    ) -> dict[str, Any]:
        dados = {
            "fonte": fonte.nome,
            "separador": separador,
            "onde": {coluna_chave: valor_chave},
            "alteracoes": alteracoes,
        }
        try:
            ws = _worksheet(_fonte_id(fonte), separador)
            cabecalho = ws.row_values(1)
            linhas = ws.get_all_records()
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        if coluna_chave not in cabecalho or any(k not in cabecalho for k in alteracoes):
            return {"status": "erro", "erro": f"Existing columns: {cabecalho}"}
        if erro := identidade.erro_de_procura(cabecalho, coluna_chave, valor_chave, tool_context.state):
            return {"status": "erro", "erro": erro}
        encontradas = [i for i, r in enumerate(linhas) if _same(r.get(coluna_chave, ""), valor_chave)]
        if len(encontradas) != 1:
            return {
                "status": "erro",
                "erro": f"{len(encontradas)} rows with {coluna_chave}={valor_chave}; there must be exactly 1.",
            }
        if erro := _acesso(fonte, ctx, tool_context).erro_ao_escrever(cabecalho, linhas[encontradas[0]], alteracoes):
            ctx.log(tool_context, "acesso_recusado", f"{fonte.nome}/{separador}")
            return {"status": "erro", "erro": erro}
        if ctx.simular:
            return ctx.simulado(tool_context, f"atualizar_linha_{fonte.nome}", dados)
        row = encontradas[0] + 2  # cabeçalho na linha 1, registos a partir da 2
        for coluna, valor in alteracoes.items():
            ws.update_cell(row, cabecalho.index(coluna) + 1, valor)
        ctx.log(tool_context, "linha_atualizada", str(dados))
        return {"status": "ok", **dados}

    doc = f"""Changes columns of ONE row of the Google Sheet '{fonte.nome}': {fonte.descricao}

    Args:
        separador: name of the tab.
        coluna_chave: column that identifies the row (e.g. "ID"). For a person, the email column, never the name.
        valor_chave: value of that column in the row to change.
        alteracoes: dictionary column_name -> new value.

    Returns:
        status ok, or status simulado in the test phase.
    """
    return [_named(fn, f"atualizar_linha_{fonte.nome}", doc)]


# --- Base de conhecimento (pasta do Drive) ---------------------------------------
_KB_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
KB_CACHE_SECONDS = 300
MAX_PASSAGEM = 2500
MAX_PESQUISA = 8000
_TITULO = re.compile(r"#{1,6}\s+\S")
_IMAGEM = re.compile(r"^\[[^\]\n]+\]:\s*<?data:image/.*$", re.MULTILINE)  # imagens dentro do Markdown do Google Docs


def _kb_documents(folder_id: str) -> list[dict[str, str]]:
    cached = _KB_CACHE.get(folder_id)
    if cached and time.time() - cached[0] < KB_CACHE_SECONDS:
        return cached[1]
    from .google_workspace import drive_service

    drive = drive_service()
    files = (
        drive.files()
        .list(
            q=f"'{folder_id}' in parents and trashed = false",
            fields="files(id, name, mimeType)",
            pageSize=100,
        )
        .execute()
        .get("files", [])
    )
    docs = []
    for f in files:
        mime = f["mimeType"]
        if mime == "application/vnd.google-apps.document":
            # Em Markdown, para se manterem os títulos e as linhas das tabelas.
            data = drive.files().export(fileId=f["id"], mimeType="text/markdown").execute()
        elif mime.startswith("text/") or f["name"].endswith((".md", ".txt")):
            data = drive.files().get_media(fileId=f["id"]).execute()
        else:
            continue
        text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
        docs.append({"titulo": f["name"], "texto": _IMAGEM.sub("", text.replace("\r\n", "\n"))})
    _KB_CACHE[folder_id] = (time.time(), docs)
    return docs


def _dividir(texto: str, maximo: int) -> list[str]:
    """Parte um texto comprido em pedaços até `maximo` caracteres, entre linhas sempre que possível, sem perder nada."""
    pedacos, atual = [], ""
    for linha in texto.split("\n"):
        if atual and len(atual) + len(linha) + 1 > maximo:
            pedacos.append(atual)
            atual = ""
        atual = f"{atual}\n{linha}" if atual else linha
        while len(atual) > maximo:
            pedacos.append(atual[:maximo])
            atual = atual[maximo:]
    return [p.strip() for p in [*pedacos, atual] if p.strip()]


def _passagens(texto: str) -> list[str]:
    """As partes de um documento: uma por título ou, se não tiver títulos, cada parágrafo com o seguinte."""
    linhas = texto.split("\n")
    titulos = [i for i, linha in enumerate(linhas) if _TITULO.match(linha)]
    if not titulos:
        blocos = [b.strip() for b in texto.split("\n\n") if b.strip()]
        # Junta o bloco seguinte, que muitas vezes continua a ideia.
        return [p for i in range(len(blocos)) for p in _dividir("\n\n".join(blocos[i:i + 2]), MAX_PASSAGEM)]
    partes = _dividir("\n".join(linhas[:titulos[0]]), MAX_PASSAGEM)
    for inicio, fim in zip(titulos, titulos[1:] + [len(linhas)]):
        titulo, corpo = linhas[inicio].strip(), "\n".join(linhas[inicio + 1:fim]).strip()
        # O título repete-se em cada pedaço, para se saber sempre de que artigo é.
        partes += [f"{titulo}\n\n{p}" for p in _dividir(corpo, MAX_PASSAGEM)]
    return partes


def procurar_passagens(docs: list[dict[str, str]], pergunta: str, maximo: int = MAX_PESQUISA) -> list[dict[str, Any]]:
    """Divide os documentos pelos títulos e devolve as partes mais próximas da pergunta, até `maximo` caracteres ao todo.

    Uma palavra vale mais quanto menos partes a têm ("férias" está em quase todas, "feriado" em poucas).
    O limite é de texto e não de partes: artigos curtos cabem quase todos, e o certo não fica de fora por pouco."""
    query = tokens(pergunta)
    partes = [(doc["titulo"], texto) for doc in docs for texto in _passagens(doc["texto"])]
    palavras = [tokens(texto) for _, texto in partes]
    peso = {t: math.log(1 + len(partes) / n) for t in query if (n := sum(t in p for p in palavras))}
    scored = []
    for (titulo, texto), tem in zip(partes, palavras):
        score = sum(peso[t] for t in query & tem) + 0.5 * len(query & tokens(titulo))
        if score > 0:
            scored.append((score, {"documento": titulo, "texto": texto}))
    scored.sort(key=lambda s: s[0], reverse=True)
    out, total = [], 0
    for _, passagem in scored:
        total += len(passagem["texto"])
        if out and total > maximo:
            break
        out.append(passagem)
    return out


def _build_kb_procurar(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    fonte = _fonte(cfg, "pasta_drive")

    def procurar(pergunta: str, tool_context: ToolContext) -> dict[str, Any]:
        try:
            docs = _kb_documents(_fonte_id(fonte))
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        passagens = procurar_passagens(docs, pergunta)
        ctx.log(tool_context, "kb_consultada", f"{fonte.nome}: {pergunta}")
        return {
            "status": "ok",
            "documentos_disponiveis": [d["titulo"] for d in docs],
            "passagens": passagens,
        }

    def ler(titulo: str, tool_context: ToolContext) -> dict[str, Any]:
        try:
            docs = _kb_documents(_fonte_id(fonte))
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        for d in docs:
            if _same(d["titulo"], titulo) or normalize(titulo) in normalize(d["titulo"]):
                ctx.log(tool_context, "kb_documento_lido", f"{fonte.nome}: {d['titulo']}")
                return {"status": "ok", "documento": d["titulo"], "texto": d["texto"][:20000]}
        return {"status": "erro", "erro": f"Document not found. Available: {[d['titulo'] for d in docs]}"}

    doc_procurar = f"""Searches the knowledge base '{fonte.nome}': {fonte.descricao}

    Always use it before answering questions on these subjects, and cite the document. Cite an article or
    paragraph only for what the document ties it to; if it gives none, cite the document and say so.

    Args:
        pergunta: the keywords to search for, in the language of the documents (see their titles), even if
            the question came in another language. The search compares words.

    Returns:
        The most relevant excerpts, with the title of the document they come from.
    """
    doc_ler = f"""Reads a whole document from the knowledge base '{fonte.nome}'.

    Args:
        titulo: title (or part of the title) of the document.

    Returns:
        The text of the document. Cite an article or paragraph only for what it ties it to.
    """
    return [
        _named(procurar, f"procurar_{fonte.nome}", doc_procurar),
        _named(ler, f"ler_documento_{fonte.nome}", doc_ler),
    ]


# --- Gmail ---------------------------------------------------------------------------
def _header(msg: dict[str, Any], name: str) -> str:
    for h in msg.get("payload", {}).get("headers", []):
        if h["name"].lower() == name.lower():
            return h["value"]
    return ""


def _body_text(payload: dict[str, Any]) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")
    for part in payload.get("parts", []) or []:
        text = _body_text(part)
        if text:
            return text
    return ""


def _anexos(payload: dict[str, Any]) -> list[str]:
    return [n for p in payload.get("parts") or [] for n in ([p["filename"]] if p.get("filename") else _anexos(p))]


def _automatico(msg: dict[str, Any]) -> bool:
    """Uma resposta de férias, um aviso de entrega falhada ou outro email que ninguém escreveu (RFC 3834)."""
    return (_header(msg, "Auto-Submitted").strip().lower() not in ("", "no")
            or _header(msg, "Precedence").strip().lower() in ("auto_reply", "bulk", "junk")
            or bool(_header(msg, "X-Autoreply") or _header(msg, "X-Autorespond"))
            or _header(msg, "Return-Path").strip() == "<>")


def resumo_email(msg: dict[str, Any]) -> dict[str, Any]:
    return {
        "email_id": msg["id"],
        "de": _header(msg, "From"),
        "assunto": _header(msg, "Subject"),
        "data": _header(msg, "Date"),
        "texto": _body_text(msg.get("payload", {}))[:5000] or msg.get("snippet", ""),
        "anexos": _anexos(msg.get("payload", {})),
        "automatico": _automatico(msg),
    }


def _gmail():
    from .google_workspace import gmail_service

    return gmail_service()


def _send(raw_msg: EmailMessage, thread_id: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"raw": base64.urlsafe_b64encode(raw_msg.as_bytes()).decode()}
    if thread_id:
        body["threadId"] = thread_id
    return _gmail().users().messages().send(userId="me", body=body).execute()


def _build_email_ler(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def ler_emails(
        tool_context: ToolContext, apenas_nao_lidos: bool = True, maximo: int = 10, pesquisa: str = ""
    ) -> dict[str, Any]:
        """Reads emails from the HR inbox.

        Args:
            apenas_nao_lidos: true to read only the ones not read yet.
            maximo: maximum number of emails (up to 20).
            pesquisa: optional, filter in Gmail search format (e.g. "from:ana").

        Returns:
            List of emails with email_id, de (from), assunto (subject), data (date) and texto (text).
        """
        q = "in:inbox" + (" is:unread" if apenas_nao_lidos else "") + (f" {pesquisa}" if pesquisa else "")
        try:
            gmail = _gmail()
            ids = gmail.users().messages().list(userId="me", q=q, maxResults=min(maximo, 20)).execute()
            emails = [
                resumo_email(gmail.users().messages().get(userId="me", id=m["id"], format="full").execute())
                for m in ids.get("messages", [])
            ]
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        ctx.log(tool_context, "emails_lidos", f"{len(emails)} emails ({q})")
        return {"status": "ok", "emails": emails}

    return [ler_emails]


def responder_no_gmail(email_id: str, texto: str, simular: bool = False) -> dict[str, Any]:
    """Responde a um email da caixa do RH, na mesma conversa, e marca-o como lido."""
    try:
        original = _gmail().users().messages().get(
            userId="me", id=email_id, format="metadata",
            metadataHeaders=["From", "Subject", "Message-ID", "References"],
        ).execute()
    except Exception as e:  # noqa: BLE001
        return {"status": "erro", "erro": f"Email {email_id} not found: {e}"}
    # Só para o From: é por ele que se reconhece quem pede (fleet/identidade.py). Responder ao Reply-To
    # entregava os dados dessa pessoa a outro endereço.
    para = _header(original, "From")
    assunto = _header(original, "Subject")
    if not assunto.lower().startswith("re:"):
        assunto = f"Re: {assunto}"
    dados = {"para": para, "assunto": assunto, "texto": texto}
    if simular:
        return {"status": "simulado", **dados}
    msg = EmailMessage()
    msg["To"] = para
    msg["Subject"] = assunto
    if mid := _header(original, "Message-ID"):
        msg["In-Reply-To"] = mid
        msg["References"] = (_header(original, "References") + " " + mid).strip()
    msg.set_content(texto)
    try:
        _send(msg, original.get("threadId"))
        marcar_lido(email_id)
    except Exception as e:  # noqa: BLE001
        return {"status": "erro", "erro": str(e)}
    return {"status": "ok", **dados}


def marcar_lido(email_id: str) -> None:
    _gmail().users().messages().modify(userId="me", id=email_id, body={"removeLabelIds": ["UNREAD"]}).execute()


def _build_email_responder(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def responder_email(email_id: str, texto: str, tool_context: ToolContext) -> dict[str, Any]:
        """Replies to an email in the HR inbox (in the same thread) and marks it as read.

        Args:
            email_id: the email_id returned by ler_emails or given in the request.
            texto: the full, polite reply text, in the language of the original email.

        Returns:
            status ok, or status simulado in the test phase.
        """
        if numero := entradas.numero_do_passo(tool_context):
            texto = f"{texto}\n\n[{numero}]"  # uma resposta a este email volta ao pedido
        r = responder_no_gmail(email_id, texto, simular=ctx.simular)
        if r["status"] == "simulado":
            return ctx.simulado(tool_context, "responder_email", {k: r[k] for k in ("para", "assunto", "texto")})
        if r["status"] == "ok":
            entradas.anotar_enviado(tool_context, r["para"])
            ctx.log(tool_context, "email_respondido", f"{parseaddr(r['para'])[1]}: {r['assunto']}")
        return r

    return [responder_email]


def _build_email_enviar(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def enviar_email(para: str, assunto: str, texto: str, tool_context: ToolContext) -> dict[str, Any]:
        """Sends a new email from the HR inbox.

        Args:
            para: recipient's email address, exactly as the request or a tool gave it. Never guess one: without it, ask for it.
            assunto: email subject.
            texto: email body.

        Returns:
            status ok, or status simulado in the test phase.
        """
        if numero := entradas.numero_do_passo(tool_context):
            assunto = f"{assunto} [{numero}]"  # uma resposta a este email volta ao pedido
        dados = {"para": para, "assunto": assunto, "texto": texto}
        if ctx.simular:
            return ctx.simulado(tool_context, "enviar_email", dados)
        msg = EmailMessage()
        msg["To"] = para
        msg["Subject"] = assunto
        msg.set_content(texto)
        try:
            _send(msg)
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        entradas.anotar_enviado(tool_context, para)
        ctx.log(tool_context, "email_enviado", f"{parseaddr(para)[1]}: {assunto}")
        return {"status": "ok", **dados}

    return [enviar_email]


# --- Perguntar a alguém e esperar ----------------------------------------------------------
PERGUNTAR = "perguntar_e_terminar"


def _build_perguntar(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def perguntar_e_terminar(perguntas: list[dict[str, str]], pedido: str, mensagem: str, tool_context: ToolContext) -> dict[str, Any]:
        """Asks somebody for an authorisation, some information or a task, and ends your work on this request for now.

        Use it when you can't go on without another person's answer, or without something the requester can only give later.
        The question is stored, emailed to that person and shown in the portal. You are not waiting: the request stays open, and the
        requester gets your mensagem. To ask the requester something they can answer right now, use pedir_informacao instead.

        Call it ONCE, with every question the request needs, each with its own entry even if they are for the same person.

        Args:
            perguntas: a list. Each question has these fields:
                tipo: "autorizacao" (a yes or no that allows something), "informacao" or "tarefa" (work a person does and confirms).
                a_quem: "manager" (of the requester), "approver" (of your area), "requester", or the work email of a person your
                    instructions or your tools gave you. Never one that only the request mentions.
                pergunta: the question, complete and polite, in the language of the request: the person sees nothing else of it.
                o_que_se_sabe: only what that person needs to decide, such as the dates and whether the balance is enough. No
                    other personal data. It is sent to them.
                como_responder: the last lines of the email to that person, in the same language: that they answer by replying to it
                    without changing the subject, or in the portal under Pending, only from this email address, and until when. For an
                    "autorizacao", ask for a clear yes or no. Write [reference] where the reference goes and [deadline] where the date goes.
                ponto: what waits for this answer, in a few words, e.g. "before booking the holidays".
            pedido: what the requester asked, in their own words.
            mensagem: your whole reply to the requester, in their language: everything you can already answer, what was asked to
                whom, and that the request waits. Write [number] where the number of the request goes and [deadline] where the
                date until which it waits goes: the platform fills them in. Don't promise to tell them when there is an answer.

        Returns:
            status. After ok, the requester gets your mensagem and you are done: nothing was authorised or done yet.
        """
        from . import espera
        from .lingua import da_pergunta
        from .process import CANAL_KEY, LINGUA_KEY, PASSO_KEY, PESSOA_KEY, PROCESS_ID_KEY, SIMULAR_KEY

        estado = tool_context.state
        if estado.get(PASSO_KEY):
            return {"status": "erro", "erro": "This is a step of a process: the platform asks people in the steps meant for that."
                    + orienta(estado, "Say in your answer what is missing.")}
        lingua = str(estado.get(LINGUA_KEY) or "") or da_pergunta(pedido) or da_pergunta(mensagem)
        try:
            r = espera.pedir(
                "perguntar", process_id=str(estado.get(PROCESS_ID_KEY) or ""), agente=ctx.agent_name, area=ctx.area, prazo=ctx.prazo,
                quem_pediu=str(estado.get(PESSOA_KEY) or ""), canal=str(estado.get(CANAL_KEY) or ""), lingua=lingua, pedido=pedido,
                perguntas=perguntas, teste=ctx.simular or bool(estado.get(SIMULAR_KEY)))
        except espera.NaoPode as e:
            return {"status": "erro", "erro": str(e)}
        except espera.Indisponivel as e:
            return {"status": "erro", "erro": f"Nothing was asked. {e}" + orienta(estado, "Say that the request couldn't go on and to try again later.")}
        for x in r["perguntas"]:
            ctx.log(tool_context, "pergunta_a_espera", f"{x['referencia']} ({x['tipo']}) {x['a_quem']}: {x['pergunta']}")
        return {"status": "ok", "numero": r["numero"], "referencias": [x["referencia"] for x in r["perguntas"]],
                "mensagem": mensagem.replace("[number]", r["numero"]).replace("[deadline]", espera.por_extenso(r["limite"], lingua))}

    return [perguntar_e_terminar]


# --- Datas -----------------------------------------------------------------------------
DIAS_SEMANA = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def parse_data(valor: Any) -> date:
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    texto = str(valor).strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(texto, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid date: '{valor}' (use YYYY-MM-DD or DD/MM/YYYY)")


def contar_dias_uteis(inicio: date, fim: date, feriados: dict[date, str]) -> dict[str, Any]:
    if fim < inicio:
        raise ValueError("The end date is before the start date")
    uteis, fds, fer = 0, 0, []
    d = inicio
    while d <= fim:
        if d.weekday() >= 5:
            fds += 1
        elif d in feriados:
            fer.append({"data": d.isoformat(), "feriado": feriados[d]})
        else:
            uteis += 1
        d += timedelta(days=1)
    return {
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "dias_uteis": uteis,
        "dias_de_fim_de_semana": fds,
        "feriados_em_dia_util": fer,
    }


def _build_data_hoje(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def data_hoje() -> dict[str, Any]:
        """Returns today's date and the day of the week (Lisbon time zone).

        Returns:
            The date (YYYY-MM-DD) and the day of the week.
        """
        from zoneinfo import ZoneInfo

        hoje = datetime.now(ZoneInfo("Europe/Lisbon")).date()
        return {"data": hoje.isoformat(), "dia_da_semana": DIAS_SEMANA[hoje.weekday()]}

    return [data_hoje]


def _build_dias_uteis(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    fonte = _fonte(cfg, "sheet") if cfg.get("fonte") else None
    separador = cfg.get("separador", "Feriados")
    coluna_data = cfg.get("coluna_data", "Data")
    coluna_nome = cfg.get("coluna_nome", "Feriado")

    def feriados() -> dict[date, str]:
        if fonte is None:
            return {}
        out: dict[date, str] = {}
        for r in _worksheet(_fonte_id(fonte), separador).get_all_records():
            try:
                out[parse_data(r.get(coluna_data, ""))] = str(r.get(coluna_nome, "feriado"))
            except ValueError:
                continue
        return out

    def calcular_dias_uteis(data_inicio: str, data_fim: str, tool_context: ToolContext) -> dict[str, Any]:
        """Counts the working days between two dates (inclusive), excluding weekends and public holidays.

        Args:
            data_inicio: first day, YYYY-MM-DD or DD/MM/YYYY.
            data_fim: last day, YYYY-MM-DD or DD/MM/YYYY.

        Returns:
            Number of working days, weekend days and public holidays that fall on working days.
        """
        try:
            resultado = contar_dias_uteis(parse_data(data_inicio), parse_data(data_fim), feriados())
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        ctx.log(tool_context, "dias_uteis_calculados", f"{data_inicio} to {data_fim}: {resultado['dias_uteis']}")
        return {"status": "ok", **resultado}

    return [calcular_dias_uteis]


def _build_nada(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    return []  # agentes_chamar: tratado pelo builder (find_agents e call_agent)


CATALOGO: dict[str, TipoFerramenta] = {
    t.tipo: t
    for t in [
        TipoFerramenta(
            "sheet_ler", "Read a Google Sheet",
            "Reads rows from a tab, with an optional filter by column.",
            _build_sheet_ler, tipo_fonte="sheet", funcoes=["ler_{fonte}"],
        ),
        TipoFerramenta(
            "sheet_acrescentar", "Add a row to a Google Sheet",
            "Writes a new row to a tab (e.g. log a request).",
            _build_sheet_acrescentar, tipo_fonte="sheet", altera=True,
            funcoes=["acrescentar_linha_{fonte}"],
        ),
        TipoFerramenta(
            "sheet_atualizar", "Change a row of a Google Sheet",
            "Changes columns of a row identified by a key (e.g. approve a request, update a balance).",
            _build_sheet_atualizar, tipo_fonte="sheet", altera=True,
            funcoes=["atualizar_linha_{fonte}"],
        ),
        TipoFerramenta(
            "kb_procurar", "Look up the knowledge base",
            "Searches the documents in a Drive folder and reads whole documents.",
            _build_kb_procurar, tipo_fonte="pasta_drive",
            funcoes=["procurar_{fonte}", "ler_documento_{fonte}"],
        ),
        TipoFerramenta(
            "email_ler", "Read emails from the HR inbox",
            "Reads received emails (by default, the unread ones).",
            _build_email_ler, funcoes=["ler_emails"],
        ),
        TipoFerramenta(
            "email_responder", "Reply to an email",
            "Replies in the same thread and marks the email as read.",
            _build_email_responder, altera=True, funcoes=["responder_email"],
        ),
        TipoFerramenta(
            "email_enviar", "Send a new email",
            "Sends an email from the HR inbox.",
            _build_email_enviar, altera=True, funcoes=["enviar_email"],
        ),
        TipoFerramenta(
            "perguntar_esperar", "Ask somebody and wait for the answer",
            "Asks another person, or the requester, for an authorisation, some information or a task, and leaves the request waiting. "
            "The person answers by email, in the chat or in the portal.",
            _build_perguntar, altera=True, funcoes=[PERGUNTAR],
        ),
        TipoFerramenta(
            "data_hoje", "Know today's date", "Today's date and day of the week.",
            _build_data_hoje, funcoes=["data_hoje"],
        ),
        TipoFerramenta(
            "dias_uteis", "Work out working days",
            "Counts working days between two dates, excluding weekends and, if a Sheet is given, the "
            "public holidays in the Feriados tab (columns Data and Feriado).",
            _build_dias_uteis, tipo_fonte="sheet", funcoes=["calcular_dias_uteis"],
        ),
        TipoFerramenta(
            "agentes_chamar", "Ask other agents for help",
            "Looks up agents with a capability in the registry and sends them requests (A2A).",
            _build_nada, funcoes=["find_agents", "call_agent"],
        ),
    ]
}


def validar(cfg: dict[str, Any]) -> list[str]:
    """Erros de uma entrada de ferramentas (lista vazia se estiver bem)."""
    tipo = cfg.get("tipo")
    if tipo not in CATALOGO:
        return [f"Tool '{tipo}' does not exist in the catalogue ({', '.join(CATALOGO)})"]
    t = CATALOGO[tipo]
    if t.tipo_fonte and (cfg.get("fonte") or tipo != "dias_uteis"):
        try:
            obter_fonte(cfg.get("fonte") or "", t.tipo_fonte)
        except ValueError as e:
            return [str(e)]
    return []


def construir(cfgs: list[dict[str, Any]], ctx: Contexto) -> list[Callable[..., Any]]:
    """Cria as funções (ferramentas ADK) das entradas do catálogo."""
    tools: list[Callable[..., Any]] = []
    for cfg in cfgs:
        erros = validar(cfg)
        if erros:
            raise ValueError("; ".join(erros))
        tools += CATALOGO[cfg["tipo"]].build(cfg, ctx)
    return tools


def altera_dados(funcao: str) -> bool:
    """Uma função, pelo nome que o modelo vê, altera dados ou envia emails?"""
    return any(re.fullmatch(re.escape(n).replace(r"\{fonte\}", ".+"), funcao)
               for t in CATALOGO.values() if t.altera for n in t.funcoes)


def conteudo_da_resposta(r: Any) -> dict[str, Any]:
    """O dicionário que uma ferramenta devolveu, também quando vem do servidor MCP."""
    if not isinstance(r, dict):
        return {}
    dentro = r.get("structuredContent")
    return dentro if isinstance(dentro, dict) else r


def estado_da_resposta(r: Any) -> str:
    """ok, simulado, erro... do que uma ferramenta devolveu, também quando a resposta vem do servidor MCP."""
    if isinstance(r, dict) and r.get("isError"):
        return "error"
    return str(conteudo_da_resposta(r).get("status", "ok"))


def tem_funcao(cfgs: list[dict[str, Any]], funcao: str) -> bool:
    """Alguma destas ferramentas (tipo e fonte) dá ao modelo a função com este nome?"""
    return any(n.replace("{fonte}", c.get("fonte") or "") == funcao
               for c in cfgs if (t := CATALOGO.get(c.get("tipo", ""))) for n in t.funcoes)


def usa_agentes(cfgs: list[dict[str, Any]]) -> bool:
    return any(c.get("tipo") == "agentes_chamar" for c in cfgs)


def fontes_usadas(cfgs: list[dict[str, Any]]) -> set[str]:
    out = {c["fonte"] for c in cfgs if c.get("fonte")}
    if any(c.get("tipo", "").startswith("email_") for c in cfgs):
        out |= {f.nome for f in _fontes_gmail()}
    return out


def _fontes_gmail():
    from .fontes import carregar_fontes

    return [f for f in carregar_fontes().values() if f.tipo == "gmail"]


def descrever(ferramentas: list[dict[str, Any]]) -> list[str]:
    """O que cada ferramenta faz e sobre que fonte, em texto, para um modelo perceber o que um agente consegue fazer."""
    out = []
    for f in ferramentas:
        t = CATALOGO.get(f.get("tipo", ""))
        fonte = f" (source: {f['fonte']})" if f.get("fonte") else ""
        out.append(f"{t.descricao if t else f.get('descricao') or f.get('tipo')}{fonte}")
    return out

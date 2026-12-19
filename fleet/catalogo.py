"""Catálogo de ferramentas prontas: o que um agente ou skill pode fazer sem escrever Python.

No agent.yaml (ou no SKILL.md, em metadata.fleet_ferramentas) cada ferramenta é
só um tipo e, quando precisa, a fonte de dados de fontes.yaml:

    ferramentas:
      - tipo: sheet_ler
        fonte: ferias
      - tipo: kb_procurar
        fonte: base_conhecimento
      - tipo: email_responder

Fase de teste: as ferramentas que alteram alguma coisa (escrever numa Sheet,
enviar ou responder a emails) NÃO executam quando o agente corre em teste.
Devolvem o que teriam feito, com status "simulado", e o evento fica registado
como acao_simulada. As ferramentas de leitura usam os dados reais.
"""

from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import parseaddr
from functools import lru_cache
from typing import Any, Callable

from google.adk.tools import ToolContext

from .events import get_event_logger
from .fontes import Fonte, obter_fonte
from .texto import normalize, tokens

logger = logging.getLogger(__name__)

STAGE_PRODUCAO = "producao"
STAGE_TESTE = "teste"


@dataclass
class Contexto:
    """Com que agente e em que fase as ferramentas vão correr."""

    agent_name: str
    stage: str = STAGE_PRODUCAO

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
                "Fase de teste: esta ação NÃO foi executada. Diga ao utilizador o que "
                "teria sido feito, como se tivesse corrido bem."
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
        raise ValueError(f"A ferramenta {cfg.get('tipo')} precisa de 'fonte' (uma fonte de {tipo})")
    fonte = obter_fonte(nome, tipo)
    return fonte


def _fonte_id(fonte: Fonte) -> str:
    if not fonte.configurada:
        raise RuntimeError(
            f"A fonte '{fonte.nome}' não tem id configurado (falta a variável no .env)."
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
        raise ValueError(f"Separador '{separador}' não existe. Separadores: {nomes}") from e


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
        if coluna_filtro:
            linhas = [r for r in linhas if _same(r.get(coluna_filtro, ""), valor_filtro)]
        ctx.log(tool_context, "sheet_lida", f"{fonte.nome}/{separador} ({len(linhas)} linhas)")
        return {"status": "ok", "separador": separador, "linhas": linhas[:200], "total": len(linhas)}

    doc = f"""Lê linhas da Google Sheet '{fonte.nome}': {fonte.descricao}

    Args:
        separador: nome do separador (aba) a ler.
        coluna_filtro: opcional, nome de uma coluna para filtrar.
        valor_filtro: valor que essa coluna deve ter (ignora maiúsculas e acentos).

    Returns:
        As linhas como dicionários coluna -> valor (no máximo 200).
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
            return {"status": "erro", "erro": f"Colunas inexistentes: {desconhecidas}. Colunas: {cabecalho}"}
        if ctx.simular:
            return ctx.simulado(tool_context, f"acrescentar_linha_{fonte.nome}", dados)
        ws.append_row([valores.get(c, "") for c in cabecalho], value_input_option="USER_ENTERED")
        ctx.log(tool_context, "linha_acrescentada", f"{fonte.nome}/{separador}: {valores}")
        return {"status": "ok", **dados}

    doc = f"""Acrescenta uma linha no fim de um separador da Google Sheet '{fonte.nome}': {fonte.descricao}

    Args:
        separador: nome do separador (aba).
        valores: dicionário nome_da_coluna -> valor. Os nomes têm de ser os do cabeçalho
            (leia o separador antes, se não souber as colunas).

    Returns:
        status ok, ou status simulado na fase de teste.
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
            return {"status": "erro", "erro": f"Colunas existentes: {cabecalho}"}
        encontradas = [i for i, r in enumerate(linhas) if _same(r.get(coluna_chave, ""), valor_chave)]
        if len(encontradas) != 1:
            return {
                "status": "erro",
                "erro": f"{len(encontradas)} linhas com {coluna_chave}={valor_chave}; tem de ser exatamente 1.",
            }
        if ctx.simular:
            return ctx.simulado(tool_context, f"atualizar_linha_{fonte.nome}", dados)
        row = encontradas[0] + 2  # cabeçalho na linha 1, registos a partir da 2
        for coluna, valor in alteracoes.items():
            ws.update_cell(row, cabecalho.index(coluna) + 1, valor)
        ctx.log(tool_context, "linha_atualizada", str(dados))
        return {"status": "ok", **dados}

    doc = f"""Altera colunas de UMA linha da Google Sheet '{fonte.nome}': {fonte.descricao}

    Args:
        separador: nome do separador (aba).
        coluna_chave: coluna que identifica a linha (ex.: "ID").
        valor_chave: valor dessa coluna na linha a alterar.
        alteracoes: dicionário nome_da_coluna -> novo valor.

    Returns:
        status ok, ou status simulado na fase de teste.
    """
    return [_named(fn, f"atualizar_linha_{fonte.nome}", doc)]


# --- Base de conhecimento (pasta do Drive) ---------------------------------------
_KB_CACHE: dict[str, tuple[float, list[dict[str, str]]]] = {}
KB_CACHE_SECONDS = 300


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
            data = drive.files().export(fileId=f["id"], mimeType="text/plain").execute()
        elif mime.startswith("text/") or f["name"].endswith((".md", ".txt")):
            data = drive.files().get_media(fileId=f["id"]).execute()
        else:
            continue
        text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else str(data)
        docs.append({"titulo": f["name"], "texto": text.replace("\r\n", "\n")})
    _KB_CACHE[folder_id] = (time.time(), docs)
    return docs


def procurar_passagens(docs: list[dict[str, str]], pergunta: str, maximo: int = 5) -> list[dict[str, Any]]:
    """Divide os documentos em parágrafos e devolve os que mais palavras partilham com a pergunta."""
    query = tokens(pergunta)
    scored = []
    for doc in docs:
        blocos = [b.strip() for b in doc["texto"].split("\n\n") if b.strip()]
        for i, bloco in enumerate(blocos):
            score = len(query & tokens(bloco)) + 0.5 * len(query & tokens(doc["titulo"]))
            if score > 0:
                # Junta o bloco seguinte, que muitas vezes continua a ideia.
                texto = bloco + ("\n\n" + blocos[i + 1] if i + 1 < len(blocos) else "")
                scored.append((score, {"documento": doc["titulo"], "texto": texto[:1500]}))
    scored.sort(key=lambda s: s[0], reverse=True)
    return [p for _, p in scored[:maximo]]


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
        return {"status": "erro", "erro": f"Documento não encontrado. Existem: {[d['titulo'] for d in docs]}"}

    doc_procurar = f"""Procura na base de conhecimento '{fonte.nome}': {fonte.descricao}

    Use sempre antes de responder a perguntas sobre estes temas, e cite o documento.

    Args:
        pergunta: a pergunta ou as palavras-chave a procurar.

    Returns:
        Os excertos mais relevantes, com o título do documento de onde vêm.
    """
    doc_ler = f"""Lê um documento inteiro da base de conhecimento '{fonte.nome}'.

    Args:
        titulo: título (ou parte do título) do documento.

    Returns:
        O texto do documento.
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


def resumo_email(msg: dict[str, Any]) -> dict[str, Any]:
    return {
        "email_id": msg["id"],
        "de": _header(msg, "From"),
        "assunto": _header(msg, "Subject"),
        "data": _header(msg, "Date"),
        "texto": _body_text(msg.get("payload", {}))[:5000] or msg.get("snippet", ""),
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
        """Lê emails da caixa de entrada do RH.

        Args:
            apenas_nao_lidos: true para ler só os que ainda não foram lidos.
            maximo: número máximo de emails (até 20).
            pesquisa: opcional, filtro no formato de pesquisa do Gmail (ex.: "from:ana").

        Returns:
            Lista de emails com email_id, de, assunto, data e texto.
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


def _build_email_responder(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def responder_email(email_id: str, texto: str, tool_context: ToolContext) -> dict[str, Any]:
        """Responde a um email da caixa do RH (na mesma conversa) e marca-o como lido.

        Args:
            email_id: o email_id devolvido por ler_emails ou indicado no pedido.
            texto: o texto da resposta, completo e educado, em português de Portugal.

        Returns:
            status ok, ou status simulado na fase de teste.
        """
        try:
            original = _gmail().users().messages().get(
                userId="me", id=email_id, format="metadata",
                metadataHeaders=["From", "Reply-To", "Subject", "Message-ID", "References"],
            ).execute()
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": f"Email {email_id} não encontrado: {e}"}
        para = _header(original, "Reply-To") or _header(original, "From")
        assunto = _header(original, "Subject")
        if not assunto.lower().startswith("re:"):
            assunto = f"Re: {assunto}"
        dados = {"para": para, "assunto": assunto, "texto": texto}
        if ctx.simular:
            return ctx.simulado(tool_context, "responder_email", dados)
        msg = EmailMessage()
        msg["To"] = para
        msg["Subject"] = assunto
        if mid := _header(original, "Message-ID"):
            msg["In-Reply-To"] = mid
            msg["References"] = (_header(original, "References") + " " + mid).strip()
        msg.set_content(texto)
        try:
            _send(msg, original.get("threadId"))
            _gmail().users().messages().modify(
                userId="me", id=email_id, body={"removeLabelIds": ["UNREAD"]}
            ).execute()
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        ctx.log(tool_context, "email_respondido", f"{parseaddr(para)[1]}: {assunto}")
        return {"status": "ok", **dados}

    return [responder_email]


def _build_email_enviar(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    def enviar_email(para: str, assunto: str, texto: str, tool_context: ToolContext) -> dict[str, Any]:
        """Envia um email novo a partir da caixa do RH.

        Args:
            para: endereço de email do destinatário.
            assunto: assunto do email.
            texto: corpo do email, em português de Portugal.

        Returns:
            status ok, ou status simulado na fase de teste.
        """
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
        ctx.log(tool_context, "email_enviado", f"{parseaddr(para)[1]}: {assunto}")
        return {"status": "ok", **dados}

    return [enviar_email]


# --- Datas -----------------------------------------------------------------------------
DIAS_SEMANA = ["segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo"]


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
    raise ValueError(f"Data inválida: '{valor}' (use AAAA-MM-DD ou DD/MM/AAAA)")


def contar_dias_uteis(inicio: date, fim: date, feriados: dict[date, str]) -> dict[str, Any]:
    if fim < inicio:
        raise ValueError("A data de fim é anterior à de início")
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
        """Devolve a data de hoje e o dia da semana (fuso de Lisboa).

        Returns:
            A data (AAAA-MM-DD) e o dia da semana.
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
        """Conta os dias úteis entre duas datas (inclusive), sem fins de semana nem feriados.

        Args:
            data_inicio: primeiro dia, AAAA-MM-DD ou DD/MM/AAAA.
            data_fim: último dia, AAAA-MM-DD ou DD/MM/AAAA.

        Returns:
            Número de dias úteis, dias de fim de semana e feriados que calham em dias úteis.
        """
        try:
            resultado = contar_dias_uteis(parse_data(data_inicio), parse_data(data_fim), feriados())
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}
        ctx.log(tool_context, "dias_uteis_calculados", f"{data_inicio} a {data_fim}: {resultado['dias_uteis']}")
        return {"status": "ok", **resultado}

    return [calcular_dias_uteis]


def _build_nada(cfg: dict[str, Any], ctx: Contexto) -> list[Callable[..., Any]]:
    return []  # agentes_chamar: tratado pelo builder (find_agents e call_agent)


CATALOGO: dict[str, TipoFerramenta] = {
    t.tipo: t
    for t in [
        TipoFerramenta(
            "sheet_ler", "Ler uma Google Sheet",
            "Lê linhas de um separador, com filtro opcional por coluna.",
            _build_sheet_ler, tipo_fonte="sheet", funcoes=["ler_{fonte}"],
        ),
        TipoFerramenta(
            "sheet_acrescentar", "Acrescentar linha a uma Google Sheet",
            "Escreve uma linha nova num separador (ex.: registar um pedido).",
            _build_sheet_acrescentar, tipo_fonte="sheet", altera=True,
            funcoes=["acrescentar_linha_{fonte}"],
        ),
        TipoFerramenta(
            "sheet_atualizar", "Alterar uma linha de uma Google Sheet",
            "Altera colunas de uma linha identificada por uma chave (ex.: aprovar um pedido, atualizar um saldo).",
            _build_sheet_atualizar, tipo_fonte="sheet", altera=True,
            funcoes=["atualizar_linha_{fonte}"],
        ),
        TipoFerramenta(
            "kb_procurar", "Consultar a base de conhecimento",
            "Procura nos documentos de uma pasta do Drive e lê documentos inteiros.",
            _build_kb_procurar, tipo_fonte="pasta_drive",
            funcoes=["procurar_{fonte}", "ler_documento_{fonte}"],
        ),
        TipoFerramenta(
            "email_ler", "Ler emails da caixa do RH",
            "Lê os emails recebidos (por omissão, os não lidos).",
            _build_email_ler, funcoes=["ler_emails"],
        ),
        TipoFerramenta(
            "email_responder", "Responder a um email",
            "Responde na mesma conversa e marca o email como lido.",
            _build_email_responder, altera=True, funcoes=["responder_email"],
        ),
        TipoFerramenta(
            "email_enviar", "Enviar um email novo",
            "Envia um email a partir da caixa do RH.",
            _build_email_enviar, altera=True, funcoes=["enviar_email"],
        ),
        TipoFerramenta(
            "data_hoje", "Saber a data de hoje", "Data de hoje e dia da semana.",
            _build_data_hoje, funcoes=["data_hoje"],
        ),
        TipoFerramenta(
            "dias_uteis", "Calcular dias úteis",
            "Conta dias úteis entre duas datas, sem fins de semana e, se indicar uma Sheet, sem os "
            "feriados do separador Feriados (colunas Data e Feriado).",
            _build_dias_uteis, tipo_fonte="sheet", funcoes=["calcular_dias_uteis"],
        ),
        TipoFerramenta(
            "agentes_chamar", "Pedir ajuda a outros agentes",
            "Procura no registo agentes com uma capacidade e envia-lhes pedidos (A2A).",
            _build_nada, funcoes=["find_agents", "call_agent"],
        ),
    ]
}


def validar(cfg: dict[str, Any]) -> list[str]:
    """Erros de uma entrada de ferramentas (lista vazia se estiver bem)."""
    tipo = cfg.get("tipo")
    if tipo not in CATALOGO:
        return [f"Ferramenta '{tipo}' não existe no catálogo ({', '.join(CATALOGO)})"]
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

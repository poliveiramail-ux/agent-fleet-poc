"""Pedidos à espera: o que os agentes perguntaram a alguém e ainda não tem resposta (Pedro, 2026-12-25).

Um agente que precisa de uma autorização, de uma informação ou de uma tarefa de outra pessoa grava aqui a pergunta e
termina. A pessoa responde no portal, no chat ou por email, e a resposta fica na linha da pergunta.

Fica numa Google Sheet própria (scripts/preparar_pedidos.py), separada da das férias, com dois separadores:
  Pedidos     uma linha por pedido que ficou à espera: FER-0042
  Perguntas   uma linha por pergunta: FER-0042-1. É esta referência que diz a que pergunta uma pessoa responde
Sem Sheet configurada (desenvolvimento), fica em espera.json, na pasta da plataforma.

Só uma parte da plataforma escreve na Sheet, uma alteração de cada vez: o servidor MCP, que tem uma só cópia. O portal e
o executor pedem-lho por HTTP (ROTA). Sem FLEET_MCP_URL corre tudo no mesmo processo.

Regras que não dependem de nenhum modelo:
- só responde quem foi perguntado, reconhecido pelo email, e uma só vez;
- ninguém autoriza o seu próprio pedido. Só autoriza o responsável de quem pediu ou o aprovador de uma área;
- só se pergunta a pessoas que a organização conhece: a folha dos colaboradores e a lista de aprovadores;
- se a Google não responde, nada se altera e quem chamou fica a saber.

Ainda não chama o agente outra vez quando a resposta chega, nem lembra, nem cancela: isso é a fase seguinte do plano.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import definicoes, prazos
from .identidade import email_de
from .paths import home
from .prazos import LISBOA
from .texto import normalize

logger = logging.getLogger(__name__)

ROTA = "/espera"
PRAZO_POR_OMISSAO = "5 working days"
AUTORIZACAO, INFORMACAO, TAREFA = "autorizacao", "informacao", "tarefa"
TIPOS = (AUTORIZACAO, INFORMACAO, TAREFA)
A_ESPERA, RESPONDIDA, CANCELADA = "à espera", "respondida", "cancelada"
AUTORIZADO, RECUSADO = "autorizado", "recusado"
RESPONSAVEL, APROVADOR, QUEM_PEDIU = "manager", "approver", "requester"
MAX_PERGUNTAS = 10
MAX_TEXTO = 2000

REFERENCIA = re.compile(r"(?<![\w-])([A-Z]{3}-\d{4,}-\d{1,2})(?![\w-])", re.I)
_NUMERO = re.compile(r"[A-Z]{3}-(\d{4,})")

PEDIDOS, PERGUNTAS = "Pedidos", "Perguntas"
# campo -> cabeçalho na Sheet
COLUNAS = {
    PEDIDOS: {
        "numero": "Número", "process_id": "Número interno", "processo": "Processo", "area": "Área", "quem_pediu": "Quem pediu",
        "canal": "Canal", "lingua": "Língua", "pedido": "Pedido", "agente": "Agente atual", "desde": "Desde", "estado": "Estado",
        "feito": "Já feito", "teste": "Teste"},
    PERGUNTAS: {
        "referencia": "Referência", "tipo": "Tipo", "pergunta": "Pergunta", "a_quem": "A quem", "sabe_se": "O que já se sabe",
        "agente": "Agente que continua", "ponto": "Ponto do processo", "criada": "Criada", "lembrete": "Lembrete",
        "limite": "Data-limite", "estado": "Estado", "decisao": "Decisão", "resposta": "Resposta", "respondeu": "Quem respondeu",
        "por_onde": "Por onde", "respondida_em": "Respondida em", "email_enviado": "Email enviado", "teste": "Teste"},
}


class NaoPode(ValueError):
    """O que se pediu não é permitido. O texto explica porquê, a um agente ou a uma pessoa."""


class Indisponivel(RuntimeError):
    """A folha não se conseguiu ler ou escrever. Nada foi alterado."""


# --- datas ------------------------------------------------------------------------------------
_MESES = {
    "English": "January February March April May June July August September October November December",
    "Portuguese": "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro",
    "Spanish": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "French": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
}


def _agora() -> datetime:
    return datetime.now(LISBOA)


def _escrever(d: datetime) -> str:
    return d.astimezone(LISBOA).strftime("%Y-%m-%d %H:%M")


def _fim(desde: datetime, prazo: str) -> datetime:
    """A data-limite. À meia-noite certa o dia que se diz é o que acaba, e não o que começa."""
    fim = prazos.momento(desde, prazo).astimezone(LISBOA)
    return fim - timedelta(minutes=1) if (fim.hour, fim.minute) == (0, 0) else fim


def ler_data(texto: str) -> datetime | None:
    try:
        return datetime.strptime(str(texto), "%Y-%m-%d %H:%M").replace(tzinfo=LISBOA)
    except ValueError:
        return None


def por_extenso(texto: str, lingua: str) -> str:
    d = ler_data(texto)
    if d is None:
        return str(texto)
    lingua = lingua if lingua in _MESES else "English"
    mes = _MESES[lingua].split()[d.month - 1]
    de = " de " if lingua in ("Portuguese", "Spanish") else " "
    return f"{d.day}{de}{mes}{de}{d.year}"


# --- onde fica guardado -------------------------------------------------------------------------
class _Local:
    def _ficheiro(self) -> Path:
        return home() / "espera.json"

    def ler(self, separador: str) -> list[dict[str, str]]:
        try:
            return json.loads(self._ficheiro().read_text(encoding="utf-8")).get(separador, [])
        except FileNotFoundError:
            return []

    def _gravar(self, separador: str, linhas: list[dict[str, str]]) -> None:
        tudo = {s: self.ler(s) for s in COLUNAS} | {separador: linhas}
        tmp = self._ficheiro().with_suffix(".tmp")
        tmp.write_text(json.dumps(tudo, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self._ficheiro())

    def juntar(self, separador: str, linhas: list[dict[str, str]]) -> None:
        self._gravar(separador, [*self.ler(separador), *linhas])

    def mudar(self, separador: str, chave: str, valor: str, alteracoes: dict[str, str]) -> None:
        self._gravar(separador, [{**x, **alteracoes} if x.get(chave) == valor else x for x in self.ler(separador)])


class _Sheet:
    def __init__(self, sheet_id: str):
        from .google_workspace import open_spreadsheet

        self.sh = open_spreadsheet(sheet_id)

    def _linhas(self, separador: str) -> tuple[Any, list[list[str]]]:
        ws = self.sh.worksheet(separador)
        linhas = ws.get_all_values()
        cabecalho = linhas[0] if linhas else []
        if falta := [c for c in COLUNAS[separador].values() if c not in cabecalho]:
            raise ValueError(f"the tab {separador} has no column {', '.join(falta)}")
        return ws, linhas

    def ler(self, separador: str) -> list[dict[str, str]]:
        _, (cabecalho, *linhas) = self._linhas(separador)
        onde = {campo: cabecalho.index(titulo) for campo, titulo in COLUNAS[separador].items()}
        return [{campo: (x[i] if i < len(x) else "") for campo, i in onde.items()} for x in linhas if any(x)]

    def juntar(self, separador: str, linhas: list[dict[str, str]]) -> None:
        ws, (cabecalho, *_) = self._linhas(separador)
        campos = {titulo: campo for campo, titulo in COLUNAS[separador].items()}
        # RAW: um texto começado por "=" é um texto, e não uma fórmula.
        ws.append_rows([[x.get(campos.get(c, ""), "") for c in cabecalho] for x in linhas], value_input_option="RAW")

    def mudar(self, separador: str, chave: str, valor: str, alteracoes: dict[str, str]) -> None:
        import gspread

        ws, (cabecalho, *linhas) = self._linhas(separador)
        i = cabecalho.index(COLUNAS[separador][chave])
        numeros = [n for n, x in enumerate(linhas, 2) if i < len(x) and x[i] == valor]
        if len(numeros) != 1:
            raise ValueError(f"{len(numeros)} rows with {valor} in the tab {separador}")
        ws.batch_update([{"range": gspread.utils.rowcol_to_a1(numeros[0], cabecalho.index(COLUNAS[separador][c]) + 1), "values": [[v]]}
                         for c, v in alteracoes.items()], value_input_option="RAW")


_trinco = threading.RLock()  # uma alteração de cada vez
LER_A_CADA = 20  # segundos: as leituras da Google por minuto são limitadas
_cache: dict[str, Any] = {}


def limpar_cache() -> None:
    _cache.clear()


def _abrir() -> _Local | _Sheet:
    sheet_id = definicoes.pedidos_sheet_id()
    return _Sheet(sheet_id) if sheet_id else _Local()


def _linhas(separador: str, fresco: bool = False) -> list[dict[str, str]]:
    chave = (str(home()), definicoes.pedidos_sheet_id(), separador)
    lido = _cache.get(chave)
    if fresco or not chave[1] or not lido or time.monotonic() - lido[0] > LER_A_CADA:
        lido = _cache[chave] = (time.monotonic(), _abrir().ler(separador))
    return lido[1]


# --- quem é quem ----------------------------------------------------------------------------------
def _pessoas() -> dict[str, set[str]]:
    """Os colaboradores e os responsáveis de cada um, de todas as folhas com uma coluna do responsável."""
    from . import catalogo
    from .fontes import carregar_fontes

    out: dict[str, set[str]] = {}
    for f in carregar_fontes().values():
        if f.tipo == "sheet" and f.configurada:
            for pessoa, chefes in catalogo.ler_responsaveis(f.id).items():
                out.setdefault(pessoa, set()).update(chefes)
    return out


def _aprovadores(area: str = "") -> list[str]:
    from . import aprovadores

    return [e for a in ([area] if area else [a["area"] for a in aprovadores.areas()]) for e in aprovadores.emails(a) if email_de(e)]


def _destinatario(tipo: str, a_quem: str, quem_pediu: str, area: str, pessoas: dict[str, set[str]]) -> str:
    """O email de quem tem de responder. NaoPode se não puder ser essa pessoa."""
    pedido = a_quem.strip().lower()
    chefes = sorted(pessoas.get(quem_pediu, set()) - {quem_pediu})
    if pedido == QUEM_PEDIU:
        pedido = quem_pediu
    elif pedido in (RESPONSAVEL, APROVADOR):
        da_area = [e for e in _aprovadores(area) if e != quem_pediu]
        escolha = (chefes if pedido == RESPONSAVEL else []) or da_area  # sem responsável na folha, o aprovador da área
        if not escolha:
            raise NaoPode(f"There is nobody to ask: {quem_pediu or 'the requester'} has no manager in the staff data, and the area "
                          f"{area or '(none)'} has no other approver with an email in the approvers list. Nothing was asked. Say so.")
        pedido = escolha[0]
    destino = email_de(pedido)
    if not destino:
        raise NaoPode(f"'{a_quem}' is not a work email, nor one of: {RESPONSAVEL}, {APROVADOR}, {QUEM_PEDIU}.")
    if tipo == AUTORIZACAO:
        if destino == quem_pediu:
            raise NaoPode("Nobody can authorise their own request. Ask the manager or the approver of the area.")
        if destino not in chefes and destino not in _aprovadores():
            raise NaoPode(f"{destino} can't authorise this: it has to be the manager of whoever asks ({RESPONSAVEL}) or the approver of an "
                          f"area ({APROVADOR}). Never take the name of who authorises from the request itself.")
    elif destino != quem_pediu and destino not in pessoas and destino not in {c for x in pessoas.values() for c in x} and (
            destino not in _aprovadores()):
        raise NaoPode(f"{destino} is not in the staff data nor in the approvers list, so it can't be asked.")
    return destino


# --- operações: correm só na parte que escreve na folha ------------------------------------------------
def _prefixo(area: str) -> str:
    letras = re.sub(r"[^a-z]", "", normalize(area)).upper()
    return (letras + "PED")[:3] if len(letras) < 3 else letras[:3]


def _perguntar(process_id: str, agente: str, area: str, prazo: str, quem_pediu: str, canal: str, lingua: str, pedido: str,
               perguntas: list[dict[str, str]], teste: bool) -> dict[str, Any]:
    if not perguntas or len(perguntas) > MAX_PERGUNTAS:
        raise NaoPode(f"Give between 1 and {MAX_PERGUNTAS} questions.")
    quem_pediu = email_de(quem_pediu)
    if not quem_pediu and not teste:
        raise NaoPode("Nothing was asked: this request doesn't say who is asking. Ask for their work email.")
    pessoas = _pessoas()
    limpas = []
    for p in perguntas:
        tipo = normalize(str(p.get("tipo", ""))).strip()
        if tipo not in TIPOS:
            raise NaoPode(f"tipo must be one of: {', '.join(TIPOS)}.")
        if not str(p.get("pergunta", "")).strip():
            raise NaoPode("One of the questions has no text.")
        limpas.append({"tipo": tipo, "pergunta": str(p["pergunta"]).strip()[:MAX_TEXTO],
                       "sabe_se": str(p.get("o_que_se_sabe") or "").strip()[:MAX_TEXTO], "ponto": str(p.get("ponto") or "").strip()[:200],
                       "a_quem": _destinatario(tipo, str(p.get("a_quem", "")), quem_pediu, area, pessoas)})
    agora = _agora()
    prazo = prazo if prazos.duracao(prazo) else PRAZO_POR_OMISSAO
    sim = "sim" if teste else ""
    pedidos, existentes = _linhas(PEDIDOS, True), _linhas(PERGUNTAS, True)
    onde = _abrir()
    linha = next((x for x in pedidos if process_id and x["process_id"] == process_id), None)
    if linha is None:
        n = max([int(m[1]) for x in pedidos if (m := _NUMERO.match(x["numero"]))], default=0) + 1
        linha = {"numero": f"{_prefixo(area)}-{n:04d}", "process_id": process_id, "area": area, "quem_pediu": quem_pediu, "canal": canal,
                 "lingua": lingua, "pedido": pedido.strip()[:MAX_TEXTO], "agente": agente, "desde": _escrever(agora),
                 "estado": A_ESPERA, "teste": sim}
        onde.juntar(PEDIDOS, [linha])
    numero = linha["numero"]
    do_pedido = [x for x in existentes if x["referencia"].startswith(f"{numero}-")]
    if ja := [x for x in do_pedido if x["agente"] == agente and x["estado"] == A_ESPERA]:
        # O mesmo agente chamado duas vezes para o mesmo pedido: não se pergunta outra vez à pessoa.
        return {"numero": numero, "limite": max(x["limite"] for x in ja), "perguntas": ja, "repetido": True}
    seguinte = max([int(x["referencia"].rsplit("-", 1)[1]) for x in do_pedido], default=0) + 1
    novas = [{"referencia": f"{numero}-{i}", **p, "agente": agente, "criada": _escrever(agora),
              "lembrete": _escrever(prazos.momento(agora, prazo, 0.5)), "limite": _escrever(_fim(agora, prazo)),
              "estado": A_ESPERA, "teste": sim} for i, p in enumerate(limpas, seguinte)]
    onde.juntar(PERGUNTAS, novas)
    limpar_cache()
    if not teste:
        for x in novas:
            erro = _enviar_email(x, lingua)
            x["email_enviado"] = erro or _escrever(_agora())
            try:
                onde.mudar(PERGUNTAS, "referencia", x["referencia"], {"email_enviado": x["email_enviado"]})
            except Exception as e:  # noqa: BLE001 - a pergunta está gravada e vê-se no portal
                logger.warning("Could not note the email of %s: %s", x["referencia"], e)
        limpar_cache()
    return {"numero": numero, "limite": max(x["limite"] for x in novas), "perguntas": novas, "repetido": False}


_NOTA = {
    "English": ("Reference: {ref}\nAnswer by {ate}, by replying to this email without changing the subject or in the portal, under Pending. "
                "Only an answer from this email address counts.", " Say clearly whether you authorise it or not."),
    "Portuguese": ("Referência: {ref}\nResponda até {ate}, respondendo a este email sem mudar o assunto ou no portal, em Pending. "
                   "Só conta uma resposta deste endereço de email.", " Diga claramente se autoriza ou não."),
    "Spanish": ("Referencia: {ref}\nResponda antes del {ate}, respondiendo a este correo sin cambiar el asunto o en el portal, en Pending. "
                "Solo cuenta una respuesta de esta dirección de correo.", " Diga claramente si lo autoriza o no."),
    "French": ("Référence : {ref}\nRépondez avant le {ate}, en répondant à cet email sans changer l'objet ou sur le portail, dans Pending. "
               "Seule une réponse de cette adresse compte.", " Dites clairement si vous l'autorisez ou non."),
}


def _enviar_email(x: dict[str, str], lingua: str) -> str:
    """Envia a pergunta, escrita pelo agente, a quem tem de responder. Devolve o erro, ou ""."""
    from email.message import EmailMessage

    from . import catalogo

    nota, clara = _NOTA.get(lingua, _NOTA["English"])
    msg = EmailMessage()
    msg["To"] = x["a_quem"]
    msg["Subject"] = f"[{x['referencia']}] {' '.join(x['pergunta'].split())[:80]}"
    msg["Auto-Submitted"] = "auto-generated"  # para outra caixa não lhe responder sozinha
    msg.set_content("\n\n".join(t for t in (
        x["pergunta"], x["sabe_se"],
        "--\n" + nota.format(ref=x["referencia"], ate=por_extenso(x["limite"], lingua)) + (clara if x["tipo"] == AUTORIZACAO else "")) if t))
    try:
        catalogo._send(msg)
    except Exception as e:  # noqa: BLE001
        logger.warning("The question %s wasn't emailed: %s", x["referencia"], e)
        return f"not sent: {type(e).__name__}"
    return ""


def _responder(referencia: str, por: str, decisao: str, resposta: str, por_onde: str) -> dict[str, Any]:
    referencia, por = referencia.strip().upper(), email_de(por)
    x = next((x for x in _linhas(PERGUNTAS, True) if x["referencia"] == referencia), None)
    if x is None:
        raise NaoPode(f"There is no question {referencia}.")
    if not por or por != email_de(x["a_quem"]):
        raise NaoPode(f"The question {referencia} was asked to another person: only the email that was asked can answer it.")
    if x["estado"] != A_ESPERA:
        raise NaoPode(f"The question {referencia} {_situacao(x)}. It doesn't take another answer.")
    if x["tipo"] == AUTORIZACAO:
        if decisao not in (AUTORIZADO, RECUSADO):
            raise NaoPode(f"The question {referencia} needs a clear yes or no.")
    else:
        decisao = ""
        if not resposta.strip():
            raise NaoPode("The answer is empty.")
    novo = {"estado": RESPONDIDA, "decisao": decisao, "resposta": resposta.strip()[:MAX_TEXTO], "respondeu": por, "por_onde": por_onde,
            "respondida_em": _escrever(_agora())}
    _abrir().mudar(PERGUNTAS, "referencia", referencia, novo)
    limpar_cache()
    return {**x, **novo}


def _situacao(x: dict[str, str]) -> str:
    if x["estado"] == A_ESPERA:
        return "is still waiting for an answer"
    if x["estado"] == CANCELADA:
        return "was cancelled"
    como = f" ({x['decisao']})" if x["decisao"] else ""
    return f"was already answered{como} on {x['respondida_em']}, by {x['por_onde'] or 'the portal'}"


def _de(email: str, referencias: list[str]) -> dict[str, Any]:
    """As perguntas que esperam por esta pessoa, e o que se passa com as que ela refere."""
    email = email_de(email)
    dela = [x for x in _linhas(PERGUNTAS) if email and email_de(x["a_quem"]) == email]
    citadas = {}
    for r in {r.upper() for r in referencias}:
        x = next((x for x in dela if x["referencia"] == r), None)
        if x is None or x["estado"] != A_ESPERA:
            citadas[r] = _situacao(x) if x else "is not a question that was asked to this person"
    return {"abertas": [x for x in dela if x["estado"] == A_ESPERA], "citadas": citadas}


def _listar() -> dict[str, Any]:
    pedidos = {x["numero"]: x for x in _linhas(PEDIDOS)}
    return {"perguntas": [{**x, "quem_pediu": p.get("quem_pediu", ""), "area": p.get("area", ""), "process_id": p.get("process_id", "")}
                          for x in _linhas(PERGUNTAS) for p in [pedidos.get(x["referencia"].rsplit("-", 1)[0], {})]]}


_OPERACOES = {"perguntar": _perguntar, "responder": _responder, "de": _de, "listar": _listar}


def executar(op: str, dados: dict[str, Any]) -> dict[str, Any]:
    with _trinco:
        try:
            return _OPERACOES[op](**dados)
        except NaoPode:
            raise
        except Exception as e:  # noqa: BLE001
            limpar_cache()
            logger.warning("Requests Sheet, %s: %s: %s", op, type(e).__name__, e)
            raise Indisponivel(f"The requests Sheet can't be used right now ({type(e).__name__}).") from e


# --- quem pede: os agentes, o portal e as receções ------------------------------------------------------
_escreve_aqui = threading.Event()  # este processo é o servidor MCP


def sou_quem_escreve() -> None:
    _escreve_aqui.set()


def pedir(op: str, **dados: Any) -> dict[str, Any]:
    """Faz a operação aqui ou, se houver um servidor MCP, pede-lha."""
    url = os.environ.get("FLEET_MCP_URL", "")
    if not url or _escreve_aqui.is_set():
        return executar(op, dados)
    import httpx

    from . import chave

    try:
        r = httpx.post(url.rstrip("/").removesuffix("/mcp") + ROTA, json={"op": op, "dados": dados}, headers=chave.cabecalho(), timeout=60)
        corpo = r.json()
    except Exception as e:  # noqa: BLE001
        raise Indisponivel(f"The part of the platform that keeps the requests can't be reached ({type(e).__name__}).") from e
    if r.status_code == 409:
        raise NaoPode(corpo["erro"])
    if r.status_code != 200:
        raise Indisponivel(corpo.get("erro") or f"The requests Sheet can't be used right now ({r.status_code}).")
    return corpo


async def rota(request: Any) -> Any:
    """O lado do servidor MCP (fleet/mcp_workspace.py). A chave da plataforma já foi confirmada."""
    import asyncio

    from starlette.responses import JSONResponse

    corpo = await request.json()
    try:
        return JSONResponse(await asyncio.to_thread(executar, corpo["op"], corpo["dados"]))
    except NaoPode as e:
        return JSONResponse({"erro": str(e)}, 409)
    except Indisponivel as e:
        return JSONResponse({"erro": str(e)}, 503)


def para_portal() -> list[dict[str, Any]]:
    """As que esperam primeiro, da que acaba mais cedo para a mais tarde; depois as respondidas, da mais recente."""
    agora, out = _agora(), []
    for x in pedir("listar")["perguntas"]:
        aviso = ""
        if x["estado"] == A_ESPERA:
            limite, lembrete = ler_data(x["limite"]), ler_data(x["lembrete"])
            aviso = "Overdue" if limite and agora > limite else "Half the time has passed" if lembrete and agora > lembrete else ""
        out.append({**x, "aviso": aviso})
    abertas = sorted((x for x in out if x["estado"] == A_ESPERA), key=lambda x: x["limite"])
    return abertas + sorted((x for x in out if x["estado"] != A_ESPERA), key=lambda x: x["respondida_em"], reverse=True)[:20]

"""Identificador de processo (process id) que acompanha um pedido entre agentes.

Um processo de negócio (ex.: um pedido de férias que chega por email) recebe um
process id no primeiro agente que o trata. Esse id viaja nos metadados de cada
mensagem A2A, fica no estado da sessão de cada agente e é escrito em cada evento
do registo de processos e em cada span de tracing. Assim, filtrar por process id
mostra o percurso completo, em todos os agentes.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from opentelemetry import trace

# Chave usada nos metadados A2A e no estado da sessão ADK.
PROCESS_ID_KEY = "process_id"
# Atributo dos spans OpenTelemetry.
PROCESS_ID_ATTRIBUTE = "fleet.process_id"
# Metadados A2A de um pedido que vem de um teste ou de um processo. Só tiram liberdade a quem os
# recebe, nunca a dão, e acompanham as chamadas que esse agente fizer a outros (que_segue).
#   simular   o pedido nasceu num teste: nada se altera, nem na cópia de produção de um agente
#   passo     a plataforma entregou a este agente um passo de um processo (fleet/execucao.py)
#   consulta  outro agente do processo pede ajuda: pode responder, mas não alterar dados, porque
#             isso é um passo e só a plataforma o começa
SIMULAR_KEY, PASSO_KEY, CONSULTA_KEY = "simular", "passo", "consulta"
# Quem fez o pedido ("Nome <email>") e por onde: postos pela receção, para um processo saber de quem é.
PESSOA_KEY, CANAL_KEY = "pessoa", "canal"
# A língua em que a pessoa escreveu (ex.: "Portuguese"). Quem a diz é o primeiro agente, que leu a pergunta original;
# daí em diante não muda, mesmo que um agente traduza o pedido ao passá-lo (fleet/lingua.py).
LINGUA_KEY = "lingua"
_LINGUA = re.compile(r"[^\W\d_][^\W\d_ ()-]*(?:[ (-]+[^\W\d_ ()-]+\)?){0,3}")
# O pedido vem de quem só o reparte pelas áreas (um principal ou uma receção de email): o especialista diz à parte o
# que não é com ele (POR_COBRIR em fleet/a2a_tools.py), porque outro agente responde a isso. Vale só nessa chamada.
REPARTE_KEY = "reparte"
# Os que cada agente guarda no estado da sessão, em cada pedido, para as ferramentas saberem o que podem fazer.
DO_PEDIDO = (PASSO_KEY, CONSULTA_KEY, SIMULAR_KEY, PESSOA_KEY)


def new_process_id() -> str:
    return f"proc-{uuid.uuid4().hex[:12]}"


def process_id_from_a2a_metadata(run_config: Any) -> str | None:
    """Lê o process id que veio nos metadados da mensagem A2A recebida."""
    if run_config is None:
        return None
    custom = getattr(run_config, "custom_metadata", None) or {}
    a2a_meta = custom.get("a2a_metadata") or {}
    value = a2a_meta.get(PROCESS_ID_KEY)
    return str(value) if value else None


def ensure_process_id(callback_context: Any) -> str:
    """before_agent_callback: dá um process id a cada pedido.

    Se o pedido veio de outro agente (A2A), continua o process id dele; senão
    (portal, email, utilizador), cada pedido é um processo novo. Fica no estado
    da sessão para as ferramentas e as chamadas A2A o usarem.
    """
    state = callback_context.state
    pid = process_id_from_a2a_metadata(callback_context.run_config) or new_process_id()
    if state.get(PROCESS_ID_KEY) != pid:
        state[PROCESS_ID_KEY] = pid
    trace.get_current_span().set_attribute(PROCESS_ID_ATTRIBUTE, pid)
    return pid


def metadado(run_config: Any, chave: str) -> str:
    """Um metadado da mensagem A2A recebida ("" se não veio)."""
    custom = getattr(run_config, "custom_metadata", None) or {}
    return str((custom.get("a2a_metadata") or {}).get(chave) or "")


def lingua_valida(lingua: Any) -> str:
    """O nome de uma língua, ou "": vai para as instruções de outro agente, por isso não pode ser texto livre."""
    texto = str(lingua or "").strip()
    return texto if len(texto) <= 40 and _LINGUA.fullmatch(texto) else ""


def que_segue(run_config: Any, em_teste: bool, encaminha: bool) -> dict[str, str]:
    """O que uma chamada a outro agente leva destes metadados.

    encaminha: quem chama é o principal de uma área. Só passa o trabalho, por isso o passo segue com ele;
    vindo de outro agente, o pedido já é uma consulta.
    """
    out = {SIMULAR_KEY: "1"} if em_teste or metadado(run_config, SIMULAR_KEY) else {}
    if metadado(run_config, CONSULTA_KEY):
        out[CONSULTA_KEY] = "1"
    elif passo := metadado(run_config, PASSO_KEY):
        out[PASSO_KEY if encaminha else CONSULTA_KEY] = passo if encaminha else "1"
    out.update({k: v for k in (PESSOA_KEY, CANAL_KEY, LINGUA_KEY) if (v := metadado(run_config, k))})
    return out


def caller_from_a2a_metadata(run_config: Any) -> str | None:
    """Nome do agente que fez o pedido por A2A (metadado "caller"), se houver."""
    if run_config is None:
        return None
    custom = getattr(run_config, "custom_metadata", None) or {}
    value = (custom.get("a2a_metadata") or {}).get("caller")
    return str(value) if value else None


def cadeia_de_chamadas(run_config: Any) -> list[str]:
    """Agentes por onde este pedido já passou até chegar aqui (metadado "cadeia" ou, sem ele, "caller")."""
    custom = getattr(run_config, "custom_metadata", None) or {}
    valor = (custom.get("a2a_metadata") or {}).get("cadeia")
    if valor:
        return [n for n in str(valor).split(",") if n]
    quem = caller_from_a2a_metadata(run_config)
    return [quem] if quem else []


def current_process_id(tool_context: Any) -> str | None:
    """Process id da sessão atual, a partir de um ToolContext ou CallbackContext."""
    if tool_context is None:
        return None
    return tool_context.state.get(PROCESS_ID_KEY)

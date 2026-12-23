"""Construir um processo: aceitar a proposta, reunir os requisitos e passar tudo a teste.

1. aceitar(): cria os agentes e skills novos, em rascunho. Um rascunho não corre.
2. responder(), definir() e verificar_fontes(): fecham-se os requisitos, ou alguém recusa um. O que a
   plataforma consegue confirmar sozinha (áreas, ferramentas, permissões, fontes) não se responde à mão.
3. passar_a_teste(): só com todos os requisitos fechados, e o processo inteiro de uma vez.

O processo nunca altera um agente que já existe: o que lhe falta vem numa skill nova.
Se a proposta mudar depois de aceite, tem de ser aceite outra vez (processos.estado). Só se volta a
escrever o que mudou; o que deixou de fazer parte do processo é retirado; e nada volta a teste antes disso.
Os avisos ficam no portal, no menu Pending (pendentes()).
"""

from __future__ import annotations

import asyncio
import copy
import logging
import os
import re
from typing import Any

import yaml

from . import aprovadores, areas, cache_ficheiros, caminhos, catalogo, ciclo, execucao, fontes, processos, redator
from .catalogo import STAGE_TESTE
from .config import AgentConfig
from .criador import DEFAULT_MODEL

logger = logging.getLogger(__name__)

EM_PARALELO = 4  # definições escritas ao mesmo tempo
CONFIRMAR, RECUSAR, REABRIR = "confirmar", "recusar", "reabrir"

ACORDADO = "AGREED FOR THIS PROCESS:"  # título, nas instruções, do que as pessoas definiram nos requisitos


class NaoPode(RuntimeError):
    """O pedido não se pode fazer agora; a mensagem diz porquê."""


def _nome_de(por: str) -> str:
    if not (por or "").strip():
        raise NaoPode("Enter your name.")
    return por.strip()


def _anotar(p: dict[str, Any], por: str, detalhe: str) -> None:
    p["historico"] = [*p.get("historico", []), {"em": ciclo.agora(), "por": por, "detalhe": detalhe}]


# --- o que se cria --------------------------------------------------------------
def _itens(p: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    return [*((ciclo.AGENTE, a) for a in p["agentes"]), *((ciclo.SKILL, s) for s in p["skills"])]


def _assinatura_do_item(p: dict[str, Any], tipo: str, item: dict[str, Any]) -> str:
    """Muda quando muda o que está na proposta sobre este agente ou skill."""
    return processos.resumo_de([
        {k: item.get(k) for k in ("nome", "descricao", "capacidades", "agente")}, redator.do_item(p, tipo, item["nome"])])


def _ferramentas(p: dict[str, Any], tipo: str, item: dict[str, Any]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """(as que já estão no catálogo, as que ainda faltam) para os passos deste agente ou skill."""
    existem: list[dict[str, str]] = []
    faltam: list[dict[str, str]] = []
    for passo in redator.do_item(p, tipo, item["nome"]):
        pedidas = passo["ferramentas"]
        if tipo == ciclo.SKILL and (agente := ciclo.Componente(ciclo.AGENTE, item["agente"])).existe:
            pedidas = processos.ferramentas_que_faltam(agente, passo, sem=item["nome"])
        for f in pedidas:
            if f["tipo"] == "agentes_chamar":
                continue
            limpa = {k: v for k, v in f.items() if v and not (k == "descricao" and f["tipo"] in catalogo.CATALOGO)}
            destino = existem if f["tipo"] in catalogo.CATALOGO else faltam
            if limpa not in destino:
                destino.append(limpa)
    return existem, faltam


def _area_do_item(p: dict[str, Any], tipo: str, item: dict[str, Any]) -> tuple[str, str]:
    """(área, aprovador) pelos passos em que entra."""
    area = redator.do_item(p, tipo, item["nome"])[0]["area"]
    try:
        r = aprovadores.da_area(area) or {}
    except Exception:  # noqa: BLE001
        r = {}
    return area, r.get("aprovador", "")


def _escrever(p: dict[str, Any], tipo: str, item: dict[str, Any], texto: redator.Definicao, por: str) -> None:
    comp = ciclo.Componente(tipo, item["nome"])
    area, aprovador = _area_do_item(p, tipo, item)
    existem, faltam = _ferramentas(p, tipo, item)
    testes = [t.model_dump() for t in texto.testes]
    if tipo == ciclo.AGENTE:
        d: dict[str, Any] = {
            "name": item["nome"], "description": item["descricao"], "version": "0.1.0", "owner": por, "area": area,
            "aprovador": aprovador, "model": os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL),
            "instruction": texto.instrucoes.strip() + "\n", "capabilities": item.get("capacidades") or [],
            "ferramentas": existem, "can_call_agents": True, **({"ferramentas_pedidas": faltam} if faltam else {}),
            "skills": [], "gatilhos": [], "testes": testes,
        }
        AgentConfig.model_validate(d)
        conteudo = (f"# Created with the process {p['nome']} (Agent Fleet portal).\n"
                    + yaml.safe_dump(d, allow_unicode=True, sort_keys=False, width=100))
    else:
        front = {"name": item["nome"], "description": item["descricao"], "metadata": {
            "tags": [], "examples": [t["pergunta"] for t in testes[:2]], "fleet_agentes": [item["agente"]],
            "fleet_ferramentas": existem, **({"fleet_ferramentas_pedidas": faltam} if faltam else {}),
            "fleet_testes": testes, "fleet_area": area, "fleet_aprovador": aprovador, "fleet_dono": por,
        }}
        conteudo = ("---\n" + yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=100)
                    + "---\n\n" + texto.instrucoes.strip() + "\n")
    existia = comp.existe
    comp.dir.mkdir(parents=True, exist_ok=True)
    comp.ficheiro.write_text(conteudo, encoding="utf-8")
    cache_ficheiros.limpar()
    comp.registar("guardado", por=por, detalhe=f"{'changed' if existia else 'created'} with the process {p['nome']}")
    comp.juntar_a_processo(p["nome"])


def _criados(p: dict[str, Any]) -> list[ciclo.Componente]:
    """Os agentes e skills novos da proposta que já foram criados."""
    return [c for tipo, item in _itens(p) if item["nome"] in processos.proprios(p, tipo)
            and (c := ciclo.Componente(tipo, item["nome"])).existe]


# --- 1. aceitar -----------------------------------------------------------------
async def aceitar(nome: str, por: str, model: Any = None) -> dict[str, Any]:
    """Cria em rascunho o que a proposta tem de novo. Ou cria tudo, ou não cria nada."""
    por = _nome_de(por)
    p = processos.ler(nome)
    if processos.estado(p) not in (processos.PROPOSTA, processos.ALTERADA):
        raise NaoPode("This proposal is already accepted.")
    if erros := processos.validar(p):
        raise NaoPode("The proposal has to be corrected first. Ask for it in the chat: " + " ".join(erros))
    feitos = p.get("criados") or {}
    por_escrever = [(tipo, item) for tipo, item in _itens(p)
                    if (feitos.get(tipo) or {}).get(item["nome"]) != _assinatura_do_item(p, tipo, item)
                    or not ciclo.Componente(tipo, item["nome"]).existe]
    vagas = asyncio.Semaphore(EM_PARALELO)

    async def escrever(tipo: str, item: dict[str, Any]) -> redator.Definicao:
        async with vagas:
            return await redator.redigir(p, tipo, item, model)

    try:
        textos = await asyncio.gather(*(escrever(t, i) for t, i in por_escrever))
    except Exception as e:  # noqa: BLE001
        logger.exception("Could not write the drafts of %s", nome)
        raise NaoPode(f"The drafts could not be written, so nothing was created. Try again. ({e})") from e

    # Daqui para a frente não se espera por mais ninguém: ou se grava tudo, ou nada mudou.
    for (tipo, item), texto in zip(por_escrever, textos):
        _escrever(p, tipo, item, texto, por)
    criados: dict[str, dict[str, str]] = {t: dict(feitos.get(t) or {}) for t in (ciclo.AGENTE, ciclo.SKILL)}
    atuais = {(tipo, item["nome"]) for tipo, item in _itens(p)}
    for tipo, nomes in criados.items():
        for n in nomes:
            comp = ciclo.Componente(tipo, n)
            if (tipo, n) not in atuais:
                nomes[n] = ""  # se voltar à proposta, é escrito de novo
                if comp.existe and comp.estado() != ciclo.RETIRADO:
                    comp.retirar(por, f"no longer part of the process {nome}")
    for tipo, item in _itens(p):
        criados[tipo][item["nome"]] = _assinatura_do_item(p, tipo, item)
        ciclo.Componente(tipo, item["nome"]).acrescentar_pendencia({
            "tipo": processos.PENDENCIA, "processo": nome,
            "detalhe": f"Waiting for everything the process '{p['titulo']}' needs.",
        })
    p.update(criados=criados, em_teste=None,
             aceite={"em": ciclo.agora(), "por": por, "assinatura": processos.assinatura(p)})
    _anotar(p, por, "proposal accepted")
    processos.gravar(p)
    await asyncio.to_thread(verificar_fontes, nome)
    return processos.ler(nome)


# --- 2. requisitos ---------------------------------------------------------------
def _aceite(nome: str) -> dict[str, Any]:
    p = processos.ler(nome)
    if processos.estado(p) != processos.REQUISITOS:
        raise NaoPode("The requirements are gathered after the proposal is accepted and before testing.")
    return p


def _requisito(p: dict[str, Any], id_: str) -> dict[str, Any]:
    r = next((r for r in processos.requisitos(p) if r["id"] == id_), None)
    if r is None:
        raise NaoPode("This requirement is no longer needed or has changed. Open the page again.")
    return r


def responder(nome: str, id_: str, acao: str, por: str, nota: str = "") -> None:
    """Alguém confirma ou recusa um requisito, ou volta atrás. Fica registado quem e quando."""
    p, por, nota = _aceite(nome), _nome_de(por), nota.strip()
    r = _requisito(p, id_)
    respostas = dict(p.get("respostas") or {})
    if acao == REABRIR:
        respostas.pop(id_, None)
    elif acao == CONFIRMAR:
        if r["tipo"] != processos.OUTRO:
            raise NaoPode("The platform checks this one by itself: it closes when it is done.")
        respostas[id_] = {"estado": processos.CONFIRMADO, "por": por, "em": ciclo.agora(), "nota": nota}
    elif acao == RECUSAR:
        if r["tipo"] in (processos.DEFINICAO, processos.CASOS):
            raise NaoPode("This one is a definition: change the process in the chat instead.")
        if not nota:
            raise NaoPode("Say why it is refused, so that another solution can be found.")
        respostas[id_] = {"estado": processos.RECUSADO, "por": por, "em": ciclo.agora(), "nota": nota}
    else:
        raise ValueError(f"Unknown action: {acao}")
    p["respostas"] = respostas
    _anotar(p, por, f"{ {CONFIRMAR: 'confirmed', RECUSAR: 'refused', REABRIR: 'reopened'}[acao]}: {r['detalhe']}"
            + (f" ({nota})" if nota else ""))
    processos.gravar(p)


def definir(nome: str, id_: str, por: str, prazo: str = "", se_recusar: str = "") -> None:
    """O dono do processo diz o prazo de um passo de uma pessoa, e o que acontece se recusar ou não responder."""
    p, por = _aceite(nome), _nome_de(por)
    r = _requisito(p, id_)
    if r["tipo"] != processos.DEFINICAO:
        raise NaoPode("This requirement is not a definition.")
    passo = next(x for x in p["passos"] if x["numero"] == r["passos"][0])
    novos = {k: v.strip() for k, v in (("prazo", prazo), ("se_recusar", se_recusar)) if v.strip() and not passo[k]}
    if not novos:
        raise NaoPode("Fill in what is missing.")
    passo.update(novos)
    _anotar(p, por, f"step {passo['numero']} defined: " + "; ".join(novos.values()))
    processos.gravar(p)


def verificar_fontes(nome: str) -> None:
    """Tenta abrir cada fonte de dados em que os agentes e skills novos vão mexer."""
    p = processos.ler(nome)
    p["verificacoes"] = {
        f: {"ok": not (erro := fontes.erro_de_acesso(f)), "erro": erro, "em": ciclo.agora()}
        for f in processos.fontes_dos_novos(p)
    }
    processos.gravar(p)


# --- 3. passar a teste --------------------------------------------------------------
def passar_a_teste(nome: str, por: str) -> None:
    """O processo inteiro entra em teste, com as ferramentas todas e as referências com que os agentes nascem."""
    por = _nome_de(por)
    _aceite(nome)
    aprovadores.limpar_cache()  # as listas de agora, não as de há um minuto
    from . import permissoes

    permissoes.limpar_cache()
    verificar_fontes(nome)
    p = _aceite(nome)
    if falta := [r["detalhe"] for r in processos.requisitos(p) if r["estado"] != processos.CONFIRMADO]:
        raise NaoPode("Still missing: " + "; ".join(falta))
    referencias = processos.referencias(p)
    titulos: dict[str, list[str]] = {}
    for x in p["passos"]:
        titulos.setdefault(x["quem"], []).append(x["titulo"])
    componentes = {(c.tipo, c.nome): c for c in _criados(p)}
    for tipo, item in _itens(p):
        comp = componentes[(tipo, item["nome"])]
        areas.usar_ferramentas(comp, _ferramentas(p, tipo, item)[0])
        _juntar_acordado(comp, _acordado(p, tipo, item))
        if tipo == ciclo.AGENTE:
            caminhos.nascer(comp.nome, STAGE_TESTE, nome, {r: titulos[r] for r in referencias[comp.nome]})
    for comp in componentes.values():
        comp.resolver_pendencia(processos.PENDENCIA, por=por)
    p["em_teste"] = {"em": ciclo.agora(), "por": por}
    _anotar(p, por, "moved to testing")
    processos.gravar(p)


def _acordado(p: dict[str, Any], tipo: str, item: dict[str, Any]) -> list[str]:
    """O que as pessoas definiram (documentos, modelos, regras) para os passos deste agente ou skill."""
    passos = {x["numero"] for x in redator.do_item(p, tipo, item["nome"])}
    propostos = {r["detalhe"] for r in p["requisitos"]}
    return [f"- {r['detalhe']}: " + (r["nota"] or "it is ready, but no details were given here. Ask for them if you need them.")
            for r in processos.requisitos(p)
            if r["tipo"] == processos.OUTRO and r["detalhe"] in propostos and (not r["passos"] or passos & set(r["passos"]))]


def _juntar_acordado(comp: ciclo.Componente, linhas: list[str]) -> None:
    """Põe as definições no fim das instruções, no lugar das que lá estavam de uma passagem anterior.

    O texto do agente pode referir o título a meio de uma frase: só conta sozinho numa linha.
    """
    skill = comp.tipo == ciclo.SKILL
    d, corpo = ciclo.ler_skill_md(comp.ficheiro) if skill else (copy.deepcopy(comp.definicao()), "")
    atual = corpo if skill else d["instruction"]
    novo = "\n\n".join(x for x in (re.split(rf"(?m)^{ACORDADO}$", atual)[0].strip(), "\n".join([ACORDADO, *linhas]) if linhas else "") if x)
    if novo == atual.strip():
        return
    if skill:
        areas.gravar_definicao(comp, d, novo)
    else:
        areas.gravar_definicao(comp, {**d, "instruction": novo + "\n"})


# --- apagar --------------------------------------------------------------------------
def apagar(nome: str) -> None:
    """Apaga o processo e retira os agentes e skills que só existiam por causa dele."""
    p = processos.ler(nome)
    for tipo, nomes in (p.get("criados") or {}).items():
        for n in nomes:
            comp = ciclo.Componente(tipo, n)
            if comp.existe and comp.processo == nome and not comp.em_producao and comp.estado() != ciclo.RETIRADO:
                comp.retirar("portal", f"the process {nome} was deleted")
    execucao.apagar_de(nome)
    processos.apagar(nome)


# --- avisos no portal -------------------------------------------------------------------
def pendentes() -> list[dict[str, str]]:
    """O que cada processo aceite está à espera de alguém, para o menu Pending."""
    out = []
    for resumo in processos.listar():
        if resumo["estado"] not in (processos.ALTERADA, processos.REQUISITOS, processos.TESTE):
            continue
        p = processos.ler(resumo["nome"])

        def junta(detalhe: str, responsavel: str, como: str, desde: str = "") -> None:
            out.append({"tipo": "processo", "detalhe": detalhe, "area": p["area"], "responsavel": responsavel,
                        "como": como, "desde": desde or p["aceite"]["em"], "de": p["titulo"],
                        "ligacao": f"#processos/{p['nome']}"})

        if resumo["estado"] == processos.TESTE:
            for r in processos.requisitos(p):
                if r["tipo"] == processos.AGENTE and r["responsavel"] == processos.DONO:
                    junta(r["detalhe"], processos.DONO, "The area's main agent gets its steps for now. Choose who does them, in the chat.")
            continue
        if resumo["estado"] == processos.ALTERADA:
            junta("The proposal changed and has to be accepted again", processos.DONO, "Open the process and accept it.",
                  p["alterado"])
            continue
        falta = [r for r in processos.requisitos(p) if r["estado"] != processos.CONFIRMADO]
        for r in falta:
            if r["estado"] == processos.RECUSADO:
                junta(f"Refused: {r['detalhe']}", processos.DONO, f"{r['por']}: {r['nota']}. Choose another solution.", r["em"])
            else:
                junta(r["detalhe"], r["responsavel"], r["como"] or "Confirm it on the page of the process.")
        if not falta:
            junta("Everything is ready: the process can move to testing", processos.DONO, "Open the process and move it.")
    return out

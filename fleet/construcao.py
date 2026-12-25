"""Construir um processo: aceitar a proposta, reunir os requisitos e passar tudo a teste.

1. aceitar(): cria os agentes e skills novos, em rascunho. Um rascunho não corre.
2. responder(), definir() e verificar_fontes(): fecham-se os requisitos, ou alguém recusa um. O que a
   plataforma consegue confirmar sozinha (áreas, ferramentas, permissões, fontes) não se responde à mão.
3. passar_a_teste(): só com todos os requisitos fechados, e o processo inteiro de uma vez.
4. aprovar(): com os casos de teste do processo todos certos, cada área aprova os agentes e skills novos
   dela. Com a última aprovação entra tudo em produção ao mesmo tempo.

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
import time
from typing import Any

import yaml

from . import acesso, aprovadores, areas, cache_ficheiros, caminhos, cartoes, catalogo, ciclo, execucao, fontes, processos, redator, sobreposicao, temas
from .catalogo import STAGE_PRODUCAO, STAGE_TESTE
from .config import AgentConfig
from .criador import DEFAULT_MODEL, modelo_por_omissao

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
        {k: item.get(k) for k in ("nome", "descricao", "capacidades", "agente")} | ({k: item[k] for k in ("exemplos", "dados_da_equipa") if item.get(k)}), redator.do_item(p, tipo, item["nome"])])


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
            "exemplos": item.get("exemplos") or [t["pergunta"] for t in testes[:3]],
            "ferramentas": existem, "can_call_agents": True, **({"ferramentas_pedidas": faltam} if faltam else {}),
            **({"dados_de_outros": acesso.EQUIPA} if item.get("dados_da_equipa") else {}),
            "skills": [], "gatilhos": [], "testes": temas.com_teste(testes),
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


# --- sobreposições --------------------------------------------------------------
def _por_escrever(p: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """O que a proposta tem de novo, ou mudou desde que foi criado."""
    feitos = p.get("criados") or {}
    return [(tipo, item) for tipo, item in _itens(p)
            if (feitos.get(tipo) or {}).get(item["nome"]) != _assinatura_do_item(p, tipo, item)
            or not ciclo.Componente(tipo, item["nome"]).existe]


def _trabalho(p: dict[str, Any], tipo: str, nome: str) -> str:
    """Os passos que faz: um cartão que os esconda não chega para não haver sobreposição."""
    return "\n".join(f"- {x['titulo']}: {x['descricao']}" for x in redator.do_item(p, tipo, nome))


def _de_fora(p: dict[str, Any]) -> list[tuple[str, str]]:
    """O que este processo criou, já não está na proposta e é retirado com ela: não conta como sobreposição."""
    atuais = {(tipo, item["nome"]) for tipo, item in _itens(p)}
    return [(tipo, n) for tipo, nomes in (p.get("criados") or {}).items() for n in nomes
            if (tipo, n) not in atuais and (c := ciclo.Componente(tipo, n)).existe and c.processo == p["nome"]
            and not [x for x in processos.que_usam(tipo, n) if x["nome"] != p["nome"]]]


async def sobreposicoes(p: dict[str, Any], model: Any = None, textos: dict[tuple[str, str], str] | None = None) -> dict[str, Any]:
    """Compara cada agente e skill por criar com todos os que existem e com os outros da mesma proposta, como o criador.

    textos: as instruções já escritas, para ver também se as regras se contradizem.
    Devolve os pontos por decidir e o que corrigir nos cartões. NaoVerificado se não se conseguir.
    """
    modelo = model or modelo_por_omissao()
    por_escrever = _por_escrever(p)
    chaves = [(tipo, item["nome"]) for tipo, item in por_escrever]

    def proposto(tipo: str, item: dict[str, Any]) -> dict[str, Any]:
        regras = (textos or {}).get((tipo, item["nome"]))
        return sobreposicao.item_proposto(
            tipo, item["nome"], redator.do_item(p, tipo, item["nome"])[0]["area"], item["descricao"], item.get("capacidades") or [],
            item.get("exemplos") or [], [item["agente"]] if tipo == ciclo.SKILL else [], regras or "")

    vagas = asyncio.Semaphore(EM_PARALELO)
    de_fora = _de_fora(p)
    propostos = [proposto(t, i) for t, i in por_escrever]

    async def um(n: int) -> dict[str, Any]:
        tipo, item = por_escrever[n]
        async with vagas:
            # Cada par só se compara uma vez: com os que vêm antes na proposta.
            return await sobreposicao.verificar(
                item["descricao"], (textos or {}).get(chaves[n], ""), item.get("capacidades") or [], item.get("exemplos") or [], modelo,
                alvos=[item["agente"]] if tipo == ciclo.SKILL else [], excluir=chaves[n],
                propostos=propostos[:n], sem=[*chaves[n + 1:], *de_fora], trabalho=_trabalho(p, tipo, item["nome"]))

    resultados = await asyncio.gather(*(um(n) for n in range(len(por_escrever))))
    pontos, corrigir, historico = [], {}, {}
    for (_, nome), r in zip(chaves, resultados):
        decisoes = [d for d in p.get("decisoes_sobreposicao") or [] if d["de"] == nome]
        pontos += [{"de": nome, **x} for x in sobreposicao.por_decidir(r["pontos"], decisoes)]
        historico[nome] = sobreposicao.para_o_historico(r, decisoes)
        if r["corrigir_no_cartao"]:
            corrigir[nome] = r["corrigir_no_cartao"]
    return {"pontos": pontos, "corrigir_no_cartao": corrigir, "historico": historico}


async def dependencias(p: dict[str, Any], model: Any = None) -> list[str]:
    """O que avisar sobre as decisões da proposta: um agente novo que fica a precisar de outro que vai acabar."""
    decisoes = p.get("decisoes_sobreposicao") or []
    if not decisoes:
        return []
    descricoes = {x["nome"]: x["descricao"] for x in sobreposicao.existentes(await cartoes.do_registo())}
    descricoes |= {item["nome"]: item["descricao"] for _, item in _itens(p)}
    avisos = []
    for tipo, item in _itens(p):
        if dele := [d for d in decisoes if d["de"] == item["nome"]]:
            existem, faltam = _ferramentas(p, tipo, item)
            avisos += [f"{item['nome']}: {a}" for a in await sobreposicao.dependencias(
                _trabalho(p, tipo, item["nome"]), catalogo.descrever([*existem, *faltam]), dele, descricoes, model or modelo_por_omissao())]
    return avisos


def _explicar(x: dict[str, Any]) -> str:
    if x["problema"] == sobreposicao.CONTRADICAO:
        return f"{x['de']} and {x['com']} have rules that contradict each other: '{x['regra_nova']}' and '{x['regra_existente']}'."
    o_que = {sobreposicao.IGUAL: "would do the same work as", sobreposicao.PARCIAL: "would do part of the work of",
             sobreposicao.AMBIGUO: "can be confused with"}[x["grau"]]
    exemplo = f" Both would answer: '{x['pergunta_que_ambos_reclamam']}'" if x["pergunta_que_ambos_reclamam"] else ""
    return f"{x['de']} {o_que} {x['com']}.{exemplo}"


async def _sem_sobreposicoes(p: dict[str, Any], model: Any, textos: dict[tuple[str, str], str] | None = None) -> dict[str, str]:
    """Pára se houver pontos por decidir; senão devolve, por agente ou skill, o que fica no histórico."""
    try:
        r = await sobreposicoes(p, model, textos)
    except sobreposicao.NaoVerificado as e:
        raise NaoPode(f"The check for overlaps could not be done, so nothing was created. Try again. ({e})") from e
    pontos = r["pontos"]
    if not pontos:
        return r["historico"]
    explicados = [_explicar(x) for x in pontos]
    atual = processos.ler(p["nome"])  # o assistente vê-o no chat, até a proposta mudar
    processos.gravar({**atual, "recusado": {"em": time.time(), "pontos": [
        {**{k: x[k] for k in ("de", "com", "problema")}, "texto": t} for x, t in zip(pontos, explicados)]}})
    raise NaoPode("Nothing was created, because there is something to resolve first. Ask for it in the chat: " + " ".join(explicados))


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
    por_escrever = _por_escrever(p)
    await _sem_sobreposicoes(p, model)  # pelos cartões, antes de gastar tempo a escrever
    vagas = asyncio.Semaphore(EM_PARALELO)

    async def escrever(tipo: str, item: dict[str, Any]) -> redator.Definicao:
        async with vagas:
            return await redator.redigir(p, tipo, item, model)

    try:
        textos = await asyncio.gather(*(escrever(t, i) for t, i in por_escrever))
    except Exception as e:  # noqa: BLE001
        logger.exception("Could not write the drafts of %s", nome)
        raise NaoPode(f"The drafts could not be written, so nothing was created. Try again. ({e})") from e

    verificado = await _sem_sobreposicoes(p, model, {(t, i["nome"]): x.instrucoes for (t, i), x in zip(por_escrever, textos)})

    # Daqui para a frente não se espera por mais ninguém: ou se grava tudo, ou nada mudou.
    for (tipo, item), texto in zip(por_escrever, textos):
        _escrever(p, tipo, item, texto, por)
        ciclo.Componente(tipo, item["nome"]).registar("verificacao_sobreposicao", por="platform", detalhe=verificado[item["nome"]])
    criados: dict[str, dict[str, str]] = {t: dict(feitos.get(t) or {}) for t in (ciclo.AGENTE, ciclo.SKILL)}
    atuais = {(tipo, item["nome"]) for tipo, item in _itens(p)}
    for tipo, nomes in criados.items():
        for n in nomes:
            comp = ciclo.Componente(tipo, n)
            if (tipo, n) not in atuais:
                nomes[n] = ""  # se voltar à proposta, é escrito de novo
                if comp.existe and comp.estado() != ciclo.RETIRADO and not comp.em_producao:  # a versão aprovada ainda o usa
                    comp.retirar(por, f"no longer part of the process {nome}")
    for tipo, item in _itens(p):
        criados[tipo][item["nome"]] = _assinatura_do_item(p, tipo, item)
        ciclo.Componente(tipo, item["nome"]).acrescentar_pendencia({
            "tipo": processos.PENDENCIA, "processo": nome,
            "detalhe": f"Waiting for everything the process '{p['titulo']}' needs.",
        })
    p.pop("recusado", None)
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
    componentes = {(c.tipo, c.nome): c for c in _criados(p)}
    for tipo, item in _itens(p):
        comp = componentes[(tipo, item["nome"])]
        areas.usar_ferramentas(comp, _ferramentas(p, tipo, item)[0])
        _juntar_acordado(comp, _acordado(p, tipo, item))
    _nascer(p, STAGE_TESTE)
    for comp in componentes.values():
        comp.resolver_pendencia(processos.PENDENCIA, por=por)
    p["em_teste"] = {"em": ciclo.agora(), "por": por}
    _anotar(p, por, "moved to testing")
    processos.gravar(p)


def _nascer(p: dict[str, Any], fase: str) -> None:
    """Dá a cada agente novo as referências aos agentes dos passos que se seguem aos dele."""
    titulos: dict[str, list[str]] = {}
    for x in p["passos"]:
        titulos.setdefault(x["quem"], []).append(x["titulo"])
    for agente, seguintes in processos.referencias(p).items():
        caminhos.nascer(agente, fase, p["nome"], {r: titulos[r] for r in seguintes})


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


# --- 4. aprovar e pôr em produção -----------------------------------------------------
def _principais_novos(comps: list[ciclo.Componente]) -> list[ciclo.Componente]:
    return list(dict.fromkeys(x for c in comps if (x := c.principal_a_aprovar_junto())))


def _por_aprovar(p: dict[str, Any]) -> dict[str, list[ciclo.Componente]]:
    """Os agentes e skills do processo que ainda não estão em produção, por área. Sem nenhum, aprova a área dona."""
    out: dict[str, list[ciclo.Componente]] = {}
    atuais = {(tipo, item["nome"]) for tipo, item in _itens(p)}
    for c in _criados(p):
        if (c.tipo, c.nome) in atuais and c.estado() != ciclo.PRODUCAO:
            out.setdefault(c.area, []).append(c)
    return {area: [*comps, *_principais_novos(comps)] for area, comps in out.items()} or {p["area"]: []}


def _marca(p: dict[str, Any]) -> str:
    """O que as áreas aprovam: os passos e as versões dos agentes. Se mudar, têm de aprovar outra vez."""
    return processos.resumo_de([processos.assinatura(p), p["passos"], processos.versoes(p)])


def _aprovadas(p: dict[str, Any]) -> dict[str, dict[str, str]]:
    marca = _marca(p)
    return {a: x for a, x in (p.get("aprovacoes") or {}).items() if x["marca"] == marca}


def _falta_ao_processo(p: dict[str, Any]) -> list[str]:
    """O que impede qualquer área de aprovar."""
    out = [f"Requirement missing: {r['detalhe']}" for r in processos.requisitos(p) if r["estado"] != processos.CONFIRMADO]
    if falta := execucao.falta_testar(p):
        out.append(f"Test cases of the process: {falta}")
    novos = _criados(p)
    out += [f"{c.nome} isn't new here and its current version isn't in production: approve it on its own page first."
            for c in processos.usados(p) if c not in novos and c.estado() != ciclo.PRODUCAO]
    return out


def _falta_a_area(comps: list[ciclo.Componente]) -> list[str]:
    # Um principal novo vai com os especialistas: os motivos dele já vêm com os deles.
    return list(dict.fromkeys(f"{c.nome}: {m}" for c in comps if c.tipo == ciclo.SKILL or not areas.e_principal(c)
                              for m in c.motivos_para_nao_aprovar(com_o_processo=True)))


def aprovacoes(nome: str) -> dict[str, Any]:
    """Para a página do processo: o que falta para produção e o que cada área tem de aprovar."""
    p = processos.ler(nome)
    if processos.estado(p) != processos.TESTE:
        return {"falta": [], "areas": []}
    feitas = _aprovadas(p)
    out = []
    for area, comps in _por_aprovar(p).items():
        try:
            quem = aprovadores.autorizados(area)
        except Exception:  # noqa: BLE001 - a lista pode não se conseguir ler: o requisito da área diz porquê
            quem = []
        out.append({"area": area, "quem": quem, "componentes": [{"tipo": c.tipo, "nome": c.nome} for c in comps],
                    "falta": _falta_a_area(comps), "aprovada": feitas.get(area)})
    return {"falta": _falta_ao_processo(p), "areas": out}


def aprovar(nome: str, area: str, por: str) -> bool:
    """Uma área aprova o que tem de novo no processo. True se era a última, e o processo entrou em produção."""
    por = _nome_de(por)
    p = processos.ler(nome)
    if processos.estado(p) != processos.TESTE:
        raise NaoPode("Only a process in testing can be approved.")
    aprovadores.limpar_cache()  # as listas de agora, não as de há um minuto
    por_aprovar = _por_aprovar(p)
    if area not in por_aprovar:
        raise NaoPode(f"The area {area} has nothing to approve in this process.")
    if not aprovadores.pode_aprovar(area, por):
        raise NaoPode(f"Only {' or '.join(aprovadores.autorizados(area)) or 'the approver'} can approve for the area {area}: "
                      "type the name exactly as it is in the approvers list, or the area email.")
    if falta := [*_falta_ao_processo(p), *_falta_a_area(por_aprovar[area])]:
        raise NaoPode(" ".join(falta))
    feitas = {**_aprovadas(p), area: {"por": por, "em": ciclo.agora(), "marca": _marca(p)}}
    ultima = set(por_aprovar) <= set(feitas)
    if ultima:
        if falta := [m for comps in por_aprovar.values() for m in _falta_a_area(comps)]:
            raise NaoPode("Something changed after another area approved. " + " ".join(falta))
        _por_em_producao(p, por_aprovar, feitas)
    p["aprovacoes"] = feitas
    _anotar(p, por, f"approved by {area}" + (": the process is in production" if ultima else ""))
    processos.gravar(p)
    return ultima


def _por_em_producao(p: dict[str, Any], por_aprovar: dict[str, list[ciclo.Componente]], feitas: dict[str, Any]) -> None:
    """Publica tudo de seguida. Se falhar a meio, a última área volta a aprovar e só se publica o que faltar."""
    ordem = sorted(((c, feitas[a]["por"]) for a, comps in por_aprovar.items() for c in comps), key=lambda x: x[0].tipo != ciclo.SKILL)
    _nascer(p, STAGE_PRODUCAO)
    for comp, por in ordem:
        comp.publicar(por, detalhe=f"with the process {p['nome']}")
    atuais = {(tipo, item["nome"]) for tipo, item in _itens(p)}
    p["publicado"] = {"em": ciclo.agora(), "por": ", ".join(dict.fromkeys(x["por"] for x in feitas.values())), "em_teste": p["em_teste"],
                      **{k: copy.deepcopy(p[k]) for k in ("titulo", "descricao", "area", "passos")}}
    for tipo, nomes in p["criados"].items():
        for n in nomes:
            comp = ciclo.Componente(tipo, n)
            if (tipo, n) not in atuais and comp.existe and comp.em_producao and comp.processo == p["nome"] \
                    and not [x for x in processos.que_usam(tipo, n) if x["nome"] != p["nome"]]:
                comp.retirar("platform", f"no longer part of the process {p['nome']}")


def tirar_de_producao(nome: str, por: str, motivo: str) -> None:
    """O processo deixa de receber pedidos. Os que já começaram acabam, e os agentes ficam em produção."""
    por, motivo = _nome_de(por), motivo.strip()
    p = processos.ler(nome)
    if not p.get("publicado"):
        raise NaoPode("The process isn't in production.")
    if not motivo:
        raise NaoPode("Say why it stops taking requests.")
    if not aprovadores.pode_aprovar(p["publicado"]["area"], por):
        raise NaoPode(f"Only the approver of {p['publicado']['area']} can take the process out of production.")
    p.update(publicado=None, aprovacoes=None)
    _anotar(p, por, f"taken out of production: {motivo}")
    processos.gravar(p)


# --- apagar --------------------------------------------------------------------------
def apagar(nome: str) -> None:
    """Apaga o processo e retira os agentes e skills que só existiam por causa dele. O que já está em produção fica."""
    p = processos.ler(nome)
    if p.get("publicado"):
        raise NaoPode("The process is in production. Take it out of production first.")
    if execucao.a_serio_por_acabar(nome):
        raise NaoPode("There are real requests of this process still open. Finish or stop them first.")
    for tipo, nomes in (p.get("criados") or {}).items():
        for n in nomes:
            comp = ciclo.Componente(tipo, n)
            if comp.existe and comp.processo == nome and not comp.em_producao and comp.estado() != ciclo.RETIRADO:
                comp.retirar("portal", f"the process {nome} was deleted")
    execucao.apagar_de(nome)
    processos.apagar(nome)


def _mudados(p: dict[str, Any]) -> list[ciclo.Componente]:
    """Os agentes do processo com uma versão nova por aprovar, e as skills que lhes estão a juntar."""
    agentes = [c for c in processos.usados(p) if c.tipo == ciclo.AGENTE]
    skills = [ciclo.Componente(ciclo.SKILL, s) for a in agentes for s in a.skills_ligadas()]
    return [c for c in dict.fromkeys([*agentes, *skills]) if c.existe and c.em_teste]


# --- avisos no portal -------------------------------------------------------------------
def pendentes() -> list[dict[str, str]]:
    """O que cada processo aceite está à espera de alguém, para o menu Pending."""
    out = []
    for resumo in processos.listar():
        if resumo["estado"] not in (processos.ALTERADA, processos.REQUISITOS, processos.TESTE, processos.PRODUCAO):
            continue
        p = processos.ler(resumo["nome"])

        def junta(detalhe: str, responsavel: str, como: str, desde: str = "") -> None:
            out.append({"tipo": "processo", "detalhe": detalhe, "area": p["area"], "responsavel": responsavel,
                        "como": como, "desde": desde or p["aceite"]["em"], "de": p["titulo"],
                        "ligacao": f"#processos/{p['nome']}"})

        if resumo["estado"] in (processos.TESTE, processos.PRODUCAO):
            for r in processos.requisitos(p):
                if r["tipo"] == processos.AGENTE and r["responsavel"] == processos.DONO:
                    junta(r["detalhe"], processos.DONO, "The area's main agent gets its steps for now. Choose who does them, in the chat.")
            falta = execucao.falta_testar(p)
            if resumo["estado"] == processos.PRODUCAO:
                mudados = [c.nome for c in _mudados(p)]
                if mudados and falta:
                    junta(f"Changed and used by this process in production: {', '.join(mudados)}", processos.DONO,
                          f"The approved version keeps working. Before the new one is approved, pass the test cases again: {falta}")
            elif not falta:
                for a in aprovacoes(p["nome"])["areas"]:
                    if not a["aprovada"]:
                        junta(f"Approve for {a['area']}: " + (", ".join(c["nome"] for c in a["componentes"]) or "the process"),
                              f"Approver of {a['area']}", "The process goes to production when every area has approved.")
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

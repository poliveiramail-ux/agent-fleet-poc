"""Processos: um conjunto de agentes e skills que seguem uma sequência definida.

A proposta é escrita pelo assistente de processos (fleet/arquiteto.py) e validada e
guardada aqui. Nada daqui cria agentes ou skills: isso só acontece quando uma pessoa aceita
a proposta (fleet/construcao.py).

Estados (calculados em estado()):
  proposta    ainda não foi aceite; nada foi criado.
  alterada    foi aceite, mas mudou depois: tem de ser aceite outra vez.
  requisitos  os agentes e skills novos existem em rascunho; o processo inteiro espera
              pelos requisitos.
  teste       tinha tudo; os agentes e skills correm em teste.
  producao    as áreas aprovaram o que é novo: recebe pedidos a sério.

O que foi aprovado fica copiado em "publicado", e é essa cópia que recebe os pedidos: se a proposta mudar
depois, a versão aprovada continua a servir até as áreas aprovarem a nova.

Cada processo fica em processos/<nome>.json: o que foi proposto e a conversa. O que
depende do estado da plataforma (se um agente já existe, se a área tem aprovador, que
ferramentas faltam) não fica gravado: é calculado em para_portal(), para estar sempre certo.

Um passo é de um de três tipos:
  agente    um agente (ou um skill dele) faz o trabalho;
  sistema   um agente lê ou altera um sistema externo, com uma ferramenta;
  pessoa    alguém valida, autoriza, ou faz uma tarefa e confirma.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from . import aprovadores, areas, cartoes, catalogo, ciclo, permissoes, recursos
from .config import AGENT_NAME_PATTERN, SKILL_NAME_PATTERN
from .paths import home
from .texto import normalize

TIPO_AGENTE, TIPO_SISTEMA, TIPO_PESSOA = "agente", "sistema", "pessoa"
TIPOS = (TIPO_AGENTE, TIPO_SISTEMA, TIPO_PESSOA)
PROPOSTA, ALTERADA, REQUISITOS, TESTE, PRODUCAO = "proposta", "alterada", "requisitos", "teste", "producao"
# O que fica com o processo quando a proposta muda: quem a aceitou, o que se criou e o que já se respondeu.
DA_CONSTRUCAO = ("aceite", "criados", "respostas", "verificacoes", "em_teste", "aprovacoes", "publicado")
ABERTO, CONFIRMADO, RECUSADO = "aberto", "confirmado", "recusado"
NOME = re.compile(r"^[a-z0-9][a-z0-9_]{0,60}$")
MAX_CONVERSA = 200  # mensagens guardadas por processo


# --- ficheiros ----------------------------------------------------------------
def pasta() -> Path:
    return home() / "processos"


def nome_de(titulo: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", normalize(titulo)).strip("_")[:60].strip("_")


def _ficheiro(nome: str) -> Path:
    if not NOME.match(nome or ""):
        raise LookupError(f"There is no process '{nome}'.")
    return pasta() / f"{nome}.json"


def existe(nome: str) -> bool:
    try:
        return _ficheiro(nome).is_file()
    except LookupError:
        return False


def ler(nome: str) -> dict[str, Any]:
    try:
        return json.loads(_ficheiro(nome).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LookupError(f"There is no process '{nome}'.") from None


def gravar(processo: dict[str, Any]) -> None:
    destino = _ficheiro(processo["nome"])
    destino.parent.mkdir(parents=True, exist_ok=True)
    temporario = destino.with_suffix(".json.tmp")
    temporario.write_text(json.dumps(processo, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporario.replace(destino)


def resumo_de(dados: Any) -> str:
    return hashlib.sha256(json.dumps(dados, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:12]


def assinatura(p: dict[str, Any]) -> str:
    """Muda quando muda o que a pessoa aceitou: os passos e o que se cria. Os prazos e o que acontece numa
    recusa são requisitos: preenchem-se depois de aceitar."""
    return resumo_de([
        p["area"], [{k: v for k, v in x.items() if k not in ("prazo", "se_recusar")} for x in p["passos"]],
        [[a["nome"], a["descricao"], a.get("capacidades") or [], *([a["exemplos"]] if a.get("exemplos") else [])] for a in p["agentes"]], p["skills"],
    ])


def estado(p: dict[str, Any]) -> str:
    if not p.get("aceite"):
        return PROPOSTA
    if p["aceite"]["assinatura"] != assinatura(p):
        return ALTERADA
    if not p.get("em_teste"):
        return REQUISITOS
    pub = p.get("publicado") or {}
    # Cada passagem a teste pede uma aprovação nova; mudar um prazo também, mas sem repetir os testes.
    return PRODUCAO if pub.get("em_teste") == p["em_teste"] and pub["passos"] == p["passos"] else TESTE


def _nomes_usados(passos: list[dict[str, Any]]) -> dict[str, list[str]]:
    dos_agentes = [x for x in passos if x["tipo"] != TIPO_PESSOA]
    return {ciclo.AGENTE: list(dict.fromkeys(x["quem"] for x in dos_agentes)),
            ciclo.SKILL: list(dict.fromkeys(x["skill"] for x in dos_agentes if x["skill"]))}


def usados(p: dict[str, Any]) -> list[ciclo.Componente]:
    """Os agentes e skills que fazem os passos do processo, novos ou não."""
    return [c for tipo, nomes in _nomes_usados(p["passos"]).items() for n in nomes if (c := ciclo.Componente(tipo, n)).existe]


def versoes(p: dict[str, Any]) -> str:
    """Muda quando muda algum agente que faz os passos, ou uma skill dele. Um teste só vale para estas versões."""
    from .plataforma import copia_atual

    return resumo_de({c.nome: copia_atual(c)["assinatura"] for c in usados(p) if c.tipo == ciclo.AGENTE})


def em_producao_com(comp: ciclo.Componente) -> list[dict[str, Any]]:
    """Os processos em produção que dependem deste agente ou skill, também através do agente que usa a skill."""
    alvos = {comp.nome} if comp.tipo == ciclo.AGENTE else set(ciclo.agentes_que_usam(comp.nome))
    out = []
    for r in listar():
        if r["em_producao"] and alvos & set(_nomes_usados((p := ler(r["nome"]))["publicado"]["passos"])[ciclo.AGENTE]):
            out.append(p)
    return out


def listar() -> list[dict[str, Any]]:
    """Resumo de cada processo, do alterado há menos tempo para o mais antigo."""
    out = []
    for f in pasta().glob("*.json") if pasta().is_dir() else []:
        p = json.loads(f.read_text(encoding="utf-8"))
        out.append({
            **{k: p.get(k, "") for k in ("nome", "titulo", "descricao", "area", "alterado")},
            "estado": estado(p),
            "em_producao": bool(p.get("publicado")),
            "passos": len(p["passos"]),
            "areas": list(dict.fromkeys(x["area"] for x in p["passos"])),
        })
    return sorted(out, key=lambda p: p["alterado"], reverse=True)


def apagar(nome: str) -> None:
    ler(nome)
    _ficheiro(nome).unlink()


def juntar_conversa(nome: str, mensagens: list[dict[str, str]]) -> None:
    p = ler(nome)
    p["conversa"] = [*p.get("conversa", []), *mensagens][-MAX_CONVERSA:]
    gravar(p)


# --- validação ----------------------------------------------------------------
def _agente(nome: str) -> ciclo.Componente | None:
    c = ciclo.Componente(ciclo.AGENTE, nome)
    return c if AGENT_NAME_PATTERN.match(nome or "") and c.existe else None


def que_usam(tipo: str, nome: str) -> list[dict[str, Any]]:
    """Os processos aceites que contam com este agente ou skill, e em que passos. Para avisar antes de o retirar."""
    campo = "quem" if tipo == ciclo.AGENTE else "skill"
    out = []
    for r in listar():
        if r["estado"] == PROPOSTA:
            continue
        p = ler(r["nome"])
        numeros = {x["numero"] for x in [*p["passos"], *(p.get("publicado") or {}).get("passos", [])]
                   if x["tipo"] != TIPO_PESSOA and x[campo] == nome}
        if numeros:
            out.append({"nome": r["nome"], "titulo": r["titulo"], "passos": sorted(numeros), "em_producao": r["em_producao"]})
    return out


def publicados(area: str = "") -> list[dict[str, str]]:
    """Os processos em produção (de uma área), como o agente principal da área dona os apresenta."""
    out = []
    for r in listar():
        if r["em_producao"]:
            pub = ler(r["nome"])["publicado"]
            if not area or areas.mesma_area(pub["area"], area):
                out.append({"nome": r["nome"], **{k: pub[k] for k in ("titulo", "descricao", "area")}})
    return sorted(out, key=lambda p: p["nome"])


def _niveis(passos: list[dict[str, Any]]) -> dict[int, int] | None:
    """Profundidade de cada passo (0 = início), ou None se a sequência tiver um ciclo."""
    niveis: dict[int, int] = {}
    por_resolver = {p["numero"]: p["depois_de"] for p in passos}
    while por_resolver:
        prontos = [n for n, antes in por_resolver.items() if all(a in niveis for a in antes)]
        if not prontos:
            return None
        for n in prontos:
            niveis[n] = 1 + max((niveis[a] for a in por_resolver.pop(n)), default=-1)
    return niveis


def _canonica(area: str) -> str:
    """Nome da área como está na Sheet de aprovadores; se lá não estiver, o que foi escrito."""
    try:
        r = aprovadores.da_area(area)
    except Exception:  # noqa: BLE001
        r = None
    return r["area"] if r else area.strip()


def _ferramentas_por_agente(passos: list[dict[str, Any]]) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {}
    for p in passos:
        if p["tipo"] == TIPO_PESSOA:
            continue
        lista = out.setdefault(p["quem"], [])
        lista += [f for f in p["ferramentas"] if f not in lista]
    return out


def proprios(processo: dict[str, Any], tipo: str) -> set[str]:
    """Os agentes ou skills que este processo já criou: para ele, continuam a ser os "novos"."""
    return set((processo.get("criados") or {}).get(tipo) or {})


def _tem(comp: ciclo.Componente, sem: str = "") -> set[tuple[str, str]]:
    """As ferramentas que um agente já tem, dele ou de uma skill que não esteja retirada (menos a skill `sem`)."""
    skills = [ciclo.Componente(ciclo.SKILL, s) for s in comp.skills_ligadas() if s != sem]
    todas = [*comp.ferramentas, *(f for s in skills if s.existe and s.estado() != ciclo.RETIRADO for f in s.ferramentas)]
    return {(f.get("tipo", ""), f.get("fonte") or "") for f in todas}


def ferramentas_que_faltam(comp: ciclo.Componente, passo: dict[str, Any], sem: str = "") -> list[dict[str, str]]:
    """As do passo que um agente existente não tem."""
    tem = _tem(comp, sem)
    return [f for f in passo["ferramentas"] if (f["tipo"], f.get("fonte") or "") not in tem
            and f["tipo"] != "agentes_chamar"]


def validar(proposta: dict[str, Any], anterior: dict[str, Any] | None = None) -> list[str]:
    """O que o assistente tem de corrigir antes de a proposta poder ser guardada.

    anterior: o processo já guardado, se houver; o que ele criou pode continuar na proposta.
    """
    erros: list[str] = []
    agentes_dele = proprios(anterior or proposta, ciclo.AGENTE)
    skills_dele = proprios(anterior or proposta, ciclo.SKILL)
    passos = proposta["passos"]
    if not nome_de(proposta["titulo"]):
        erros.append("The process needs a title.")
    if not proposta["area"]:
        erros.append("The area that owns the process is missing.")
    if not passos:
        return [*erros, "The process has no steps."]

    numeros = [p["numero"] for p in passos]
    if len(set(numeros)) != len(numeros):
        erros.append("Two steps have the same number.")
    for p in passos:
        onde = f"Step {p['numero']}"
        for ref in [*p["depois_de"], *([p["se_recusar_volta_a"]] if p["se_recusar_volta_a"] else [])]:
            if ref not in numeros:
                erros.append(f"{onde} points to step {ref}, which does not exist.")
        if not p["titulo"] or not p["area"]:
            erros.append(f"{onde} needs a title and an area.")
        if p["tipo"] not in TIPOS:
            erros.append(f"{onde}: the type must be one of {', '.join(TIPOS)}.")
        if not p["quem"]:
            erros.append(f"{onde}: say who does it (the agent's name or, for a person, their role).")
        if p["tipo"] == TIPO_SISTEMA and not (p["sistema"] and p["ferramentas"]):
            erros.append(f"{onde}: an external system step needs the system and at least one tool.")
        if p["tipo"] != TIPO_PESSOA and p["se_recusar_volta_a"]:
            erros.append(f"{onde}: only a person can refuse.")
        for f in p["ferramentas"]:
            if f["tipo"] in catalogo.CATALOGO:
                erros += [f"{onde}: {e}" for e in catalogo.validar(f)]
                if f["tipo"] == "perguntar_esperar":
                    erros.append(f"{onde}: 'perguntar_esperar' is not for a process. Who has to authorise, answer or do something is a step of its own.")
            elif not f.get("descricao"):
                erros.append(f"{onde}: the tool '{f['tipo']}' is not in the catalogue; describe what it should do.")
    if len(set(numeros)) == len(numeros) and all(r in numeros for p in passos for r in p["depois_de"]):
        if _niveis(passos) is None:
            erros.append("The steps go round in a circle. Use se_recusar_volta_a for going back after a refusal.")

    novos = {a["nome"]: a for a in proposta["agentes"]}
    usados: dict[str, set[str]] = {}
    for p in passos:
        if p["tipo"] != TIPO_PESSOA and p["quem"]:
            usados.setdefault(p["quem"], set()).add(p["area"])
    if len(novos) != len(proposta["agentes"]):
        erros.append("Two new agents have the same name.")
    for nome, a in novos.items():
        if not AGENT_NAME_PATTERN.match(nome):
            erros.append(f"The agent name '{nome}' can only have lowercase letters, digits and _.")
        elif nome.startswith(areas.PREFIXO):
            erros.append(f"{nome}: the platform creates the area main agents on its own; leave them out.")
        elif nome not in agentes_dele and _agente(nome):
            erros.append(f"An agent '{nome}' already exists: use it (leave it out of agentes) or pick another name.")
        if not a["descricao"]:
            erros.append(f"{nome}: say in one sentence what the agent does.")
        if not a["capacidades"]:
            erros.append(f"{nome}: list what it is able to do (capacidades).")
        if not a["porque_novo"]:
            erros.append(f"{nome}: compare it with the cards of the existing agents and say why none can do this (porque_novo).")
        if a["mais_parecido"] and not _agente(a["mais_parecido"]):
            erros.append(f"{nome}: mais_parecido must be an agent that exists, or empty.")
        if nome not in usados:
            erros.append(f"No step uses the new agent {nome}.")
    for nome, areas_do_agente in usados.items():
        atual = _agente(nome)
        if nome in novos and nome in agentes_dele:
            atual = None  # foi este processo que o criou: segue o que a proposta disser
        if atual is None and nome not in novos:
            erros.append(f"The agent '{nome}' does not exist. Add it to agentes or use an existing one.")
        elif atual is not None and areas.encaminha(atual):
            erros.append(f"{nome} is a main agent or a reception: it only routes. Use a specialist for the step.")
        elif atual is not None and atual.estado() == ciclo.RETIRADO:
            erros.append(f"{nome} was retired from production. Use another agent or a new one with another name.")
        elif atual is not None and atual.area and any(not areas.mesma_area(x, atual.area) for x in areas_do_agente):
            erros.append(f"{nome} belongs to the area {atual.area}: its steps must be in that area.")
        elif len(areas_do_agente) > 1:
            erros.append(f"{nome} appears in several areas ({', '.join(sorted(areas_do_agente))}). An agent has one area.")

    for s in proposta["skills"]:
        if not SKILL_NAME_PATTERN.match(s["nome"]):
            erros.append(f"The skill name '{s['nome']}' can only have lowercase letters, digits and -.")
        elif s["nome"] not in skills_dele and ciclo.Componente(ciclo.SKILL, s["nome"]).existe:
            erros.append(f"A skill '{s['nome']}' already exists. Leave it out of skills, or pick another name.")
        if s["agente"] not in usados:
            erros.append(f"The skill {s['nome']} is taught to '{s['agente']}', which no step uses.")
    nomes_skills = {s["nome"] for s in proposta["skills"]}
    for p in passos:
        if p["skill"] and p["skill"] not in nomes_skills and not ciclo.Componente(ciclo.SKILL, p["skill"]).existe:
            erros.append(f"Step {p['numero']} uses the skill '{p['skill']}', which does not exist. Add it to skills.")

        # Um agente que já existe não é alterado pelo processo: o que lhe falta vem numa skill nova.
        existente = _agente(p["quem"]) if p["tipo"] != TIPO_PESSOA and p["quem"] not in novos else None
        if existente and p["skill"] not in nomes_skills and (falta := ferramentas_que_faltam(existente, p)):
            erros.append(
                f"Step {p['numero']}: {p['quem']} already exists and doesn't have {', '.join(f['tipo'] for f in falta)}. "
                "Teach it a new skill that uses it: add the skill to skills and put its name in the step.")
    for s in proposta["skills"]:
        if not any(p["skill"] == s["nome"] and p["quem"] == s["agente"] for p in passos):
            erros.append(f"No step of {s['agente']} uses the skill {s['nome']}.")

    # Cada recurso tem um só dono. Os emails não contam: vários passos podem enviar da mesma caixa.
    de_quem: dict[str, str] = {}
    for nome, ferramentas in _ferramentas_por_agente(passos).items():
        diretas = [f for f in ferramentas if f["tipo"] in catalogo.CATALOGO and not f["tipo"].startswith("email_")]
        erros += recursos.verificar(nome, diretas, False)[0]
        for fonte in sorted(catalogo.fontes_usadas(diretas)):
            outro = de_quem.setdefault(fonte, nome)
            if outro != nome:
                erros.append(f"{outro} and {nome} both touch the source '{fonte}'. Only one can own it.")
    return erros


# --- guardar ------------------------------------------------------------------
def guardar(proposta: dict[str, Any], nome: str = "", alteracao: str = "") -> dict[str, Any]:
    """Guarda a proposta (já validada). Com `nome`, substitui a desse processo e mantém o histórico."""
    agora = ciclo.agora()
    if nome:
        anterior = ler(nome)
    else:
        nome = nome_de(proposta["titulo"])
        if existe(nome):
            raise FileExistsError(nome)
        anterior = {"criado": agora, "historico": [], "conversa": []}
    novo = {
        **proposta, "nome": nome, **{k: anterior[k] for k in (*DA_CONSTRUCAO, "recusado") if k in anterior},
        "criado": anterior["criado"], "alterado": agora,
        "historico": [*anterior["historico"], {"em": agora, "detalhe": alteracao.strip() or "saved"}],
        "conversa": anterior.get("conversa", []),
    }
    gravar(novo)
    return novo


def com_areas_canonicas(proposta: dict[str, Any]) -> dict[str, Any]:
    return {**proposta, "area": _canonica(proposta["area"]),
            "passos": [{**p, "area": _canonica(p["area"])} for p in proposta["passos"]]}


# --- o que se mostra ------------------------------------------------------------
def referencias(processo: dict[str, Any]) -> dict[str, list[str]]:
    """As referências com que cada agente novo nasce: os agentes dos passos que se seguem aos seus.

    Um passo de uma pessoa não tem agente, por isso segue-se para o passo depois dele.
    """
    passos = {p["numero"]: p for p in processo["passos"]}
    seguintes = {n: [q["numero"] for q in processo["passos"] if n in q["depois_de"]] for n in passos}

    def agentes_depois(n: int) -> list[str]:
        out: list[str] = []
        for s in seguintes[n]:
            out += agentes_depois(s) if passos[s]["tipo"] == TIPO_PESSOA else [passos[s]["quem"]]
        return out

    out = {}
    for a in processo["agentes"]:
        proximos = [x for n, p in passos.items() if p["tipo"] != TIPO_PESSOA and p["quem"] == a["nome"]
                    for x in agentes_depois(n) if x != a["nome"]]
        out[a["nome"]] = list(dict.fromkeys(proximos))
    return out


def fontes_dos_novos(processo: dict[str, Any]) -> dict[str, list[int]]:
    """Fontes de dados em que os agentes e skills novos vão mexer, e em que passos."""
    novos = {a["nome"] for a in processo["agentes"]}
    skills = {s["nome"] for s in processo["skills"]}
    out: dict[str, list[int]] = {}
    for p in processo["passos"]:
        if p["tipo"] == TIPO_PESSOA or not (p["quem"] in novos or p["skill"] in skills):
            continue
        for fonte in sorted(catalogo.fontes_usadas([f for f in p["ferramentas"] if f["tipo"] in catalogo.CATALOGO])):
            out.setdefault(fonte, []).append(p["numero"])
    return out


def parecidos(processo: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Por cada agente novo, os existentes com um cartão A2A parecido: para não criar um repetido.

    Junta o que o assistente considerou mais próximo aos que têm palavras em comum no cartão.
    """
    dele = proprios(processo, ciclo.AGENTE)
    existentes = {c["nome"]: c for c in cartoes.gerados() if c["nome"] not in dele}
    out = {}
    for a in processo["agentes"]:
        novo = {"descricao": a["descricao"], "capacidades": a.get("capacidades") or [],
                "skills": [{**s, "capacidades": []} for s in processo["skills"] if s["agente"] == a["nome"]]}
        nomes = dict.fromkeys([a.get("mais_parecido", ""), *cartoes.parecidos(novo, list(existentes.values()))])
        lista = [{"nome": n, "capacidades": existentes[n]["capacidades"]}
                 for n in nomes if n in existentes and n != a["nome"]]
        if lista:
            out[a["nome"]] = lista
    return out


def _areas(processo: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    """Áreas do processo, com o que falta em cada uma; e o erro, se a lista não se conseguir ler."""
    erro = ""
    try:
        lista = {normalize(a["area"]).strip(): a for a in aprovadores.areas()}
    except Exception as e:  # noqa: BLE001
        lista, erro = None, str(e) or type(e).__name__
    com_agentes = {p["area"] for p in processo["passos"] if p["tipo"] != TIPO_PESSOA}
    out = []
    for nome in dict.fromkeys(p["area"] for p in processo["passos"]):
        linha = (lista or {}).get(normalize(nome).strip())
        out.append({
            "area": nome,
            "nova": None if lista is None else linha is None,
            "aprovador": (linha or {}).get("aprovador", ""),
            "principal_novo": areas.nome_principal(nome)
            if nome in com_agentes and areas.principal_da_area(nome) is None else "",
        })
    return out, erro


# Tipos de requisito. Os da plataforma fecham-se sozinhos quando ela vê que já estão resolvidos;
# os outros são respondidos por uma pessoa, no processo.
AREA, FERRAMENTA, PERMISSAO, FONTE, AGENTE = "area", "ferramenta", "permissao", "fonte", "agente"
DEFINICAO, CASOS, OUTRO = "definicao", "casos", "outro"
DONO = "Process owner"


def requisitos(processo: dict[str, Any], lista_areas: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """O que tem de estar disponível e definido antes de o processo poder passar a teste.

    Os que já não faltam desaparecem, menos os que alguém confirmou: esses ficam com quem e quando.
    """
    if lista_areas is None:
        lista_areas = _areas(processo)[0]
    respostas = processo.get("respostas") or {}
    out: dict[str, dict[str, Any]] = {}

    def junta(tipo: str, detalhe: str, passos: list[int], responsavel: str, como: str = "", chave: str = "") -> None:
        id_ = resumo_de([tipo, chave or detalhe, responsavel])
        if id_ in out:
            out[id_]["passos"] = sorted({*out[id_]["passos"], *passos})
            return
        r = respostas.get(id_) or {}
        out[id_] = {"id": id_, "tipo": tipo, "detalhe": detalhe, "passos": sorted(passos), "responsavel": responsavel,
                    "como": como, "estado": r.get("estado", ABERTO),
                    **{k: r.get(k, "") for k in ("por", "em", "nota")}}

    for a in lista_areas:
        nums = [p["numero"] for p in processo["passos"] if p["area"] == a["area"]]
        if a["nova"]:
            junta(AREA, f"Area {a['area']} in the approvers Sheet, with an approver", nums, "Platform administrators",
                  "Add it to the Areas tab of the approvers Sheet.")
        elif a["nova"] is None:
            junta(AREA, "The list of areas and approvers", nums, "Platform administrators",
                  "The approvers Sheet could not be read: see Administration.")
        elif not a["aprovador"]:
            junta(AREA, f"Approver for the area {a['area']}", nums, "Platform administrators",
                  "Write the name in the Areas tab of the approvers Sheet.")
    dele = proprios(processo, ciclo.AGENTE)
    novos = {a["nome"] for a in processo["agentes"]}
    for p in processo["passos"]:
        n = [p["numero"]]
        for f in p["ferramentas"]:
            if f["tipo"] not in catalogo.CATALOGO:
                junta(FERRAMENTA, f"Tool {f['tipo']}: {f['descricao']}", n, "Technical team", "Add it to the catalogue.",
                      chave=f["tipo"])
        if p["tipo"] == TIPO_SISTEMA and any(f["tipo"] not in catalogo.CATALOGO for f in p["ferramentas"]):
            junta(OUTRO, f"Access to {p['sistema']}" + (f" ({p['acesso']})" if p["acesso"] else ""), n,
                  f"Owner of {p['sistema']}", "Give only this access. Passwords and keys go to the technical team, never here.")
        conhecidas = [f for f in p["ferramentas"] if f["tipo"] in catalogo.CATALOGO]
        for f in permissoes.em_falta(p["area"], conhecidas):
            junta(PERMISSAO, f"Permission to use {f['tipo']}" + (f" on {f['fonte']}" if f["fonte"] else ""), n,
                  f"Approver of {p['area']}", "Confirm it in the Ferramentas tab of the approvers Sheet.")
        if p["tipo"] == TIPO_PESSOA:
            falta = [t for t, v in (("the deadline", p["prazo"]), ("what happens if refused or not answered", p["se_recusar"])) if not v]
            if falta:
                junta(DEFINICAO, "Define " + " and ".join(falta), n, DONO, chave=str(p["numero"]))
        else:
            atual = _agente(p["quem"])
            if atual is None and p["quem"] not in novos:
                junta(AGENTE, f"The agent {p['quem']} no longer exists", n, DONO, "Choose who does this step, in the chat.")
            elif atual is not None and atual.estado() == ciclo.RETIRADO and p["quem"] not in novos:
                junta(AGENTE, f"The agent {p['quem']} was retired", n, DONO, "Choose who does this step, in the chat.")
            elif atual is not None and (p["quem"] not in novos or p["quem"] in dele):
                for x in atual.pendencias():
                    if x.get("tipo") != PENDENCIA:
                        junta(AGENTE, f"{p['quem']}: {x.get('detalhe') or x.get('tipo')}", n, "See Pending")
    for fonte, nums in fontes_dos_novos(processo).items():
        v = (processo.get("verificacoes") or {}).get(fonte)
        if not (v or {}).get("ok"):
            junta(FONTE, f"Access to the data source {fonte}" + (f": {v['erro']}" if v else ""), nums, "Technical team",
                  "The platform tries to open it by itself." if not v else
                  "Share it with the platform's Google account, then use Check now.", chave=fonte)
    for r in processo["requisitos"]:
        junta(OUTRO, r["detalhe"], r["passos"], r["responsavel"])
    casos = {c["tipo"] for c in processo.get("casos_de_teste") or []}
    if not casos:
        junta(CASOS, "Test cases for the whole process, with the expected result", [], DONO, "Ask for them in the chat.")
    elif any(p["tipo"] == TIPO_PESSOA for p in processo["passos"]) and not {"recusa", "sem_resposta"} <= casos:
        junta(CASOS, "Test cases with a refusal and with someone who doesn't answer", [], DONO, "Ask for them in the chat.")
    return list(out.values())


# A pendência com que nasce tudo o que o processo cria: ninguém entra em teste antes do processo inteiro.
PENDENCIA = "processo"


def para_portal(nome: str) -> dict[str, Any]:
    """O processo com o estado atual da plataforma: o que já existe, o que é novo e o que falta."""
    p = ler(nome)
    novos = {a["nome"] for a in p["agentes"]}
    skills_novos = {s["nome"] for s in p["skills"]}
    niveis = _niveis(p["passos"]) or {}

    def situacao(passo: dict[str, Any]) -> dict[str, Any]:
        if passo["tipo"] == TIPO_PESSOA:
            return {}
        atual = _agente(passo["quem"])
        if passo["quem"] in novos:
            return {"agente": "novo", **({"estado": atual.estado()} if atual else {})}
        if atual is None:
            # Existia quando foi proposto e entretanto foi apagado: também tem de se ver.
            return {"agente": "desapareceu"}
        muda = any(ferramentas_que_faltam(atual, x) or x["skill"] in skills_novos for x in p["passos"]
                   if x["quem"] == passo["quem"])
        return {"agente": "muda" if muda else "existe", "estado": atual.estado()}

    lista_areas, erro = _areas(p)
    lista = requisitos(p, lista_areas)
    return {
        **p,
        "estado": estado(p),
        "publicado": {k: v for k, v in (p.get("publicado") or {}).items() if k in ("em", "por")} or None,
        "existem": [n for n in [*(a["nome"] for a in p["agentes"]), *skills_novos]
                    if n in proprios(p, ciclo.AGENTE) | proprios(p, ciclo.SKILL)],
        "casos_de_teste": p.get("casos_de_teste") or [],
        "passos": [{**x, "nivel": niveis.get(x["numero"], 0), "situacao": situacao(x),
                    "skill_novo": x["skill"] in skills_novos,
                    "ferramentas": [{**f, "existe": f["tipo"] in catalogo.CATALOGO} for f in x["ferramentas"]]}
                   for x in p["passos"]],
        "areas": lista_areas,
        "erro_areas": erro,
        "referencias": referencias(p),
        "parecidos": parecidos(p),
        "requisitos": lista,
        "em_falta": sum(1 for r in lista if r["estado"] != CONFIRMADO),
    }

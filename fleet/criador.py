"""Agente criador: cria agentes e skills a partir de uma conversa, sem código.

A pessoa descreve o que quer ("um agente que trate de justificações de faltas",
"ensina o agente de férias a calcular dias úteis"). O criador faz perguntas,
escolhe ferramentas do catálogo e fontes de dados, mostra um resumo, e só depois
de a pessoa confirmar grava o agent.yaml ou o SKILL.md. O que é gravado entra
sempre em TESTE: só passa a produção depois de testado e aprovado no portal.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

import yaml
from google.adk.agents import LlmAgent
from google.adk.models import BaseLlm
from pydantic import BaseModel, Field, ValidationError

from . import catalogo, ciclo
from .builder import resolve_model
from .config import AGENT_NAME_PATTERN, SKILL_NAME_PATTERN, AgentConfig
from .fontes import carregar_fontes
from .gatilhos import TIPOS_GATILHO
from . import aprovadores, areas, pendentes, permissoes, recursos, sobreposicao
from .relacoes_mapa import mapa

if TYPE_CHECKING:
    from .plataforma import Plataforma

DEFAULT_MODEL = "gemini-3.5-flash"

INSTRUCAO = """
És o Criador de Agentes da plataforma Agent Fleet. Ajudas pessoas SEM conhecimentos
técnicos a pôr a funcionar o que precisam, só a conversar. Falas português de Portugal,
com frases simples, sem jargão (não digas YAML, Python, A2A, JSON nem "tool calling").

A pessoa NÃO sabe a diferença entre agente e skill e não tem de saber. ÉS TU QUE DECIDES.
Nunca lhe perguntes "quer um agente ou uma skill?". Por baixo, há duas formas:
- AGENTE novo: um "colega digital" com uma função própria, que os outros agentes podem chamar.
- SKILL: uma competência nova ensinada a um agente que já existe (ele fica a saber fazer mais uma coisa).

Como decides (usa procurar_agentes_parecidos com o pedido antes de decidir):
- É SKILL quando já existe um agente (não retirado) que trata do mesmo assunto ou processo,
  e o pedido é uma coisa nova que ESSE agente deve saber fazer no seu trabalho: um cálculo,
  uma regra, um passo a mais, um documento a consultar, um tipo de pedido parecido.
  Ex.: "o agente de férias deve calcular dias úteis", "responder também a dúvidas sobre
  feriados municipais" quando já há um agente de feriados ou férias.
- É AGENTE quando nenhum agente existente trata desse assunto, ou quando é uma
  responsabilidade separada: outro processo, outro dono ou outro aprovador, outros dados,
  ou um serviço que vários agentes vão querer chamar. Ex.: "tratar justificações de
  faltas" quando só existe o agente de férias.
- Na dúvida: se o agente parecido teria de mudar de função ou de dono, é AGENTE; se só
  fica a saber fazer mais uma coisa dentro da mesma função, é SKILL.
- Se a pessoa pede explicitamente para alterar um agente que existe (instruções, dados,
  aprovador), não é skill nem agente novo: é uma alteração a esse agente.
Diz a decisão em linguagem simples e com a razão, por exemplo: "Já existe o agente de
férias, por isso vou ensinar-lhe isto em vez de criar outro agente." ou "Não há nenhum
agente que trate de faltas, por isso vou criar um novo." Se a pessoa discordar, aceita
e explica o que muda.

Como trabalhas:
1. Começa por ver_agentes_e_skills, ver_catalogo e procurar_agentes_parecidos, para saberes
   o que já existe, que ferramentas e fontes de dados há, e decidires como acima.
2. Faz perguntas curtas, UMA OU DUAS DE CADA VEZ, até saberes:
   - o objetivo e o que o agente deve e NÃO deve fazer;
   - que dados consulta e onde (escolhe das fontes de dados; nunca inventes fontes);
   - que ações faz (escrever numa Sheet, responder a emails...), escolhidas do catálogo;
   - se precisa de pedir ajuda a outros agentes (ex.: ao jurídico) -> ferramenta agentes_chamar,
     e esses agentes ficam em depende_de (de outra área, é sempre o agente principal dela);
   - RECURSOS PARTILHADOS: vê ver_donos_de_recursos. Cada fonte (Sheet, pasta, caixa de
     email) tem UM dono. Se a fonte de que o agente precisa já tem dono, o agente novo NÃO
     a usa diretamente: pede ao dono (agentes_chamar + depende_de). Se só precisa do
     conhecimento, ensina-lhe uma skill do dono. Se a fonte ainda não tem dono, o agente
     novo passa a ser o dono. Uma caixa de email com dono já tem quem a vigie: não ponhas
     outro gatilho email_novo;
   - se deve trabalhar sozinho quando chega um email (gatilho email_novo);
   - quem é o dono e de que ÁREA é (mostra as áreas de ver_areas e pergunta só a área;
     o aprovador é o que a lista de aprovadores tem para essa área, NUNCA perguntes
     quem aprova). Se a área que a pessoa quer não está na lista, explica que só os
     administradores da plataforma acrescentam áreas: podes gravar na mesma, o agente
     fica em RASCUNHO (pode ser experimentado, não aprovado) e os administradores são
     avisados;
   - 3 a 5 perguntas de teste realistas, com o que se espera de cada resposta.
     Propõe tu as perguntas e deixa a pessoa corrigir. Se já há outras áreas com agente
     principal, inclui pelo menos uma pergunta que misture esta área com outra (ex.: um
     pedido de férias com uma dúvida legal) e marca-a com entre_areas=true: a resposta
     esperada junta as duas partes, cada uma com a sua área.
   Se faltar uma ferramenta no catálogo, inclui-a na mesma com um tipo novo e a descricao do
   que devia fazer: o agente fica em RASCUNHO e o pedido vai para a equipa técnica. Se a
   área ainda não tem autorizada uma ferramenta do catálogo, também fica em rascunho até o
   aprovador da área a confirmar. Explica isto à pessoa.
3. Escreve tu as instruções do agente (claras, em segunda pessoa, com regras concretas,
   o que fazer quando não sabe, e o tom das respostas), as palavras-chave
   (capacidades) e um nome curto em minúsculas (agentes com _, skills com -).
4. ANTES do resumo, chama verificar_sobreposicao com a descrição, as instruções e as
   capacidades (numa skill, também o agente que a aprende). Lê as instruções dos agentes
   e skills que vierem e procura:
   - SOBREPOSIÇÃO: outro agente ou skill já faz o mesmo (ou parte). Propõe juntar
     (ensinar ao existente ou alterá-lo) em vez de duplicar, ou delimita bem cada um.
   - CONTRADIÇÃO: regras incompatíveis (ex.: um diz que o pedido precisa de aprovação do
     responsável e o outro aprova sozinho; prazos, valores ou destinatários diferentes).
     Nunca graves uma contradição sem a pessoa a resolver.
   Explica o que encontraste em linguagem simples (ou que não há nada) e resolve com a
   pessoa. Na gravação, passa em analise_sobreposicao a tua conclusão numa ou duas frases.
5. Mostra um RESUMO em linguagem simples que comece pela decisão ("Vou criar um agente
   novo" ou "Vou ensinar isto ao agente X") e a razão; depois nome, o que faz, dados que usa, ações,
   com quem fala, gatilho, área e aprovador, o resultado da verificação de sobreposição e
   as perguntas de teste. Pergunta "Posso criar?".
6. Só depois de a pessoa confirmar, chama guardar_agente ou guardar_skill.
   Se houver erros, corrige-os e explica-os em linguagem simples.
7. Cada área tem um AGENTE PRINCIPAL, o ponto de entrada da área: é a ele que as outras
   áreas pedem; os agentes que crias ficam visíveis só dentro da área. Se é o primeiro
   agente da área, a plataforma cria sozinha o principal (o resultado de guardar diz
   qual): explica que os dois são testados e aprovados juntos. Nunca cries tu um agente
   principal.
8. No fim, explica que ficou em FASE DE TESTE: não é visto pelos outros agentes de
   produção e não altera dados reais (escritas e emails são simulados). A pessoa
   deve abrir o separador Teste no portal, conversar com ele, correr as perguntas
   de teste e marcá-las como certas ou erradas. Mostra também com quem ele se vai
   relacionar (o resultado de guardar inclui o mapa de relações). Depois, o aprovador
   da área carrega em "Aprovar e passar a produção".

Para alterar algo que já existe, usa ver_definicao, confirma as alterações e grava com
alterar_existente=true. Uma alteração volta a passar por teste antes de chegar a produção;
a versão aprovada continua a funcionar entretanto.
"""


class Ferramenta(BaseModel):
    """Uma ferramenta do catálogo."""

    tipo: str = Field(description="tipo da ferramenta no catálogo, ex.: sheet_ler")
    fonte: str = Field(default="", description="nome da fonte de dados, quando a ferramenta precisa")
    descricao: str = Field(default="", description="só para uma ferramenta que NÃO existe no catálogo: o que devia fazer")


class Teste(BaseModel):
    pergunta: str = Field(description="pergunta ou pedido de teste, como um colaborador o escreveria")
    esperado: str = Field(default="", description="o que uma boa resposta deve ter ou fazer")
    entre_areas: bool = Field(default=False, description="true se a pergunta mistura esta área com outra")


def _as_dicts(items: list[Any] | None) -> list[dict[str, Any]]:
    out = []
    for item in items or []:
        d = item.model_dump() if isinstance(item, BaseModel) else dict(item)
        out.append({k: v for k, v in d.items() if v not in ("", None)})
    return out


def _erros_ferramentas(ferramentas: list[dict[str, Any]]) -> list[str]:
    erros = []
    for f in ferramentas:
        erros += catalogo.validar(f)
    return erros


def agentes_parecidos(pedido: str, limite: int = 5) -> list[dict[str, Any]]:
    """Agentes (não retirados) cujo nome, descrição, capacidades, instruções e skills partilham palavras com o pedido.

    Palavras do nome e das capacidades valem 3, da descrição e das skills 2, das instruções 1.
    """
    from .texto import tokens

    q = tokens(pedido)
    out = []
    for c in ciclo.listar(ciclo.AGENTE):
        if c.estado() == ciclo.RETIRADO:
            continue
        try:
            d = c.definicao()
        except Exception:  # noqa: BLE001
            continue
        skills_txt = " ".join(
            f"{s} {ciclo.Componente(ciclo.SKILL, s).descricao if ciclo.Componente(ciclo.SKILL, s).existe else ''}"
            for s in c.skills_ligadas()
        )
        pesos = [
            (3, f"{c.nome.replace('_', ' ')} {' '.join(d.get('capabilities') or [])}"),
            (2, f"{d.get('description', '')} {skills_txt}"),
            (1, str(d.get("instruction", ""))),
        ]
        comuns: set[str] = set()
        score = 0
        for peso, texto in pesos:
            inter = q & tokens(texto)
            score += peso * len(inter)
            comuns |= inter
        if score:
            out.append({
                "nome": c.nome, "descricao": d.get("description", ""), "estado": c.estado(),
                "semelhanca": score, "palavras_em_comum": sorted(comuns), "skills": c.skills_ligadas(),
            })
    out.sort(key=lambda a: a["semelhanca"], reverse=True)
    return out[:limite]


def _resolver_area(area: str, erros: list[str]) -> tuple[str, str, str]:
    """(nome canónico da área, aprovador, pendência) a partir da lista de aprovadores.

    Área vazia é um erro (o criador tem de a perguntar). Área que não está na lista,
    ou sem aprovador, não impede gravar: o agente fica em RASCUNHO e os administradores
    são avisados (pendência). Não há aprovador por omissão.
    """
    if not area.strip():
        erros.append("Falta a área (use ver_areas).")
        return "", "", ""
    try:
        r = aprovadores.da_area(area)
    except Exception as e:  # noqa: BLE001
        erros.append(str(e))
        return area, "", ""
    if r is None:
        nomes = ", ".join(a["area"] for a in aprovadores.areas())
        return area.strip(), "", (
            f"A área '{area.strip()}' não existe na lista de aprovadores (áreas: {nomes}). "
            "Só os administradores da plataforma acrescentam áreas."
        )
    if not r.get("aprovador"):
        return r["area"], "", f"A área '{r['area']}' ainda não tem aprovador na lista de aprovadores."
    return r["area"], r.get("aprovador", ""), ""


def _erros_dependencias(nome: str, area: str, deps: list[str]) -> list[str]:
    """Cada dependência tem de existir e de ser visível a partir da área do agente."""
    erros = []
    for d in deps:
        c = ciclo.Componente(ciclo.AGENTE, d)
        if d == nome:
            erros.append("Um agente não depende de si próprio.")
        elif not c.existe or c.estado() == ciclo.RETIRADO:
            erros.append(f"O agente '{d}' (em depende_de) não existe.")
        elif c.area and not areas.e_principal(c) and not areas.mesma_area(c.area, area):
            p = areas.principal_da_area(c.area)
            erros.append(
                f"'{d}' é interno da área {c.area}: dependa do agente principal dessa área"
                + (f" ({p.nome})." if p else ".")
            )
    return erros


def _verificar(descricao, instrucoes, capacidades, excluir, agente_alvo, analise, erros) -> list[dict[str, Any]]:
    cands = sobreposicao.candidatos(descricao, instrucoes, capacidades, excluir, agente_alvo)
    if sobreposicao.precisa_de_analise(cands) and not analise.strip():
        nomes = ", ".join(f"{c['tipo']} {c['nome']}" for c in cands)
        erros.append(
            f"Há agentes ou skills parecidos ({nomes}). Use verificar_sobreposicao, explique à pessoa "
            "se há sobreposição ou contradição e grave com analise_sobreposicao preenchida."
        )
    return cands


def construir_ferramentas(plataforma: Plataforma | None):
    async def _sincronizar() -> None:
        if plataforma is not None:
            await plataforma.sincronizar()

    def ver_catalogo() -> dict[str, Any]:
        """Mostra as ferramentas prontas, as fontes de dados e os gatilhos disponíveis.

        Returns:
            ferramentas (tipo, título, se precisa de fonte e se altera dados), fontes e gatilhos.
        """
        return {
            "ferramentas": [t.resumo() for t in catalogo.CATALOGO.values()],
            "fontes_de_dados": [f.resumo() for f in carregar_fontes().values()],
            "gatilhos": TIPOS_GATILHO,
        }

    def ver_agentes_e_skills() -> dict[str, Any]:
        """Lista os agentes e skills que já existem, com o estado (teste, producao...).

        Returns:
            Lista com tipo, nome, descrição, estado, ferramentas e skills.
        """
        out = []
        for c in ciclo.listar():
            r = c.resumo()
            out.append({k: r[k] for k in ("tipo", "nome", "descricao", "estado", "ferramentas", "skills", "agentes_alvo")})
        return {"componentes": out}

    def procurar_agentes_parecidos(pedido: str) -> dict[str, Any]:
        """Procura agentes que já tratam do assunto do pedido, para decidir entre skill e agente novo.

        Args:
            pedido: o que a pessoa quer, nas palavras dela (ex.: "calcular dias úteis das férias").

        Returns:
            Agentes existentes ordenados por semelhança, com as palavras em comum e as skills que já têm.
        """
        return {"agentes": agentes_parecidos(pedido)}

    def ver_donos_de_recursos() -> dict[str, Any]:
        """Mostra cada fonte de dados e o agente dono dela (quem lhe mexe).

        Returns:
            Fontes com o dono. Os outros agentes pedem ao dono em vez de usarem a fonte.
        """
        return {"fontes": recursos.donos()}

    def ver_areas() -> dict[str, Any]:
        """Lista as áreas da organização e o aprovador de cada uma (lista de aprovadores).

        Returns:
            Áreas com descrição, aprovador e suplente.
        """
        try:
            return {"status": "ok", "areas": [
                {k: r.get(k, "") for k in ("area", "descricao", "aprovador", "suplente")}
                for r in aprovadores.areas()
            ]}
        except Exception as e:  # noqa: BLE001
            return {"status": "erro", "erro": str(e)}

    def verificar_sobreposicao(
        descricao: str, instrucoes: str, capacidades: list[str], agente_alvo: str = "", nome: str = ""
    ) -> dict[str, Any]:
        """Procura agentes e skills existentes que fazem o mesmo ou podem contradizer o novo.

        Args:
            descricao: o que o novo agente ou skill faz.
            instrucoes: as instruções que vais gravar.
            capacidades: palavras-chave do novo.
            agente_alvo: numa skill, o agente que a aprende (vazio num agente novo).
            nome: o nome do agente ou skill, quando é uma alteração a um que já existe.

        Returns:
            Candidatos com descrição e instruções, para comparares; e se a análise é obrigatória.
        """
        excluir = None
        if nome:
            tipo = ciclo.SKILL if "-" in nome else ciclo.AGENTE
            excluir = (tipo, nome)
        cands = sobreposicao.candidatos(descricao, instrucoes, capacidades, excluir, agente_alvo or None)
        return {
            "candidatos": cands,
            "analise_obrigatoria": sobreposicao.precisa_de_analise(cands),
            "o_que_fazer": "Compara as instruções, diz à pessoa se há sobreposição ou contradição e resolve antes de gravar.",
        }

    def ver_definicao(tipo: str, nome: str) -> dict[str, Any]:
        """Mostra a definição atual de um agente ou skill (para o alterar).

        Args:
            tipo: "agente" ou "skill".
            nome: nome do agente ou da skill.

        Returns:
            O conteúdo da definição.
        """
        comp = ciclo.Componente(tipo, nome)
        if not comp.existe:
            return {"status": "erro", "erro": f"Não existe {tipo} '{nome}'"}
        return {"status": "ok", "estado": comp.estado(), "definicao": comp.ficheiro.read_text(encoding="utf-8")}

    async def guardar_agente(
        nome: str,
        descricao: str,
        instrucoes: str,
        capacidades: list[str],
        ferramentas: list[Ferramenta],
        testes: list[Teste],
        area: str,
        dono: str,
        analise_sobreposicao: str = "",
        gatilho_email: bool = False,
        alterar_existente: bool = False,
        depende_de: list[str] | None = None,
    ) -> dict[str, Any]:
        """Grava um agente novo (ou alterado) e põe-no em FASE DE TESTE. Só depois de a pessoa confirmar o resumo.

        Args:
            nome: nome curto, minúsculas, dígitos e _ (ex.: justificacao_faltas).
            descricao: uma frase concreta sobre o que o agente faz (os outros agentes leem-na).
            instrucoes: instruções completas do agente, escritas por ti.
            capacidades: palavras-chave pelas quais outros agentes o encontram.
            ferramentas: ferramentas do catálogo, cada uma com tipo e, se precisar, fonte.
            testes: 3 a 5 perguntas de teste com o resultado esperado.
            area: área da organização (de ver_areas); o aprovador é o dessa área.
            dono: nome da pessoa ou equipa responsável.
            analise_sobreposicao: a tua conclusão da verificação de sobreposição e contradição.
            gatilho_email: true se deve tratar sozinho cada email novo da caixa do RH.
            alterar_existente: true só para alterar um agente que já existe.
            depende_de: agentes a que vai pedir ajuda (ex.: os donos dos recursos de que precisa,
                ou o agente principal de outra área). Chama-os pelo nome.

        Returns:
            status, estado (teste), erros a corrigir, e o mapa de relações com outros agentes.
        """
        ferr = _as_dicts(ferramentas)
        tests = _as_dicts(testes)
        erros = []
        if not AGENT_NAME_PATTERN.match(nome or ""):
            erros.append("O nome só pode ter minúsculas, dígitos e _ (ex.: justificacao_faltas).")
        elif nome.startswith(areas.PREFIXO):
            erros.append(f"Nomes começados por {areas.PREFIXO} são dos agentes principais das áreas, que a plataforma cria sozinha.")
        comp = ciclo.Componente(ciclo.AGENTE, nome)
        if comp.existe and not alterar_existente:
            erros.append(f"Já existe um agente '{nome}'. Escolha outro nome ou confirme que é para o alterar.")
        pedidas = [f for f in ferr if f.get("tipo") not in catalogo.CATALOGO]
        ferr = [f for f in ferr if f.get("tipo") in catalogo.CATALOGO]
        erros += _erros_ferramentas(ferr)
        if not tests:
            erros.append("Faltam perguntas de teste.")
        area, aprovador, pendencia = _resolver_area(area, erros)
        sem_permissao = permissoes.em_falta(area, ferr) if area and not pendencia else []
        deps = list(dict.fromkeys(d.strip() for d in depende_de or [] if d.strip()))
        erros += _erros_dependencias(nome, area, deps)
        erros_rec, recursos_proprios = recursos.verificar(nome, ferr, gatilho_email)
        erros += erros_rec
        outras = areas.outras_areas_com_principal(area) if area else []
        if tests and outras and not any(t.get("entre_areas") for t in tests):
            erros.append(
                "Falta pelo menos uma pergunta de teste que misture esta área com outra "
                f"(áreas com agente principal: {', '.join(outras)}), marcada com entre_areas=true."
            )
        _verificar(descricao, instrucoes, capacidades, (ciclo.AGENTE, nome), None, analise_sobreposicao, erros)
        anterior = comp.definicao() if comp.existe else {}
        definicao: dict[str, Any] = {
            "name": nome,
            "description": descricao.strip(),
            "version": anterior.get("version", "0.1.0"),
            "owner": dono,
            "area": area,
            "aprovador": aprovador,
            "model": anterior.get("model") or os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL),
            "instruction": instrucoes.strip() + "\n",
            "capabilities": capacidades,
            "ferramentas": [f for f in ferr if f.get("tipo") != "agentes_chamar"],
            "can_call_agents": catalogo.usa_agentes(ferr) or bool(deps),
            "depende_de": deps,
            **({"ferramentas_pedidas": pedidas} if pedidas else {}),
            "skills": anterior.get("skills", []),
            "gatilhos": [{"tipo": "email_novo", "intervalo_segundos": 60}] if gatilho_email else [],
            "testes": tests,
        }
        if anterior.get("tools"):
            definicao["tools"] = anterior["tools"]
        try:
            AgentConfig.model_validate(definicao)
        except ValidationError as e:
            erros.append(str(e))
        if erros:
            return {"status": "erro", "erros": erros}
        comp.dir.mkdir(parents=True, exist_ok=True)
        cabecalho = (
            "# Criado pelo agente criador (portal Agent Fleet). Pode ser alterado no portal,\n"
            "# a conversar com o criador; cada alteração volta a passar por teste.\n"
        )
        comp.ficheiro.write_text(
            cabecalho + yaml.safe_dump(definicao, allow_unicode=True, sort_keys=False, width=100),
            encoding="utf-8",
        )
        comp.registar("guardado", por=dono, detalhe="alterado" if anterior else "criado")
        if analise_sobreposicao.strip():
            comp.registar("verificacao_sobreposicao", por="criador", detalhe=analise_sobreposicao.strip())
        principal = None
        avisos = []
        novas: list[tuple[str, str, str]] = []  # (tipo de pendência, tipo de pendente, detalhe)
        if pendencia:
            novas.append((areas.PENDENCIA_AREA, pendentes.AREA_EM_FALTA, pendencia))
        for f in pedidas:
            novas.append((pendentes.FERRAMENTA_EM_FALTA, pendentes.FERRAMENTA_EM_FALTA,
                          f"Falta a ferramenta '{f.get('tipo')}' no catálogo: {f.get('descricao', '')}".strip(": ")))
        if sem_permissao:
            lista = ", ".join(f"{x['tipo']}" + (f" ({x['fonte']})" if x["fonte"] else "") for x in sem_permissao)
            novas.append((pendentes.PERMISSAO_EM_FALTA, pendentes.PERMISSAO_EM_FALTA,
                          f"A área {area} ainda não tem autorizadas: {lista}. O aprovador da área tem de confirmar."))
        for tipo in (areas.PENDENCIA_AREA, pendentes.FERRAMENTA_EM_FALTA, pendentes.PERMISSAO_EM_FALTA):
            if tipo not in {n[0] for n in novas} and any(p.get("tipo") == tipo for p in comp.pendencias()):
                comp.resolver_pendencia(tipo, por=dono)
        for tipo_pend, tipo_pendente, detalhe in novas:
            comp.acrescentar_pendencia({"tipo": tipo_pend, "area": area, "detalhe": detalhe})
            p = pendentes.registar(tipo_pendente, area, nome, detalhe)
            avisos.append(f"{detalhe} (registado em: {p['onde']})")
        if not pendencia:
            principal = areas.criar_principal(area, aprovador, comp).nome
        aviso = ""
        if avisos:
            aviso = (
                "O agente fica em RASCUNHO: pode ser experimentado no separador Teste, mas não pode "
                "ser aprovado até isto se resolver. " + " ".join(avisos)
                + " Quem trata: áreas novas os administradores da plataforma, ferramentas novas a "
                "equipa técnica, autorizações o aprovador da área."
            )
        await _sincronizar()
        return {
            "status": "ok",
            "estado": comp.estado(),
            "area": area,
            "aprovador": aprovador,
            "agente_principal_da_area": principal,
            "dono_de": recursos_proprios,
            "depende_de": deps,
            "aviso": aviso,
            "portal": f"/#agente/{nome}",
            "relacoes": mapa(comp),
            "proximo_passo": "Abrir o separador Teste no portal, conversar e correr as perguntas de teste.",
        }

    async def guardar_skill(
        nome: str,
        descricao: str,
        instrucoes: str,
        agentes: list[str],
        ferramentas: list[Ferramenta],
        testes: list[Teste],
        area: str,
        dono: str,
        palavras_chave: list[str],
        exemplos: list[str],
        analise_sobreposicao: str = "",
        alterar_existente: bool = False,
    ) -> dict[str, Any]:
        """Grava uma skill nova (ou alterada), ensinada a um ou mais agentes, em FASE DE TESTE.

        Os agentes indicados ganham a skill sem serem alterados: a cópia de teste deles
        passa a tê-la já; a de produção só depois de a skill ser aprovada.

        Args:
            nome: nome curto, minúsculas, dígitos e hífens (ex.: calcular-dias-uteis).
            descricao: quando usar a skill (o agente lê isto para decidir se a usa).
            instrucoes: passo a passo do que o agente deve fazer com esta skill.
            agentes: nomes dos agentes que aprendem esta skill.
            ferramentas: ferramentas do catálogo que a skill usa (tipo e, se precisar, fonte).
            testes: 3 a 5 perguntas de teste com o resultado esperado.
            area: área da organização (de ver_areas); o aprovador é o dessa área.
            dono: nome da pessoa ou equipa responsável.
            palavras_chave: palavras pelas quais outros agentes encontram esta capacidade.
            exemplos: 1 a 3 exemplos de pedidos que esta skill resolve.
            analise_sobreposicao: a tua conclusão da verificação de sobreposição e contradição.
            alterar_existente: true só para alterar uma skill que já existe.

        Returns:
            status, estado (teste), erros a corrigir, e o mapa de relações.
        """
        ferr = _as_dicts(ferramentas)
        tests = _as_dicts(testes)
        erros = []
        if not SKILL_NAME_PATTERN.match(nome or ""):
            erros.append("O nome só pode ter minúsculas, dígitos e hífens (ex.: calcular-dias-uteis).")
        comp = ciclo.Componente(ciclo.SKILL, nome)
        if comp.existe and not alterar_existente:
            erros.append(f"Já existe uma skill '{nome}'. Escolha outro nome ou confirme que é para a alterar.")
        existentes = {c.nome for c in ciclo.listar(ciclo.AGENTE)}
        for a in agentes:
            if a not in existentes:
                erros.append(f"Não existe o agente '{a}'.")
        if not agentes:
            erros.append("Diga a que agente(s) se ensina esta skill.")
        if any(f.get("tipo") == "agentes_chamar" for f in ferr):
            erros.append("Pedir ajuda a outros agentes é uma ferramenta do agente, não da skill.")
        erros += _erros_ferramentas(ferr)
        if not tests:
            erros.append("Faltam perguntas de teste.")
        area, aprovador, pendencia = _resolver_area(area, erros)
        if pendencia:
            erros.append(pendencia + " Escolha uma área da lista (a do agente que aprende a skill).")
        for a in agentes[:1]:
            _verificar(descricao, instrucoes, palavras_chave, (ciclo.SKILL, nome), a, analise_sobreposicao, erros)
        if erros:
            return {"status": "erro", "erros": erros}
        front = {
            "name": nome,
            "description": descricao.strip(),
            "metadata": {
                "tags": palavras_chave,
                "examples": exemplos,
                "fleet_agentes": agentes,
                "fleet_ferramentas": ferr,
                "fleet_testes": tests,
                "fleet_area": area,
                "fleet_aprovador": aprovador,
                "fleet_dono": dono,
            },
        }
        comp.dir.mkdir(parents=True, exist_ok=True)
        anterior = comp.existe
        comp.ficheiro.write_text(
            "---\n" + yaml.safe_dump(front, allow_unicode=True, sort_keys=False, width=100)
            + "---\n\n" + instrucoes.strip() + "\n",
            encoding="utf-8",
        )
        comp.registar("guardado", por=dono, detalhe="alterada" if anterior else "criada")
        if analise_sobreposicao.strip():
            comp.registar("verificacao_sobreposicao", por="criador", detalhe=analise_sobreposicao.strip())
        await _sincronizar()
        return {
            "status": "ok",
            "estado": comp.estado(),
            "testa_se_com": comp.agente_de_teste,
            "area": area,
            "aprovador": aprovador,
            "portal": f"/#skill/{nome}",
            "relacoes": mapa(comp),
            "proximo_passo": f"Abrir o separador Teste no portal e testar com o agente {comp.agente_de_teste}.",
        }

    return [
        ver_catalogo, ver_agentes_e_skills, procurar_agentes_parecidos, ver_areas, ver_donos_de_recursos,
        verificar_sobreposicao, ver_definicao,
        guardar_agente, guardar_skill,
    ]


def criar_criador(plataforma: Plataforma | None = None, model: str | BaseLlm | None = None) -> LlmAgent:
    model = model or os.environ.get("FLEET_CRIADOR_MODEL") or os.environ.get("FLEET_DEFAULT_MODEL", DEFAULT_MODEL)
    return LlmAgent(
        name="criador_agentes",
        description="Cria agentes e skills a partir de uma conversa, sem código.",
        model=resolve_model(model),
        instruction=INSTRUCAO,
        tools=construir_ferramentas(plataforma),
    )

"""Ciclo de vida de agentes e skills: teste -> aprovação -> produção.

Cada agente (agents/<nome>/) ou skill (skills/<nome>/) tem um ciclo.json ao lado
da definição, com o histórico, os resultados dos testes e a versão aprovada.

Estados:
  teste                      ainda não aprovado. Corre só como cópia de teste: os
                             agentes de produção não o encontram e as ações
                             que alteram dados são simuladas.
  producao                   aprovado e sem alterações desde a aprovação.
  producao_com_alteracoes    a versão aprovada continua em produção, e a versão
                             alterada corre ao lado, em teste, até ser aprovada.
  retirado                   tirado de produção; não corre.
  rascunho                   gravado mas com requisitos em falta (ex.: a área não existe
                             na lista de aprovadores, falta uma ferramenta).

Nada entra em teste com requisitos em falta (pendencias no ciclo.json), seja qual for a
forma como foi criado: um rascunho não corre, e a versão alterada de um agente em
produção também não, até os ter todos. A versão aprovada continua a servir. O que falta
vê-se no menu Pending do portal (fleet/pendentes.py).

Agentes principais (fleet/areas.py): o principal de uma área é aprovado junto com
o primeiro especialista dela (aprovar o especialista aprova os dois) e nunca vai
sozinho para produção. A receção de uma caixa de email, que também é criada pela
plataforma, aprova-se sozinha.

Aprovar exige: pelo menos uma pergunta de teste, todas marcadas como certas na
versão atual, o nome de quem aprova igual ao aprovador definido e, num agente,
todas as skills que ele usa já em produção. Aprovar copia a definição para
publicado/<agents|skills>/<nome>/, que é o que corre em produção.
Qualquer alteração à definição muda a versão e apaga os resultados dos testes.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from . import cache_ficheiros
from .identidade import email_de
from .paths import agents_dir, published_dir, skills_dir
from .texto import normalize

AGENTE, SKILL = "agente", "skill"
TESTE, PRODUCAO, PRODUCAO_ALTERADO, RETIRADO, RASCUNHO = (
    "teste",
    "producao",
    "producao_com_alteracoes",
    "retirado",
    "rascunho",
)
CICLO_FILE = "ciclo.json"
IGNORAR = {CICLO_FILE, "__pycache__"}


def agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ler_skill_md(path: Path) -> tuple[dict[str, Any], str]:
    """Frontmatter (dict) e corpo de um SKILL.md."""
    text = cache_ficheiros.ler_texto(path)
    if text.startswith("---"):
        _, front, body = text.split("---", 2)
        return yaml.safe_load(front) or {}, body.strip()
    return {}, text


@dataclass(frozen=True)
class Componente:
    tipo: str  # agente | skill
    nome: str

    # --- localização -------------------------------------------------------
    @property
    def dir(self) -> Path:
        return (agents_dir() if self.tipo == AGENTE else skills_dir()) / self.nome

    @property
    def dir_publicado(self) -> Path:
        return published_dir("agents" if self.tipo == AGENTE else "skills") / self.nome

    @property
    def ficheiro(self) -> Path:
        return self.dir / ("agent.yaml" if self.tipo == AGENTE else "SKILL.md")

    @property
    def existe(self) -> bool:
        return self.ficheiro.is_file()

    # --- definição ---------------------------------------------------------
    def definicao(self) -> dict[str, Any]:
        """agent.yaml como dict; numa skill, o frontmatter com o corpo em 'instrucoes'."""
        if self.tipo == AGENTE:
            return cache_ficheiros.ler_yaml(self.ficheiro) or {}
        front, body = ler_skill_md(self.ficheiro)
        return {**front, "instrucoes": body}

    def _meta(self) -> dict[str, Any]:
        d = self.definicao()
        return d if self.tipo == AGENTE else (d.get("metadata") or {})

    @property
    def descricao(self) -> str:
        return str(self.definicao().get("description", ""))

    @property
    def aprovador(self) -> str:
        m = self._meta()
        return str(m.get("aprovador" if self.tipo == AGENTE else "fleet_aprovador", "") or "")

    @property
    def area(self) -> str:
        m = self._meta()
        return str(m.get("area" if self.tipo == AGENTE else "fleet_area", "") or "")

    def aprovadores_autorizados(self) -> tuple[list[str], str]:
        """Quem pode aprovar agora: o aprovador e o suplente da área na Sheet de aprovadores.

        Se não houver área ou a Sheet não estiver acessível, vale o aprovador gravado.
        Devolve (nomes, aviso).
        """
        if self.area:
            from . import aprovadores

            try:
                nomes = aprovadores.autorizados(self.area)
                if nomes:
                    return nomes, ""
                return [], f"The area '{self.area}' has no approver in the approvers list."
            except Exception as e:  # noqa: BLE001
                aviso = f"Approvers list unavailable ({e}); the saved approver applies."
                return ([self.aprovador] if self.aprovador else []), aviso
        return ([self.aprovador] if self.aprovador else []), ""

    def e_autorizado(self, por: str, autorizados: list[str]) -> bool:
        """`por` é o aprovador ou o suplente da área (pelo nome, ou pelo email da área)."""
        from . import aprovadores

        mails: list[str] = []
        if self.area:
            try:
                mails = aprovadores.emails(self.area)
            except Exception:  # noqa: BLE001
                mails = []
        return aprovadores.corresponde(por, autorizados, mails)

    @property
    def dono(self) -> str:
        m = self._meta()
        return str(m.get("owner" if self.tipo == AGENTE else "fleet_dono", "") or "")

    @property
    def testes(self) -> list[dict[str, str]]:
        m = self._meta()
        raw = m.get("testes" if self.tipo == AGENTE else "fleet_testes") or []
        return [
            {"pergunta": str(t.get("pergunta", "")), "esperado": str(t.get("esperado", "")),
             **({"entre_areas": True} if t.get("entre_areas") else {}),
             **({"email": email} if (email := email_de(t.get("email"))) else {})}
            for t in raw
        ]

    @property
    def ferramentas(self) -> list[dict[str, Any]]:
        m = self._meta()
        return list(m.get("ferramentas" if self.tipo == AGENTE else "fleet_ferramentas") or [])

    @property
    def ferramentas_pedidas(self) -> list[dict[str, Any]]:
        """As que ainda não estão no catálogo."""
        m = self._meta()
        return list(m.get("ferramentas_pedidas" if self.tipo == AGENTE else "fleet_ferramentas_pedidas") or [])

    @property
    def dados_de_outros(self) -> str:
        """Num agente: "equipa" se declara que mostra ao responsável os dados de quem depende diretamente dele (fleet/acesso.py)."""
        return str(self.definicao().get("dados_de_outros") or "") if self.tipo == AGENTE else ""

    def _dados_em_producao(self) -> str | None:
        """O mesmo na versão aprovada, ou None se não há nenhuma."""
        ficheiro = self.dir_publicado / "agent.yaml"
        return str((cache_ficheiros.ler_yaml(ficheiro) or {}).get("dados_de_outros") or "") if (
            self.tipo == AGENTE and self.em_producao and ficheiro.is_file()) else None

    @property
    def skills(self) -> list[str]:
        return list(self.definicao().get("skills") or []) if self.tipo == AGENTE else []

    @property
    def agentes_alvo(self) -> list[str]:
        """Numa skill sem código: os agentes a que ela foi acrescentada (metadata.fleet_agentes)."""
        if self.tipo != SKILL:
            return []
        return [str(a) for a in (self._meta().get("fleet_agentes") or [])]

    def skills_ligadas(self) -> list[str]:
        """Num agente: skills do agent.yaml e skills que se acrescentaram a ele (fleet_agentes)."""
        if self.tipo != AGENTE:
            return []
        ligadas = [c.nome for c in listar(SKILL) if self.nome in c.agentes_alvo]
        return list(dict.fromkeys([*self.skills, *ligadas]))

    @property
    def agente_de_teste(self) -> str | None:
        """Agente com que se testa: o próprio, ou (numa skill) o agente indicado ou o primeiro que a usa."""
        if self.tipo == AGENTE:
            return self.nome
        if self.agentes_alvo:
            return self.agentes_alvo[0]
        usam = agentes_que_usam(self.nome)
        return usam[0] if usam else None

    def versao(self) -> str:
        """Hash do conteúdo da definição (todos os ficheiros menos ciclo.json)."""
        return cache_ficheiros.memo(("versao", str(self.dir)), self._calcular_versao)

    def _calcular_versao(self) -> str:
        h = hashlib.sha256()
        for path in sorted(p for p in self.dir.rglob("*") if p.is_file()):
            if IGNORAR & set(path.relative_to(self.dir).parts):
                continue
            h.update(path.relative_to(self.dir).as_posix().encode())
            h.update(cache_ficheiros.ler_bytes(path).replace(b"\r\n", b"\n"))
        return h.hexdigest()[:12]

    # --- ciclo.json --------------------------------------------------------
    def ler_ciclo(self) -> dict[str, Any]:
        path = self.dir / CICLO_FILE
        try:
            return cache_ficheiros.ler_json(path)
        except FileNotFoundError:
            pass
        return {"historico": [], "testes": {}, "versao_publicada": None, "retirado": False}

    def _gravar(self, ciclo: dict[str, Any]) -> None:
        (self.dir / CICLO_FILE).write_text(
            json.dumps(ciclo, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        cache_ficheiros.limpar()

    def registar(self, evento: str, por: str = "", detalhe: str = "") -> None:
        ciclo = self.ler_ciclo()
        ciclo["historico"].append(
            {"em": agora(), "evento": evento, "por": por, "detalhe": detalhe, "versao": self.versao()}
        )
        if evento == "guardado":
            ciclo["retirado"] = False
        self._gravar(ciclo)

    # --- ligações observadas, aprovadas pelo dono ------------------------------
    def ligacoes_aprovadas(self) -> list[str]:
        """Agentes cuja chamada a este (descoberta por pesquisa) o dono deste aprovou."""
        return [x["de"] for x in self.ler_ciclo().get("ligacoes_aprovadas") or []]

    def aprovar_ligacao(self, de: str, por: str) -> None:
        """O aprovador da área deste agente aceita que `de` o passe a chamar."""
        autorizados, aviso = self.aprovadores_autorizados()
        if not por.strip():
            raise PermissionError("Enter the name of the person approving.")
        if autorizados and not self.e_autorizado(por, autorizados):
            raise PermissionError(f"Only {' or '.join(autorizados)} can approve links to {self.nome}.")
        if not autorizados and aviso:
            raise PermissionError(aviso)
        ciclo = self.ler_ciclo()
        atuais = [x for x in ciclo.get("ligacoes_aprovadas") or [] if x.get("de") != de]
        ciclo["ligacoes_aprovadas"] = [*atuais, {"de": de, "por": por, "em": agora()}]
        ciclo["historico"].append({"em": agora(), "evento": "ligacao_aprovada", "por": por,
                                   "detalhe": f"{de} can call {self.nome}", "versao": self.versao()})
        self._gravar(ciclo)

    def decidir_caminho(self, para: str, decisao: str, por: str) -> None:
        """O dono deste agente (ou o aprovador da área) diz o que fazer a um caminho descoberto.

        decisao: "preferencial", "nao" (pesquisar sempre) ou "" (volta ao automático).
        """
        if decisao not in ("preferencial", "nao", ""):
            raise ValueError(f"Unknown decision: {decisao}")
        if not por.strip():
            raise PermissionError("Enter your name.")
        autorizados, aviso = self.aprovadores_autorizados()
        nomes = list(dict.fromkeys(n for n in [self.dono, *autorizados] if n))
        if nomes and not self.e_autorizado(por, nomes):
            raise PermissionError(f"Only {' or '.join(nomes)} can decide the links of {self.nome}.")
        if not nomes and aviso:
            raise PermissionError(aviso)
        ciclo = self.ler_ciclo()
        caminhos = dict(ciclo.get("caminhos") or {})
        if decisao:
            caminhos[para] = {"decisao": decisao, "por": por, "em": agora()}
        else:
            caminhos.pop(para, None)
        ciclo["caminhos"] = caminhos
        texto = {"preferencial": "preferred link", "nao": "always search instead of", "": "automatic link"}[decisao]
        ciclo["historico"].append({"em": agora(), "evento": "caminho_decidido", "por": por,
                                   "detalhe": f"{texto}: {para}", "versao": self.versao()})
        self._gravar(ciclo)

    # --- processo a que pertence ----------------------------------------------
    @property
    def processo(self) -> str:
        """O processo com que foi criado (fleet/construcao.py), ou ""."""
        return str(self.ler_ciclo().get("processo") or "")

    def juntar_a_processo(self, processo: str) -> None:
        ciclo = self.ler_ciclo()
        ciclo["processo"] = processo
        self._gravar(ciclo)

    # --- pendências (rascunho) ---------------------------------------------
    def pendencias(self) -> list[dict[str, str]]:
        """O que falta resolver fora do agente (ex.: a área na lista de aprovadores)."""
        return list(self.ler_ciclo().get("pendencias") or [])

    def acrescentar_pendencia(self, pendencia: dict[str, str]) -> None:
        ciclo = self.ler_ciclo()
        anteriores = ciclo.get("pendencias") or []
        atuais = [p for p in anteriores if p.get("tipo") != pendencia.get("tipo")]
        desde = next((p.get("em") for p in anteriores if p.get("tipo") == pendencia.get("tipo")), None)
        ciclo["pendencias"] = [*atuais, {**pendencia, "em": desde or agora()}]
        ciclo["historico"].append({"em": agora(), "evento": "rascunho", "por": "plataforma",
                                   "detalhe": pendencia.get("detalhe", ""), "versao": self.versao()})
        self._gravar(ciclo)

    def resolver_pendencia(self, tipo: str, por: str = "") -> None:
        ciclo = self.ler_ciclo()
        ciclo["pendencias"] = [p for p in ciclo.get("pendencias") or [] if p.get("tipo") != tipo]
        ciclo["historico"].append({"em": agora(), "evento": "pendencia_resolvida", "por": por,
                                   "detalhe": tipo, "versao": self.versao()})
        self._gravar(ciclo)

    def estado(self) -> str:
        ciclo = self.ler_ciclo()
        if ciclo.get("retirado"):
            return RETIRADO
        publicada = ciclo.get("versao_publicada")
        if publicada and self.dir_publicado.is_dir():
            return PRODUCAO if publicada == self.versao() else PRODUCAO_ALTERADO
        if ciclo.get("pendencias"):
            return RASCUNHO
        return TESTE

    @property
    def em_producao(self) -> bool:
        return self.estado() in (PRODUCAO, PRODUCAO_ALTERADO)

    @property
    def em_teste(self) -> bool:
        """Corre como cópia de teste (sandbox). Com requisitos em falta, não."""
        return self.estado() in (TESTE, PRODUCAO_ALTERADO) and not self.pendencias()

    # --- testes ------------------------------------------------------------
    def resultados(self) -> list[dict[str, Any]]:
        """Um resultado por pergunta de teste, na versão atual (vazio se a versão mudou)."""
        guardados = self.ler_ciclo().get("testes", {})
        anteriores = guardados.get("resultados", []) if guardados.get("versao") == self.versao() else []
        out = []
        for i, t in enumerate(self.testes):
            r = anteriores[i] if i < len(anteriores) else {}
            if r.get("pergunta") != t["pergunta"]:
                r = {}
            out.append({**t, "resposta": r.get("resposta"), "ferramentas": r.get("ferramentas", []),
                        "ok": r.get("ok"), "nota": r.get("nota", ""), "por": r.get("por", ""),
                        "em": r.get("em")})
        return out

    def _gravar_resultados(self, resultados: list[dict[str, Any]]) -> None:
        ciclo = self.ler_ciclo()
        ciclo["testes"] = {"versao": self.versao(), "resultados": resultados}
        self._gravar(ciclo)

    def guardar_resposta(self, indice: int, resposta: str, ferramentas: list[str] | None = None) -> None:
        res = self.resultados()
        res[indice].update(resposta=resposta, ferramentas=ferramentas or [], ok=None, nota="", por="", em=agora())
        self._gravar_resultados(res)

    def marcar(self, indice: int, ok: bool, por: str = "", nota: str = "") -> None:
        res = self.resultados()
        if res[indice].get("resposta") is None:
            raise ValueError("Run the test before marking it")
        res[indice].update(ok=ok, nota=nota, por=por, em=agora())
        self._gravar_resultados(res)

    # --- aprovação ---------------------------------------------------------
    def principal_a_aprovar_junto(self) -> Componente | None:
        """Num especialista: o principal da área, se ainda não está em produção (aprovam-se juntos)."""
        from . import areas

        if self.tipo != AGENTE or not self.area or areas.encaminha(self):
            return None
        p = areas.principal_da_area(self.area)
        return p if p is not None and not p.em_producao else None

    def _motivos_dos_processos(self) -> list[str]:
        """Os processos não deixam: o que o criou vai todo junto, e o que o usa em produção tem de voltar a passar nos testes."""
        from . import execucao, processos

        if self.processo and processos.existe(self.processo):
            p = processos.ler(self.processo)
            if processos.estado(p) != processos.PRODUCAO:
                return [f"It belongs to the process '{p['titulo']}', and a process goes to production as a whole: "
                        "approve it on the page of the process."]
        return [f"The process '{p['titulo']}' is in production and uses it. Pass its test cases again with this version: {falta}"
                for p in processos.em_producao_com(self) if (falta := execucao.falta_testar(p))]

    def motivos_para_nao_aprovar(self, por: str | None = None, junto_com: str = "", com_o_processo: bool = False) -> list[str]:
        """Porque não pode ser aprovado agora. junto_com: o especialista com que um principal é aprovado.
        com_o_processo: é o processo inteiro que se está a aprovar (fleet/construcao.py)."""
        from . import areas

        motivos = []
        estado = self.estado()
        if estado == PRODUCAO:
            return ["Already in production, with no changes to approve."]
        if not com_o_processo:
            motivos += self._motivos_dos_processos()
        motivos += [f"Requirement missing: {p.get('detalhe') or p.get('tipo')}" for p in self.pendencias()]
        if self.tipo == AGENTE and areas.e_principal(self) and not self.em_producao and not junto_com:
            if not [e for e in areas.especialistas(self.area) if e.em_producao]:
                em_teste = [e.nome for e in areas.especialistas(self.area, incluir_teste=True)]
                quem = f" ({', '.join(em_teste)})" if em_teste else ""
                motivos.append(
                    "The main agent doesn't go to production on its own: it is approved together with the "
                    f"area's first specialist{quem}. Mark all of this agent's tests right, then approve the specialist."
                )
        elif self.tipo == AGENTE and self.area and not areas.encaminha(self):
            if areas.principal_da_area(self.area) is None:
                motivos.append(f"The main agent of the {self.area} area is missing (the platform creates it when it syncs).")
        res = self.resultados()
        if not res:
            motivos.append("It has no test questions.")
        elif not all(r["ok"] is True for r in res):
            feitos = sum(1 for r in res if r["ok"] is True)
            por_marcar = [str(i + 1) for i, r in enumerate(res) if r["ok"] is None]
            errados = [str(i + 1) for i, r in enumerate(res) if r["ok"] is False]
            falta = []
            if por_marcar:
                falta.append(f"not marked yet: test {', '.join(por_marcar)}")
            if errados:
                falta.append(f"marked wrong: test {', '.join(errados)}")
            motivos.append(f"Tests right: {feitos} of {len(res)} ({'; '.join(falta)}). All of them must be right.")
        autorizados, aviso = self.aprovadores_autorizados()
        if self.area and not autorizados:
            motivos.append(aviso)
        if por is not None:
            if not por.strip():
                motivos.append("Enter the name of the person approving.")
            elif autorizados and not self.e_autorizado(por, autorizados):
                onde = f" (area {self.area})" if self.area else ""
                motivos.append(
                    f"Only {' or '.join(autorizados)} can approve{onde}: type the name exactly as it is in the "
                    "approvers list, or the area email."
                )
        for skill in self.skills:
            s = Componente(SKILL, skill)
            if not s.existe:
                continue  # skill de outra pasta (ex.: dentro do agente); vai com o agente
            if s.estado() != PRODUCAO and not com_o_processo:
                motivos.append(f"The skill '{skill}' must be approved first.")
        principal = self.principal_a_aprovar_junto()
        if principal is not None:
            proprios = list(motivos)
            motivos += [
                f"Main agent {principal.nome} (approved together): {m}"
                for m in principal.motivos_para_nao_aprovar(por, junto_com=self.nome)
                if m not in proprios  # o aprovador é o mesmo (mesma área): não repetir
            ]
        return motivos

    def aprovar(self, por: str) -> list[str]:
        """Passa a produção. Num especialista, aprova também o principal da área, se for preciso.

        Devolve os nomes aprovados.
        """
        motivos = self.motivos_para_nao_aprovar(por)
        if motivos:
            raise PermissionError(" ".join(motivos))
        aprovados = []
        principal = self.principal_a_aprovar_junto()
        if principal is not None:
            principal.publicar(por, detalhe=f"together with {self.nome}")
            aprovados.append(principal.nome)
        self.publicar(por)
        return [*aprovados, self.nome]

    def publicar(self, por: str, detalhe: str = "") -> None:
        destino = self.dir_publicado
        if destino.exists():
            shutil.rmtree(destino)
        destino.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.dir, destino, ignore=shutil.ignore_patterns(*IGNORAR))
        cache_ficheiros.limpar()
        ciclo = self.ler_ciclo()
        versao = self.versao()
        ciclo.update(versao_publicada=versao, retirado=False, aprovado_por=por, aprovado_em=agora())
        ciclo["historico"].append({"em": agora(), "evento": "aprovado", "por": por, "detalhe": detalhe, "versao": versao})
        self._gravar(ciclo)

    def retirar(self, por: str, motivo: str = "") -> None:
        if self.dir_publicado.exists():
            shutil.rmtree(self.dir_publicado)
        cache_ficheiros.limpar()
        ciclo = self.ler_ciclo()
        ciclo.update(retirado=True, versao_publicada=None)
        ciclo["historico"].append({"em": agora(), "evento": "retirado", "por": por, "detalhe": motivo, "versao": self.versao()})
        self._gravar(ciclo)

    # --- resumo para o portal ---------------------------------------------
    def resumo(self) -> dict[str, Any]:
        ciclo = self.ler_ciclo()
        try:
            d = self.definicao()
            erro = None
        except Exception as e:  # noqa: BLE001
            d, erro = {}, str(e)
        return {
            "tipo": self.tipo,
            "nome": self.nome,
            "descricao": d.get("description", ""),
            "estado": self.estado(),
            "versao": self.versao(),
            "aprovador": self.aprovador,
            "area": self.area,
            "dono": self.dono,
            "aprovado_por": ciclo.get("aprovado_por"),
            "aprovado_em": ciclo.get("aprovado_em"),
            "ferramentas": self.ferramentas,
            "skills": self.skills_ligadas(),
            "agentes_alvo": self.agentes_alvo,
            "agente_de_teste": self.agente_de_teste,
            "testes": self.resultados(),
            "motivos_para_nao_aprovar": self.motivos_para_nao_aprovar(),
            "papel": d.get("papel", "especialista") if self.tipo == AGENTE else "",
            "aprovadores_autorizados": self.aprovadores_autorizados()[0],
            "pendencias": self.pendencias(),
            "processo": self.processo,
            "aprovar_junto_com": getattr(self.principal_a_aprovar_junto(), "nome", None) if not erro else None,
            "historico": ciclo.get("historico", [])[-20:],
            "erro": erro,
            "mostra_dados": self._mostra_dados() if not erro else None,
        }

    def _mostra_dados(self) -> dict[str, Any] | None:
        """De quem são os dados que mostra, para o aprovador saber o que autoriza. antes: na versão aprovada, se era diferente."""
        from . import acesso, areas

        if self.tipo != AGENTE or areas.encaminha(self):
            return None
        antes = self._dados_em_producao()
        return {"excecao": self.dados_de_outros == acesso.EQUIPA, "texto": acesso.de_quem(self.dados_de_outros),
                "antes": acesso.de_quem(antes) if antes not in (None, self.dados_de_outros) else ""}


def listar(tipo: str | None = None) -> list[Componente]:
    return cache_ficheiros.memo(("listar", str(agents_dir()), str(skills_dir()), tipo), lambda: _listar(tipo))


def _listar(tipo: str | None) -> list[Componente]:
    out: list[Componente] = []
    for t, base, fname in ((AGENTE, agents_dir(), "agent.yaml"), (SKILL, skills_dir(), "SKILL.md")):
        if tipo and t != tipo:
            continue
        if base.is_dir():
            out += [Componente(t, p.name) for p in sorted(base.iterdir()) if (p / fname).is_file()]
    return out


def agentes_que_usam(skill: str) -> list[str]:
    alvo = Componente(SKILL, skill)
    declarados = alvo.agentes_alvo if alvo.existe else []
    return list(dict.fromkeys([*declarados, *(c.nome for c in listar(AGENTE) if skill in c.skills)]))


def skills_publicadas_para(agente: str) -> list[str]:
    """Skills em produção que se acrescentaram a um agente (pela versão publicada)."""
    base = published_dir("skills")
    out = []
    if base.is_dir():
        for p in sorted(base.iterdir()):
            if (p / "SKILL.md").is_file():
                front, _ = ler_skill_md(p / "SKILL.md")
                if agente in ((front.get("metadata") or {}).get("fleet_agentes") or []):
                    out.append(p.name)
    return out

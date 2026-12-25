"""Criador sem código e ciclo de vida teste -> aprovação -> produção, sem GCP nem modelo real.

Arranca a plataforma inteira (registo, portal e agentes) com modelos falsos e uma
Sheet falsa, e faz o percurso de um utilizador não técnico pelo portal.
"""

from __future__ import annotations

import socket
from datetime import date
from typing import Any, AsyncGenerator

import httpx
import pytest
from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types

from fleet import catalogo, ciclo, relacoes


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _text(t: str) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=t)]))


def _call(name: str, args: dict[str, Any]) -> LlmResponse:
    return LlmResponse(
        content=types.Content(role="model", parts=[types.Part(function_call=types.FunctionCall(name=name, args=args))])
    )


AGENTE_FALTAS = {
    "nome": "justificacao_faltas",
    "descricao": "Trata justificações de faltas dos colaboradores.",
    "instrucoes": "Regista justificações de faltas na Sheet de férias. Em dúvidas legais, pede ajuda ao agente juridico.",
    "capacidades": ["faltas", "justificações"],
    "ferramentas": [{"tipo": "sheet_acrescentar", "fonte": "ferias"}, {"tipo": "agentes_chamar"}],
    "testes": [
        {"pergunta": "regista a falta da Ana no dia 3", "esperado": "Regista na Sheet"},
        {"pergunta": "que faltas são justificadas?", "esperado": "Explica"},
    ],
    "area": "faltas e justificações",
    "dono": "RH",
    "analise_sobreposicao": "Não há agentes de faltas; o jurídico só responde a dúvidas legais.",
}


class CriadorFalso(BaseLlm):
    """Faz o papel do criador: depois da confirmação do utilizador, grava o agente."""

    model: str = "criador-falso"

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        last = llm_request.contents[-1]
        fr = [p.function_response for p in last.parts if p.function_response]
        if fr:
            yield _text(f"Gravado: {fr[0].response.get('status')} {fr[0].response.get('erros', '')}")
        else:
            yield _call("guardar_agente", AGENTE_FALTAS)


class AgenteFalso(BaseLlm):
    """Se o pedido diz "regista", escreve na Sheet de férias; senão responde."""

    model: str = "agente-falso"

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        last = llm_request.contents[-1]
        fr = [p.function_response for p in last.parts if p.function_response]
        if fr:
            yield _text(f"Feito ({fr[0].response.get('status')}).")
            return
        texto = " ".join(p.text for p in last.parts if p.text)
        if "regista" in texto and "acrescentar_linha_ferias" in llm_request.tools_dict:
            yield _call("acrescentar_linha_ferias", {"separador": "Pedidos", "valores": {"Nome": "Ana", "Tipo": "Falta"}})
        else:
            yield _text("As faltas justificadas estão no artigo 249.º.")


class FakeWorksheet:
    def __init__(self):
        self.appended: list[list[Any]] = []

    def row_values(self, i: int) -> list[str]:
        return ["Nome", "Tipo"]

    def get_all_records(self) -> list[dict[str, Any]]:
        return [{"Data": "2026-12-25", "Feriado": "Natal"}, {"Data": "08/12/2026", "Feriado": "Imaculada Conceição"}]

    def append_row(self, row, value_input_option=None):
        self.appended.append(row)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    monkeypatch.setenv("FERIAS_SHEET_ID", "sheet-falsa")
    (tmp_path / "fontes.yaml").write_text(
        "fontes:\n  ferias:\n    tipo: sheet\n    id: ${FERIAS_SHEET_ID}\n    descricao: Dados de férias\n"
        "  caixa_rh:\n    tipo: gmail\n    descricao: Caixa do RH\n",
        encoding="utf-8",
    )
    ws = FakeWorksheet()
    monkeypatch.setattr(catalogo, "_worksheet", lambda sheet_id, separador: ws)
    relacoes.limpar()
    from fleet import aprovadores, permissoes

    aprovadores.limpar_cache()
    permissoes.limpar_cache()
    monkeypatch.setattr(aprovadores, "_ler", lambda: [
        {"area": "Faltas e justificações", "aprovador": "Pedro", "suplente": "", "ativo": "sim"},
        {"area": "Férias e ausências", "aprovador": "Pedro", "suplente": "Marta", "ativo": "sim"},
        {"area": "Recrutamento", "aprovador": "Rui", "suplente": "", "ativo": "não"},
    ])
    from registry import app as registry_module

    registry_module._agents.clear()
    yield tmp_path, ws
    registry_module._agents.clear()


def test_dias_uteis_sem_fins_de_semana_nem_feriados():
    r = catalogo.contar_dias_uteis(date(2026, 12, 21), date(2026, 12, 31), {date(2026, 12, 25): "Natal"})
    assert r["dias_uteis"] == 8  # 9 dias de semana menos o Natal
    assert r["dias_de_fim_de_semana"] == 2
    assert catalogo.parse_data("08/12/2026") == date(2026, 12, 8)


def test_procurar_passagens_ignora_acentos():
    docs = [{"titulo": "Faltas", "texto": "Introdução\n\nAs faltas justificadas incluem casamento.\n\nOutro"}]
    out = catalogo.procurar_passagens(docs, "quais as faltas justificadas?")
    assert out and "casamento" in out[0]["texto"]


def test_procurar_passagens_divide_pelos_titulos_e_nao_corta():
    from pathlib import Path

    pasta = Path(__file__).parents[1] / "dados-exemplo" / "knowledge-base"
    # O Google Docs exporta quase sem linhas em branco: a divisão não pode depender delas.
    docs = [{"titulo": f.stem, "texto": f.read_text(encoding="utf-8").replace("\n\n", "\n")} for f in sorted(pasta.glob("*.md"))]
    out = catalogo.procurar_passagens(docs, "gozar férias no ano seguinte, art. 240.º")
    artigo = next(p["texto"] for p in out if p["texto"].startswith("## Ano do gozo (art. 240.º)"))
    assert "30 de abril" in artigo and "residente no estrangeiro" in artigo and "metade do período" in artigo
    assert "art. 241.º" not in artigo


def test_o_artigo_certo_nao_fica_de_fora_da_pesquisa():
    from pathlib import Path

    pasta = Path(__file__).parents[1] / "dados-exemplo" / "knowledge-base"
    docs = [{"titulo": f.stem, "texto": f.read_text(encoding="utf-8")} for f in sorted(pasta.glob("*.md"))]
    for pergunta, artigo in {
        "férias dias de férias por ano direito a férias": "238.º", "trabalhar num feriado direitos": "269.º",
        "transportar férias para o ano seguinte": "240.º", "faltar para ir ao médico com o meu filho": "49.º",
    }.items():
        out = catalogo.procurar_passagens(docs, pergunta)
        assert any(artigo in p["texto"].split("\n")[0] for p in out), pergunta
        assert sum(len(p["texto"]) for p in out) <= catalogo.MAX_PESQUISA


def test_uma_parte_comprida_vem_em_pedacos_com_o_titulo():
    linhas = [f"- regra {i} sobre horários" for i in range(400)]
    partes = catalogo._passagens("Introdução\n# Horários\n" + "\n".join(linhas))
    assert partes[0] == "Introdução" and len(partes) > 3
    assert all(p.startswith("# Horários\n\n") and len(p) < catalogo.MAX_PASSAGEM + 50 for p in partes[1:])
    assert [li for p in partes for li in p.split("\n") if li.startswith("- ")] == linhas


async def test_percurso_completo_criar_testar_aprovar(home):
    tmp, ws = home
    from fleet.plataforma import Plataforma

    plat = Plataforma(
        host="127.0.0.1", registry_port=free_port(), portal_port=free_port(), base_port=free_port(),
        model_factory=lambda nome, stage: AgenteFalso(), criador_model=CriadorFalso(),
    )
    await plat.iniciar(gatilhos=False)
    try:
        async with httpx.AsyncClient(base_url=plat.portal_url, timeout=30) as portal, \
                httpx.AsyncClient(base_url=plat.registry_url, timeout=10) as reg:
            # 1. Conversa com o criador -> agente gravado em teste e cópia de teste a correr.
            r = (await portal.post("/api/criador", json={"texto": "Sim, pode criar."})).json()
            assert "Gravado: ok" in r["resposta"], r
            comp = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas")
            assert comp.estado() == ciclo.TESTE
            assert ("justificacao_faltas", "teste") in plat.instancias
            assert ("justificacao_faltas", "producao") not in plat.instancias
            # 1b. Primeiro agente da área: a plataforma criou o agente principal, também em teste.
            principal = ciclo.Componente(ciclo.AGENTE, "principal_faltas_e_justificacoes")
            assert principal.estado() == ciclo.TESTE and principal.definicao()["papel"] == "principal"
            assert [t["pergunta"] for t in principal.testes] == [t["pergunta"] for t in comp.testes]
            assert ("principal_faltas_e_justificacoes", "teste") in plat.instancias

            # 2. Em teste, os agentes de produção não o encontram; as cópias de teste sim.
            assert (await reg.get("/agents/search", params={"q": "faltas"})).json() == []
            em_teste = (await reg.get("/agents/search", params={"q": "faltas", "stage": "teste,producao"})).json()
            assert {e["card"]["name"] for e in em_teste} == {"justificacao_faltas", "principal_faltas_e_justificacoes"}

            # 3. Sandbox: escrever na Sheet é simulado.
            r = (await portal.post("/api/sandbox/agente/justificacao_faltas", json={"texto": "regista a falta"})).json()
            assert r["ferramentas"][0]["status"] == "simulado"
            assert ws.appended == []

            # 4. Aprovar sem testes falha; correr e marcar os testes; só o aprovador aprova.
            assert (await portal.post("/api/aprovar/agente/justificacao_faltas", json={"por": "Pedro"})).status_code == 409
            r = (await portal.post("/api/testes/agente/justificacao_faltas/correr", json={})).json()
            assert all(t["resposta"] for t in r["componente"]["testes"])
            assert "acrescentar_linha_ferias (simulated)" in r["componente"]["testes"][0]["ferramentas"]
            for i in range(2):
                await portal.post("/api/testes/agente/justificacao_faltas/marcar", json={"indice": i, "ok": True, "por": "Ana"})
            assert (await portal.post("/api/aprovar/agente/justificacao_faltas", json={"por": "Ana"})).status_code == 409
            # O principal não vai sozinho, e o especialista só vai com os testes do principal certos.
            r = await portal.post("/api/aprovar/agente/principal_faltas_e_justificacoes", json={"por": "pedro"})
            assert r.status_code == 409 and "doesn't go to production on its own" in r.text
            r = await portal.post("/api/aprovar/agente/justificacao_faltas", json={"por": "pedro"})
            assert r.status_code == 409 and "principal_faltas_e_justificacoes" in r.text
            await portal.post("/api/testes/agente/principal_faltas_e_justificacoes/correr", json={})
            for i in range(2):
                await portal.post("/api/testes/agente/principal_faltas_e_justificacoes/marcar", json={"indice": i, "ok": True})
            r = await portal.post("/api/aprovar/agente/justificacao_faltas", json={"por": "pedro"})
            assert r.status_code == 200, r.text
            assert comp.estado() == ciclo.PRODUCAO and principal.estado() == ciclo.PRODUCAO
            assert set(plat.instancias) == {("justificacao_faltas", "producao"), ("principal_faltas_e_justificacoes", "producao")}
            assert (tmp / "publicado" / "agents" / "justificacao_faltas" / "agent.yaml").is_file()
            producao = (await reg.get("/agents/search", params={"q": "faltas"})).json()
            cartoes = {e["card"]["name"]: e["card"] for e in producao}
            assert set(cartoes) == {"justificacao_faltas", "principal_faltas_e_justificacoes"}
            # O principal encontra-se pelas capacidades dos especialistas; o especialista é interno.
            from fleet.a2a_tools import visivel

            assert "justificações" in cartoes["principal_faltas_e_justificacoes"]["skills"][0]["tags"]
            assert visivel(cartoes["principal_faltas_e_justificacoes"], "Recrutamento")
            assert not visivel(cartoes["justificacao_faltas"], "Recrutamento")
            assert visivel(cartoes["justificacao_faltas"], "faltas e justificações")

            # 5. Em produção, a escrita é real.
            await plat.perguntar("justificacao_faltas", "producao", "regista a falta")
            assert ws.appended == [["Ana", "Falta"]]

            # 6. Uma skill ensinada ao agente: entra só na cópia de teste até ser aprovada.
            from fleet.criador import construir_ferramentas

            guardar_skill = {f.__name__: f for f in construir_ferramentas(plat)}["guardar_skill"]
            r = await guardar_skill(
                nome="calcular-dias-uteis", descricao="Calcula dias úteis de um período de faltas ou férias.",
                instrucoes="Use calcular_dias_uteis.", agentes=["justificacao_faltas"],
                ferramentas=[{"tipo": "dias_uteis", "fonte": "ferias"}],
                testes=[{"pergunta": "quantos dias úteis de 21 a 31 de dezembro?", "esperado": "8"}],
                area="Férias e ausências", dono="RH", palavras_chave=["dias úteis"], exemplos=[],
                analise_sobreposicao="Complementa o agente; sem contradições.",
            )
            assert r["status"] == "ok", r
            assert r["testa_se_com"] == "justificacao_faltas"
            assert comp.estado() == ciclo.PRODUCAO  # o agente não foi alterado
            assert set(plat.instancias) == {("justificacao_faltas", "producao"), ("justificacao_faltas", "teste"), ("principal_faltas_e_justificacoes", "producao")}
            teste_tools = {getattr(t, "name", getattr(t, "__name__", "")) for t in plat.instancias[("justificacao_faltas", "teste")].fleet_agent.agent.tools}
            assert any("Skill" in type(t).__name__ for t in plat.instancias[("justificacao_faltas", "teste")].fleet_agent.agent.tools)
            assert not any("Skill" in type(t).__name__ for t in plat.instancias[("justificacao_faltas", "producao")].fleet_agent.agent.tools)
            assert teste_tools  # sem erro ao construir

            skill = ciclo.Componente(ciclo.SKILL, "calcular-dias-uteis")
            await portal.post("/api/testes/skill/calcular-dias-uteis/correr", json={})
            await portal.post("/api/testes/skill/calcular-dias-uteis/marcar", json={"indice": 0, "ok": True})
            assert (await portal.post("/api/aprovar/skill/calcular-dias-uteis", json={"por": "Pedro"})).status_code == 200
            assert skill.estado() == ciclo.PRODUCAO
            assert set(plat.instancias) == {("justificacao_faltas", "producao"), ("principal_faltas_e_justificacoes", "producao")}
            assert any("Skill" in type(t).__name__ for t in plat.instancias[("justificacao_faltas", "producao")].fleet_agent.agent.tools)

            # 7. Alterar um agente em produção: a versão aprovada continua, a nova vai a teste.
            text = comp.ficheiro.read_text(encoding="utf-8").replace("Trata justificações", "Trata e valida justificações")
            comp.ficheiro.write_text(text, encoding="utf-8")
            await plat.sincronizar()
            assert comp.estado() == ciclo.PRODUCAO_ALTERADO
            assert set(plat.instancias) == {("justificacao_faltas", "producao"), ("justificacao_faltas", "teste"), ("principal_faltas_e_justificacoes", "producao")}
            assert all(t["ok"] is None for t in comp.resultados())  # testes voltam a zero

            # 7b. Monitorização: chamadas por agente e percurso de um pedido.
            for inst in plat.instancias.values():
                inst.fleet_agent.events.flush()
            mon = (await portal.get("/api/monitor")).json()
            faltas = {(a["agente"], a["stage"]): a for a in mon["agentes"]}
            assert faltas[("justificacao_faltas", "teste")]["simuladas"] >= 1
            assert faltas[("justificacao_faltas", "producao")]["pedidos"] >= 1
            sandbox_proc = next(p for p in mon["processos"] if p["entrada"] == "portal (test)")
            perc = (await portal.get(f"/api/monitor/{sandbox_proc['process_id']}")).json()
            tipos = [x["tipo"] for x in perc["passos"]]
            assert tipos[0] == "pedido" and tipos[-1] == "resposta" and "ferramenta" in tipos
            assert perc["passos"][-1]["texto"] == "Feito (simulado)."
            assert (await portal.get("/api/monitor/proc-nao-existe")).status_code == 404

            # 8. Retirar.
            await portal.post("/api/retirar/agente/justificacao_faltas", json={"por": "Pedro", "motivo": "fim"})
            assert comp.estado() == ciclo.RETIRADO and set(plat.instancias) == {("principal_faltas_e_justificacoes", "producao")}

            estado = (await portal.get("/api/estado")).json()
            assert {c["nome"] for c in estado["componentes"]} == {"justificacao_faltas", "calcular-dias-uteis", "principal_faltas_e_justificacoes"}
            assert (await portal.get("/")).status_code == 200
    finally:
        await plat.parar()


def test_mapa_de_relacoes(home):
    tmp, _ = home
    import yaml

    def agente(nome, instr, caps, ferramentas, chama):
        d = tmp / "agents" / nome
        d.mkdir(parents=True)
        (d / "agent.yaml").write_text(yaml.safe_dump({
            "name": nome, "description": instr, "instruction": instr, "capabilities": caps,
            "ferramentas": ferramentas, "can_call_agents": chama,
        }, allow_unicode=True), encoding="utf-8")
        return ciclo.Componente(ciclo.AGENTE, nome)

    juridico = agente("juridico", "Responde sobre o código do trabalho.", ["lei", "jurídico"], [], False)
    agente("rececionista", "Lê emails e encaminha pedidos de faltas e férias para quem trata.", ["email"],
           [{"tipo": "email_ler"}], True)
    faltas = agente("faltas", "Trata faltas. Em dúvidas de lei pergunta ao jurídico.", ["faltas"],
                    [{"tipo": "sheet_ler", "fonte": "ferias"}], True)
    agente("ferias", "Trata férias.", ["férias"], [{"tipo": "sheet_acrescentar", "fonte": "ferias"}], False)
    relacoes.registar("faltas", "juridico", "teste", "pergunta")

    m = relacoes_mapa(faltas)
    lig = {(l["de"], l["para"], l["natureza"]) for l in m["ligacoes"]}
    assert ("agente:faltas", "agente:juridico", "provavel") in lig
    assert ("agente:rececionista", "agente:faltas", "provavel") in lig
    assert ("agente:faltas", "fonte:ferias", "declarada") in lig
    assert ("agente:ferias", "fonte:ferias", "declarada") in lig
    assert ("agente:faltas", "agente:juridico", "observada") in lig
    assert any("also used by ferias" in f for f in m["resumo"])
    assert juridico.estado() == ciclo.TESTE


def test_mapa_provaveis_respeitam_as_areas(home):
    """Um agente só 'deve pedir ajuda' a quem consegue chamar: especialistas da sua área e
    principais; um especialista de outra área chega-se pelo principal dela. O nome da área
    não conta como palavra em comum."""
    tmp, _ = home
    import yaml

    def agente(nome, area, papel, instr, caps, chama):
        d = tmp / "agents" / nome
        d.mkdir(parents=True)
        (d / "agent.yaml").write_text(yaml.safe_dump({
            "name": nome, "description": instr, "instruction": instr, "capabilities": caps,
            "can_call_agents": chama, "area": area, "papel": papel,
        }, allow_unicode=True), encoding="utf-8")
        return ciclo.Componente(ciclo.AGENTE, nome)

    principal = agente("principal_ferias_e_ausencias", "Férias e ausências", "principal",
                       "Main agent of the Férias e ausências area. Ask the legal area about legal limits.", [], True)
    agente("saldos_ferias", "Férias e ausências", "especialista", "Vacation balances.", ["saldo", "ausencias"], False)
    agente("principal_juridico_laboral", "Jurídico laboral", "principal", "Main agent of Jurídico laboral.", ["laboral"], True)
    agente("duvidas_codigo_trabalho", "Jurídico laboral", "especialista", "Labour code questions.",
           ["legal", "limits", "ferias"], False)

    lig = {(l["de"], l["para"], l["natureza"]) for l in relacoes_mapa(principal)["ligacoes"]}
    assert ("agente:principal_ferias_e_ausencias", "agente:saldos_ferias", "provavel") in lig
    assert ("agente:principal_ferias_e_ausencias", "agente:principal_juridico_laboral", "provavel") in lig
    assert not any("duvidas_codigo_trabalho" in l[1] for l in lig)


def relacoes_mapa(comp):
    from fleet.relacoes_mapa import mapa

    return mapa(comp)


def test_criador_valida_antes_de_gravar(home):
    import asyncio

    from fleet.criador import construir_ferramentas

    guardar = {f.__name__: f for f in construir_ferramentas(None)}["guardar_agente"]
    r = asyncio.run(guardar(
        nome="Mau Nome", descricao="x", instrucoes="x", capacidades=[],
        ferramentas=[{"tipo": "nao_existe"}, {"tipo": "sheet_ler", "fonte": "inexistente"}],
        testes=[], area="Recrutamento", dono="",
    ))
    assert r["status"] == "erro"
    texto = " ".join(r["erros"])
    assert "lowercase" in texto and "inexistente" in texto
    assert "Test questions" in texto
    assert ciclo.listar() == []


def test_fluxo_entradas_consultas_e_saidas(home):
    tmp, _ = home
    import yaml

    from fleet.relacoes_mapa import fluxo

    def escrever(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    escrever(tmp / "agents" / "juridico" / "agent.yaml", {
        "name": "juridico", "description": "lei", "instruction": "lei", "capabilities": ["jurídico"], "can_call_agents": False})
    escrever(tmp / "agents" / "rececionista" / "agent.yaml", {
        "name": "rececionista", "description": "encaminha", "instruction": "Encaminha pedidos de faltas.",
        "capabilities": ["email"], "can_call_agents": True, "gatilhos": [{"tipo": "email_novo"}],
        "ferramentas": [{"tipo": "email_ler"}, {"tipo": "email_responder"}]})
    escrever(tmp / "agents" / "faltas" / "agent.yaml", {
        "name": "faltas", "description": "faltas", "instruction": "Trata faltas; dúvidas ao jurídico.",
        "capabilities": ["faltas"], "can_call_agents": True,
        "ferramentas": [{"tipo": "sheet_acrescentar", "fonte": "ferias"}]})
    skill = tmp / "skills" / "dias-uteis" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\n" + yaml.safe_dump({"name": "dias-uteis", "description": "dias úteis", "metadata": {
        "fleet_agentes": ["faltas"], "fleet_ferramentas": [{"tipo": "dias_uteis", "fonte": "ferias"}]}}) + "---\n\nx\n",
        encoding="utf-8")

    rec = fluxo(ciclo.Componente(ciclo.AGENTE, "rececionista"))[0]
    assert [e["nome"] for e in rec["entradas"]] == ["Portal", "HR inbox"]
    assert any(s["nome"] == "Replies to the sender by email" and s["simulado_em_teste"] for s in rec["saidas"])
    assert any(c.get("agente") == "faltas" for c in rec["consultas"])

    f = fluxo(ciclo.Componente(ciclo.AGENTE, "faltas"))[0]
    assert any(e["tipo"] == "agente" and e["nome"] == "rececionista" for e in f["entradas"])
    assert [s["nome"] for s in f["skills"]] == ["dias-uteis"]
    assert any(c["nome"].startswith("Works out working days") and c["via_skill"] == "dias-uteis" for c in f["consultas"])
    assert any(c.get("agente") == "juridico" for c in f["consultas"])
    assert f["saidas"][0]["nome"] == "Answer to the requester"
    assert "to agent rececionista" in f["saidas"][0]["descricao"]

    s = fluxo(ciclo.Componente(ciclo.SKILL, "dias-uteis"))
    assert [x["agente"]["nome"] for x in s] == ["faltas"] and s[0]["skills"][0]["destaque"]

    from fleet.relacoes_mapa import workflow

    w = workflow(ciclo.Componente(ciclo.AGENTE, "faltas"))[0]
    assert w["entradas"][-1]["tipo"] == "portal" and w["entradas"][-1]["so_teste"]
    rec_in = next(e for e in w["entradas"] if e["tipo"] == "agente" and e["nome"] == "rececionista")
    assert rec_in["via_email"] and not w["aviso"]  # o email chega pelo rececionista
    wr = workflow(ciclo.Componente(ciclo.AGENTE, "rececionista"))[0]
    assert wr["entradas"][0]["tipo"] == "email" and wr["entradas"][0]["porta_real"]
    skill = next(x for x in w["ferramentas"] if x["tipo"] == "skill")
    assert skill["id"] == "skill:dias-uteis" and skill["pai"] == w["agente"]["id"]
    assert any(x["pai"] == "skill:dias-uteis" and x["nome"].startswith("Works out working days") for x in w["ferramentas"])
    assert any(x["tipo"] == "agente" and x["nome"] == "juridico" for x in w["ferramentas"])
    assert w["saidas"][0]["tipo"] == "resposta"
    assert any(x.get("simulado_em_teste") and "Sheet ferias" in x["nome"] for x in w["saidas"])
    ws = workflow(ciclo.Componente(ciclo.SKILL, "dias-uteis"))
    assert ws[0]["agente"]["nome"] == "faltas" and any(x.get("destaque") for x in ws[0]["ferramentas"])


def test_monitor_percurso_entre_agentes():
    from fleet import monitor

    def ev(t, ag, e, d, pid="proc-1"):
        return {"timestamp": f"2026-12-19T10:00:0{t}.000+00:00", "process_id": pid, "trace_id": "t",
                "agente": ag, "evento": e, "detalhe": d}

    eventos = [
        ev(0, "rececionista", "pedido_recebido", "via caixa de email: Posso faltar dia 3?"),
        ev(1, "rececionista", "chamada_agente", "faltas: Posso faltar dia 3?"),
        ev(2, "faltas", "pedido_recebido", "via agente rececionista: Posso faltar dia 3?"),
        ev(3, "faltas", "ferramenta", "ler_ferias [ok] separador=Saldos"),
        ev(4, "faltas", "resposta_enviada", "Pode."),
        ev(5, "rececionista", "resposta_agente", "faltas: Pode."),
        ev(6, "rececionista", "ferramenta", "responder_email [ok] email_id=1"),
        ev(7, "rececionista", "resposta_enviada", "Respondi."),
        ev(8, "faltas@teste", "pedido_recebido", "via portal (teste): ola", pid="proc-2"),
    ]
    r = monitor.resumo(eventos)
    por = {(a["agente"], a["stage"]): a for a in r["agentes"]}
    assert por[("faltas", "producao")]["pedidos"] == 1
    assert por[("faltas", "producao")]["de_outros_agentes"] == 1
    assert por[("rececionista", "producao")]["chamadas_a_outros"] == 1
    assert por[("faltas", "teste")]["pedidos"] == 1
    p1 = next(p for p in r["processos"] if p["process_id"] == "proc-1")
    assert p1["entrada"] == "caixa de email" and p1["agentes"] == ["rececionista", "faltas"]
    assert p1["estado"] == "respondido" and p1["duracao_s"] == 7.0
    assert monitor.resumo(eventos, "teste")["total_processos"] == 1

    perc = monitor.percurso(eventos, "proc-1")
    assert perc["raias"] == ["entrada", "rececionista", "faltas", "saida"]
    assert [(x["de"], x["para"], x["tipo"]) for x in perc["passos"]] == [
        ("entrada", "rececionista", "pedido"),
        ("rececionista", "faltas", "chamada"),
        ("faltas", "faltas", "ferramenta"),
        ("faltas", "rececionista", "resposta_agente"),
        ("rececionista", "rececionista", "ferramenta"),
        ("rececionista", "saida", "resposta"),
    ]


def test_procurar_agentes_parecidos_para_decidir(home):
    tmp, _ = home
    import yaml

    from fleet.criador import agentes_parecidos

    for nome, desc, caps in [
        ("ferias", "Trata pedidos de férias e saldos de dias de férias.", ["férias", "saldos"]),
        ("juridico", "Responde a dúvidas sobre o Código do Trabalho.", ["lei"]),
    ]:
        d = tmp / "agents" / nome
        d.mkdir(parents=True)
        (d / "agent.yaml").write_text(yaml.safe_dump(
            {"name": nome, "description": desc, "instruction": desc, "capabilities": caps}, allow_unicode=True), encoding="utf-8")
    r = agentes_parecidos("calcular os dias úteis de um pedido de férias")
    assert r[0]["nome"] == "ferias" and "ferias" in r[0]["palavras_em_comum"]
    assert agentes_parecidos("tratar justificações de faltas por email") == []
    assert agentes_parecidos("juridico") == []  # só o nome não chega


def test_a_sobreposicao_compara_o_cartao_e_nao_o_nome(home):
    import yaml

    from fleet import sobreposicao

    for nome, caps in [("ferias_saldos", ["viagens de grupo"]), ("descanso", ["saldo de dias de férias"])]:
        d = home[0] / "agents" / nome
        d.mkdir(parents=True)
        (d / "agent.yaml").write_text(yaml.safe_dump(
            {"name": nome, "description": "Ajuda.", "capabilities": caps}, allow_unicode=True), encoding="utf-8")
    cands = sobreposicao.candidatos("Diz o saldo de férias e os dias", capacidades=["férias"])
    assert [c["nome"] for c in cands] == ["descanso"] and sobreposicao.precisa_de_analise(cands)


def test_area_define_o_aprovador_e_sobreposicao_obrigatoria(home):
    import asyncio

    from fleet.criador import construir_ferramentas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    base = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "sheet_acrescentar", "fonte": "ferias"}])
    r = asyncio.run(t["guardar_agente"](**base))
    assert r["status"] == "ok" and r["aprovador"] == "Pedro" and r["area"] == "Faltas e justificações"
    comp = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas")
    assert comp.area == "Faltas e justificações"
    assert any(h["evento"] == "verificacao_sobreposicao" for h in comp.ler_ciclo()["historico"])

    # Um segundo agente parecido não é gravado sem a análise de sobreposição.
    outro = dict(base, nome="registo_faltas", descricao="Regista justificações de faltas dos colaboradores.",
                 analise_sobreposicao="")
    r = asyncio.run(t["guardar_agente"](**outro))
    assert r["status"] == "erro" and any("justificacao_faltas" in e for e in r["erros"])
    v = asyncio.run(t["verificar_sobreposicao"](outro["descricao"], outro["instrucoes"], outro["capacidades"]))
    assert v["analise_obrigatoria"] and v["candidatos"][0]["nome"] == "justificacao_faltas"
    assert "instrucoes" in v["candidatos"][0]

    # A aprovação usa o aprovador ou suplente que a lista tem AGORA para a área.
    from fleet import aprovadores

    assert [a["area"] for a in t["ver_areas"]()["areas"]] == ["Faltas e justificações", "Férias e ausências"]
    principal = ciclo.Componente(ciclo.AGENTE, "principal_faltas_e_justificacoes")
    for c in (comp, principal):
        for i in range(len(c.resultados())):
            c.guardar_resposta(i, "ok")
            c.marcar(i, True, por="Pedro")
    # Correr um teste outra vez apaga a marca e quem marcou; a mensagem diz qual falta.
    principal.guardar_resposta(0, "outra")
    assert principal.resultados()[0]["ok"] is None and principal.resultados()[0]["por"] == ""
    assert any("principal_faltas_e_justificacoes" in m and "not marked yet: test 1" in m
               for m in comp.motivos_para_nao_aprovar("Pedro"))
    principal.marcar(0, True, por="Pedro")
    [motivo] = comp.motivos_para_nao_aprovar("Marta")
    assert motivo.startswith("Only Pedro can approve (area Faltas e justificações)")
    # Também pelo email da área, ou "Nome <email>"; o nome completo só se for o da lista.
    aprovadores.limpar_cache()
    linhas = aprovadores._ler()
    aprovadores._ler = lambda: [{**r, "email": "pedro@exemplo.pt"} if r["area"] == "Faltas e justificações" else r for r in linhas]
    assert comp.motivos_para_nao_aprovar("PEDRO@exemplo.pt") == []
    assert comp.motivos_para_nao_aprovar("Pedro Oliveira <pedro@exemplo.pt>") == []
    assert comp.motivos_para_nao_aprovar("Pedro Oliveira") != []
    assert comp.resumo()["aprovadores_autorizados"] == ["Pedro"]
    assert comp.motivos_para_nao_aprovar("pedro") == []
    aprovadores.limpar_cache()
    aprovadores._ler = lambda: [{"area": "Faltas e justificações", "aprovador": "Rui", "suplente": "Marta", "ativo": "sim"}]
    assert comp.motivos_para_nao_aprovar("Marta") == []
    assert comp.motivos_para_nao_aprovar("Pedro") != []


async def test_portal_e_executor_separados(home):
    """Como nos contentores: portal (cópias de teste) e executor partilhado (produção)."""
    import asyncio

    import uvicorn

    from fleet import registry_client
    from fleet.executor import Executor
    from fleet.plataforma import Plataforma, _Server

    tmp, ws = home
    plat = Plataforma(
        host="127.0.0.1", registry_port=free_port(), portal_port=free_port(), base_port=free_port(),
        model_factory=lambda nome, stage: AgenteFalso(), criador_model=CriadorFalso(),
        fases=("teste",),
    )
    await plat.iniciar(gatilhos=False)
    porta = free_port()
    executor = Executor(public_host="127.0.0.1", port=porta, sincronizar_a_cada=0, gatilhos=False,
                        model_factory=lambda nome, stage: AgenteFalso())
    server = _Server(uvicorn.Config(executor, host="127.0.0.1", port=porta, log_level="warning"))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.05)
        async with httpx.AsyncClient(base_url=plat.portal_url, timeout=30) as portal:
            await portal.post("/api/criador", json={"texto": "Sim, pode criar."})
            await portal.post("/api/testes/agente/justificacao_faltas/correr", json={})
            for nome in ("justificacao_faltas", "principal_faltas_e_justificacoes"):
                await portal.post(f"/api/testes/agente/{nome}/correr", json={})
                for i in range(2):
                    await portal.post(f"/api/testes/agente/{nome}/marcar", json={"indice": i, "ok": True})
            r = await portal.post("/api/aprovar/agente/justificacao_faltas", json={"por": "Pedro"})
            assert r.status_code == 200, r.text
        # O portal não corre produção; o executor regista o agente com o seu endereço.
        assert set(plat.instancias) == set()
        await executor.sincronizar()
        card = await registry_client.get_card("justificacao_faltas")
        url = card["supportedInterfaces"][0]["url"]
        assert url == f"http://127.0.0.1:{porta}/agentes/justificacao_faltas/"
        assert executor.carregados == {}  # só carrega quando é chamado

        # Chamada A2A real, pelo endereço do cartão.
        from a2a.client import ClientConfig, create_client
        from a2a.client.card_resolver import parse_agent_card
        from a2a.helpers.proto_helpers import get_stream_response_text, new_text_message
        from a2a.types import Role, SendMessageRequest

        client = await create_client(parse_agent_card(card), client_config=ClientConfig(streaming=False))
        textos = []
        async with client:
            async for resp in client.send_message(SendMessageRequest(message=new_text_message("regista a falta", role=Role.ROLE_USER))):
                if t := get_stream_response_text(resp):
                    textos.append(t)
        assert "Feito (ok)" in " ".join(textos), textos
        assert ws.appended == [["Ana", "Falta"]]
        assert list(executor.carregados) == ["justificacao_faltas"]
        async with httpx.AsyncClient(timeout=10) as h:
            assert (await h.get(f"http://127.0.0.1:{porta}/agentes/nao_existe/")).status_code == 404

        # Retirar no portal -> o executor tira-o do registo na sincronização seguinte.
        async with httpx.AsyncClient(base_url=plat.portal_url, timeout=30) as portal:
            await portal.post("/api/retirar/agente/justificacao_faltas", json={"por": "Pedro", "motivo": "fim"})
        await executor.sincronizar()
        assert await registry_client.get_card("justificacao_faltas") is None
        assert executor.carregados == {}
    finally:
        server.should_exit = True
        await task
        await plat.parar()


def test_area_que_nao_existe_fica_em_rascunho_ate_os_administradores_a_criarem(home):
    import asyncio

    from fleet import aprovadores, areas, pendentes
    from fleet.criador import construir_ferramentas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    novo = dict(AGENTE_FALTAS, nome="compras_material", descricao="Trata pedidos de compra de material.",
                capacidades=["compras"], area="Compras", ferramentas=[{"tipo": "sheet_ler", "fonte": "ferias"}],
                instrucoes="Regista pedidos de compra.")
    r = asyncio.run(t["guardar_agente"](**novo))
    assert r["status"] == "ok" and "DRAFT" in r["aviso"], r
    comp = ciclo.Componente(ciclo.AGENTE, "compras_material")
    assert comp.estado() == ciclo.RASCUNHO and not comp.em_teste  # não corre, nem para testar
    assert r["agente_principal_da_area"] is None and areas.principal_da_area("Compras") is None
    assert any("Requirement missing" in m for m in comp.motivos_para_nao_aprovar("Pedro"))
    [linha] = pendentes.listar_locais()
    assert linha["tipo"] == "area_em_falta" and linha["area"] == "Compras" and linha["agente"] == "compras_material"

    # Nomes de principais estão reservados à plataforma.
    r = asyncio.run(t["guardar_agente"](**dict(novo, nome="principal_compras")))
    assert r["status"] == "erro" and any("main agents" in e for e in r["erros"])

    # Os administradores acrescentam a área: na sincronização seguinte volta a teste e ganha principal.
    antigo = aprovadores._ler
    aprovadores._ler = lambda: [*antigo(), {"area": "Compras", "aprovador": "Rui", "suplente": "", "ativo": "sim"}]
    aprovadores.limpar_cache()
    mudancas = areas.manter()
    assert comp.estado() == ciclo.TESTE and len(mudancas) == 2
    principal = areas.principal_da_area("compras")
    assert principal is not None and principal.nome == "principal_compras" and principal.estado() == ciclo.TESTE
    assert principal.motivos_para_nao_aprovar()[0].startswith("The main agent doesn't go to production on its own")
    assert areas.manter() == []


def test_agente_antigo_com_area_ganha_principal(home):
    from fleet import areas

    comp = ciclo.Componente(ciclo.AGENTE, "duvidas_codigo_trabalho")
    comp.dir.mkdir(parents=True)
    comp.ficheiro.write_text(
        "name: duvidas_codigo_trabalho\ndescription: Dúvidas sobre o Código do Trabalho\n"
        "area: Férias e ausências\ncapabilities: [férias]\n"
        "testes:\n  - pergunta: quantos dias de férias?\n    esperado: 22\n",
        encoding="utf-8",
    )
    comp.registar("guardado")
    assert areas.manter() == ["principal_ferias_e_ausencias: created for the Férias e ausências area"]
    p = ciclo.Componente(ciclo.AGENTE, "principal_ferias_e_ausencias")
    assert p.area == "Férias e ausências" and p.testes[0]["pergunta"] == "quantos dias de férias?"
    assert p.aprovador == "Pedro"


def test_principal_regista_sem_dono_e_triagem_e_pede_perguntas_entre_areas(home):
    import asyncio
    from types import SimpleNamespace

    from fleet import areas, pendentes
    from fleet.builder import FleetAgent
    from fleet.criador import construir_ferramentas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    base = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "sheet_acrescentar", "fonte": "ferias"}])
    assert asyncio.run(t["guardar_agente"](**base))["status"] == "ok"
    p = ciclo.Componente(ciclo.AGENTE, "principal_faltas_e_justificacoes")

    # Ferramentas do principal: encaminhar, e registar o que não tem dono ou precisa de triagem.
    teste = FleetAgent(p.dir, model=AgenteFalso(), stage="teste")
    nomes = {getattr(x, "__name__", getattr(x, "name", "")) for x in teste.agent.tools}
    assert {"especialistas_da_area", "registar_sem_dono", "enviar_para_triagem", "find_agents", "call_agent"} <= nomes
    tools = {x.__name__: x for x in teste.agent.tools if hasattr(x, "__name__")}
    ctx = SimpleNamespace(state={"process_id": "proc-1"})
    assert tools["registar_sem_dono"]("comprar um portátil", "nenhuma área de compras", ctx)["status"] == "simulado"
    assert pendentes.listar_locais() == []
    # Em produção fica registado, com o processo.
    import shutil

    shutil.copytree(p.dir, p.dir_publicado)
    prod = FleetAgent(p.dir_publicado, model=AgenteFalso())
    tools = {x.__name__: x for x in prod.agent.tools if hasattr(x, "__name__")}
    assert tools["registar_sem_dono"]("comprar um portátil", "nenhuma área de compras", ctx)["status"] == "ok"
    assert tools["enviar_para_triagem"]("falta e férias no mesmo dia", "faltas ou férias?", ctx)["status"] == "ok"
    linhas = pendentes.listar_locais()
    assert [(l["tipo"], l["area"], l["processo"]) for l in linhas] == [
        ("sem_dono", "Faltas e justificações", "proc-1"), ("triagem", "Faltas e justificações", "proc-1")]

    # Com outra área que já tem principal em produção, o criador exige uma pergunta entre áreas.
    import json

    c = p.ler_ciclo()
    c["versao_publicada"] = p.versao()
    (p.dir / "ciclo.json").write_text(json.dumps(c), encoding="utf-8")
    from fleet import cache_ficheiros

    cache_ficheiros.limpar()  # escrita por fora da plataforma: a cache só a veria ao fim de 10 s
    assert areas.outras_areas_com_principal("Férias e ausências") == ["Faltas e justificações"]
    ferias = dict(base, nome="marcacao_ferias", descricao="Marca férias.", capacidades=["marcar férias"],
                  ferramentas=[{"tipo": "data_hoje"}],
                  instrucoes="Marca férias na Sheet.", area="Férias e ausências", analise_sobreposicao="ok")
    r = asyncio.run(t["guardar_agente"](**ferias))
    assert r["status"] == "erro" and any("entre_areas" in e for e in r["erros"])
    testes = [*ferias["testes"], {"pergunta": "quero férias dia 5 e justificar a falta de dia 4", "esperado": "as duas partes", "entre_areas": True}]
    r = asyncio.run(t["guardar_agente"](**dict(ferias, testes=testes)))
    assert r["status"] == "ok", r
    pf = ciclo.Componente(ciclo.AGENTE, r["agente_principal_da_area"])
    assert pf.testes[-1]["entre_areas"] and "other area" in pf.testes[-1]["esperado"]


def test_cada_recurso_tem_um_dono_e_os_outros_pedem_lhe(home):
    import asyncio

    from fleet import recursos
    from fleet.criador import construir_ferramentas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    base = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "sheet_acrescentar", "fonte": "ferias"}], gatilho_email=True)
    r = asyncio.run(t["guardar_agente"](**base))
    assert r["status"] == "ok" and r["dono_de"] == ["caixa_rh", "ferias"], r
    assert recursos.dono_da_fonte("ferias") == "justificacao_faltas"
    assert {f["nome"]: f["dono"] for f in t["ver_donos_de_recursos"]()["fontes"]}["caixa_rh"] == "justificacao_faltas"

    # Outro agente não usa a Sheet nem vigia a caixa: pede ao dono.
    novo = dict(AGENTE_FALTAS, nome="saldos_ferias", descricao="Responde a saldos de férias.",
                capacidades=["saldos"], instrucoes="Diz o saldo de férias.", area="Férias e ausências",
                ferramentas=[{"tipo": "sheet_ler", "fonte": "ferias"}], gatilho_email=True,
                analise_sobreposicao="ok")
    r = asyncio.run(t["guardar_agente"](**novo))
    erros = " ".join(r["erros"])
    assert "belongs to agent justificacao_faltas" in erros and "already watched by agent justificacao_faltas" in erros
    # Sem a Sheet, grava-se. Nenhuma ligação fica escrita: descobre o dono num pedido concreto.
    r = asyncio.run(t["guardar_agente"](**dict(novo, ferramentas=[], gatilho_email=False)))
    assert r["status"] == "ok", r
    d = ciclo.Componente(ciclo.AGENTE, "saldos_ferias").definicao()
    assert "depende_de" not in d and d["can_call_agents"] is True

    # O dono fixado em fontes.yaml vale mais do que o primeiro a usar.
    tmp, _ = home
    (tmp / "fontes.yaml").write_text(
        (tmp / "fontes.yaml").read_text(encoding="utf-8").replace("descricao: Dados de férias", "descricao: Dados de férias\n    dono: saldos_ferias"),
        encoding="utf-8",
    )
    assert recursos.dono_da_fonte("ferias") == "saldos_ferias"


def test_ligacao_descoberta_por_pesquisa_fica_por_aprovar_pelo_dono(home):
    import asyncio

    from fleet.criador import construir_ferramentas
    from fleet.relacoes_mapa import mapa

    t = {f.__name__: f for f in construir_ferramentas(None)}
    assert asyncio.run(t["guardar_agente"](**dict(AGENTE_FALTAS, ferramentas=[{"tipo": "agentes_chamar"}])))["status"] == "ok"
    outro = dict(AGENTE_FALTAS, nome="faltas_formacao", descricao="Faltas por formação.", capacidades=["formação"],
                 instrucoes="Trata faltas por formação.", ferramentas=[{"tipo": "agentes_chamar"}], analise_sobreposicao="ok")
    assert asyncio.run(t["guardar_agente"](**outro))["status"] == "ok"
    faltas = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas")

    # Chamadas nos testes: ao principal e do principal aos especialistas não precisam de aprovação.
    relacoes.registar("faltas_formacao", "principal_faltas_e_justificacoes", "teste")
    relacoes.registar("principal_faltas_e_justificacoes", "justificacao_faltas", "teste")
    assert mapa(faltas)["ligacoes_por_aprovar"] == []
    # Uma chamada direta, não declarada, fica por aprovar pelo aprovador de quem é chamado.
    relacoes.registar("faltas_formacao", "justificacao_faltas", "teste")
    m = mapa(faltas)
    assert m["ligacoes_por_aprovar"] == [{"de": "faltas_formacao", "para": "justificacao_faltas", "area": "Faltas e justificações"}]
    assert any("has to approve" in f for f in m["resumo"])
    with pytest.raises(PermissionError):
        faltas.aprovar_ligacao("faltas_formacao", "Marta")
    faltas.aprovar_ligacao("faltas_formacao", "Pedro")
    m = mapa(faltas)
    assert m["ligacoes_por_aprovar"] == []
    assert any(l["rotulo"] == "approved link" for l in m["ligacoes"])


def test_ferramenta_em_falta_ou_sem_autorizacao_deixa_em_rascunho(home, monkeypatch):
    import asyncio

    from fleet import areas, pendentes, permissoes
    from fleet.criador import construir_ferramentas

    linhas = [{"area": "Faltas e justificações", "ferramenta": "sheet_ler", "fonte": "ferias", "confirmado_por": "Pedro"}]
    monkeypatch.setattr(permissoes, "_ler", lambda: linhas)
    permissoes.limpar_cache()
    assert permissoes.permitida("faltas e justificações", "sheet_ler", "ferias") is True
    assert permissoes.permitida("Faltas e justificações", "sheet_acrescentar", "ferias") is False
    assert permissoes.permitida("Recrutamento", "data_hoje") is True  # livre

    t = {f.__name__: f for f in construir_ferramentas(None)}
    pedido = dict(AGENTE_FALTAS, ferramentas=[
        {"tipo": "sheet_acrescentar", "fonte": "ferias"},
        {"tipo": "assinar_pdf", "descricao": "Assina digitalmente um PDF"},
    ])
    r = asyncio.run(t["guardar_agente"](**pedido))
    assert r["status"] == "ok" and "DRAFT" in r["aviso"], r
    comp = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas")
    assert comp.estado() == ciclo.RASCUNHO
    assert {p["tipo"] for p in comp.pendencias()} == {"ferramenta_em_falta", "permissao_em_falta"}
    assert comp.definicao()["ferramentas_pedidas"] == [{"tipo": "assinar_pdf", "descricao": "Assina digitalmente um PDF"}]
    assert {l["tipo"] for l in pendentes.listar_locais()} == {"ferramenta_em_falta", "permissao_em_falta"}
    # O principal só aparece quando houver um especialista a entrar em teste.
    assert r["agente_principal_da_area"] is None and areas.principal_da_area("Faltas e justificações") is None
    pend = {x["tipo"]: x for x in pendentes.requisitos_em_falta()}
    assert pend["ferramenta_em_falta"]["responsavel"] == "Technical team"
    assert pend["permissao_em_falta"]["responsavel"] == "Approver of Faltas e justificações (Pedro)"
    assert all(x["desde"] and x["ligacao"] == "#agente/justificacao_faltas" for x in pend.values())

    # O aprovador confirma a ferramenta: a pendência de autorização resolve-se sozinha.
    linhas.append({"area": "Faltas e justificações", "ferramenta": "sheet_acrescentar", "fonte": "", "confirmado_por": "Pedro"})
    permissoes.limpar_cache()
    assert "justificacao_faltas: tools authorised by the area" in areas.manter()
    assert [p["tipo"] for p in comp.pendencias()] == ["ferramenta_em_falta"]
    # A equipa técnica não tem a ferramenta: o criador grava sem ela e o rascunho sai.
    r = asyncio.run(t["guardar_agente"](**dict(AGENTE_FALTAS, ferramentas=[{"tipo": "sheet_acrescentar", "fonte": "ferias"}],
                                                alterar_existente=True)))
    assert r["status"] == "ok" and r["aviso"] == "" and comp.estado() == ciclo.TESTE, r
    assert pendentes.requisitos_em_falta() == []


def _copias():
    from fleet.plataforma import copias_desejadas

    return set(copias_desejadas({}))


def test_uma_alteracao_com_requisitos_em_falta_nao_entra_em_teste_e_a_producao_continua(home, monkeypatch):
    import asyncio

    from fleet import areas, cartoes
    from fleet.criador import construir_ferramentas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    base = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "data_hoje"}])
    assert asyncio.run(t["guardar_agente"](**base))["status"] == "ok"
    comp = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas")
    comp.publicar("Pedro")
    assinar = {"tipo": "assinar_pdf", "descricao": "Assina um PDF"}
    assert asyncio.run(t["guardar_agente"](**dict(base, ferramentas=[assinar], alterar_existente=True)))["status"] == "ok"
    assert comp.estado() == ciclo.PRODUCAO_ALTERADO and not comp.em_teste
    # Só a versão aprovada corre, e a nova não pode ser aprovada.
    assert ("justificacao_faltas", "producao") in _copias() and ("justificacao_faltas", "teste") not in _copias()
    assert any("assinar_pdf" in m for m in comp.motivos_para_nao_aprovar("Pedro"))

    # A equipa técnica põe a ferramenta no catálogo: o agente passa a usá-la e entra em teste sozinho.
    monkeypatch.setitem(catalogo.CATALOGO, "assinar_pdf", catalogo.CATALOGO["data_hoje"])
    assert "justificacao_faltas: the tools it was waiting for are in the catalogue" in areas.manter()
    assert comp.definicao()["ferramentas"] == [{"tipo": "assinar_pdf"}] and "ferramentas_pedidas" not in comp.definicao()
    assert comp.pendencias() == [] and comp.em_teste and ("justificacao_faltas", "teste") in _copias()
    assert [c["fase"] for c in cartoes.gerados()] == ["producao"]


async def test_um_rascunho_nao_corre_nem_fica_no_registo(home):
    from fleet import cartoes, registry_client
    from fleet.criador import construir_ferramentas
    from fleet.plataforma import Plataforma

    plat = Plataforma(host="127.0.0.1", registry_port=free_port(), portal_port=free_port(), base_port=free_port(),
                      model_factory=lambda nome, stage: AgenteFalso(), criador_model=CriadorFalso())
    t = {f.__name__: f for f in construir_ferramentas(None)}
    pedido = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "assinar_pdf", "descricao": "Assina um PDF"}])
    assert (await t["guardar_agente"](**pedido))["status"] == "ok"
    await plat.iniciar(gatilhos=False)
    try:
        assert plat.instancias == {}
        # Uma cópia de teste que ficou no registo de um arranque anterior sai de lá.
        cartao = {"name": "justificacao_faltas", "description": "Faltas", "skills": []}
        assert await registry_client.register(cartao, stage="teste")
        plat._registo_limpo = False
        await plat.sincronizar()
        assert await registry_client.listar("teste") == []
        # O assistente continua a saber que existe, pelo cartão que vai publicar.
        [c] = await cartoes.do_registo()
        assert (c["nome"], c["fase"], c["origem"]) == ("justificacao_faltas", "rascunho", "definition")
        async with httpx.AsyncClient(base_url=plat.portal_url, timeout=30) as portal:
            r = await portal.post("/api/sandbox/agente/justificacao_faltas", json={"texto": "olá"})
            assert r.status_code == 409 and "assinar_pdf" in r.json()["detail"]
            [p] = (await portal.get("/api/pendentes")).json()["pendentes"]
            assert "assinar_pdf" in p["detalhe"] and p["responsavel"] == "Technical team"
            catalogo.CATALOGO["assinar_pdf"] = catalogo.CATALOGO["data_hoje"]
            try:
                r = await portal.post("/api/pendentes/verificar", json={})
                assert r.json()["pendentes"] == [] and ("justificacao_faltas", "teste") in plat.instancias
                assert ("principal_faltas_e_justificacoes", "teste") in plat.instancias
            finally:
                del catalogo.CATALOGO["assinar_pdf"]
    finally:
        await plat.parar()


async def test_ferramentas_pelo_servidor_mcp(home, monkeypatch):
    """As ferramentas do catálogo pelo servidor MCP fleet-workspace, com permissões por área."""
    import asyncio

    import uvicorn

    from fleet import mcp_workspace, permissoes
    from fleet.builder import FleetAgent
    from fleet.plataforma import _Server, conversar
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService

    tmp, ws = home
    porta = free_port()
    server = _Server(uvicorn.Config(mcp_workspace.app(), host="127.0.0.1", port=porta, log_level="warning"))
    task = asyncio.create_task(server.serve())
    monkeypatch.setenv("FLEET_MCP_URL", f"http://127.0.0.1:{porta}/mcp")
    try:
        while not server.started:
            await asyncio.sleep(0.05)
        spec = await mcp_workspace.toolspec()
        nomes = {x["name"] for x in spec["tools"]}
        ler = next(x for x in spec["tools"] if x["name"] == "ler_ferias")
        assert ler["inputSchema"]["required"] == ["separador"] and "ctx" not in ler["inputSchema"]["properties"]
        assert next(x for x in spec["tools"] if x["name"] == "data_hoje")["inputSchema"]["type"] == "object"
        assert {"ler_ferias", "acrescentar_linha_ferias", "responder_email", "calcular_dias_uteis",
                "calcular_dias_uteis_ferias"} <= nomes
        async with httpx.AsyncClient() as h:
            assert "ler_ferias" in (await h.get(f"http://127.0.0.1:{porta}/health")).json()["ferramentas"]

        d = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas").dir
        d.mkdir(parents=True)
        (d / "agent.yaml").write_text(
            "name: justificacao_faltas\ndescription: Faltas\narea: Faltas e justificações\n"
            "ferramentas:\n  - tipo: sheet_acrescentar\n    fonte: ferias\ncan_call_agents: false\n",
            encoding="utf-8",
        )

        async def pergunta(stage: str) -> dict:
            fa = FleetAgent(d, model=AgenteFalso(), stage=stage)
            runner = Runner(app_name=f"t_{stage}", agent=fa.agent, session_service=InMemorySessionService())
            try:
                return await conversar(runner, "regista a falta", None, "testes")
            finally:
                for t in fa.agent.tools:
                    if hasattr(t, "close"):
                        await t.close()

        r = await pergunta("teste")
        assert r["ferramentas"][0]["nome"] == "acrescentar_linha_ferias", r
        assert "simulado" in str(r["ferramentas"][0]["resultado"]) and ws.appended == []
        r = await pergunta("producao")
        assert ws.appended == [["Ana", "Falta"]], r

        # Sem autorização da área, o servidor recusa.
        monkeypatch.setattr(permissoes, "_ler", lambda: [])
        permissoes.limpar_cache()
        r = await pergunta("producao")
        assert "is not authorised" in str(r["ferramentas"][0]["resultado"]) and len(ws.appended) == 1
    finally:
        permissoes.limpar_cache()
        server.should_exit = True
        await task


def test_perguntas_do_principal_acompanham_os_especialistas_enquanto_esta_em_teste(home):
    import asyncio

    from fleet import areas
    from fleet.criador import construir_ferramentas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    base = dict(AGENTE_FALTAS, ferramentas=[{"tipo": "data_hoje"}])
    assert asyncio.run(t["guardar_agente"](**base))["status"] == "ok"
    p = ciclo.Componente(ciclo.AGENTE, "principal_faltas_e_justificacoes")
    assert [x["pergunta"] for x in p.testes] == [x["pergunta"] for x in base["testes"]]

    # O especialista muda as perguntas: o principal (ainda em teste) acompanha.
    novas = [{"pergunta": "a falta de dia 3 está justificada?", "esperado": "Sim, com atestado"}]
    r = asyncio.run(t["guardar_agente"](**dict(base, testes=novas, alterar_existente=True)))
    assert r["status"] == "ok", r
    assert [x["pergunta"] for x in p.testes] == ["a falta de dia 3 está justificada?"]
    assert "Sim, com atestado" in p.testes[0]["esperado"]
    assert p.definicao()["papel"] == "principal"
    assert areas.atualizar_testes_principais() == []  # já está igual

    # Um segundo especialista da área junta as suas perguntas.
    outro = dict(base, nome="faltas_formacao", descricao="Faltas por formação.", capacidades=["formação"],
                 instrucoes="Trata faltas por formação.", analise_sobreposicao="ok",
                 testes=[{"pergunta": "faltei para uma formação", "esperado": "Regista"}])
    assert asyncio.run(t["guardar_agente"](**outro))["status"] == "ok"
    assert {x["pergunta"] for x in p.testes} == {"a falta de dia 3 está justificada?", "faltei para uma formação"}

    # Em produção, o principal não é mexido (obrigava a nova aprovação).
    import json
    import shutil

    shutil.copytree(p.dir, p.dir_publicado)
    c = p.ler_ciclo()
    c["versao_publicada"] = p.versao()
    (p.dir / "ciclo.json").write_text(json.dumps(c), encoding="utf-8")
    antes = p.testes
    asyncio.run(t["guardar_agente"](**dict(outro, testes=[{"pergunta": "outra", "esperado": "x"}], alterar_existente=True)))
    assert p.testes == antes


def test_skill_com_ferramenta_em_falta_fica_em_rascunho(home, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from fleet import areas, pendentes
    from fleet.criador import construir_ferramentas
    from fleet.plataforma import copias_desejadas

    t = {f.__name__: f for f in construir_ferramentas(None)}
    assert asyncio.run(t["guardar_agente"](**dict(AGENTE_FALTAS, ferramentas=[{"tipo": "data_hoje"}])))["status"] == "ok"
    agente = ciclo.Componente(ciclo.AGENTE, "justificacao_faltas")

    def extra():
        return copias_desejadas({})[("justificacao_faltas", "teste")]["extra"]

    skill = dict(
        nome="avisar-por-sms", descricao="Avisa por SMS.", instrucoes="Envia o SMS.", agentes=["justificacao_faltas"],
        ferramentas=[{"tipo": "data_hoje"}, {"tipo": "sms_enviar", "descricao": "Sends an SMS"}, {"tipo": "sms_ler", "descricao": "Reads SMS"}],
        testes=[{"pergunta": "avisa", "esperado": "avisa"}], area="Faltas e justificações", dono="RH",
        palavras_chave=["sms"], exemplos=["avisa"], analise_sobreposicao="ok")
    r = asyncio.run(t["guardar_skill"](**skill))
    assert r["status"] == "ok" and r["estado"] == ciclo.RASCUNHO and "skill stays as a DRAFT" in r["aviso"], r
    comp = ciclo.Componente(ciclo.SKILL, "avisar-por-sms")
    assert comp.ferramentas == [{"tipo": "data_hoje"}] and [f["tipo"] for f in comp.ferramentas_pedidas] == ["sms_enviar", "sms_ler"]
    # Não corre, não se aprova, e o que falta está no menu Pending. O agente continua em teste sem ela.
    assert not comp.em_teste and agente.em_teste and extra() == []
    assert any("sms_enviar" in m and "sms_ler" in m for m in comp.motivos_para_nao_aprovar("Pedro"))
    [p] = pendentes.requisitos_em_falta()
    assert p["responsavel"] == "Technical team" and p["ligacao"] == "#skill/avisar-por-sms"

    from fastapi.testclient import TestClient

    from fleet.portal import create_app
    # O agente corre, mas sem o skill: testá-lo agora não provava nada.
    plat = SimpleNamespace(instancias={("justificacao_faltas", "teste"): object()}, erros={})
    r = TestClient(create_app(plat)).post("/api/sandbox/skill/avisar-por-sms", json={"texto": "avisa"})
    assert r.status_code == 409 and "sms_enviar" in r.json()["detail"]

    # Só entra em teste quando estiverem todas no catálogo.
    monkeypatch.setitem(catalogo.CATALOGO, "sms_enviar", catalogo.CATALOGO["data_hoje"])
    assert areas.manter() == [] and comp.estado() == ciclo.RASCUNHO
    monkeypatch.setitem(catalogo.CATALOGO, "sms_ler", catalogo.CATALOGO["data_hoje"])
    assert areas.manter() == ["avisar-por-sms: the tools it was waiting for are in the catalogue"]
    assert comp.estado() == ciclo.TESTE and comp.ferramentas_pedidas == [] and extra() == ["avisar-por-sms"]
    assert [f["tipo"] for f in comp.ferramentas] == ["data_hoje", "sms_enviar", "sms_ler"]

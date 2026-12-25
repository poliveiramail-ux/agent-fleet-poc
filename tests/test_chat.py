"""Chat dos colaboradores (/chat): só fala com agentes em produção, pelo principal da área."""

from __future__ import annotations

import csv
from typing import AsyncGenerator

import httpx
from google.adk.models import BaseLlm, LlmRequest, LlmResponse

from fleet import ciclo
from fleet.chat import areas_em_producao
from test_criador_ciclo import AgenteFalso, CriadorFalso, _call, _text, free_port, home  # noqa: F401


class RececaoFalsa(BaseLlm):
    """Faz o papel da receção: vê as áreas, passa o pedido à primeira e devolve a resposta."""

    model: str = "rececao-falsa"

    async def generate_content_async(self, llm_request: LlmRequest, stream: bool = False) -> AsyncGenerator[LlmResponse, None]:
        last = llm_request.contents[-1]
        fr = [p.function_response for p in last.parts if p.function_response]
        if not fr:
            yield _call("areas_disponiveis", {})
        elif fr[0].name == "areas_disponiveis":
            lista = fr[0].response["areas"]
            if not lista:
                yield _text("No area handles this yet.")
            else:
                yield _call("perguntar_area", {"area": lista[0]["area"], "pedido": "Que faltas são justificadas?"})
        else:
            r = fr[0].response
            yield _text(f"{r.get('response') or r.get('error')} ({r.get('area', '')})")


def fabrica(nome: str, stage: str) -> BaseLlm:
    return RececaoFalsa() if nome in ("rececao_chat", "rececao_email") else AgenteFalso()


async def _aprovar(portal: httpx.AsyncClient) -> None:
    await portal.post("/api/criador", json={"texto": "Sim, pode criar."})
    for nome in ("justificacao_faltas", "principal_faltas_e_justificacoes"):
        await portal.post(f"/api/testes/agente/{nome}/correr", json={})
        for i in range(2):
            await portal.post(f"/api/testes/agente/{nome}/marcar", json={"indice": i, "ok": True})
    r = await portal.post("/api/aprovar/agente/justificacao_faltas", json={"por": "Pedro"})
    assert r.status_code == 200, r.text


async def test_chat_dos_colaboradores(home):
    tmp, _ = home
    from fleet.plataforma import Plataforma

    plat = Plataforma(
        host="127.0.0.1", registry_port=free_port(), portal_port=free_port(), base_port=free_port(),
        model_factory=fabrica, criador_model=CriadorFalso(),
    )
    await plat.iniciar(gatilhos=False)
    ana = {"pessoa": "Ana.Silva@empresa.pt", "nome": "Ana Silva"}
    try:
        async with httpx.AsyncClient(base_url=plat.portal_url, timeout=30) as portal:
            # A página é outra, sem as áreas de criação.
            pagina = (await portal.get("/chat")).text
            assert "Ask the organisation" in pagina
            # O ecrã inicial não lista áreas nem agentes (vão ser muitos).
            assert "/api/chat/areas" not in pagina and (await portal.get("/api/chat/areas")).status_code in (404, 405)
            assert "/api/aprovar" not in pagina and "/api/criador" not in pagina and "/api/monitor" not in pagina

            # Agentes só em teste: o chat não os vê nem os chama.
            await portal.post("/api/criador", json={"texto": "Sim, pode criar."})
            assert ciclo.Componente(ciclo.AGENTE, "principal_faltas_e_justificacoes").em_teste
            assert await areas_em_producao() == []
            r = (await portal.post("/api/chat/mensagem", json={**ana, "texto": "Que faltas são justificadas?"})).json()
            assert r["mensagem"]["texto"] == "No area handles this yet." and r["mensagem"]["areas"] == []

            # Em produção: a receção passa o pedido ao principal da área, por A2A.
            await _aprovar(portal)
            areas = await areas_em_producao()
            assert [a["area"] for a in areas] == ["Faltas e justificações"]
            assert areas[0]["trata"] == ["Trata justificações de faltas dos colaboradores."]
            r = (await portal.post("/api/chat/mensagem", json={**ana, "texto": "Que faltas são justificadas?"})).json()
            msg = r["mensagem"]
            assert "artigo 249" in msg["texto"] and msg["areas"] == ["Faltas e justificações"]
            conversa = r["conversa"]["id"]

            # A mesma conversa continua; o histórico fica guardado.
            r = (await portal.post("/api/chat/mensagem", json={**ana, "texto": "E por casamento?", "conversa": conversa})).json()
            assert r["conversa"]["id"] == conversa
            conv = (await portal.get(f"/api/chat/conversas/{conversa}", params={"pessoa": "ana.silva@empresa.pt"})).json()
            assert [m["de"] for m in conv["mensagens"]] == ["eu", "agente", "eu", "agente"]
            assert conv["titulo"] == "Que faltas são justificadas?"
            assert len((await portal.get("/api/chat/conversas", params={"pessoa": ana["pessoa"]})).json()["conversas"]) == 2

            # Cada pessoa só vê as suas conversas.
            rui = {"pessoa": "rui@empresa.pt"}
            assert (await portal.get("/api/chat/conversas", params=rui)).json() == {"conversas": []}
            assert (await portal.get(f"/api/chat/conversas/{conversa}", params=rui)).status_code == 404
            r = await portal.post("/api/chat/mensagem", json={**rui, "texto": "olá", "conversa": conversa})
            assert r.status_code == 404
            assert (await portal.post("/api/chat/mensagem", json={"pessoa": " ", "texto": "olá"})).status_code == 400

            # Monitorização: entrada "chat", e o mesmo processo continua no principal.
            for inst in plat.instancias.values():
                inst.fleet_agent.events.flush()
            mon = (await portal.get("/api/monitor")).json()
            proc = next(p for p in mon["processos"] if p["process_id"] == msg["process_id"])
            assert proc["entrada"] == "chat" and proc["estado"] == "respondido"
            assert "principal_faltas_e_justificacoes" in proc["agentes"]
            with (tmp / "events.csv").open(encoding="utf-8") as f:
                eventos = [e for e in csv.DictReader(f) if e["process_id"] == msg["process_id"]]
            recebido = next(e for e in eventos if e["agente"] == "principal_faltas_e_justificacoes" and e["evento"] == "pedido_recebido")
            assert recebido["detalhe"].startswith("via agent rececao_chat: Request from the employee Ana Silva <ana.silva@empresa.pt>")
            perc = (await portal.get(f"/api/monitor/{msg['process_id']}")).json()
            assert perc["passos"][0]["titulo"] == "Request (chat)"

            # O chat não entra nas relações observadas (não é um agente da frota).
            from fleet import relacoes

            assert not [c for c in relacoes.chamadas() if c["de"] == "rececao_chat"]

            # Email novo na caixa do RH: vai pela receção do email ao principal da área
            # (não ao agente que verifica a caixa), e a resposta da área segue por email.
            from fleet import catalogo, gatilhos

            enviados = []
            orig = catalogo.responder_no_gmail
            catalogo.responder_no_gmail = lambda email_id, texto, simular=False: (
                enviados.append((email_id, texto)) or {"status": "ok", "para": "Ana Silva <ana.silva@empresa.pt>",
                                                       "assunto": "Re: Faltas", "texto": texto})
            try:
                out = await gatilhos.entregar(plat, "justificacao_faltas", {
                    "email_id": "m1", "de": "Ana Silva <ana.silva@empresa.pt>", "assunto": "Faltas",
                    "data": "", "texto": "Que faltas são justificadas?"})
            finally:
                catalogo.responder_no_gmail = orig
            assert out["areas"] == ["Faltas e justificações"] and out["envio"]["status"] == "ok"
            assert enviados and enviados[0][0] == "m1" and "artigo 249" in enviados[0][1]
            for inst in plat.instancias.values():
                inst.fleet_agent.events.flush()
            with (tmp / "events.csv").open(encoding="utf-8") as f:
                eventos = [e for e in csv.DictReader(f) if e["process_id"] == out["process_id"]]
            assert any(e["agente"] == "principal_faltas_e_justificacoes" and e["evento"] == "pedido_recebido"
                       and "via agent rececao_email: Request from the employee Ana Silva <ana.silva@empresa.pt>, "
                       "through the HR email inbox" in e["detalhe"] for e in eventos)
            proc = next(p for p in (await portal.get("/api/monitor")).json()["processos"]
                        if p["process_id"] == out["process_id"])
            assert proc["entrada"] == "email inbox"
        assert any(p.suffix == ".json" for p in (tmp / "conversas").iterdir())
    finally:
        await plat.parar()


async def test_o_que_nenhuma_area_trata_fica_registado(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fleet import chat, pendentes

    monkeypatch.setenv("FLEET_HOME", str(tmp_path))
    monkeypatch.setenv("FLEET_PENDENTES_FILE", str(tmp_path / "pendentes.csv"))
    monkeypatch.setenv("FLEET_EVENTS_BACKEND", "local")
    monkeypatch.setenv("FLEET_EVENTS_FILE", str(tmp_path / "events.csv"))
    monkeypatch.setattr(pendentes, "_separador", lambda: None)
    registo = {"em_baixo": True}

    async def areas():
        if registo["em_baixo"]:
            raise RuntimeError("em baixo")
        return []

    monkeypatch.setattr(chat, "areas_em_producao", areas)
    rececao = chat.Chat(RececaoFalsa())
    tool = next(t for t in rececao.agent.tools if t.__name__ == "registar_sem_dono")
    ctx = SimpleNamespace(invocation_id="i", state={"process_id": "proc-1"})

    # Sem o registo A2A não se sabe se há uma área para isto.
    assert (await tool("um portátil novo", ctx))["status"] == "error" and not pendentes.listar_locais()
    registo["em_baixo"] = False
    # Uma área já tem o pedido: é ela que regista o que ninguém trata.
    ctx.state[chat._ocupada(ctx)] = "Férias"
    assert (await tool("um portátil novo", ctx))["status"] == "error" and not pendentes.listar_locais()
    ctx.state[chat._ocupada(ctx)] = ""
    r = [await tool("um portátil novo", ctx, "Portuguese"), await tool("um portátil novo", ctx)]
    assert "whole reply in Portuguese" in r[0]["next"]
    assert [x["status"] for x in r] == ["ok", "ok"] and "onde" not in r[0]
    assert [(l["tipo"], l["area"], l["agente"], l["detalhe"], l["processo"]) for l in pendentes.listar_locais()] == [
        ("sem_dono", "", "rececao_chat", "um portátil novo", "proc-1")]

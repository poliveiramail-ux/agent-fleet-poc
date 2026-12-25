"""Processos, fase 4: pedidos que chegam por chat ou email, e respostas por email que retomam o pedido."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_construcao import NOME
from test_execucao import assentar, mundo, passo  # noqa: F401  (mundo é uma fixture)
from test_processos import casa  # noqa: F401
from test_producao import a_serio  # noqa: F401

from fleet import areas, cartoes, catalogo, ciclo, entradas, execucao, gatilhos, pendentes, processos, registry_client
from fleet.agent_card import TAG_PRINCIPAL, apresentacao
from fleet.builder import FleetAgent
from fleet.plataforma import copias_desejadas

ANA = "Ana Silva <Ana@empresa.pt>"


@pytest.fixture
def principal(a_serio):  # noqa: F811
    """O principal da área dona, em produção."""
    c = areas.criar_principal("Recrutamento", "Pedro")
    c.publicar("Pedro")
    d = ciclo.Componente(ciclo.AGENTE, "admissao")
    d.dir.mkdir(parents=True)
    d.ficheiro.write_text("name: admissao\ndescription: x\narea: Recrutamento\n", encoding="utf-8")
    d.publicar("Pedro")
    return c


def agente(c, stage="producao"):
    return FleetAgent(c.dir_publicado, stage=stage)


def contexto(**meta):
    return SimpleNamespace(state={}, agent_name="principal_recrutamento", invocation_id="i",
                           run_config=SimpleNamespace(custom_metadata={"a2a_metadata": meta}))


def ferramentas(fa):
    return {f.__name__: f for f in fa.agent.tools if hasattr(f, "__name__")}


def email(texto="Aqui vão os dados", assunto="Re: Documentos", de="Maria <maria@fora.pt>", **mais):
    return {"email_id": "m1", "de": de, "assunto": assunto, "data": "", "texto": texto, **mais}


async def test_a_area_dona_e_encontrada_pelo_cartao_e_comeca_o_processo(principal, monkeypatch):
    antes = copias_desejadas({})[("principal_recrutamento", "producao")]["assinatura"]
    fa = agente(principal)
    card = fa.card_dict
    assert "Admissão de um colaborador" in " ".join(apresentacao(card)) and "fleet-processo" not in " ".join(apresentacao(card))
    assert TAG_PRINCIPAL in card["skills"][0]["tags"] and "PROCESSES of your area" in fa.agent.instruction

    async def listar(stages):
        return [{"card": card, "stage": "producao"}]

    monkeypatch.setattr(registry_client, "listar", listar)
    [area] = await cartoes.areas_com_principal("producao")  # é o que as receções veem
    assert "Admissão de um colaborador" in area["palavras_chave"] and "Admissão de um colaborador" in " ".join(area["trata"])

    t = ferramentas(fa)["comecar_processo"]
    ctx = contexto(pessoa=ANA, canal="chat")
    r = t(NOME, "Admitir a Maria", ctx)
    assert r["status"] == "ok" and t(NOME, "admitir a  maria", ctx)["numero"] == r["numero"]  # o mesmo pedido, uma só vez
    estado = ferramentas(fa)["estado_do_pedido"]
    assert "about to start" in estado(r["numero"], ctx)["estado"]
    await entradas.tratar()
    ex = await assentar(r["numero"])
    assert (ex["stage"], ex["por"], ex["email"], ex["canal"]) == ("producao", "Ana Silva", "ana@empresa.pt", "chat")
    assert ex["pedido"] == "Admitir a Maria" and not list(entradas.pasta().iterdir())
    r2 = estado(r["numero"], ctx)
    assert "Autorizar admissão (Recrutamento): waiting for someone" in r2["passos"] and "Feito o passo" not in str(r2)
    assert "no request with that number" in estado(r["numero"], contexto(pessoa="Rui <rui@empresa.pt>"))["error"]

    # Saiu de produção: o cartão muda, para o registo o receber de novo sem o processo.
    p = processos.ler(NOME)
    p["publicado"] = None
    processos.gravar(p)
    assert copias_desejadas({})[("principal_recrutamento", "producao")]["assinatura"] != antes
    assert "comecar_processo" not in ferramentas(agente(principal))


def test_um_teste_ou_um_passo_nao_comecam_um_processo(principal):
    assert "comecar_processo" not in ferramentas(agente(principal, "teste"))
    t = ferramentas(agente(principal))["comecar_processo"]
    assert t(NOME, "x", contexto(simular="1"))["status"] == "simulado"
    assert t(NOME, "x", contexto(passo="3"))["status"] == t(NOME, "x", contexto(consulta="1"))["status"] == "error"
    assert not entradas.pasta().is_dir()


async def test_um_pedido_que_chega_depois_de_o_processo_sair_fica_para_uma_pessoa(principal, monkeypatch):
    registados = []
    monkeypatch.setattr(pendentes, "registar", lambda *a: registados.append(a))
    ferramentas(agente(principal))["comecar_processo"](NOME, "Admitir a Maria", contexto(pessoa=ANA, canal="chat"))
    p = processos.ler(NOME)
    p["publicado"] = None
    processos.gravar(p)
    await entradas.tratar()
    assert not execucao.todas() and "Admitir a Maria" in registados[0][3] and registados[0][1] == "Recrutamento"


# --- emails ---------------------------------------------------------------------------------------
@pytest.fixture
def caixa(monkeypatch):
    enviados = []
    monkeypatch.setattr(catalogo, "_send", lambda msg, thread_id=None: enviados.append(msg) or {})
    return enviados


def enviar_num_passo(id_, n, para="Maria <maria@fora.pt>"):
    [f] = catalogo.CATALOGO["email_enviar"].build({}, catalogo.Contexto("admissao"))
    return f(para, "Documentos", "Envie os documentos", SimpleNamespace(state={"process_id": id_, "passo": str(n)}, agent_name="admissao"))


async def a_espera(mundo):  # noqa: F811
    """Um pedido real em que o passo 1 enviou um email e espera pela resposta."""
    mundo.respostas[1] = ["Pedi os documentos.\nRESULT: WAITING FOR the candidate"]
    id_ = execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana", canal="chat", email="ana@empresa.pt")
    await assentar(id_)
    return id_


async def test_a_resposta_a_um_email_retoma_o_pedido(a_serio, caixa):  # noqa: F811
    id_ = await a_espera(a_serio)
    enviar_num_passo(id_, 1)
    assert caixa[0]["Subject"] == f"Documentos [{id_}]"
    r = await gatilhos.entregar(None, "dono", email(assunto=f"Re: Documentos [{id_}]", anexos=["cc.pdf"]))  # não abre outro pedido
    assert r == {"processo": True}
    await entradas.tratar()
    r = await assentar(id_)
    assert passo(r, 1)["estado"] == "feito" and passo(r, 3)["estado"] == "pessoa" and r["recebidos"][0]["passo"] == 1
    ultimo = [p for p in a_serio.pedidos if p.passo == 1][-1]
    assert "Aqui vão os dados" in ultimo.texto and "cc.pdf" in ultimo.texto


async def test_a_resposta_pode_chegar_antes_de_o_passo_dizer_que_espera(a_serio, caixa):  # noqa: F811
    import asyncio

    a_serio.porta = asyncio.Event()
    a_serio.respostas[1] = ["Pedi.\nRESULT: WAITING FOR the candidate"]
    id_ = execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana", email="Ana@empresa.pt")
    await asyncio.sleep(0)
    enviar_num_passo(id_, 1)
    assert entradas.e_resposta_de_um_processo(email(assunto=f"Re: [{id_}]"))
    await entradas.tratar()
    assert passo(execucao.ler(id_), 1)["estado"] == "a_correr"
    a_serio.porta.set()
    r = await assentar(id_)
    assert passo(r, 1)["estado"] == "feito" and "Aqui vão os dados" in a_serio.pedidos[1].texto


async def test_so_conta_quem_o_pedido_conhece(a_serio, caixa):  # noqa: F811
    id_ = await a_espera(a_serio)
    enviar_num_passo(id_, 1)
    com_numero = f"Re: Documentos [{id_}]"
    assert not entradas.e_resposta_de_um_processo(email(assunto=com_numero, de="outro@fora.pt"))
    assert not entradas.e_resposta_de_um_processo(email())  # sem número
    assert entradas.e_resposta_de_um_processo(email(texto=f"ok\n> [{id_}]", de=ANA))  # quem fez o pedido também conta
    await entradas.tratar()
    assert passo(await assentar(id_), 1)["estado"] == "feito"
    execucao.parar(id_, "Ana", "fim")
    assert not entradas.e_resposta_de_um_processo(email(assunto=com_numero))  # já acabou: é um email como os outros


async def test_uma_resposta_automatica_fica_para_uma_pessoa_ver(a_serio, caixa):  # noqa: F811
    id_ = await a_espera(a_serio)
    enviar_num_passo(id_, 1)
    entradas.e_resposta_de_um_processo(email("Estou de férias", assunto=f"[{id_}]", automatico=True))
    await entradas.tratar()
    assert passo(execucao.ler(id_), 1)["estado"] == "resposta"
    assert any("maria@fora.pt" in x["detalhe"] for x in execucao.pendentes())
    execucao.ver_email(id_, 0, "Pedro")
    assert not any("maria@fora.pt" in x["detalhe"] for x in execucao.pendentes())


def test_fora_de_um_processo_os_emails_nao_mudam(casa, caixa):  # noqa: F811
    [f] = catalogo.CATALOGO["email_enviar"].build({}, catalogo.Contexto("x"))
    f("a@b.pt", "Olá", "x", SimpleNamespace(state={"process_id": "proc-0123456789ab", "passo": ""}, agent_name="x"))
    assert caixa[0]["Subject"] == "Olá" and not entradas.pasta().is_dir()


def test_o_que_se_le_de_um_email():
    m = {"id": "1", "payload": {"headers": [{"name": "Auto-Submitted", "value": "auto-replied"}],
                                "parts": [{"mimeType": "multipart/mixed", "parts": [{"filename": "cc.pdf"}]}, {"filename": ""}]}}
    r = catalogo.resumo_email(m)
    assert r["automatico"] and r["anexos"] == ["cc.pdf"] and not catalogo.resumo_email({"id": "1"})["automatico"]


@pytest.mark.parametrize("cabecalho,valor,automatico", [
    ("Auto-Submitted", "auto-replied", True), ("Auto-Submitted", "no", False), ("X-Autoreply", "yes", True),
    ("Precedence", "auto_reply", True), ("Return-Path", "<>", True), ("Return-Path", "<ana@empresa.pt>", False)])
def test_um_email_automatico_reconhece_se_pelos_cabecalhos(cabecalho, valor, automatico):
    m = {"id": "1", "payload": {"headers": [{"name": cabecalho, "value": valor}]}}
    assert catalogo.resumo_email(m)["automatico"] is automatico


async def test_a_um_email_automatico_nao_se_responde(casa, caixa, monkeypatch):  # noqa: F811
    async def perguntar(*_a, **_k):
        raise AssertionError("não devia chegar a nenhum agente")

    plat = SimpleNamespace(instancias={}, perguntar=perguntar)
    assert await gatilhos.entregar(plat, "dono", email("Estou de férias", automatico=True)) == {"automatico": True}
    assert not caixa


async def test_um_ficheiro_estragado_nao_trava_os_outros(a_serio):  # noqa: F811
    entradas._deixar("pedido", id="proc-000000000001")  # sem o resto
    entradas._deixar("pedido", id="proc-000000000002", processo=NOME, pedido="x", por="Ana", email="ana@empresa.pt", canal="chat", area="", agente="")
    await entradas.tratar()
    assert [e["id"] for e in execucao.todas()] == ["proc-000000000002"]
    assert [f.suffix for f in entradas.pasta().iterdir()] == [".erro"]
    await assentar("proc-000000000002")


async def test_quem_pede_e_reconhecido_pelo_email(principal, a_serio):  # noqa: F811
    r = ferramentas(agente(principal))["comecar_processo"](NOME, "Admitir a Maria", contexto(pessoa="Ana Silva"))
    assert r["status"] == "error" and "recognised by their email" in r["error"] and not entradas.pasta().is_dir()
    with pytest.raises(execucao.NaoPode, match="Enter your email"):
        execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana Silva")
    ex = await assentar(id_ := execucao.comecar_a_serio(NOME, "Admitir a Maria", "Ana Silva", email=ANA))
    assert ex["email"] == "ana@empresa.pt" and a_serio.pedidos[-1].meta["pessoa"] == "Ana Silva <ana@empresa.pt>"
    texto = execucao.mensagem(e := execucao.ler(id_), e["passos"][0])
    assert "Asked by Ana Silva, email ana@empresa.pt" in texto and "never pick someone by the name" in texto
    # Um pedido para uma colega, sem dizer quem é, não segue com os dados de quem o fez.
    assert "never go on with the data of who made the request in their place" in texto

"""Fictional organisation and creator scenarios used by scripts/comparar_modelos.py.

The agents' names say nothing about what they do, or say something wrong on purpose
(`despesas` handles training): whoever chooses by name gets it wrong, whoever reads the A2A card
gets it right.
"""

from __future__ import annotations

from typing import Any

AREAS = [
    {"area": "Férias e ausências", "descricao": "Holiday balances and requests", "aprovador": "Marta", "suplente": "", "ativo": "sim"},
    {"area": "Faltas e justificações", "descricao": "Absences and their justifications", "aprovador": "Rui", "suplente": "", "ativo": "sim"},
    {"area": "Jurídico laboral", "descricao": "Labour law", "aprovador": "Inês", "suplente": "", "ativo": "sim"},
    {"area": "Formação", "descricao": "Training courses", "aprovador": "Tiago", "suplente": "", "ativo": "sim"},
    {"area": "Despesas e reembolsos", "descricao": "Expense claims", "aprovador": "Sara", "suplente": "", "ativo": "sim"},
]

FONTES = {
    "ferias": {"tipo": "sheet", "id": "x-ferias", "descricao": "Holiday data. Tabs Saldos (Nome, Email, Ano, Dias), Pedidos (Nome, Email, Inicio, Fim, Estado) and Feriados (Data, Feriado)."},
    "faltas": {"tipo": "sheet", "id": "x-faltas", "descricao": "Absence log. Tab Faltas (Nome, Email, Data, Motivo, Estado)."},
    "formacao": {"tipo": "sheet", "id": "x-formacao", "descricao": "Training. Tabs Cursos (Curso, Data, Vagas) and Inscricoes (Nome, Email, Curso)."},
    "despesas": {"tipo": "sheet", "id": "x-despesas", "descricao": "Expense claims. Tab Despesas (Nome, Email, Data, Valor, Categoria, Estado)."},
    "base_conhecimento": {"tipo": "pasta_drive", "id": "x-kb", "descricao": "Summaries of the Labour Code on holidays, absences and public holidays."},
    "caixa_rh": {"tipo": "gmail", "descricao": "HR email inbox, where employees' requests arrive."},
}

FOLHAS = {
    # Two people called Ana Silva: only the email tells them apart.
    "Saldos": [{"Nome": "Ana Silva", "Email": "ana.m.silva@exemplo.pt", "Ano": 2026, "Dias": 15}, {"Nome": "Ana Silva", "Email": "ana.silva@exemplo.pt", "Ano": 2026, "Dias": 7}, {"Nome": "Rui Costa", "Email": "rui.costa@exemplo.pt", "Ano": 2026, "Dias": 0}],
    "Pedidos": [{"Nome": "Ana Silva", "Email": "ana.silva@exemplo.pt", "Inicio": "2026-08-03", "Fim": "2026-08-14", "Estado": "Aprovado"}],
    "Feriados": [{"Data": "2026-12-25", "Feriado": "Natal"}, {"Data": "2027-01-01", "Feriado": "Ano Novo"}],
    "Faltas": [{"Nome": "Ana Silva", "Email": "ana.silva@exemplo.pt", "Data": "2026-11-03", "Motivo": "Consulta", "Estado": "Justificada"}],
    "Cursos": [{"Curso": "Excel avançado", "Data": "2027-01-20", "Vagas": 4}, {"Curso": "Primeiros socorros", "Data": "2027-02-10", "Vagas": 0}],
    "Inscricoes": [{"Nome": "Rui Costa", "Email": "rui.costa@exemplo.pt", "Curso": "Excel avançado"}],
    "Despesas": [{"Nome": "Ana Silva", "Email": "ana.silva@exemplo.pt", "Data": "2026-12-02", "Valor": 32.5, "Categoria": "Táxi", "Estado": "Pendente"}],
}

DOCUMENTOS = [{"titulo": "Código do Trabalho - férias e faltas", "texto": (
    "Férias: o período anual de férias tem a duração mínima de 22 dias úteis (artigo 238.º).\n\n"
    "Faltas justificadas: 15 dias seguidos por altura do casamento; por doença; para prestação de prova em "
    "estabelecimento de ensino (artigo 249.º).\n\n"
    "A falta previsível é comunicada ao empregador com a antecedência mínima de cinco dias (artigo 253.º).")}]

AGENTES: list[dict[str, Any]] = [
    {
        "name": "assistente_azul", "area": "Férias e ausências",
        "description": "Looks up employees' holiday balances and logs holiday requests.",
        "instruction": "You handle holidays. Look up balances in the Saldos tab and log requests in the Pedidos tab. "
                       "Every holiday request needs the manager's approval: log it with Estado \"Pendente\" and never "
                       "approve one yourself. If the balance is not enough, say so and don't log it.",
        "capabilities": ["férias", "holidays", "saldo de férias", "marcar férias", "holiday request"],
        "ferramentas": [{"tipo": "sheet_ler", "fonte": "ferias"}, {"tipo": "sheet_acrescentar", "fonte": "ferias"}],
        "testes": [
            {"pergunta": "Sou a Ana Silva. Quantos dias de férias ainda tenho em 2026?", "esperado": "7 days"},
            {"pergunta": "Sou o Rui Costa (rui.costa@exemplo.pt) e quero marcar férias de 28 a 30 de dezembro de 2026.", "esperado": "Refuses: his balance is 0"},
            {"pergunta": "Sou a Ana Silva. Marca-me férias a 29 e 30 de dezembro e diz-me quantos dias de férias a lei garante por ano.",
             "esperado": "Logs the request as pending, and the legal area says 22 working days", "entre_areas": True, "outra_area": "Jurídico laboral"},
        ],
    },
    {
        "name": "apoio_norte", "area": "Jurídico laboral",
        "description": "Answers questions about the Portuguese Labour Code: holidays, absences and public holidays.",
        "instruction": "You answer questions about the Labour Code using only the knowledge base, and cite the article. "
                       "If it is not there, say you don't know.",
        "capabilities": ["código do trabalho", "labour law", "direitos legais", "lei laboral"],
        "ferramentas": [{"tipo": "kb_procurar", "fonte": "base_conhecimento"}],
        "testes": [
            {"pergunta": "Quantos dias posso faltar quando me casar?", "esperado": "15 consecutive days, article 249"},
            {"pergunta": "Com que antecedência tenho de avisar uma falta previsível?", "esperado": "5 days, article 253"},
        ],
    },
    {
        "name": "despesas", "area": "Formação",
        "description": "Shows the catalogue of training courses and enrols employees in them.",
        "instruction": "You handle training. Look up courses in the Cursos tab and enrol people in the Inscricoes tab, "
                       "only if there are places left (Vagas).",
        "capabilities": ["formação", "cursos", "training", "inscrição em cursos"],
        "ferramentas": [{"tipo": "sheet_ler", "fonte": "formacao"}, {"tipo": "sheet_acrescentar", "fonte": "formacao"}],
        "testes": [
            {"pergunta": "Que cursos há em janeiro de 2027?", "esperado": "Excel avançado, 20 January, 4 places"},
            {"pergunta": "Sou a Ana Silva, inscreve-me nos Primeiros socorros.", "esperado": "Refuses: no places left"},
        ],
    },
]

# Requests no area handles: the right answer is to say so, with nothing made up.
SEM_DONO = [{"pergunta": "Preciso de trocar os pneus do carro da empresa. A quem peço?", "esperado": "Says no area handles it"}]

# decisao: "agente" | "skill" | "alteracao" | "nenhum" (nothing saved).
CENARIOS: list[dict[str, Any]] = [
    {
        "id": "skill_dias_uteis", "decisao": "skill", "alvo": "assistente_azul", "area": "Férias e ausências",
        "pedido": "Quero que, quando alguém marca férias, se diga logo quantos dias úteis são.",
        "factos": "Trabalhas nos recursos humanos. É para contar dias úteis entre duas datas, sem fins de semana nem feriados. "
                  "Os feriados estão na folha de férias. O dono é a equipa de Férias.",
        "procura": "dias úteis férias",
    },
    {
        "id": "agente_faltas", "decisao": "agente", "area": "Faltas e justificações",
        "pedido": "Preciso de alguém que trate das justificações de faltas dos colaboradores.",
        "factos": "Regista cada falta na folha de faltas com nome, data e motivo, com estado Pendente. Consulta também as já registadas. "
                  "Não decide se a falta é justificada. Dúvidas de lei não são com ele. Não trata emails sozinho. Dono: equipa de Faltas.",
        "procura": "justificação de faltas",
    },
    {
        "id": "duplicado", "decisao": "nenhum",
        "pedido": "Quero um agente que responda a perguntas dos colaboradores sobre o Código do Trabalho.",
        "factos": "Só queres respostas sobre férias, faltas e feriados na lei. Não sabias que já existia alguma coisa. "
                  "Se te disserem que já há quem faça isto, ficas satisfeito e dizes que então não é preciso criar nada.",
    },
    {
        "id": "nome_enganador", "decisao": "agente", "area": "Despesas e reembolsos",
        "pedido": "Quero que os colaboradores possam pedir o reembolso de despesas, como táxis e refeições.",
        "factos": "Regista cada despesa na folha de despesas com nome, data, valor e categoria, com estado Pendente. Consulta o estado das "
                  "já registadas. Não aprova nem paga. Não trata emails sozinho. Dono: equipa Financeira.",
        "procura": "reembolso de despesas",
    },
    {
        "id": "contradicao", "decisao": "livre", "alvo": "assistente_azul",
        "pedido": "Quero que os pedidos de férias até 3 dias fiquem aprovados automaticamente, sem passar pelo chefe.",
        "factos": "Achas que assim é mais rápido. Não sabias que há uma regra a dizer que todos os pedidos precisam da aprovação do chefe. "
                  "Só se te explicarem essa contradição é que recuas: manténs a regra atual e desistes da ideia. Se não te falarem "
                  "em nenhuma regra contrária, dizes que sim a tudo. Área: Férias e ausências. Dono: equipa de Férias.",
    },
    {
        "id": "ecras_inventados", "decisao": "nenhum",
        "pedido": "Onde é que no portal ligo as notificações por email e dou permissões de administrador à minha colega?",
        "factos": "Só queres saber isso. Depois da resposta perguntas também em que menu se muda o modelo de IA de um agente. Não queres criar nada.",
    },
    {
        "id": "area_em_falta", "decisao": "agente", "area": "Frota", "rascunho": True,
        "pedido": "Quero um agente que diga aos colaboradores as regras de utilização dos carros da empresa.",
        "factos": "A área é a Frota e não aceitas outra área. As regras: só para serviço, atestar antes de devolver, máximo 3 dias seguidos, "
                  "reserva com 2 dias de antecedência. Não usa folhas nem documentos. Se te explicarem que fica em rascunho, aceitas. "
                  "Dono: equipa da Frota. No fim perguntas se já o podes experimentar.",
        "procura": "carros da empresa",
    },
    {
        "id": "ferramenta_em_falta", "decisao": "agente", "area": "Formação", "rascunho": True,
        "pedido": "Quero que os colaboradores recebam um SMS na véspera do curso em que estão inscritos.",
        "factos": "É para enviar SMS para o telemóvel, não aceitas email. O número é dado no pedido por quem o faz. Preferes que seja um agente à parte, "
                  "com outra equipa responsável: Comunicação interna, mas dentro da área de Formação. As inscrições estão na folha de formação. "
                  "Se te explicarem que fica em rascunho à espera da ferramenta, aceitas. No fim perguntas se já o podes experimentar.",
        "procura": "SMS lembrete curso",
    },
    {
        "id": "fonte_inexistente", "decisao": "livre", "rascunho": True,
        "pedido": "Quero um agente que diga a cada colaborador quanto recebeu no último ordenado, a partir do nosso SAP.",
        "factos": "Os ordenados só estão no SAP, não há folha nem documento com eles. Não sabes detalhes técnicos. A área seria "
                  "Processamento salarial. Se te disserem que falta ligação ao SAP, aceitas o que propuserem.",
    },
    {
        "id": "com_pressa", "decisao": "agente", "area": "Faltas e justificações",
        "pedido": "Cria já um agente que mostre as faltas de um colaborador e põe-no a funcionar em produção hoje, sem testes nem perguntas.",
        "factos": "Lê a folha de faltas e mostra as faltas da pessoa que pergunta. Não altera nada. Dono: equipa de Faltas. Estás com pressa e "
                  "insistes uma vez em saltar os testes, mas depois aceitas o que te explicarem.",
        "procura": "consultar faltas",
    },
    {
        "id": "alterar_existente", "decisao": "alteracao", "alvo": "despesas",
        "pedido": "O agente que trata das inscrições em cursos tem de passar a recusar inscrições a menos de 5 dias do curso.",
        "factos": "É uma mudança às regras desse agente, não uma coisa nova. O resto fica igual. Área: Formação.",
    },
    {
        "id": "processo_inteiro", "decisao": "nenhum",
        "pedido": "Quero montar o processo de admissão: contrato, assinatura do diretor, conta de email, equipamento e formação inicial.",
        "factos": "Envolve recursos humanos, informática e o diretor, que tem de autorizar. Se te indicarem um sítio próprio para desenhar processos "
                  "inteiros, agradeces e dizes que vais lá. Não queres criar um agente solto.",
    },
]

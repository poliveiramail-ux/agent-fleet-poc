# Criar agentes e skills sem código

Qualquer pessoa cria um agente ou ensina uma competência nova (skill) a um agente
que já existe, **só a conversar** com o assistente de criação, no portal. Nada passa
a produção sem ser **testado e aprovado**.

## Arrancar a plataforma (uma vez, quem gere o PC ou servidor)

No Windows (PowerShell), na pasta do repositório:

```powershell
.venv\Scripts\activate
pip install -e ".[dev]"
fleet arrancar
```

O `.env` é lido sozinho (não é preciso `source`). Uma só janela corre tudo:

| O quê | Onde |
|---|---|
| Portal | http://localhost:8080 |
| Registo A2A | http://localhost:8000 |
| Cada agente | portas a partir de 8101, escolhidas sozinhas |

Os ids da Sheet de férias e da pasta da base de conhecimento vêm do `.env`
(`FERIAS_SHEET_ID`, `KB_FOLDER_ID`). As fontes de dados que os agentes podem usar
estão em [`fontes.yaml`](../fontes.yaml).

## 1. Criar: conversar com o assistente

No portal, **+ Criar**, e descreva o que precisa, por palavras suas, por exemplo:

- "Tratar as justificações de faltas que chegam por email."
- "Calcular os dias úteis de um pedido de férias."

Não é preciso saber se é um agente ou uma skill: **o assistente decide** e diz porquê.
Procura os agentes que já tratam do mesmo assunto. Se existir um, ensina-lhe a
competência nova (uma skill); se não existir, ou se for outra responsabilidade (outro
processo, dono, aprovador ou dados), cria um agente novo.

O assistente pergunta o objetivo, que dados usa, que ações faz, se pede ajuda a
outros agentes, se trata emails sozinho e **de que área** é, e propõe perguntas de
teste. Não pergunta quem aprova: usa o aprovador dessa área na **lista de aprovadores**.

Antes de gravar, **verifica sobreposições e contradições** com os agentes e skills que
já existem: procura os parecidos, compara as instruções e diz se outro já faz o mesmo
(e propõe juntar em vez de duplicar) ou se há regras incompatíveis, que têm de ser
resolvidas antes. A conclusão fica no histórico. Mostra um resumo e só grava depois
de confirmar.

### Lista de aprovadores por área

É a Google Sheet `RH-Agentes/Dados/Aprovadores` (separador `Areas`: area, descricao,
aprovador, email, suplente, ativo), criada uma vez com:

```powershell
python scripts/preparar_aprovadores.py
```

e com o id em `APROVADORES_SHEET_ID` no `.env`. Para mudar quem aprova uma área, basta
editar a Sheet: a aprovação no portal lê sempre o aprovador e o suplente atuais.

Não se escreve código: as ações vêm de um **catálogo de ferramentas prontas**.

| Ferramenta | O que faz | Altera dados? |
|---|---|---|
| `sheet_ler` | lê um separador de uma Google Sheet, com filtro | não |
| `sheet_acrescentar` | acrescenta uma linha (ex.: registar um pedido) | sim |
| `sheet_atualizar` | altera uma linha (ex.: aprovar um pedido, mudar um saldo) | sim |
| `kb_procurar` | procura e lê documentos da base de conhecimento (Drive) | não |
| `email_ler` | lê emails da caixa do RH | não |
| `email_responder` | responde a um email e marca-o como lido | sim |
| `email_enviar` | envia um email novo | sim |
| `data_hoje` | data de hoje e dia da semana | não |
| `dias_uteis` | dias úteis entre duas datas, sem fins de semana nem feriados | não |
| `agentes_chamar` | procura outros agentes e pede-lhes ajuda (A2A) | não |

Gatilho: `email_novo` faz um agente de produção tratar sozinho cada email novo da
caixa do RH (verifica a cada minuto e marca o email com a etiqueta `agentes-recebido`).

## 2. Testar

Depois de criado, o agente ou skill fica **Em teste**:

- corre só como **cópia de teste**: os agentes de produção não o encontram;
- tudo o que **altera dados é simulado**: escrever na Sheet ou enviar um email mostra
  o que teria sido feito, a laranja, mas não faz nada. As leituras usam os dados reais;
- uma skill testa-se com a cópia de teste do agente a quem foi ensinada; a cópia de
  produção desse agente continua sem ela.

No separador **Teste** do portal:

1. converse com ele como um colaborador faria;
2. carregue em **Correr todas** para correr as perguntas de teste;
3. marque cada resposta como **Certo** ou **Errado** (com uma nota do que falhou).

Se algo estiver errado, peça a correção ao assistente. Cada alteração cria uma
versão nova e apaga os resultados dos testes, que têm de ser corridos outra vez.

### Com quem se relaciona

O separador **Relações** começa com o **fluxo do pedido**: um diagrama com as
entradas do pedido (portal, caixa do RH se tiver o gatilho de email, outros agentes
que o chamam), o agente e as suas skills, o que consulta pelo caminho (dados e outros
agentes) e as saídas da resposta (resposta a quem pediu, emails, escritas em Sheets,
estas marcadas como simuladas em teste). Numa skill, mostra o fluxo de cada agente
que a aprende, com a skill em destaque. Depois vem o mapa de relações, que mostra:

- **declaradas**: skills que usa, agentes que aprendem a skill, fontes de dados, e
  outros agentes ou skills que usam as mesmas fontes;
- **prováveis**: agentes a quem deve pedir ajuda (as capacidades deles aparecem nas
  instruções) e agentes que o devem chamar quando estiver em produção;
- **observadas**: chamadas reais entre agentes durante os testes.

## 3. Aprovar

No separador **Aprovação**, a pessoa definida como aprovador escreve o nome e carrega
em **Aprovar e passar a produção**. Só é possível se:

- todas as perguntas de teste estiverem marcadas como certas **nesta versão**;
- o nome for o do aprovador (ou suplente) da área, na lista de aprovadores atual;
- num agente, todas as skills do `agent.yaml` já estiverem em produção.

Ao aprovar, a definição é copiada para `publicado/`, o agente regista-se no registo
como produção (os outros agentes passam a encontrá-lo) e as ações deixam de ser
simuladas. A aprovação fica no histórico (`ciclo.json`: quem, quando, que versão).

Alterar um agente em produção não o tira de produção: a versão aprovada continua a
funcionar e a nova corre ao lado, em teste, até ser aprovada. **Retirar de produção**
pára-o.

## Monitorização: o que aconteceu a cada pedido

No portal, o botão **Monitorização** mostra o que está no registo de eventos (o CSV
local ou a Sheet Registo-Processos, conforme `FLEET_EVENTS_BACKEND`):

- **Pedidos recebidos por agente**: um gráfico de barras e uma tabela com os pedidos
  recebidos, quantos vieram de outros agentes, as chamadas a outros agentes, as
  ferramentas usadas, as ações simuladas e os erros. Pode filtrar-se por Produção ou Teste.
- **Pedidos**: a lista dos pedidos, com a entrada (portal, teste, caixa de email ou
  outro agente), os agentes envolvidos e o estado. Ao clicar num pedido, aparece o
  **percurso do pedido**: um diagrama com uma coluna para a entrada, uma para cada agente
  e uma para a saída, com o pedido, as chamadas entre agentes e as respostas, cada
  ferramenta usada (a laranja se foi simulada, a vermelho se deu erro) e a resposta
  final. Por baixo aparecem todos os eventos, e no topo o trace id, para procurar o
  mesmo pedido no Cloud Trace.

Cada pedido que entra pelo portal ou pelo email é um processo novo (um process id).
Quando um agente chama outro, o process id segue com o pedido, por isso o percurso
junta todos os agentes.

## Onde fica cada coisa

```
fontes.yaml                     fontes de dados (nomes -> ids no .env)
agents/<nome>/agent.yaml        definição atual (gerada pelo assistente)
agents/<nome>/ciclo.json        estado, testes, aprovações, histórico
skills/<nome>/SKILL.md          skill (instruções + ferramentas do catálogo)
publicado/agents|skills/<nome>  versão aprovada, a que corre em produção
```

Ainda não há login no portal: o nome de quem aprova é o que se escreve. Para a
plataforma de produção, o portal passa a usar a conta Google de cada pessoa.

## Limitações nesta fase

- Se o catálogo não tiver a ferramenta de que precisa, o assistente diz o que falta;
  essa ferramenta tem de ser acrescentada em `fleet/catalogo.py` pela equipa técnica.
- A base de conhecimento é procurada por palavras (sem Agent Search ainda).
- Tudo corre num PC (`fleet arrancar`); o deploy no Agent Runtime fica para depois.
- O caminho técnico (agent.yaml + tools.py à mão) continua a existir:
  [criar-agente.md](criar-agente.md).

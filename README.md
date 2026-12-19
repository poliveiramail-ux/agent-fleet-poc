# Agent Fleet — PoC

Prova de conceito de uma plataforma onde várias pessoas da organização podem criar **skills** e **agentes** de forma descentralizada, e esses agentes conseguem **coordenar-se entre si**.

> Estado: templates de agente e de skill, biblioteca comum e registo A2A prontos e testados localmente. Os agentes de RH ainda não foram criados.

## Arquitetura planeada

| Camada | Tecnologia |
|---|---|
| Framework de agentes | Google **ADK** (Agent Development Kit) |
| Execução | **Agent Runtime** (ex-Vertex AI Agent Engine) da **Gemini Enterprise Agent Platform**, projeto GCP `Agentes-POC`, service account `agente-poc` |
| Modelos | Gemini ou Claude, via Model Garden da Agent Platform |
| Comunicação entre agentes | Protocolo **A2A**, com um registo central de *Agent Cards* |
| Ferramentas | **MCP** + ferramentas Google para acesso ao Workspace (Gmail, Drive, Sheets) |
| Base de conhecimento | Pasta do Google Drive indexada com **Agent Search** (ex-Vertex AI Search) |
| Caixa de email do RH | Conta Gmail pessoal (consumer), acedida por OAuth (ecrã de consentimento) |
| Monitorização | Registo de eventos do processo numa **Google Sheet** (nesta fase) + **Cloud Trace** |

> Nota: em abril de 2026 a Google passou a chamar ao Vertex AI **Gemini Enterprise Agent Platform** ("Agent Platform"). A API mantém o endpoint `aiplatform.googleapis.com`.

### Skills vs agentes

- **Skill**: capacidade reutilizável (instruções, ferramentas, prompts) que um agente inclui. Não tem endereço próprio; corre dentro do agente que a usa.
- **Agente**: serviço autónomo, publicado no Agent Runtime, com o seu próprio *Agent Card* no registo A2A. Outros agentes descobrem-no e chamam-no por A2A.

Os utilizadores criam ambos a partir de **templates** neste repositório, via Git (branch + pull request). Ao fazer merge, o agente é publicado e o seu Agent Card é registado.

## Cenário de teste: serviço de RH

Uma caixa de email (conta Gmail pessoal, acedida por OAuth) funciona como caixa do RH e recebe pedidos. Cada passo do processo fica registado numa Google Sheet de eventos, e os traces técnicos no Cloud Trace.

1. **Agente rececionista**: lê os emails, percebe o pedido e encaminha-o, por A2A, para o agente certo (descoberto no registo).
2. **Agente jurídico**: responde a questões sobre o Código do Trabalho português (apenas a lei, sem políticas internas nesta fase).
3. **Agente de férias**: consulta os dados de férias numa Google Sheet, pode submeter pedidos, e consulta o agente jurídico por A2A quando há dúvidas legais.

Mais tarde, uma pasta do Drive servirá de base de conhecimento com a descrição dos processos internos.

### Teste de descentralização

Um utilizador adiciona, a partir dos templates, uma **nova skill** e um **novo agente**. O rececionista passa a usá-los **sem qualquer alteração ao seu código**, apenas porque o novo agente aparece no registo A2A.

## Estrutura do repositório

```
fleet/      Biblioteca comum: Agent Card, auto-registo, tracing, process id, registo de eventos, skills
registry/   Registo central de Agent Cards (A2A), serviço FastAPI
templates/  Templates para criar novos agentes (agent/) e skills (skill/)
agents/     Um diretório por agente (agent.yaml + tools.py)
skills/     Skills partilhadas (SKILL.md + tools.py)
docs/       Documentação: criar-agente.md, criar-skill.md
tests/      Testes, incluindo dois agentes a falar por A2A com um modelo falso
```

## Começar

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest                                   # 9 testes, sem GCP nem modelo real

uvicorn registry.app:app --port 8000     # registo A2A
python -m fleet.new agent o_meu_agente   # cria agents/o_meu_agente/
python agents/o_meu_agente/agent.py      # arranca e regista-se sozinho
```

Guias: [criar um agente](docs/criar-agente.md) · [criar uma skill](docs/criar-skill.md).

## Plano por fases

1. PoC com um processo (serviço de RH).
2. Segundo agente + comunicação A2A.
3. Plataforma: templates, registo e publicação automática.

# Testar com credenciais reais

Passos para pôr a plataforma a falar com o Gemini, o Claude, a Google Sheet de
registo e o Cloud Trace. Faz-se uma vez, no computador de quem desenvolve.
Precisa do [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) e de
Python 3.11 ou mais recente.

## 1. Código e ambiente

```bash
git clone https://github.com/poliveiramail-ux/agent-fleet-poc.git
cd agent-fleet-poc
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
```

## 2. Projeto GCP e credenciais

```bash
gcloud auth login
gcloud projects list                      # anote o PROJECT_ID do Agentes-POC
gcloud config set project PROJECT_ID
gcloud auth application-default login     # credenciais que os agentes usam
gcloud auth application-default set-quota-project PROJECT_ID
gcloud services enable aiplatform.googleapis.com sheets.googleapis.com \
  cloudtrace.googleapis.com telemetry.googleapis.com
```

No `.env`, ponha `GOOGLE_CLOUD_PROJECT=PROJECT_ID` (o id, que pode ser diferente
do nome "Agentes-POC").

## 3. Claude no Model Garden

1. Consola GCP → Agent Platform → **Model Garden** → procure "Claude".
2. Abra o modelo (por exemplo Claude Sonnet 5.5) e carregue em **Enable** /
   aceite os termos.
3. Copie o id do modelo mostrado na página para `FLEET_CLAUDE_MODEL` no `.env`.
   Se a página indicar regiões, e `global` não estiver entre elas, defina
   `FLEET_CLAUDE_LOCATION` com uma das regiões indicadas.

O Gemini não precisa deste passo.

**Alternativa: Claude pela API da Anthropic.** Se tiver uma chave de
[console.anthropic.com](https://console.anthropic.com) (com créditos), ponha-a no
`.env` como `ANTHROPIC_API_KEY=...` (nunca num chat nem no Git) e use nos agentes
`model: anthropic/claude-sonnet-5-5`. Verifique com
`python scripts/verificar_ligacoes.py claude-api`. Nesse caso, ignore o Model Garden
e deixe `FLEET_CLAUDE_MODEL` comentado.

## 4. Sheet de registo de processos

Com a conta **pmai.demo.mail@gmail.com**, no Google Drive:

1. Crie (se não existir) a pasta `RH-Agentes/Dados/` e, dentro dela, uma Google Sheet
   chamada `Registo-Processos`.
2. Copie o id da Sheet: a parte do URL entre `/d/` e `/edit`.
3. No `.env`: `FLEET_EVENTS_BACKEND=sheet` e `FLEET_EVENTS_SHEET_ID=<id>`.

Os cabeçalhos são escritos automaticamente na primeira linha.

## 5. Consentimento OAuth da conta Gmail

A Sheet está numa conta Gmail pessoal, por isso os agentes acedem-lhe com o
consentimento dessa conta (e não com a service account).

1. Consola GCP → **Google Auth Platform** (ecrã de consentimento OAuth):
   - tipo **External**, estado **Testing**;
   - em **Audience / Test users**, adicione `pmai.demo.mail@gmail.com`.
2. **Clients** → **Create client** → tipo **Desktop app** → descarregue o JSON e
   guarde-o como `client_secret.json` na raiz do repositório (está no `.gitignore`).
3. Corra:

   ```bash
   python -m fleet.google_auth --client-secret client_secret.json
   ```

   O browser abre: entre com **pmai.demo.mail@gmail.com** e aceite. O aviso "app
   não verificada" é normal em modo Testing (Avançadas → Continuar).

Em modo Testing o token expira ao fim de 7 dias; quando a escrita na Sheet começar
a falhar, repita o passo 3.

## 6. Verificar

```bash
set -a; source .env; set +a
python scripts/verificar_ligacoes.py
```

Deve mostrar `OK` em credenciais, gemini, sheet e trace, e no Claude que tiver configurado (claude ou claude-api). Cada falha vem com
a causa e o que fazer. Para repetir só uma: `python scripts/verificar_ligacoes.py claude`.

## 7. Dois agentes reais a falar por A2A

```bash
python -m fleet.new agent agente_a
python -m fleet.new agent agente_b
```

Em `agents/agente_b/agent.yaml`, mude `server.port` para `8002` e a descrição
para algo que o distinga. Depois, em três terminais (com o `.env` carregado e
`FLEET_TRACE_EXPORTER=gcp`):

```bash
uvicorn registry.app:app --port 8000     # registo
python agents/agente_b/agent.py          # agente B, servido por A2A
adk web --port 8080 --trace_to_cloud agents   # interface (o 8000 é do registo)
```

Em http://localhost:8080 escolha `agente_a` e peça-lhe "pergunta ao
agente_b que horas são". O agente A procura o B no registo e chama-o por A2A. Na Sheet aparecem as linhas dos dois agentes com o
mesmo process id, e no Cloud Trace (Trace Explorer) um só trace com os dois.
Estes dois agentes são só para teste; apague as pastas no fim.

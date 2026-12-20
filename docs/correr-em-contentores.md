# Correr o protótipo em contentores, com o Agent Registry

Dois contentores no seu PC e o catálogo de agentes no Google Agent Registry:

| Contentor | O que corre | Endereço |
| --- | --- | --- |
| `portal` | Portal, criador e cópias de teste (escritas simuladas) | http://localhost:8080 |
| `executor` | Todos os agentes em produção; cada um tem o seu endereço A2A `http://executor:8200/agentes/<nome>/` e é carregado quando é chamado | http://localhost:8200/health |
| `mcp` | Servidor MCP fleet-workspace: as ferramentas do catálogo (Sheets, Drive, Gmail), com as permissões de cada área; registado no Agent Registry | http://localhost:8300/health |

O Agent Registry (na nuvem) guarda só o cartão de cada agente. As chamadas entre
agentes são diretas, entre os contentores. A base de conhecimento (pasta do Drive),
as Sheets, o Gemini e o Cloud Trace ficam como estão.

Os comandos abaixo são para o PowerShell, na pasta `C:\Users\poliv\agent-fleet-poc`.

## 1. Uma vez só

1. Instale o [Docker Desktop](https://www.docker.com/products/docker-desktop/) e abra-o.
2. Pare o `fleet arrancar`, se estiver a correr (Ctrl+C), e atualize o código:

   ```powershell
   git pull
   ```

3. Ative a API do Agent Registry no projeto (precisa de ser Owner ou ter o papel
   *Agent Registry API Editor*):

   ```powershell
   gcloud services enable agentregistry.googleapis.com --project agentes-poc-518218
   ```

4. Confirme que as credenciais do `gcloud` estão em dia (são as que os contentores usam):

   ```powershell
   gcloud auth application-default login
   gcloud auth application-default set-quota-project agentes-poc-518218
   ```

5. Acrescente ao `.env` (use `/` nos caminhos, mesmo no Windows):

   ```
   FLEET_REGISTRY=agent_registry
   AGENT_REGISTRY_LOCATION=global
   GOOGLE_CLOUD_PROJECT=agentes-poc-518218
   GCLOUD_CONFIG_DIR=C:/Users/poliv/AppData/Roaming/gcloud
   FLEET_CONFIG_DIR=C:/Users/poliv/.config/agent-fleet
   ```

   `FLEET_CONFIG_DIR` é a pasta do token do Google (Sheets, Drive, Gmail). Se o
   `FLEET_GOOGLE_TOKEN` do `.env` apontar para outro sítio, use a pasta desse ficheiro.

## 2. Arrancar

```powershell
docker compose up --build
```

A primeira vez demora alguns minutos (constrói a imagem). Depois:

- Portal: http://localhost:8080 (se a 8080 estiver ocupada por outro programa, ponha `FLEET_PORTAL_PORT=8090` no .env e use http://localhost:8090)
- Executor: http://localhost:8200/health mostra os agentes em produção e os que estão carregados.
- Agent Registry: [consola, projeto agentes-poc-518218](https://console.cloud.google.com/agent-platform/agent-registry?project=agentes-poc-518218), separador **Agents**.
  Os agentes em produção aparecem com o nome deles; as cópias em teste com `(teste)`.

Para parar: Ctrl+C, ou `docker compose down`.

## 3. Testar com `duvidas_codigo_trabalho`

1. Confirme que o agente aparece no Agent Registry (consola) e no registo:

   ```powershell
   docker compose exec portal fleet procurar "código do trabalho"
   ```

2. Faça-lhe uma pergunta por A2A, pelo endereço que está no cartão:

   ```powershell
   docker compose exec portal fleet chamar duvidas_codigo_trabalho "Quantos dias de férias tenho por ano?"
   ```

3. No portal, crie ou altere um agente que precise de dúvidas legais e teste-o na
   sandbox: a cópia de teste deve encontrar o `duvidas_codigo_trabalho` com o
   `find_agents` e chamá-lo no executor.
4. Aprove esse agente no portal. Em cerca de 10 segundos o executor regista-o no
   Agent Registry e passa a responder no endereço dele.
5. O percurso de cada pedido continua no Cloud Trace e na Sheet Registo-Processos
   (separador Monitorização do portal).

## Como crescer

- **Mais agentes:** não é preciso mudar nada; o executor carrega cada agente quando é
  chamado e mantém em memória os 50 usados mais recentemente
  (`FLEET_EXECUTOR_MAX_CARREGADOS`).
- **Mais carga:** `docker compose up --scale executor=3`. Os gatilhos de email devem
  correr numa só réplica (`FLEET_GATILHOS=0` nas outras). Com várias réplicas, as
  conversas longas precisam de sessões numa base de dados (fica para depois).
- **Kubernetes:** a mesma imagem, um Deployment para o portal e outro para o executor.

## Sem nuvem (testes automáticos)

`FLEET_REGISTRY=local` volta a usar o nosso registo (`registry/app.py`), arrancado pelo
`fleet arrancar`. É o que os testes automáticos usam (`pytest`).

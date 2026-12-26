# Run the prototype in containers, with Agent Registry

Containers on your PC and the agent catalogue in Google Agent Registry:

| Container | What it runs | Address |
| --- | --- | --- |
| `portal` | Portal, creator and test copies (simulated writes) | http://localhost:8080 |
| | Employee chat (production agents only), same container | http://localhost:8080/chat |
| `executor` | All production agents; each has its own A2A address `http://executor:8200/agentes/<name>/` and is loaded when it is called | http://localhost:8200/health |
| `mcp` | fleet-workspace MCP server: the catalogue tools (Sheets, Drive, Gmail), with each area's permissions, and the only writer of the requests Sheet (run a single copy); registered in Agent Registry | http://localhost:8300/health |

Agent Registry (in the cloud) only stores each agent's card. Calls between agents are
direct, between the containers. The knowledge base (Drive folder), the Sheets, Gemini and
Cloud Trace stay as they are.

The commands below are for PowerShell, in the `C:\Users\poliv\agent-fleet-poc` folder.

## 1. Once only

1. Install [Docker Desktop](https://www.docker.com/products/docker-desktop/) and open it.
2. Stop `fleet arrancar` if it is running (Ctrl+C), and update the code:

   ```powershell
   git pull
   ```

3. Enable the Agent Registry API in the project (you need to be Owner or have the
   *Agent Registry API Editor* role):

   ```powershell
   gcloud services enable agentregistry.googleapis.com --project agentes-poc-518218
   ```

4. Make sure the `gcloud` credentials are up to date (they are the ones the containers use):

   ```powershell
   gcloud auth application-default login
   gcloud auth application-default set-quota-project agentes-poc-518218
   ```

5. Add to `.env` (use `/` in paths, even on Windows):

   ```
   FLEET_REGISTRY=agent_registry
   AGENT_REGISTRY_LOCATION=global
   GOOGLE_CLOUD_PROJECT=agentes-poc-518218
   GCLOUD_CONFIG_DIR=C:/Users/poliv/AppData/Roaming/gcloud
   FLEET_CONFIG_DIR=C:/Users/poliv/.config/agent-fleet
   ```

   `FLEET_CONFIG_DIR` is the folder of the Google token (Sheets, Drive, Gmail). If
   `FLEET_GOOGLE_TOKEN` in `.env` points somewhere else, use that file's folder.

## 2. Start

```powershell
docker compose up --build
```

The first time takes a few minutes (it builds the image). Then:

- Portal: http://localhost:8080 (if 8080 is taken by another program, put `FLEET_PORTAL_PORT=8090` in .env and use http://localhost:8090)
- Employee chat: the portal's address followed by `/chat` (e.g. http://localhost:8090/chat). See [employee chat](chat-colaboradores.md).
- Executor: http://localhost:8200/health shows the production agents and the ones that are loaded.
- Agent Registry: [console, project agentes-poc-518218](https://console.cloud.google.com/agent-platform/agent-registry?project=agentes-poc-518218), **Agents** tab.
  Production agents show up with their name; test copies with `(test)`.

To stop: Ctrl+C, or `docker compose down`.

## 3. Test with `duvidas_codigo_trabalho`

1. Check that the agent shows up in Agent Registry (console) and in the registry:

   ```powershell
   docker compose exec portal fleet procurar "labour code"
   ```

2. Ask it a question over A2A, at the address in its card:

   ```powershell
   docker compose exec portal fleet chamar duvidas_codigo_trabalho "How many days of holiday do I get per year?"
   ```

3. In the portal, create or change an agent that needs legal answers and test it in the
   sandbox: the test copy should find `duvidas_codigo_trabalho` with `find_agents` and
   call it in the executor.
4. Approve that agent in the portal. In about 10 seconds the executor registers it in
   Agent Registry and starts answering at its address.
5. The path of each request is still in Cloud Trace and in the Registo-Processos Sheet
   (the portal's Monitoring page).

## Who can call the agents

Agents and the MCP server only answer the platform. Each request carries a key in the `Authorization` header, as
each agent's A2A card declares; without it the answer is 401. Only the card and `/health` are open.

- Nothing to set up: the first container to start creates the key in `.a2a-key`, in the repository folder (it is not
  in Git). To use your own, set `FLEET_A2A_KEY` in `.env`. To change it, delete the file and restart all containers.
- Ports 8200 and 8300 can only be reached from this PC.
- The key is only sent to the platform's own addresses (`localhost`, `portal`, `executor`, `mcp`). If you give the
  containers other names, list them in `FLEET_A2A_HOSTS`, separated by commas.
- The key proves that a request comes from the platform, not which person or agent made it. Traffic is still HTTP:
  use HTTPS when the platform moves to a server.
- The portal and the employee chat are not covered: they have no login.
- What the platform adds to each request (who is asking, the process it belongs to) is described in
  [the platform's A2A extension](extensao-a2a.md).

## How to grow

- **More agents:** nothing needs to change; the executor loads each agent when it is
  called and keeps the 50 most recently used in memory (`FLEET_EXECUTOR_MAX_CARREGADOS`).
- **More load:** `docker compose up --scale executor=3`. Email triggers must run in a
  single replica (`FLEET_GATILHOS=0` in the others). With several replicas, long
  conversations need sessions in a database (later).
- **Kubernetes:** the same image, one Deployment for the portal and another for the executor.

## Without the cloud (automated tests)

`FLEET_REGISTRY=local` goes back to our own registry (`registry/app.py`), started by
`fleet arrancar`. It is what the automated tests use (`pytest`).

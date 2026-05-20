# OM-Migration-orchestrator

A unified orchestrator for Azure migration tooling. Sign in once with Azure
device code, choose your source and target subscription, and access multiple
migration tools from a single shell:

- **Assessment** — multi-cloud assessment (Azure, AWS, GCP source environments) with AI-driven migration plans and architecture diagrams.
- **VM Migration** — snapshot-based Azure VM migration between subscriptions with Marketplace terms handling and Public IP moves.
- **Database** — placeholder for an upcoming database migration tool.

Each tool lives in its own folder on both the backend (`backend/app/tools/<name>/`) and frontend (`frontend/src/tools/<name>/`) so they can be developed and troubleshot in isolation.

---

## Repository layout

```
OM-Migration-orchestrator/
├── backend/                   # FastAPI app
│   ├── app/
│   │   ├── auth/              # Global Azure device-code sign-in
│   │   ├── tools/
│   │   │   ├── assessment/    # Assessment tool (AWS + GCP source clouds kept; Azure uses global)
│   │   │   ├── vm_migration/  # VM migration tool
│   │   │   └── database/      # Placeholder (UI disabled)
│   │   ├── config.py
│   │   ├── healthz.py
│   │   ├── logging_config.py
│   │   └── main.py
│   ├── pyproject.toml
│   └── requirements.txt
├── frontend/                  # React + Vite SPA
│   ├── src/
│   │   ├── pages/             # GlobalLoginPage, ToolPickerPage
│   │   ├── shared/            # AuthContext, api.js, ProtectedRoute
│   │   └── tools/
│   │       ├── assessment/
│   │       ├── vm-migration/
│   │       └── database/
│   ├── package.json
│   └── vite.config.js
├── Dockerfile                 # Multi-stage: builds SPA, runs FastAPI
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## Local development

### Prerequisites

- Python 3.12
- Node.js 20 LTS
- Azure CLI (`az`) — required by the assessment tool's Azure Resource Graph queries
- Optional: GCP OAuth client credentials (see configuration)

### 1. Configure environment

```powershell
copy .env.example .env
notepad .env
```

Edit `.env` to set at least the Azure OpenAI credentials (used by the
assessment tool's AI analysis). All values are documented in the file.

### 2. Backend (terminal 1)

```powershell
cd backend
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

The API will be available at `http://localhost:8000`. The OpenAPI docs are
at `http://localhost:8000/docs`. Health check: `http://localhost:8000/healthz`.

### 3. Frontend (terminal 2)

```powershell
cd frontend
npm install
npm run dev
```

Open `http://localhost:5173`. Vite proxies `/api/*` and `/healthz` to the
backend on port 8000 so the SPA can be developed with hot reload while the
backend runs separately.

### Smoke test

1. Open `http://localhost:5173`.
2. Click **Start device-code sign-in** and complete authentication.
3. Pick a source and target subscription, click **Continue to tools**.
4. From the tool picker:
   - **VM Migration**: opens straight into the inventory UI — no sign-in card.
   - **Assessment**: runs through the pre-assessment questionnaire. `azure_to_azure` skips the Azure login step (uses your global session). `aws_to_azure` and `gcp_to_azure` collect their respective credentials inside the tool, then run.
   - **Database**: tile is disabled with a "Coming soon" badge.

---

## Production / Docker

### Build and run locally with Docker

```powershell
docker compose build
docker compose up -d
```

The single container serves both the API (`/api/*`) and the built SPA
(`/`) on port 8000. Once it's healthy:

```
http://localhost:8000
```

### Build a portable image

```powershell
docker build -t om-migration-orchestrator:latest .
docker run --env-file .env -p 8000:8000 om-migration-orchestrator:latest
```

### Deploy to Azure Web App for Containers

1. Push the image to a registry your Web App can pull from (Azure Container Registry recommended):

   ```powershell
   az acr login --name <your-registry>
   docker tag om-migration-orchestrator:latest <your-registry>.azurecr.io/om-migration-orchestrator:latest
   docker push <your-registry>.azurecr.io/om-migration-orchestrator:latest
   ```

2. Create (or update) the Web App to use the image:

   ```powershell
   az webapp config container set `
     --name <your-webapp-name> `
     --resource-group <your-resource-group> `
     --docker-custom-image-name <your-registry>.azurecr.io/om-migration-orchestrator:latest
   ```

3. Set application settings (in **Configuration → Application settings** of the Web App) for every value listed in `.env.example`. The `WEBSITES_PORT` setting must equal `8000`.

4. Restart the Web App. The image's HEALTHCHECK hits `/healthz`, so the
   platform will mark the container healthy once FastAPI is serving.

---

## Authentication architecture

```
                ┌────────────────────────────────┐
                │ POST /api/auth/device-code     │  Microsoft device-code flow
  Frontend ──▶  │ GET  /api/auth/device-code/... │  MSAL token cache
                │ POST /api/auth/subscriptions   │  Source/target selection
                └────────────────┬───────────────┘
                                 │
                  session id (header: session-id)
                                 │
                ┌────────────────▼───────────────┐
                │ Every tool endpoint depends on │
                │   get_session()                │
                │   require_selected_subs()      │
                │   get_authenticated_credential │
                └────────────────────────────────┘
                                 │
            ┌────────────────────┼───────────────────────┐
            │                    │                       │
   /api/tools/vm-migration  /api/tools/assessment  (future tools)
```

- The **global** Azure device-code flow lives in `backend/app/auth/`. Tools never run their own Azure login.
- The **VM Migration** tool has no per-tool credentials — it uses the global Azure session and the globally selected source/target subscriptions.
- The **Assessment** tool keeps its own AWS keys form and GCP OAuth flow because those are non-Azure source-cloud credentials. Azure-to-Azure assessment uses the global Azure session.

---

## Reference projects

Two folders alongside this repo contain the reference implementations the orchestrator was built from. **They are not modified by this project — they remain functional and can run independently.**

- `../azure-assessment-gpt/azure-assessment/AzureAssessment/` — original assessment tool.
- `../VM-migration-snapshot-approach-claude/` — original VM migration tool.

---

## Operational notes

- **Sessions** are currently kept in memory (`InMemorySessionStore`). The store is behind an interface (`backend/app/auth/session_store.py`) so swapping in Redis later requires no changes to call sites. Sessions expire after `SESSION_TTL_SECONDS` (default 24h).
- **Logs** go to stdout. The Docker container forwards them to the platform's log collector.
- **Runtime caches** (move support cache, non-movable resources cache) live under `runtime/`. In Docker, this is a named volume so caches survive restarts.
- **CORS** is configured for `http://localhost:5173` in dev. In Docker the SPA is same-origin and CORS is not in play.
- The Azure CLI binary is installed inside the runtime image because the assessment tool's Resource Graph queries shell out to `az` for some operations.

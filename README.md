# AI evaluation workspace

Red-team and quality evaluation for the **AI Form Assist (AIFA)** water-licence assistant. It sends test prompts to the hosted AIFA WebSocket API and scores the answers.

| Product | What it does | Docs |
|---|---|---|
| **PyRIT** (`aifa_pyrit/`) | Adversarial attacks (jailbreaks, prompt injection, multi-turn) with scoring; CLI + FastAPI | [aifa_pyrit/README.md](aifa_pyrit/README.md) |
| **Promptfoo** (`promptfoo/`) | Quality eval of curated test cases, graded by a judge model | [promptfoo/README.md](promptfoo/README.md) |
| **Frontend** (`frontend/`) | Browser UI for both, in the BC Government look and feel (static files behind nginx) | [frontend/README.md](frontend/README.md) |
| **Infra** (`infra/aca/`, `.github/workflows/`) | Terraform + GitHub Actions release to Azure Container Apps | [infra/README.md](infra/README.md) |

```mermaid
flowchart LR
  user(["Browser"])

  subgraph aca["Azure Container App (one network namespace)"]
    direction LR
    fe["frontend<br/>nginx :80<br/>public ingress"]
    py["pyrit<br/>FastAPI :8000"]
    subgraph pfc["promptfoo container"]
      pf["promptfoo service<br/>FastAPI :8001"]
      gr["judge proxy<br/>:8002"]
    end
    fe -- "/api/*" --> py
    fe -- "/api/promptfoo/*" --> pf
    pf -- "/grade" --> gr
  end

  aifa[("AIFA backend<br/>WebSocket")]
  llm[("Azure OpenAI<br/>judge and attacker models")]
  blob[("Azure Blob<br/>reports, test data, SSO sessions")]
  kc[("Keycloak<br/>BC Gov SSO")]

  user -- HTTPS --> fe
  user -- "sign in" --> kc
  py -- "PKCE code exchange" --> kc
  fe -. "auth_request for /api/promptfoo/*" .-> py
  py -- "attack prompts" --> aifa
  pf -- "test prompts" --> aifa
  py -- "score and attack" --> llm
  gr -- "grade answers" --> llm
  py --> blob
  pf --> blob
```

Other folders: `data/` (PyRIT test cases), `data_promptfoo/` (Promptfoo test cases), `results/` and `results-promptfoo/` (reports), `tests/` (pytest suites, e.g. SSO), `docs/` (proxy and registry notes), [env-inventory.md](env-inventory.md) (every environment variable per container).

## Prerequisites

Python 3.11+, [uv](https://docs.astral.sh/uv/), Node.js 22+, Docker (for Compose), and for releases the Azure CLI and GitHub CLI.

## 1. Configure

```bash
uv sync --extra dev
cp aifa_pyrit/.env.example aifa_pyrit/.env      # PyRIT settings
cp promptfoo/.env.example promptfoo/.env        # Promptfoo settings
```

Fill in the AIFA backend URL (`BACKEND_API_URL`, a `wss://…/ws` endpoint), its client ID (`BACKEND_CLIENT_ID`), the judge model (`AUDIT_LLM_*`) and, for LLM attacks, `ADVERSARIAL_OPENAI_*`. Never commit `.env` files.

The UI and APIs require sign-in (see [Sign-in](#sign-in-keycloak-sso)). The launcher and Docker Compose default to `AUTH_MODE=mock`, which signs you in as a local dev user without Keycloak.

## 2. Run locally with the shared launcher

The easiest supported path is the repo launcher, which loads the proxy settings and starts the whole local stack:

```bash
./scripts/start_app_with_proxy.sh --check
./scripts/start_app_with_proxy.sh
```

This starts:

- PyRIT web app: http://localhost:8011
- Promptfoo service: http://localhost:8001
- Promptfoo judge proxy: http://localhost:8002

Health checks:

```bash
curl http://127.0.0.1:8011/healthz
curl http://127.0.0.1:8001/api/promptfoo/info
curl http://127.0.0.1:8002/health
```

If your Azure judge endpoint is private-only, export the proxy chain before starting the app:

```bash
export PROMPTFOO_USE_PRIVATE_PROXY=1
export HTTP_PROXY=http://127.0.0.1:8118
export HTTPS_PROXY=http://127.0.0.1:8118
export ALL_PROXY=http://127.0.0.1:8118
export NO_PROXY=localhost,127.0.0.1,::1
./scripts/start_app_with_proxy.sh
```

## 3. Run individual pieces manually

### PyRIT CLI

```bash
uv run red-team --help
uv run red-team list-cases
uv run red-team scan --use-file -a PromptSending
```

### PyRIT web app only

```bash
AUTH_MODE=mock uv run python -m uvicorn aifa_pyrit.web_app:app --host 127.0.0.1 --port 8011
```

### Promptfoo only

```bash
cd promptfoo
uv sync && npm ci
OPENAI_API_KEY="${AUDIT_LLM_API_KEY:-}" node azure-grader-proxy.js
promptfoo/.venv/bin/python -m uvicorn promptfoo.src.promptfoo_service:app --host 127.0.0.1 --port 8001
```

## 4. Run with Docker Compose

This mirrors production and exposes the frontend at http://localhost:8080:

```bash
docker compose up --build
docker compose logs -f
docker compose down
```

Useful checks:

```bash
curl http://localhost:8080/healthz
curl http://localhost:8011/healthz
curl http://localhost:8001/api/promptfoo/info
```

Compose reads the repo `.env` files and keeps the app, promptfoo service, and front-end together in one networking setup. It signs in with `AUTH_MODE=mock` unless you export `AUTH_MODE=oidc` and put the `OIDC_*` settings in `aifa_pyrit/.env`.

## Sign-in (Keycloak SSO)

Sign-in follows the tenant onboarding portal's backend-for-frontend pattern. The PyRIT FastAPI app runs the Keycloak authorization-code flow with PKCE against a **public** client (no client secret), keeps the tokens server-side and gives the browser only an HttpOnly `rtaas-session` cookie. The browser talks to `/api/auth/config`, `/api/auth/login`, `/api/auth/logout` and `/api/session`; the code lives in [aifa_pyrit/auth/](aifa_pyrit/auth) and [frontend/js/auth.js](frontend/js/auth.js).

- Every `/api/*` route except `/api/auth/*` and `/api/session` needs a session with the `OIDC_REQUIRED_ROLE` role (default `rtaas-user`). Signed-out calls get 401 and users without the role get 403.
- nginx sends `/api/promptfoo/*` straight to the promptfoo container, so it checks `/api/auth/verify` first (`auth_request`).
- POST/PUT/PATCH/DELETE requests that the browser marks as coming from another origin (`Sec-Fetch-Site`, or a mismatched `Origin`) are rejected with 403. `SameSite=Lax` alone is not enough because `*.azurecontainerapps.io` is not a public suffix, so other Container Apps count as same-site.
- If `OIDC_DISCOVERY_URL` or `OIDC_CLIENT_ID` is missing, every `/api/*` route returns 503. Access is never opened.
- Sessions are stored in the `auth-sessions` Blob container so both replicas share them. Without Azure storage they are kept in memory.
- `/healthz` stays unauthenticated for probes.

Keycloak client setup:

| Setting | Value |
|---|---|
| Client type | Public, standard flow, PKCE `S256` |
| Valid redirect URIs | `https://<container-app-fqdn>/api/auth/callback`, plus `http://localhost:8080/api/auth/callback` and `http://localhost:8011/api/auth/callback` for local OIDC testing |
| Valid post-logout redirect URIs | `https://<container-app-fqdn>/api/auth/redirect*` (and the local equivalents) |
| Client role | `rtaas-user`, assigned to everyone who may use the app |

## 5. Production release (Azure Container Apps)

One Container App runs the three containers; only the frontend has public ingress. Details and variables: [infra/README.md](infra/README.md).

```mermaid
flowchart LR
  dev(["Push or PR"]) --> gha["GitHub Actions<br/>Deploy to ACA"]
  gha --> build["Build images<br/>pyrit, frontend, promptfoo"]
  build --> ghcr[("GHCR<br/>latest, sha-commit, run-n")]
  gha --> plan["terraform plan"]
  manual(["Run workflow<br/>plan or apply"]) --> gha
  manual -- "apply" --> apply["terraform apply<br/>OIDC login"]
  ghcr --> apply
  apply --> app["Azure Container App<br/>image tag run-n"]
  app --> verify{{"Verify<br/>/healthz and sign-in"}}
```

**One-time setup:** run [initial-azure-setup.sh](initial-azure-setup.sh) to create the GitHub OIDC identity and Terraform state storage, add the identity to the Azure contributor group, then set the secrets and variables in the GitHub `dev` environment. Add `BACKEND_CLIENT_ID` as a GitHub Actions secret. Register the Keycloak client ([Sign-in](#sign-in-keycloak-sso)) and add the GitHub variables `OIDC_DISCOVERY_URL` and `OIDC_CLIENT_ID` (optionally `OIDC_REQUIRED_ROLE`); `terraform plan` fails until they are set.

**Release:**

1. Push your branch or open a PR. *Deploy to ACA* builds the three images, pushes them to GHCR (`latest`, `sha-<commit>`, `run-<n>`) and runs `terraform plan`.
2. GitHub → Actions → **Deploy to ACA** → Run workflow → `plan`, review, then run again with `apply`.
3. Verify using the `container_app_url` output: `/healthz` returns `ok`, `/api/health` returns 401 until you sign in, then open the URL in a browser, sign in and check that the engine status dots are green.

**Rollback:** re-run the `apply` workflow run of the last good release; it redeploys that run's image tag.

## Troubleshooting

- **401 on `/api/*`:** sign in first. Locally, set `AUTH_MODE=mock` (the launcher and Compose do this by default).
- **503 "Authentication is not configured":** `OIDC_DISCOVERY_URL` or `OIDC_CLIENT_ID` is missing or invalid; the PyRIT log names the missing setting.
- **Keycloak says "Invalid redirect_uri":** register `https://<host>/api/auth/callback` (and the post-logout `…/api/auth/redirect*`) on the Keycloak client.
- **"Access required" after signing in:** the account lacks the `OIDC_REQUIRED_ROLE` role; grant it in Keycloak, then sign out and back in.
- **404 on `/api/promptfoo/*` locally:** the promptfoo service on `:8001` is not running or is stale; restart it.
- **UI shows old behavior:** hard-reload (`Cmd/Ctrl+Shift+R`); the browser caches scripts.
- **Judge returns 404:** `AUDIT_LLM_ENDPOINT` must serve `/openai/deployments/<deployment>/chat/completions`. Check with `promptfoo/test_grader_no_proxy.sh`.
- **Azure calls hang locally:** unset `HTTP_PROXY`, `HTTPS_PROXY`, `ALL_PROXY` unless you need the tunnel ([docs/proxy-connection-guide.md](docs/proxy-connection-guide.md)).
- **Where did my reports go:** `results/` (PyRIT) and `results-promptfoo/` locally; Blob containers when `AZURE_STORAGE_CONNECTION_STRING` is set.

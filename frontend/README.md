# Frontend

Static single-page UI (plain HTML, CSS and ES modules, no build step) for both evaluation products. Pages: **New Run**, **Live Run**, **Results**, **Export** (PyRIT) and **Run tests**, **Results** (Promptfoo). `classic.html` is the older single-page PyRIT view and keeps its own dark theme.

The UI follows the BC Government look and feel used by the tenant onboarding portal (`bcgov/ai-hub-tracking`):
- the BC Gov header (logo, app title, signed-in user and **Sign out**)
- a row of navy pill buttons for navigation, with engine status and **Classic view** on the right
- BC Sans throughout, and colours from the BC design tokens
- gold primary buttons and white rounded cards
- the standard BC Gov footer

The font, tokens, logo and header/footer CSS are copied into [vendor/bcgov/](vendor/bcgov) with their licences (see [vendor/bcgov/README.md](vendor/bcgov/README.md)), so there is no CDN dependency.

Users must sign in with Keycloak before any page loads data. The UI follows the tenant onboarding portal's pattern: it only calls `/api/auth/config`, `/api/session`, `/api/auth/login` and `/api/auth/logout`, holds no tokens, and shows a **Sign in** or **Access required** screen until the backend confirms a session with the required role. See [../README.md](../README.md#sign-in-keycloak-sso).

## Run locally

Use the repo-level launcher for the supported local setup:

```bash
cd /Users/jatindersingh/Desktop/Projects/AI/project/aifa-ai-evaluation
./scripts/start_app_with_proxy.sh
```

This starts the backend and Promptfoo services that the frontend depends on, and serves the UI on http://localhost:8011. The launcher defaults to `AUTH_MODE=mock`, so **Sign in with BCGov** signs you in as a local dev user without Keycloak.

If you only want to run the app itself manually:

```bash
AUTH_MODE=mock uv run python -m uvicorn aifa_pyrit.web_app:app --host 127.0.0.1 --port 8011
```

To see the **Access required** screen, start it with `AUTH_MOCK_USER_ROLES=viewer` (any role other than `rtaas-user`).

PyRIT pages work immediately. The Promptfoo pages need the Promptfoo service on `:8001`; the app forwards `/api/promptfoo/*` there (`PROMPTFOO_SERVICE_URL` can override it). After editing JS or CSS, hard-reload the page.

## Run with nginx (Docker)

```bash
docker compose up --build
# UI at http://localhost:8080
docker compose logs -f
docker compose down
```

Or build the image alone:

```bash
docker build -t aifa-frontend frontend
docker run --rm -p 8080:80 -e PYRIT_UPSTREAM=host.docker.internal:8011 -e PROMPTFOO_UPSTREAM=host.docker.internal:8001 aifa-frontend
```

nginx ([nginx.conf](nginx.conf)) serves the static files and proxies `/api/promptfoo/*` to the Promptfoo service and `/api/*` to PyRIT; `/healthz` is the health check. PyRIT enforces sign-in itself. `/api/promptfoo/*` bypasses PyRIT, so nginx first checks the session with PyRIT's `/api/auth/verify` (`auth_request`) and returns a JSON 401, 403 or 503 when access is denied. nginx forwards the client's `X-Forwarded-Proto` (ACA terminates TLS) so the backend builds `https` callback URLs and `Secure` cookies.

On Windows, a checkout with `core.autocrlf=true` gives `05-aifa-defaults.envsh` CRLF line endings, and the container then fails at start with `envsubst: too many arguments`. CI builds on Linux are unaffected; for local builds, convert the file to LF first.

| Variable | Default | Purpose |
|---|---|---|
| `PYRIT_UPSTREAM` | `127.0.0.1:8000` | Where `/api/*` goes (Compose: `backend:8000`) |
| `PROMPTFOO_UPSTREAM` | `127.0.0.1:8001` | Where `/api/promptfoo/*` goes (Compose: `promptfoo:8001`) |
| `PROMPTFOO_RUN_TOKEN` | empty | Sent as `X-Run-Token`; must match the promptfoo container |

In Azure all three containers share one network namespace, so the defaults apply.

## Layout

- `index.html`, `css/`, `js/`: pages and one module per page (`new-run.js`, `live-run.js`, `export.js`, `pf-commands.js`, `pf-run.js`, `pf-results.js`); `app.js` is the hash router (`#/new`, `#/live/<id>`, `#/pf-commands`, `#/pf-run/<job>`, `#/pf-results/<name>`) and shows the sign-in / access-required gates
- `css/base.css`: BC Gov colours, BC Sans, the header/toolbar/page/footer shell and shared controls; the other `css/` files style one page each and use its CSS variables
- `vendor/bcgov/`: BC Sans fonts, `@bcgov/design-tokens` variables, the BC Gov logo and the design system's header/footer CSS
- `auth.js`: session state (`initAuth`, `refreshSession` every 2 minutes, `login`, `logout`); `classic-gate.js` applies the same gate to `classic.html`
- `api.js`, `promptfoo-api.js`: the only places that call the backends; a 401/403 makes `auth.js` re-check `/api/session`
- `config.js.template`: rendered to `config.js` at container start

The Dockerfile copies `index.html`, `classic.html`, `css/`, `js/` and `vendor/`; add new top-level folders there too.

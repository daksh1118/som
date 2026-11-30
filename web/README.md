# SOM Medication Safety — SMART on FHIR app

React + TypeScript clinician app for the SOM Polypharmacy Safety Agent. Design: [ADR-0014](../docs/adr/0014-smart-web-app.md).
Usability notes: [docs/usability/alert-ui.md](../docs/usability/alert-ui.md).

## Run

```bash
npm ci
npm run dev:demo      # in-browser mock API over synthetic, backend-generated fixtures (no EHR needed)
npm run dev           # proxies /v1 and /health to SOM_API_URL (default http://127.0.0.1:8000)
```

SMART launch: register `https://<app-origin>/launch.html` as the launch URL and
`https://<app-origin>/` as the redirect URI. Build-time settings (no secrets):

| Variable | Meaning |
|---|---|
| `VITE_SMART_CLIENT_ID` | Public client id registered with the EHR's authorization server |
| `VITE_SMART_SCOPE` | Override the default SMART v2 scopes (`src/config.ts`) |
| `VITE_SMART_ISS` | FHIR base URL for standalone launch (EHR launch passes `iss`) |

The access token must also be accepted by the agent API (audience and `fhirUser` claim
mapped in Keycloak; see the Phase 7 report).

## Checks

```bash
npm run lint && npm run typecheck && npm run test:coverage && npm run build
npm run api:check     # generated API types match openapi.json
```

From the repository root, refresh the contract after backend changes:

```bash
uv run python scripts/export_openapi.py && (cd web && npm run api:types)
uv run python scripts/export_ui_fixtures.py
```

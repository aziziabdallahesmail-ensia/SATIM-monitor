# SATIM Monitor — web console

React 19 + TypeScript + Vite single-page app, built with shadcn/ui (Base UI, `base-nova` preset), TanStack Query, React Router and Recharts.
The console only displays data computed by the FastAPI backend. It calls the backend through a same-origin `/api` prefix.

See the [developer guide](../dev.md) for full-stack setup and the [project showcase](../README.md) for the operator workflow.

## Development (hot reload)

```bash
# 1. Start the backend stack (from the repository root)
docker compose up -d --wait backend worker
# 2. Start the dev server (proxies /api -> http://127.0.0.1:8000)
cd frontend
npm install
npm run dev            # http://localhost:5173
```

Set `VITE_PROXY_TARGET` to proxy to a different backend URL.

## Scripts

| Command | Purpose |
| --- | --- |
| `npm run dev` | Dev server with `/api` proxy |
| `npm run build` | Type-check and build to `dist/` |
| `npm run lint` | ESLint |
| `npm run typecheck` | TypeScript only |
| `npx shadcn@latest add <component>` | Add another shadcn component to `src/components/ui` |

## Layout

```
src/
  main.tsx            providers: theme, react-query, auth, tooltips, toasts
  App.tsx             routes + auth guard (pages are lazy-loaded)
  lib/
    api.ts            fetch client, ApiError kinds (unauthorized/unavailable/...)
    auth.tsx          operator session (token verified via /auth/me)
    filters.ts        global filters in the URL + filter-preserving links
    format.ts         number/date formatting, plain-language labels
    types.ts          mirrors backend/src/technocraft_backend/schemas.py
  components/
    app-shell.tsx     sidebar, header (freshness, refresh, theme)
    filter-bar.tsx    global filters + date range presets
    states.tsx        loading / empty / error / unavailable / stale states
    charts.tsx, kpi.tsx, badges.tsx, table-tools.tsx, transaction-sheet.tsx
    ui/               shadcn components (generated, editable)
  pages/              dashboard, merchants, merchant-detail, transactions,
                      anomalies, anomaly-detail, system, login
```

In Docker, `Dockerfile` builds the app, and nginx (`nginx.conf`) serves it and proxies `/api/*` to `backend:8000`.

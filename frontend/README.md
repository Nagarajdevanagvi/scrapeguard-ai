# ScrapeGuard AI — Frontend

React 19 + TypeScript + Vite + Tailwind dashboard for ScrapeGuard AI.

```bash
npm ci          # install exact versions from package-lock.json
npm run dev     # http://localhost:3000
npm run typecheck
npm run build
```

The app reads live data from the FastAPI backend at `VITE_API_BASE_URL`
(default `http://localhost:8000`, see `.env.example`). If the backend is
unreachable it falls back to the mock data in `src/data/mockData.ts`.

See the [root README](../README.md) for the full setup and demo script.

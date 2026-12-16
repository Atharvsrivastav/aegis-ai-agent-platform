# AEGIS Frontend Development Guide

## Prerequisites

- Node.js 22+ (verified locally on Node `v24.19.0`, `npm 11.17.0`)
- Running AEGIS FastAPI backend (see `README.md`)

## Setup & Environment

```bash
cd frontend
cp .env.example .env.local
npm ci
```

Configure server-only variables in `frontend/.env.local`:
- `AEGIS_API_BASE_URL=http://127.0.0.1:8000`
- `AEGIS_API_KEY=<matches backend API_KEY>`
- `AEGIS_CONSOLE_ACCESS_SECRET=<operator login passphrase>`
- `AEGIS_TRUSTED_PROXY=false` (set `true` only behind a trusted reverse proxy)

## Commands

```bash
cd frontend
npm run dev        # Start Next.js dev server on http://localhost:3000
npm run typecheck  # tsc --noEmit
npm run lint       # eslint .
npm test           # vitest run
npm run build      # Production build
npm run test:e2e   # Playwright E2E + axe-core accessibility + responsive checks
```

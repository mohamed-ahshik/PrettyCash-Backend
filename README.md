# PrettyCash Backend

FastAPI backend for PrettyCash's AI receipt scanning. Accepts a receipt image, classifies it with
Jev, extracts receipt data with Gemini, and exposes the result via a polling endpoint. AI provider
calls go through LiteLLM. Uses Redis for the job queues and Supabase (Postgres) for durable job
status.

## Documentation

- [Backend architecture](docs/prettycash-backend-architecture/ARCHITECTURE.md)
- [Agent workflow rules](AGENT.md)
- [Specs map](docs/specs/SPECS.md)
- [Plans map](docs/plans/PLANS.md)

Read the architecture before creating, writing, or implementing any spec.

## Setup

```bash
uv sync
cp .env.example .env   # fill in GEMINI_API_KEY, VISION_API_KEY, REDIS_URL,
                       # SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, SUPABASE_ANON_KEY,
                       # OPENROUTER_JEV_API_KEY
```

## Run locally

```bash
uv run uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000
uv run python -m app.workers.classifier
uv run python -m app.workers.worker
```

## Test & lint

```bash
uv run pytest
uv run ruff check .
```

## API

- `POST /api/v1/analyze-receipt` → `202 { "jobId", "status": "pending" }`
- Send an optional `Idempotency-Key` header (1–128 characters) to make retries reuse the same job;
  a repeated key returns the existing job and does not enqueue it again.
- The request may also include optional `autoCategorize` + `categories` (expense categories with
  `id`, `name`, and `description`).
- `GET /api/v1/jobs/{jobId}` → `{ status }` | `{ status, result }` | `{ status, error }`
- A completed result may include `categoryId` and `categoryConfidence`.
- A non-receipt image returns `200 { "status": "rejected", "error": { "code": "NOT_A_RECEIPT", ... } }`
- Manual runs without `autoCategorize` behave exactly as before.

See `docs/specs/SPECS.md` for the full contract.

## Public web pages

Served by the API without authentication:

- `GET /privacy` — `https://prettycash.app/privacy` (or `http://localhost:8000/privacy` locally).
- `GET /delete-account` — branded account-deletion page. It sends a real Supabase magic-link email,
  verifies the returning session, and shows the final delete action. Deletion is disabled unless
  `ACCOUNT_DELETION_WEB_ENABLED=true`; the page still runs the verification flow when false.
- `GET /` returns the plain text `PrettyCash` until a landing page replaces it.

## LLM Observability

Set `POSTHOG_ENABLED=true`, `POSTHOG_PROJECT_API_KEY`, `POSTHOG_HOST`, and `ENVIRONMENT` to emit
one PostHog `$ai_generation` event per Gemini/Jev call with provider/model, tokens, cost, latency,
and success/error. Receipt images, prompts, extracted values, and keys are never sent. Until JWT
auth lands, events use the receipt job ID as `distinct_id` and `attribution=job_only`.

## Docker Compose

```bash
docker compose build
docker compose up
```

Runs `api`, `classifier`, `worker`, and `redis` (persisted via the `redis-data` volume with AOF).
`classifier` drains `receipt:classify`, calls OpenRouter Jev through LiteLLM, and either rejects
the job or forwards it to `receipt:queue` for Gemini extraction. Supabase is external — configure
`SUPABASE_URL` / `SUPABASE_SERVICE_ROLE_KEY` and apply the migrations in `supabase/migrations/` to
your project.

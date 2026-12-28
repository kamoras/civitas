# Contributing to Civitas

Thanks for your interest in contributing. Civitas is a civic transparency project — contributions that improve data accuracy, methodology, or public usability are especially welcome.

## Before you start

- Read the [Code of Conduct](CODE_OF_CONDUCT.md) — it covers the usual ground, plus a
  section on political subject matter that is specific to this project
- Read the [README](README.md), then [docs/data-pipeline.md](docs/data-pipeline.md) and [docs/methodology/scoring.md](docs/methodology/scoring.md) to understand how the pipeline and the figures work
- Every figure is computed from public federal records. The platform is intentionally non-partisan — changes to methodology require clear academic or empirical justification
- No user accounts, no tracking, no PII processing — contributions should preserve this

## Development setup

### Prerequisites

- Docker and Docker Compose
- Node.js 24+ (the version CI builds against)
- Python 3.13+
- A local LLM: either [llama.cpp](https://github.com/ggerganov/llama.cpp) server or [Ollama](https://ollama.ai)
- A free [api.data.gov](https://api.data.gov/signup/) key (covers Congress.gov, FEC, GovInfo, Regulations.gov)

### Running locally

```bash
git clone https://github.com/kamoras/civitas.git
cd civitas

# Copy and fill in the environment file
cp .env.example .env
# Edit .env — set DATA_GOV_API_KEY and choose LLM_BACKEND

# Start all services
docker compose up -d

# Trigger the pipeline (generates all data)
curl -X POST http://localhost:8000/api/pipeline/trigger \
  -H "Authorization: Bearer <PIPELINE_TRIGGER_TOKEN>"

# Frontend
cd frontend && npm install && npm run dev
```

The first pipeline run takes several hours. Subsequent nightly runs are incremental.

### Project layout

```
backend/        FastAPI app + pipeline
  app/
    api/        HTTP endpoints
    pipeline/   Data ingestion and analysis
      analyze/  Member and president figures, bill classifier
    models.py   SQLAlchemy models
frontend/       Next.js 16 app
  src/
    app/        Pages (App Router)
    components/ Reusable UI components
    hooks/      Custom React hooks
    lib/        API client, formatting utils
    types/      TypeScript types
```

## Making changes

1. Fork the repository and create a branch from `main`
2. Make your changes with focused commits
3. Run the backend tests: `cd backend && python -m pytest tests/`
   (`-m "not slow"` skips the tests that load the sentence-transformer model)
4. Run the frontend checks: `cd frontend && npm run lint && npm run knip && npm test && npm run build`
5. A new page or feature a reader would notice: add its entry to
   `backend/app/data/whats_new.json` (the file's `_contract` says how). It
   becomes the `/changelog` line, the What's new feed entry and one Bluesky
   post; nobody writes the post by hand.
6. Open a pull request with a clear description of what changed and why

CI gates every PR on all of the above, plus `ruff check app/ scripts/ tests/ migrations/` (ruff 0.16.9, pinned; rules in `backend/ruff.toml`) and two backend
coverage checks: a 46% total floor and a 60% floor on the lines your PR
changes (`diff-cover`). Adding tests alongside a change is the path of least
resistance.

## What to contribute

**High value:**
- Improving the accuracy of a figure, especially edge cases where a method gives a counterintuitive result
- Adding test coverage for pipeline phases
- Fixing data gaps (senators/reps with missing sponsored bills, platform data, etc.)
- Performance improvements to the nightly pipeline

**Out of scope:**
- User accounts, authentication flows, or any form of user tracking
- Features that require cloud AI services (the LLM runs locally by design)
- Partisan framing in UI copy or analysis logic

## Code style

**Backend (Python):** Follow the existing patterns — SQLAlchemy 2.0 declarative style, async FastAPI endpoints, type hints throughout. Run `ruff check` before submitting.

**Frontend (TypeScript):** Next.js 16 App Router patterns. Run `npm run lint` and `npm run build` — lint failures and TypeScript errors both block CI.

No AI-generated comments explaining what code does. If a line needs a comment, the comment should explain *why* something non-obvious is done.

## AI-generated work

Civitas is built and reviewed by people. Do not submit code, prose, tests, labels or data that a model wrote and you have not read and understood in full; you are the author and you answer for every line. Unreviewed AI output ("slop") is closed without further review. Nothing in a commit, pull request or file may name an AI tool or model as author or co-author (no `Co-Authored-By` trailers, no "generated with" lines).

## Methodology changes

Civitas does not score or rank anyone, and a composite score will not be accepted. Changes to how a figure is measured (`member_figures.py`, `president_figures.py`), what it is compared with, or classification logic require a written rationale citing observable behavior or academic precedent. The methodology is documented in the About page and must be kept consistent.

## License

By contributing you agree your contributions will be licensed under the project's [GNU AGPL v3.0](LICENSE).

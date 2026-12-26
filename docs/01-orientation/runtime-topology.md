# Runtime topology & ports

> **What this is:** what runs, where it listens, what talks to what, and which parts are optional.
> Read this before debugging anything that looks like a connection problem.
>
> **Owns:** the service inventory and the network edges between services.
> **Does not own:** how to start them ([setup.md](setup.md)), env-var meanings
> ([configuration.md](../03-reference/configuration.md)).
>
> **Status:** current · Reconciled with code: 2026-10-05 (48cb8c6), checked against
> [docker-compose.yml](../../backend/docker-compose.yml) and [main.py](../../backend/app/main.py).
> No running service was contacted.
> **Verify with:** `docker compose ps` · `curl localhost:8000/api/v1/health`

---

## Service inventory

The v3 Arabic classifier uses the host-local Ollama vision endpoint from API/ingest
containers. OCR requests can leave the host for configured ModelGateway, direct Gemini
or Gemma providers; this is separate from ordinary chat provider resolution.
The light worker owns model availability refresh and the queue sweeper/summary schedules.
Nginx serves the generated public About/robots/sitemap files from frontend build output.
See [Arabic operations](../runbooks/arabic-document-ocr.md),
[queue operations](../runbooks/queue-reliability.md) and
[public discovery](../05-features/15-public-discovery.md).

| Service | Default URL | Required | Notes |
| --- | --- | --- | --- |
| FastAPI | `http://localhost:8000` | Yes | `uvicorn app.main:app` |
| Vite dev server | `http://localhost:5173` | Dev only | Proxies `/api` and legacy `/static` paths to `:8000`; current stored files use authenticated API routes |
| PostgreSQL | `localhost:5432` | Yes | `pgvector/pgvector:pg16`; needs `vector` + `uuid-ossp` |
| Redis | `localhost:6379` | Yes | Celery broker **and** result backend |
| Celery ingest worker | n/a | Yes | `celery_worker`, queue `ingest` |
| Celery light worker | n/a | Yes | `celery_worker_light`, queue `celery` |
| Ollama | `http://localhost:11434` | Optional* | Chat / VLM / classifier / embedding host |
| MinerU | `MINERU_API_URL`, else a local `mineru-api` subprocess | Yes | `mineru` on `$PATH` shows it is installed. `ALLOW_PYMUPDF_FALLBACK=true` degrades gracefully |
| Web search | n/a | Optional | Cascade of 5 providers (tavily, linkup, exa, serpapi, then duckduckgo — see `search/web.py`); no local service. Tavily rotates across a list of keys first. The last needs no key, so this is never fully off. |
| autoheal | n/a | Compose only | Restarts containers whose healthcheck goes unhealthy |

\* **One AI backend is required**: either Ollama or a cloud API key. Neither ⇒ chat returns
503 `NO_LLM_CONFIGURED` with configure-me instructions, but stored papers still serve.

---

## Topology

```text
        ┌──────────────────────────────────────┐
        │  Browser                             │
        │  dev:  localhost:5173  (Vite)        │
        │  prod: localhost:8000  (SPA from API)│
        └──────────────┬───────────────────────┘
                       │ /api/v1/*
                       │ (dev: proxied by Vite → :8000)
                       ▼
        ┌──────────────────────────────────────┐
        │  FastAPI  :8000                      │
        │   middleware: CORS → RateLimit →     │
        │               SecurityHeaders        │
        │   /api/v1/*         (router)         │
        │   authenticated /assets, /raw, /media │
        └───┬──────────────────────┬───────────┘
            │ asyncpg              │ .delay()
            ▼                      ▼
  ┌───────────────────┐   ┌──────────────────┐
  │ Postgres :5432    │   │ Redis :6379      │
  │  + pgvector HNSW  │   │  broker + result │
  └───────────────────┘   └────────┬─────────┘
            ▲                      │ consumes
            │ psycopg2 (sync)      ▼
            │            ┌──────────────────────────┐
            └────────────┤ Celery workers           │
                         │ ingest: PDF extraction,   │
                         │   reading-order repair    │
                         │ light: article imports,   │
                         │   embeddings, summaries,   │
                         │   article thumbnails       │
                         └──┬────────────────┬──────┘
                            │ subprocess     │ HTTP
                            ▼                ▼
                  ┌──────────────┐  ┌─────────────────────────┐
                  │ MinerU CLI   │  │ Ollama :11434           │
                  │ PDF → md+img │  │  chat · vlm · classifier│
                  └──────────────┘  │  · embedding            │
                                    │ OR cloud API fallback   │
                                    └─────────────────────────┘

                  ┌───────────────────────────────────────────────┐
                  │ External calls depend on configuration/use:    │
                  │ web search (query only), cloud models, OCR,    │
                  │ article fetchers, Cloudflare image generation  │
                  └───────────────────────────────────────────────┘
                  Web search: Tavily → Linkup → Exa → SerpApi →
                  DuckDuckGo (no key; last fallback).
```

### (rendered)

```mermaid
%%{init: {'themeVariables': {'fontFamily': 'ui-monospace, SFMono-Regular, Menlo, monospace', 'lineColor': '#8b949e'}}}%%
flowchart TD
    B([Browser]) -->|"/api/v1"| API[FastAPI :8000]
    API --> PG[(Postgres :5432<br/>pgvector HNSW)]
    API -->|".delay()"| RD[(Redis :6379)]
    RD --> WI["Celery ingest worker · ingest"]
    RD --> WL["Celery light worker · celery"]
    WI --> PG
    WL --> PG
    WI -->|subprocess| MU[MinerU CLI]
    WI -->|HTTP| OL([Ollama :11434])
    WL -->|HTTP · configured image generation| CF([Cloudflare Workers AI])
    WL -->|HTTP · configured article fetch| SCRAPE([scraping providers])
    API -->|HTTP| OL
    API -->|"EXTERNAL route · WEB tool"| SX{{"search/web.py cascade"}}
    SX -->|"1st — rotates across its key list"| TV([api.tavily.com])
    SX -.->|"2nd, on failure"| LK([api.linkup.so])
    SX -.->|"3rd, on failure"| EX([api.exa.ai])
    SX -.->|"4th, on failure"| SP([serpapi.com])
    SX -.->|"5th, on failure — no key needed"| DDG([DuckDuckGo scrape])
    OL -.->|"when selected or fallback is needed"| CLOUD([cloud LLM API])
    API -.->|"configured LLM / OCR requests"| CLOUD
    TV --> NET([public internet])
    LK -.-> NET
    EX -.-> NET
    SP -.-> NET
    DDG -.-> NET

    classDef owned stroke:#3b82f6,stroke-width:2px
    classDef store stroke:#10b981,stroke-width:2px
    classDef ext stroke:#f59e0b,stroke-dasharray:4 3
    class API,WI,WL,MU owned
    class PG,RD store
    class OL,TV,LK,EX,SP,DDG,CLOUD,CF,SCRAPE,NET ext
```

> 🟦 owned process · 🟩 data store · 🟨 external / optional.
> The API uses asyncpg and Celery workers use psycopg2 against the same Postgres database.
> Outbound traffic is conditional: configured model, search, article-fetch, OCR, and thumbnail
> features call their providers when used.

---

## Deployment modes

| Mode | Command | UI | API | Notes |
| --- | --- | --- | --- | --- |
| Host dev | `uvicorn` + `npm run dev` + compose infra | `:5173` | `:8000` | Hot reload both sides. The normal loop. |
| Single-port server | `docker compose --profile server up` | `:8000` | `:8000` | `frontend-build` one-shot builds the SPA into a volume; the API serves it at `/`. No CORS. |
| LAN server | `backend/start-lan-server.sh` | `:8000` | `:8000` | Same as above + removes the upload cap, prints the LAN URL, tears down on Ctrl+C. |

⚠ In compose, `OLLAMA_BASE_URL` is deliberately **not** inherited from the host `.env`. It is
hardcoded to `http://host.docker.internal:11434`, because a value like `http://localhost:11434`
inside a container resolves to *that container* and every model call fails with
connection-refused. The five web search providers don't have this trap — they're all reached over
the public internet by a fixed hostname, not a compose service name, so their API keys ARE
inherited from the host `.env` unchanged.

---

## Recovery layers

Two mechanisms, covering two different failure modes:

| Mechanism | Covers | Applies to |
| --- | --- | --- |
| `restart: unless-stopped` | Process **exits**, crash, OOM-kill (exit 137) | `postgres`, `redis`, `celery_worker`, `celery_worker_light`, `api` |
| `autoheal` watchdog | Process **hangs**, running but healthcheck unhealthy | containers labeled `autoheal=true`: `api`, `postgres`, `redis` |

`restart:` cannot see a hung-but-alive container, which is why autoheal exists; it needs
`/var/run/docker.sock` mounted to issue restarts. Neither mechanism touches data volumes.

The ingest worker has a memory limit (`WORKER_MEM_LIMIT`, default 12 G) so a MinerU OOM on a large book
kills *that container* cleanly and it restarts, rather than pressuring the host. ⚠ This limit must
stay below Docker Desktop's total VM memory or the worker is OOM-killed mid-extraction every time.

## Celery queue split

Current workers: `celery_worker` consumes `ingest`; `celery_worker_light`
consumes the light/default queue `celery` (retaining the old backlog), including article-thumbnail generation when configured.
`LIGHT_WORKER_CONCURRENCY=2` and `LIGHT_WORKER_MEM_LIMIT=2G` are the defaults.
Rebuild/update `api` and both workers together. See [deployment queue details](../../backend/DEPLOYMENT-PRODUCTION.md#celery-queue-split)
for routing, ingest limits, startup recovery and migration caveats.

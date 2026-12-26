# 9XAIPal

**Version 3.0.0** · **v3 — Arabic document routing** · an AI research and reading companion for Arabic and English papers, books, and articles.

## What's new in v3

- **Arabic-aware PDF routing.** A local classifier distinguishes English, printed Arabic,
  handwritten Arabic and uncertain writing styles. Printed and mixed-language PDFs use
  the Arabic OCR path; confidently classified handwriting has its own configured route.
  Arabic document content reads right to left. See the
  [Arabic routing feature](docs/05-features/16-arabic-document-routing.md).
- **OCR provider recovery.** When `DEEPSEEK_API_KEY` is set, Arabic page pictures are sent to
  DeepSeek first; a page it cannot read goes on to the chain below. The direct Gemini keys run first in that chain; a configured
  ModelGateway key is the backup. Recoverable exhaustion can continue with Gemma at the next uncommitted
  page, with provider provenance retained. See the
  [operator runbook](docs/runbooks/arabic-document-ocr.md).
- **Installable mobile app.** The landing page's **Get the app** button supports Android
  installation, iPhone Home Screen instructions and a desktop QR code. Installed apps
  receive web updates automatically. See [PWA](docs/05-features/14-pwa.md).
- **Model availability refresh.** The shared picker reads cached provider availability;
  the light worker refreshes it every three hours by default. See
  [models and configuration](docs/05-features/08-models-and-configuration.md#120-scheduled-model-availability-refresh).
- **Durable ingestion and retries.** Upload identity, admission reservations, execution
  fencing, progress heartbeats and a dead-letter queue support recovery. See
  [queue reliability](docs/runbooks/queue-reliability.md).
- **Public discovery.** A crawlable About page, SEO metadata, JSON-LD, sitemaps and
  AI-readable references explain the app, Khaled's fellowship, 9XAI and its
  leader, Rami Alkarmi. See [public discovery](docs/05-features/15-public-discovery.md).

[Release notes and current limitations](CHANGELOG.md#v3--arabic-document-routing).

---

## What is it?

**9XAIPal** helps students and researchers read **papers, technical books, PDFs and imported
articles in Arabic and English**. Upload a PDF or import an article URL, then read, ask
questions with source citations, and keep notes alongside the material.

A **paper** then reads as one continuous article. Highlight a passage, a figure, or an equation and ask about it: the answer arrives as a note in the margin, beside the thing it is about. A **book** keeps the chapter-by-chapter reader and its side chat.

Created by [Khaled Saleh](https://portfolio.kl1.site/), an AI engineer based in
Amman, Jordan, and a **9XAI fellow at Al Hussein Technical University (HTU)**.
9XAI connects young technical talent with government institutions to develop
AI solutions for real public-sector challenges; see
[HTU's program description](https://htu.edu.jo/news/al-balbeisi-and-al-hinti-sign-mou-to-advance-the-use-of-artificial-intelligence-in-the-public-sector).
Our leader, **Rami Alkarmi (Rami Al Karmi)**, leads 9XAI.
He serves as [HTU's President's Assistant for Innovation](https://www.htu.edu.jo/centers/digital-learning-center),
with a background in AI, entrepreneurship, fintech and digital learning; see
[his speaker biography](https://def.jo/speakers/rami-al-karmi/).
9XAIPal is Khaled's personal research companion project, with Arabic and English
reading, questions with source citations, notes and library search.
Read the [public About page](https://9xaipal.kl1.site/about.html) for more.

---

## Why I built it

Reading dense material is cognitively expensive, whether it's a 12-page paper or a 600-page textbook. Most people skim and retain surprisingly little. Research in **cognitive load theory** and the **segmented learning** literature shows that breaking content into small, labeled units, and pairing it with **generative questioning**, significantly improves comprehension and retention over passive scrolling.

9XAIPal adapts to what you uploaded:
- **Research papers**: the whole paper as an article, with questions anchored where you asked them. Nothing is gated behind a keypress; the interruption is yours to choose.
- **Books**: read one *chapter* at a time. The system detects major chapter boundaries and lets you study an entire chapter as a single unit, so you stay in narrative flow while still avoiding wall-of-text overwhelm.

Either way you learn by asking, not just by highlighting, and for papers the question and its answer stay pinned to the paragraph that provoked them.

Documents and conversations are stored by the backend you configure. External calls depend on the feature and its settings: cloud model requests can carry the prompt, selected context, and relevant images; web search carries the query; URL imports can send the requested URL to configured scraping providers; citation resolution can send bibliography text to Semantic Scholar; Arabic OCR can send page images to its configured provider; and optional article thumbnails send article text to the configured prompt-writing model and an image prompt to Cloudflare Workers AI. See [configuration](docs/03-reference/configuration.md), the [Arabic OCR runbook](docs/runbooks/arabic-document-ocr.md), and [article thumbnails](docs/05-features/13-article-thumbnails.md).

---

## Tech stack & why

| Layer | Technology | Why it was chosen |
|-------|-----------|-------------------|
| **Frontend** | Vite + React 19 + Tailwind CSS + KaTeX | Fast dev/build cycle, precise math rendering, responsive dark/light mode |
| **API** | FastAPI + Pydantic v2 | Async Python backend, automatic validation, native OpenAPI docs |
| **Database** | PostgreSQL 16 + **pgvector** | ACID document storage; native vector similarity search so no extra vector DB is needed |
| **Embeddings** | Ollama (local) or OpenAI (cloud) | Provider resolution uses the configured backend; cloud embedding requests send chunk text to that provider |
| **LLM** | Ollama (Gemma 4, etc.) or GPT-4o / Claude / Grok / DeepSeek | The selected backend receives the prompt and context; configured cloud providers process requests off-host |
| **PDF extraction** | **MinerU** 3.x (with PyMuPDF fallback) | State-of-the-art structural extraction: OCR, table recognition, equation → LaTeX |
| **Background jobs** | Celery + Redis | Heavy extraction runs asynchronously so uploads never hang |
| **Web search** | Tavily → Linkup → Exa → SerpApi → DuckDuckGo, cascading | Each is tried in order; a provider error or empty result falls through to the next. The query is sent to the provider handling the request; see [configuration](docs/03-reference/configuration.md#web-search). |
| **Vector index** | pgvector HNSW | Fast approximate nearest neighbors inside Postgres; no extra service to run |

---

## Features

- **Arabic routing and RTL reading.** English PDFs retain the configured extractor;
  Arabic and mixed PDFs use the writing-style-aware OCR route. An uncertain style prompts
  for confirmation. Printed confirmation requeues the existing job; manual handwritten
  confirmation currently reports unavailable. Source defaults enable Arabic routing and
  automatic handwriting, but local classification and OCR credentials must be configured.
  See [routing and its limits](docs/05-features/16-arabic-document-routing.md).
- **PDF-only upload.** Drop or browse for a PDF in the library or Add paper dialog, choose book or research paper, and follow the processing overlay. Papers use the fast ingest profile by default; see [the upload flow](docs/05-features/12-add-paper-drop-zone.md).
- **A landing journey and shared motion system**, with reduced-motion handling and an auth sheet; see [landing and motion](docs/05-features/10-landing-and-motion.md).
- **Installable app and automatic updates** on Android and iPhone; see [PWA](docs/05-features/14-pwa.md).
- **Public About page and SEO/AI discovery** with biography, fellowship and program leadership; see [public discovery](docs/05-features/15-public-discovery.md).
- **Reasoning rows** summarize each agent round and expose the underlying tool activity; see [reasoning UI](docs/05-features/11-reasoning-ui.md).
- **Generated article thumbnails** are an optional background feature when Cloudflare Workers AI is configured; see [article thumbnails](docs/05-features/13-article-thumbnails.md).
- **Article reading for papers**: the whole document at once, in serif prose, with KaTeX math, extracted figures, and real tables that scroll in their own box with the header row pinned.
- **Margin notes**: highlight text, or pick a figure, an equation, or a table, and ask. The answer streams into a card beside it, keeps the quote highlighted in the page, and offers jump chips back to the blocks it cites. Notes persist, thread with follow-ups, and can sit in either margin.
- **Your own notes and bookmarks**: write a note beside any passage, and mark as many places as you like. Bookmarks show as ribbons in the text and as ticks on the progress rail, so the paper carries a map of where you have been. One panel puts contents, bookmarks and every note behind a single search.
- **Decks**: drag one margin card onto another and they stack. The gutter's scarce resource is vertical space, and a deck spends one card's worth of it on several, so every card stays beside the passage that produced it. Turn on study mode and the deck hides each answer until you ask for it, and the same stack becomes flashcards.
- **Everything follows you**: notes, bookmarks and decks live in Postgres, not the browser, so a paper opened from another device on the network carries all of it.
- **Answers from where you are asking**: the model is given what you highlighted, the lines around it, and the paper's table of contents. Not the paper. It reads a section, searches, or widens a range itself when the passage depends on something elsewhere, so the answer is about your sentence rather than a summary of the document.
- **Pick the model per question**: any model Ollama can serve, local or cloud-hosted, chosen from the composer. Each answer is labelled, so you can ask two models the same thing and compare. Follow-ups stay on the model the note started with.
- **Book mode**: chapter-by-chapter study with the side chat, smart context routing (`LOCAL` / `GLOBAL` / `OVERVIEW` / `EXTERNAL`), pre-computed summaries, VLM figure descriptions, and conversation compaction.
- **Research agent**: iterative Observe → Reason → Act loop for deep external questions
- **Reading-order reconstruction**: fixes two-column and complex-layout papers via LLM
- **Glyph repair**: MinerU mangles inline math variables typeset with Unicode Mathematical Alphanumeric Symbols into `�`; the PDF is re-read to recover each one and re-emit it as LaTeX.

---

## Quick start

Arabic PDF routing is enabled by the source defaults. Configure the local classifier
and direct `GEMINI_API_KEYS` before starting API/workers, or explicitly disable
`ARABIC_OCR_ENABLED` for an English-only setup. The optional gateway does not remove
the current direct-Gemini startup probe. Follow the
[Arabic OCR runbook](docs/runbooks/arabic-document-ocr.md) for provisioning and confirmation limits.

### Prerequisites
- Python 3.11+
- [uv](https://docs.astral.sh/uv/getting-started/installation/) *(`curl -LsSf https://astral.sh/uv/install.sh | sh`; the Python package/project manager this repo uses exclusively)*
- Node.js 22 recommended (matches CI and the production build image)
- PostgreSQL 15+ *(or use the bundled Docker compose service)*
- Redis *(or use the bundled Docker compose service)*
- Ollama *(optional, a cloud API key works instead)*

### 1. Clone the repo
```bash
git clone https://github.com/Khaled-Saleh-KL1/9XAIPal.git
cd 9XAIPal
```

### 2. Start the backend
```bash
cd backend
uv sync --extra mineru  # creates .venv and installs everything, including MinerU + torch
source .venv/bin/activate

# Copy and edit environment variables
cp .env.example .env

# Start the API
uvicorn app.main:app --reload --port 8000

# Terminal 1: PDF extraction and other heavy jobs
WORKER_ROLE=ingest celery -A app.core.celery_app worker --loglevel=info -Q ingest --hostname=ingest@%h

# Terminal 2: article imports, embeddings, summaries, and other light jobs
WORKER_ROLE=light celery -A app.core.celery_app worker --loglevel=info -Q celery --concurrency=2 --hostname=light@%h
```

### 3. Start the frontend
```bash
cd frontend
npm install
npm run dev      # opens at http://localhost:5173
```

### 4. Or skip steps 2–3 and run the whole thing in Docker (recommended)
```bash
cd backend
docker compose up -d --build
```
Brings up Postgres, Redis, both Celery workers, the API, and a one-shot container that builds the
SPA, then serves **the UI and the API on a single port**: <http://localhost:8000>. No Node or
Python needed on the host. Ollama stays on your machine.

If another project already holds `8000`, `5432` or `6379`, override the host side in
`backend/.env`: `API_PORT`, `POSTGRES_PORT`, `REDIS_PORT`.

Just the infrastructure, if you want to run the app from source:
```bash
docker compose up -d postgres redis
```

### 🌐 LAN server mode
To let any device on the **same Wi-Fi** use the app, run the bundled script:
```bash
cd backend
./start-lan-server.sh
```
It builds the full stack, removes upload limits, prints the exact LAN URL, and tears everything down cleanly on `Ctrl+C`.

---

## Documentation

Full docs live in [`docs/`](docs/): start at [`docs/README.md`](docs/README.md), which routes you
to the right document by task.

| Want to… | Go to |
| --- | --- |
| Get it running | [docs/01-orientation/setup.md](docs/01-orientation/setup.md) |
| Fix something broken | [docs/01-orientation/operations.md](docs/01-orientation/operations.md) |
| Understand the system | [docs/02-architecture/overview.md](docs/02-architecture/overview.md) |
| Look something up | [docs/03-reference/](docs/03-reference/) |
| See what's missing | [docs/roadmap.md](docs/roadmap.md) |
| Learn the landing, motion, reasoning, or upload UI | [feature catalogue](docs/05-features/README.md) |
| Configure or backfill article thumbnails | [thumbnail runbook](docs/runbooks/article-thumbnails.md) |
| Configure Arabic routing, OCR and confirmation | [Arabic OCR runbook](docs/runbooks/arabic-document-ocr.md) |
| Read the v3 changes and limitations | [CHANGELOG.md](CHANGELOG.md) |
| Maintain public identity and search metadata | [public discovery](docs/05-features/15-public-discovery.md) |
| Re-embed the library safely | [re-embedding runbook](docs/runbooks/reembed-library.md) |

A sample paper for testing ingestion ships at
[`samples/attention-is-all-you-need.pdf`](samples/).

---

## Repository

[https://github.com/Khaled-Saleh-KL1/9XAIPal.git](https://github.com/Khaled-Saleh-KL1/9XAIPal.git)

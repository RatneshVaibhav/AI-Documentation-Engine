# Project Planning & Decision Log — AI-Powered Developer Documentation Engine

> A living design document capturing **what** we built, **why** each choice was made,
> the **alternatives** rejected, and the **techniques** behind the system. Written to be
> defensible in a deep-dive engineering interview.

---

## 1. Project Overview

### What it is
An automated documentation engine that ingests a public GitHub repository, parses its
Python source with an AST engine, generates handbook-quality Markdown docs per code
entity with an LLM, **detects when code drifts from its docs**, drafts updates as a
reviewable diff, and exposes a **RAG chatbot** that answers questions grounded strictly
in the generated docs.

### The problem it solves
Documentation rots. The moment code changes, docs silently become wrong, and developers
lose hours debugging against stale references. The fix is not "write more docs" — it's
**docs that stay accurate automatically**: a system that monitors the repo, flags exactly
which docs a change invalidated, classifies severity, and proposes the corrected version
for human approval. This drives documentation debt toward zero.

### Target users
- **Engineering teams** maintaining libraries/services where API docs drift from code.
- **Open-source maintainers** who can't keep handbooks current by hand.
- **New joiners** who need a trustworthy, queryable knowledge base over a codebase.

### High-level architecture

```mermaid
flowchart LR
  subgraph Client["Frontend — Next.js 14 (App Router)"]
    UI[Dashboard / Repos / Docs / Stale Center / Chat]
  end

  subgraph API["Backend — FastAPI (routers → services → data)"]
    R[Routers /api/*]
    ING[IngestionService]
    DOC[DocGenerationService]
    CHG[ChangeDetectionService]
    STALE[StalenessService]
    RAG[RAGService]
    POLL[Background Poller]
    AIS[AIService — provider pool]
  end

  subgraph Data
    DB[(SQLite + SQLAlchemy)]
    VEC[(ChromaDB — per-repo collections)]
    FS[/docs_storage · repositories · vector_storage/]
  end

  subgraph External
    GH[(GitHub — git clone/fetch)]
    LLM[(LLM Pool: Groq · Cerebras · OpenRouter)]
  end

  UI -- REST/JSON --> R
  R --> ING & DOC & CHG & STALE & RAG
  ING -- GitPython --> GH
  ING --> DB
  DOC --> AIS --> LLM
  DOC --> DB & FS
  DOC --> RAG
  RAG -- local embeddings --> VEC
  RAG --> AIS
  CHG --> DB
  STALE --> AIS & DB & VEC
  POLL -- every 120s --> ING & CHG
```

**Layering:** `routers` (HTTP/validation) → `services` (business logic) →
`models`/`schemas` (data) with focused helpers in `parsers`, `diffing`, `rag`,
`prompts`, `core`, `utils`. This keeps HTTP concerns out of business logic and makes the
service layer unit-testable without a web server.

---

## 2. Tech Stack Breakdown

### Backend

| Tech | What it is | Why chosen over alternatives | How it fits here |
|------|-----------|------------------------------|------------------|
| **Python 3.11+** | Language | The target domain is Python repos; using Python means the **same `ast` module** that parses user code is first-class and battle-tested. Node/Go would need a third-party Python parser. | Powers the AST parsing engine and all services. |
| **FastAPI** | ASGI web framework | Chosen over Flask/Django: native **async** (critical — doc-gen fires many concurrent LLM calls), **Pydantic-based** request/response validation for free, and auto-generated OpenAPI docs. Django is too heavyweight for a service with no admin/templating needs. | Hosts `/api/*` routers; async endpoints `await` the LLM pool directly. |
| **Uvicorn** | ASGI server | Standard high-perf ASGI server; `--reload --reload-dir app` for dev. | Serves the app; reload scoped to `app/` so stray writes don't restart mid-request. |
| **SQLAlchemy 2.0 (SQLite)** | ORM + DB | SQLite needs **zero infra** for a demo/MVP and is file-based (trivially portable). SQLAlchemy 2.0's typed `Mapped[]` API gives a clean migration path to Postgres later by only changing `DATABASE_URL`. Chosen over raw SQL (loses type safety) and Django ORM (coupled to Django). | Stores repos, entities, docs, snapshots, staleness flags. WAL mode + `busy_timeout` tuned for concurrent reads during long writes. |
| **Pydantic v2 / pydantic-settings** | Validation + config | One source of truth for request/response shapes and env config; v2 is fast (Rust core). | All schemas; `Settings` object loads `.env` and validates types. |
| **GitPython** | Git via API (no shell) | Avoids constructing shell commands from user input (**injection-safe**). Provides clone/fetch/reset/`ls-remote`/HEAD-read with an argument-list API. | Shallow clone on ingest; incremental `fetch_latest` + cheap `ls-remote` for polling. |
| **ChromaDB** | Embedded vector store | Chosen over Pinecone/Weaviate (require a server/account) and FAISS (no metadata/persistence layer). Chroma is **embedded** (no infra), persists to disk, supports **per-collection** isolation and cosine distance out of the box. | One collection per repository (`repo_{id}_docs`) holding doc chunks + metadata. |
| **httpx (AsyncClient)** | Async HTTP | Needed for concurrent, awaitable LLM calls; `requests` is sync-only. | The `AIService` talks to every OpenAI-compatible provider over httpx. |
| **Local hashing embedder** | Deterministic embeddings | See §4 (RAG). Avoids a heavyweight model dependency and remote-embedding rate limits while guaranteeing a fixed vector dimension. | Embeds doc chunks + queries with zero API calls. |

### Frontend

| Tech | What it is | Why chosen | How it fits |
|------|-----------|------------|-------------|
| **Next.js 14 (App Router)** | React framework | App Router + RSC, file-based routing, first-class TS. SPA-like UX without hand-rolling routing/build. | Routes: dashboard, repositories, docs, stale, chat, settings. |
| **TypeScript** | Typed JS | Shared `types/index.ts` mirrors backend Pydantic schemas → end-to-end type safety across the network boundary. | All components/hooks/services are typed. |
| **TanStack Query** | Server-state cache | Handles caching, background refetch, and invalidation declaratively. Used to **poll active repos** (status) and **auto-refresh stale flags** so the poller's results surface without manual reload. | `use-docengine.ts` hooks; query keys centralized for typo-proof invalidation. |
| **Tailwind + shadcn/ui** | Styling + components | Utility CSS + accessible Radix-based components → fast, consistent dark UI. | Dialogs, tabs, badges, command palette. |
| **react-markdown + remark-gfm** | Markdown rendering | Docs are Markdown; GFM for tables/code fences. | Doc explorer + draft preview. |
| **diff (jsdiff)** | Client-side diffing | Pure-JS, SSR-safe, tiny. Lets us compute a **GitHub-style** line diff in the browser from `old_source`/`new_source` without a heavy diff component. | `CodeDiffViewer` split/inline view. |

### AI / Providers

| Tech | What it is | Why chosen | How it fits |
|------|-----------|------------|-------------|
| **OpenAI-compatible chat API** | A wire format | Picking the OpenAI `/chat/completions` shape means **any** compatible provider (Groq, Cerebras, OpenRouter, OpenAI) is a drop-in — only base URL + key + model change. | The `AIService` speaks this one format to every provider. |
| **Groq / Cerebras / OpenRouter** | LLM providers (free tiers) | Each is an **independent rate-limit bucket**; Groq & Cerebras use fast inference hardware. Combined into a pool to beat single-provider free-tier limits. | The provider pool round-robins bulk generation across them. |

---

## 3. Feature-by-Feature Planning

### 3.1 Code Ingestion & Parsing
- **What:** Clone a public GitHub repo, scan `*.py`, parse each file into structured
  entities (modules, classes, functions, methods) with signatures, params, return types,
  type hints, decorators, docstrings, imports, async flags, line spans.
- **Design:** `IngestionService.ingest()` runs `clone (shallow, --depth=1, --no-tags) →
  scan → AST parse → persist entities → baseline snapshot`. Status machine:
  `PENDING → INGESTING → PARSING → READY|FAILED`. A `BaseParser` abstraction isolates the
  `PythonParser` so other languages can be added without touching services.
- **Decisions & reasoning:**
  - **AST over regex/text:** `ast` gives exact structure (param kinds, defaults,
    annotations) and **never executes code** — safe for untrusted repos. Regex would be
    brittle and miss decorators/overloads.
  - **Shallow clone:** we only need the working tree at HEAD, not history → faster, less disk.
  - **Dedup by qualified name (keep last):** handles `@overload` stubs and conditional
    redefinitions where several defs share one qualified name.
  - **Size/skip guards:** vendored/hidden dirs skipped, files size-bounded → avoids parsing
    `.venv`, `node_modules`, generated blobs.
- **Rejected alternatives:** running the code to introspect (unsafe); `inspect` at runtime
  (requires importing untrusted code); tree-sitter (extra native dep; Python `ast` suffices
  for an MVP scoped to Python).

### 3.2 Documentation Generation
- **What:** For each entity, generate Markdown (Overview, Purpose, Params, Returns, Raises,
  Side effects, Usage example, Edge cases), stored in DB + mirrored to `docs_storage/`.
- **Design:** `DocGenerationService.generate_for_repository()` selects entities (all, a
  subset, or only-undocumented), generates concurrently, persists, and refreshes the RAG
  index. Default (non-`force`) only documents entities **without** docs → incremental.
- **Decisions & reasoning:**
  - **Concurrency (asyncio.gather + semaphore):** the original loop was **serial** (one
    awaited LLM call per entity → minutes). Parallelizing turned "sum of N calls" into
    "~N / concurrency". DB writes stay **sequential after** the gather (SQLite is
    single-writer).
  - **Batching (N entities per call):** the single largest lever against rate limits —
    110 entities → ~22 calls. A delimiter (`@@@DOC <qualified_name>`) lets us split one
    response back into per-entity Markdown; matching is exact-name first, then positional,
    then deterministic fallback.
  - **Deterministic fallback:** if the LLM is unavailable, a structured doc is generated
    from the signature so the product is always usable offline/demo.
  - **Token budget tuned (1024/entity, scaled for batches):** complete docs while reducing
    tokens-per-minute pressure on free tiers.
- **Rejected alternatives:** background job + polling status (kept the endpoint synchronous
  for simplicity; progress is observable via `documented_count`); one giant prompt for the
  whole repo (blows the context window and truncates).

### 3.3 Change Detection
- **What:** Re-parse the current working tree and structurally diff it against the
  **baseline snapshot** to find what changed.
- **Design:** `ChangeDetectionService.detect_changes()` parses in place (no git ops),
  builds `EntityState`s, diffs vs baseline, classifies each change, and **recreates** the
  staleness flag set (idempotent: flags always equal "current tree vs baseline").
- **Decisions & reasoning:**
  - **Structural (AST) diff, not text diff:** compares parsed param names, return types,
    signatures, body hash, docstring — so we know *what kind* of change happened, which
    drives severity. A `git diff` can't tell "signature changed" from "comment edited".
  - **Fixed baseline:** detection is cumulative and stable — editing two files then
    detecting reports both; detecting again reports the same set (doesn't "consume" changes).
  - **Rename heuristic:** a deleted entity whose `body_hash` matches an added entity is
    reported as `RENAMED` (one flag) instead of delete+add (two).
- **Rejected alternatives:** diffing raw text (no semantics); diffing against the previous
  detection run (would make results non-deterministic and "consume" changes).

### 3.4 Staleness Flagging + Severity
- **What:** Each detected change becomes a flag classified `BROKEN`,
  `POTENTIALLY_OUTDATED`, or `REVIEW_RECOMMENDED`.
- **Design:** severity is a **central policy table** in `entity_diff._SEVERITY`:
  - BROKEN: deleted, signature/params/return changed, renamed (public contract broke).
  - POTENTIALLY_OUTDATED: body changed, interface same.
  - REVIEW_RECOMMENDED: docstring changed, or newly added.
- **Reasoning:** severity maps to *developer risk* — a changed signature breaks callers
  (and docs) hard; a body tweak might only affect examples. Centralizing the policy makes
  it auditable and tunable in one place.

### 3.5 Update Drafting + GitHub-style Diff
- **What:** For a flag, draft the corrected doc and present **(a)** a code diff (previous
  vs current source) and **(b)** a doc diff (current vs drafted Markdown).
- **Design:** `StalenessService.draft_update()` feeds old code + new code + existing docs
  to the LLM and returns `drafted_markdown`, `unified_diff` (doc), `code_diff`, plus
  `old_source`/`new_source`. Frontend renders a **GitHub-style split/inline** code diff
  (jsdiff) and the unified doc diff.
- **Decisions & reasoning:**
  - **Expose old/new source on the flag** so the UI can render the code diff without an
    extra round trip.
  - **"Accept & apply" closes the loop** (see §5 Challenges): applying the draft updates
    stored docs, re-indexes for chat, **advances the baseline for that entity**, and
    resolves — so the flag never resurfaces.

### 3.6 Documentation Chat (RAG)
- **What:** Answer developer questions grounded **only** in generated docs, citing sources;
  says "Information not found in documentation" when nothing relevant is retrieved.
- **Design:** see §4 (RAG pipeline).
- **Decisions:** grounding is enforced by the system prompt and a relevance threshold; the
  prompt was tuned to **elaborate** (explain the concept) rather than answer tersely, while
  staying within the retrieved context.

### 3.7 Automatic Monitoring (Polling)
- **What:** Without webhooks, automatically pick up pushed commits and re-detect.
- **Design:** an asyncio loop started in the FastAPI lifespan runs every 120s. For each
  READY, polling-enabled repo it does a **cheap `git ls-remote`** to read the remote HEAD;
  only when it advanced does it `fetch_latest` + `detect_changes`. Tracks
  `last_commit_sha`/`last_polled_at`.
- **Decisions & reasoning:**
  - **`ls-remote` first:** a refs-only network read — cheap enough to poll frequently
    without fetching objects when nothing changed.
  - **asyncio loop over APScheduler/Celery:** zero extra dependency/infra for an MVP; runs
    in the same process via the lifespan, cleanly cancelled on shutdown.
  - **Guarded hard-reset:** `sync_from_remote` only `reset --hard`s when the remote SHA
    actually differs from local — so a routine sync never wipes uncommitted local edits.
  - **Manual "Detect changes" → `/sync-and-detect`:** a click now pulls the remote first
    (the original bug: detect only parsed the stale local clone, so pushes never showed).

---

## 4. Key Techniques & Algorithms

### 4.1 LLM Provider Pool (the headline technique)
- **Problem:** Free LLM tiers are rate-limited **per provider/account**, not per model.
  Bulk doc generation is bursty (one repo = hundreds of calls) and instantly trips a single
  provider's tokens-per-minute / requests-per-day caps.
- **Why pooling:** rate buckets are **independent across providers**. Spreading batches
  across Groq + Cerebras + OpenRouter means each bucket sees a fraction of the load and they
  run **in parallel** → effective throughput ≈ sum of buckets.
- **How it works here (`AIService`):**
  - A `Provider` = `{name, base_url, api_key, models[]}`, parsed from a JSON `LLM_POOL`
    env var (falls back to a single provider from the legacy `OPENROUTER_*` settings).
  - **Round-robin entry:** batch *i* enters provider `i % N` (`_provider_order`), keeping
    the **bucket split balanced** (e.g. 3 providers → ~33% each). Balancing by *bucket* is
    deliberate — splitting one account's 3 models into 3 equal slots would overload that
    single account.
  - **Intra-provider model rotation (`_rotate`):** within a provider, the model list is
    rotated by batch index so all of a provider's models are exercised (avoids hitting any
    single model's sub-limit) while remaining models serve as fallback.
  - **Cross-provider + cross-model fallback:** on any failure, `complete()` walks the full
    rotated order until one succeeds; only raises when the entire pool is exhausted.
  - **429 backoff with a hard cap:** retries with exponential backoff honoring
    `Retry-After`, but if a provider asks for a long cooldown (e.g. a 5093s daily-quota
    reset) it **fails over immediately instead of waiting** (this bug once hung a request
    for 85 minutes).
- **Problem it solves:** turns "5 min, frequently rate-limited" bulk generation into
  "~1–2 min across parallel buckets," and makes the system resilient to any one provider
  being down/throttled.

### 4.2 RAG Pipeline
- **Chunking (`rag/chunking.py`):** **entity-first** — each entity's doc is kept whole if
  it fits `_MAX_CHARS = 1800`; longer docs split on paragraph boundaries with a 200-char
  overlap. Each chunk is prefixed with `# {qualified_name} ({kind})` and carries metadata
  (`entity_id`, `qualified_name`, `relative_path`, `kind`, `chunk_index`).
  *Why:* entity-aligned chunks keep a function's docs together, so retrieval returns
  coherent, citable units.
- **Embedding (`rag/embeddings.py`):** default is a **deterministic local hashing
  embedder** (MD5 bag-of-words → 384-dim, L2-normalized). *Why:* free, no API/rate-limit,
  and **guarantees a fixed dimension** (a fixed-dim vector store can't mix embedders).
  Remote OpenAI-compatible embeddings are opt-in (`USE_OPENROUTER_EMBEDDINGS`).
- **Vector store (`rag/vector_store.py`):** **ChromaDB**, **one collection per repo**
  (`repo_{id}_docs`), cosine space; similarity = `1 - distance`. Self-heals on a dimension
  mismatch by rebuilding the index.
- **Retrieval + rerank (`rag_service.py`):** retrieve a **wide candidate set**
  (`max(top_k*6, 24)`), then **re-rank** blending vector similarity with a **lexical
  score** weighted toward the entity's qualified name (handles camelCase/snake_case). *Why:*
  the local embedder is lexical, so name-based queries ("`URLSafeSerializer`") reliably hit
  the right entity. A lenient relevance threshold (0.05) filters genuine noise; empty →
  honest "Information not found."
- **Answer:** top-k chunks (truncated ~1600 chars each) → grounded prompt → LLM
  (temp 0.2, ~1500 tokens). Sources returned with scores/excerpts.
- **Indexing trigger:** after doc generation, after "Accept & apply", and lazily on first
  chat if the collection is empty.

### 4.3 Staleness Detection
- **Trigger:** manual **Detect changes** (now sync+detect), the **120s poller**, or the
  GitHub webhook.
- **Logic:** parse current tree → `EntityState` (structure_hash + body_hash + fields) →
  `diff_snapshots` vs baseline → classify → severity → recreate flags.
- **What advances the baseline:** **only** accepting a flag (re-baseline that entity) or
  re-ingesting. This is what makes resolution durable.

### 4.4 Code Ingestion Pipeline
- `clone (shallow) → iter *.py (skip vendored/hidden, size-bounded) → ast.parse → extract
  {kind, name, qualified_name, signature, return_type, params(kind/annotation/default),
  decorators, imports, docstring, async, line span, source_code} → persist SourceFile +
  CodeEntity → create baseline snapshot (structure_hash + body_hash per entity)`.
- **Never executes code** — pure static analysis.

### 4.5 Prompt Engineering
- **Doc generation:** role = senior engineer; rules forbid inventing behavior, require
  precise types, no top-level H1, no wrapping fence; section list adapts by entity kind.
- **Batched generation:** strict delimiter contract so one response is splittable per entity.
- **Doc update:** old code + new code + existing docs → "update only what the change
  requires; preserve structure; no changelog."
- **Chat:** "ground every claim in context; elaborate the concept (not just the signature);
  synthesize across sources; cite qualified names; only say *not found* when nothing is
  relevant." Tuned away from terse/over-eager-refusal behavior.

### 4.6 Caching / Batching / Optimization
- **Batching** doc-gen (biggest token-burst reduction).
- **Concurrency** via semaphore (parallel batches).
- **`ls-remote` pre-check** so polling avoids fetching when HEAD is unchanged.
- **WAL + busy_timeout** so the polling frontend reads while a long write holds the DB.
- **Lazy + on-write RAG indexing** so chat is always consistent without redundant rebuilds.

---

## 5. Challenges & How They Were Solved

| Challenge | Symptom | Root cause | Solution |
|---|---|---|---|
| **Misconfigured key** | "AI disabled" despite a key in `.env` | Key pasted into a non-existent var (`OPENROUTER_APP_KEY`) + leading space | Diagnosed via per-var emptiness check; moved to `OPENROUTER_API_KEY`. |
| **No credits** | Every call `402 Payment Required` | OpenRouter account had no credits | Switched to **free models**, then to **Groq** (free, fast, OpenAI-compatible). |
| **Detect showed nothing** | Pushes never appeared | `detect-changes` parsed the stale local clone, never pulled | Added the **poller** + pointed manual button at **`/sync-and-detect`** (fetch then detect), with a guarded reset. |
| **Doc-gen too slow** | ~minutes for 110 entities | Serial LLM loop | **asyncio.gather + semaphore**, then **batching**, then **provider pool**. |
| **Weak chat** | Terse / "not found" answers | Local embedder weakness + terse prompt + tiny context | Wide-candidate retrieval + **lexical rerank**, larger context, elaboration-focused prompt. |
| **Provider lock-in** | OpenRouter `models[]` fallback not portable | Proprietary param | Reimplemented as **client-side cross-provider/model fallback** (works on any OpenAI-compatible endpoint). |
| **85-minute hang** | A request blocked for ~5093s | Honoring a daily-quota `Retry-After` literally | **Capped backoff** (`_MAX_BACKOFF`); long cooldown ⇒ immediate failover. |
| **Gemini key dead** | 403 "project denied" / `limit: 0` | Restricted credential, 1.5-pro retired | Validated against the live catalog; **excluded** it (a dead provider would just slow failover). |
| **Flags kept reappearing** | Resolved/drafted flags returned within 2 min | Resolving never advanced the baseline; detect rebuilds flags from the fixed baseline every cycle | **"Accept & apply"**: apply draft → re-index → **re-baseline that entity** (+`renamed_from` column) → resolve. Verified: resolved flag does not return on re-detect. |
| **Split diff overlapped** | Left/right columns bled across the divider | grid columns lacked `min-w-0`; `whitespace-pre` overflowed | `min-w-0` + **per-column horizontal scroll**. |
| **Doc diff sparse** | Big empty bands | Blank markdown lines rendered as tall rows | **Collapse consecutive blank context lines**. |
| **SQLite "database is locked"** | Concurrent poll + write | Single-writer + naive journal | **WAL** + `busy_timeout=10s` + commit-after-each-write (don't hold the lock across slow AI calls). |
| **Existing DB lacked new columns** | `create_all` never alters tables | New columns post-release | **Lightweight auto-migration** adds missing columns via `ALTER TABLE` on startup. |

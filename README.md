# 🧠 AI-Powered Developer Documentation Engine

> **Code that documents itself — and stays accurate automatically as the codebase evolves.**
> Ingest a GitHub repo → AST-parse it → generate handbook-quality docs with an LLM →
> detect when code drifts from its docs → draft the fix as a reviewable diff → and chat
> with a documentation-grounded assistant. Full-stack: **Next.js + FastAPI + ChromaDB +
> a multi-provider LLM pool.**

---

## Problem Statement

Documentation rots the instant code changes. Stale docs are worse than no docs — they
actively mislead, costing developers hours debugging against references that are no longer
true. Writing *more* docs doesn't help; the fix is **documentation that maintains itself**:
a system that monitors a repository, pinpoints exactly which docs a change invalidated,
classifies how badly, drafts the corrected version for human review, and answers questions
grounded strictly in those docs. That drives documentation debt toward zero.

---

## Architecture

```mermaid
flowchart LR
  subgraph FE["Frontend · Next.js 14 (App Router, TS)"]
    UI[Dashboard · Repos · Docs · Stale Center · Chat]
  end
  subgraph BE["Backend · FastAPI (routers → services → data)"]
    direction TB
    RT[Routers /api/*]
    ING[Ingestion]; DG[DocGeneration]; CD[ChangeDetection]
    ST[Staleness]; RG[RAG]; PL[Poller 120s]; AI[AIService · Provider Pool]
  end
  subgraph DATA[Data]
    DB[(SQLite · SQLAlchemy 2.0)]
    VS[(ChromaDB · per-repo)]
    FS[/docs_storage · repositories · vector_storage/]
  end
  subgraph EXT[External]
    GH[(GitHub · GitPython)]
    LLM[(LLM Pool · Groq/Cerebras/OpenRouter)]
  end
  UI -- REST/JSON --> RT
  RT --> ING & DG & CD & ST & RG
  ING -- clone/fetch/ls-remote --> GH
  ING --> DB
  DG --> AI --> LLM
  DG --> DB & FS & RG
  RG -- local embeddings --> VS
  RG --> AI
  CD --> DB
  ST --> AI & DB & VS
  PL -- ls-remote → fetch → detect --> ING & CD
```

**Data flow (happy path):**
`Add repo → clone+AST-parse → persist entities + baseline snapshot → Generate docs (batched,
parallel LLM calls) → store + index in ChromaDB → Detect/poll re-parses & diffs vs baseline
→ staleness flags by severity → Draft update (old+new code+docs → diff) → Accept & apply
(update doc, re-index, re-baseline, resolve) → Chat (embed → retrieve → grounded answer +
sources).`

---

## Features (with technical depth)

1. **GitHub ingestion & AST parsing** — Shallow-clones a public repo via GitPython (no
   shell → injection-safe), scans `*.py` (skips vendored/hidden dirs, size-bounded), and
   parses each file with Python's `ast` module. **Code is never executed.** Extracts
   modules/classes/functions/methods with signatures, parameter kinds/annotations/defaults,
   return types, decorators, imports, docstrings, async flags, and line spans.
2. **AI documentation generation** — Per-entity Markdown (Overview, Purpose, Params,
   Returns, Raises, Side Effects, Usage Example, Edge Cases). Runs **batched + concurrent**
   LLM calls across a **provider pool**, with a deterministic structural fallback when no
   LLM is available.
3. **AST-aware change detection** — Re-parses the working tree and **structurally** diffs
   it against a fixed baseline snapshot (compares params, return types, signatures, body
   hash, docstring) — not naive text diff. Detects additions, deletions, renames
   (body-hash heuristic), signature/param/return changes.
4. **Staleness flagging** — Each change → a flag classified `BROKEN` /
   `POTENTIALLY_OUTDATED` / `REVIEW_RECOMMENDED` via a central severity policy.
5. **Update drafting + GitHub-style diff** — Re-drafts the doc from old code + new code +
   existing docs; UI shows a **split/inline code diff** (jsdiff) and a unified **doc diff**.
   **Accept & apply** updates the stored doc, re-indexes it, **advances the baseline**, and
   resolves — so the flag never resurfaces.
6. **Automatic monitoring** — A 120s background poller reads each repo's remote HEAD via
   cheap `git ls-remote`; only when it advanced does it fetch + re-detect. Plus a manual
   sync-and-detect and a GitHub push webhook.
7. **RAG chatbot** — Answers grounded **only** in generated docs (chunk → embed → ChromaDB
   → wide retrieval → lexical rerank → grounded LLM answer), cites sources, and refuses to
   hallucinate.

---

## Tech Stack

| Technology | Role | Why Chosen |
|---|---|---|
| **FastAPI** (Python 3.11) | Backend API | Native async (concurrent LLM calls), Pydantic validation, auto OpenAPI. Lighter than Django, async-first vs Flask. |
| **Python `ast`** | Parsing engine | Target is Python repos; exact structure, never executes code. Safer/more precise than regex or runtime `inspect`. |
| **SQLAlchemy 2.0 + SQLite** | ORM + DB | Zero-infra, file-based, portable; typed `Mapped[]` API; one-line swap to Postgres via `DATABASE_URL`. |
| **ChromaDB** | Vector store | Embedded (no server/account), persistent, per-collection isolation, cosine out of the box. Beats Pinecone/Weaviate (infra) and FAISS (no metadata/persistence). |
| **httpx (Async)** | LLM transport | Awaitable concurrent calls to OpenAI-compatible providers. |
| **Local hashing embedder** | Embeddings | Free, no rate limit, fixed dimension guaranteed. Remote embeddings opt-in. |
| **GitPython** | Git ops | API-based clone/fetch/ls-remote (no shell → injection-safe). |
| **Next.js 14 + TypeScript** | Frontend | App Router, RSC, file routing, end-to-end types mirroring backend schemas. |
| **TanStack Query** | Server-state | Declarative caching, status polling, and invalidation (auto-refreshes stale flags from the poller). |
| **Tailwind + shadcn/ui** | UI | Fast, accessible, consistent dark UI. |
| **jsdiff (`diff`)** | Code diff | Pure-JS, SSR-safe, tiny → GitHub-style split/inline diff in the browser. |
| **OpenAI-compatible LLMs** (Groq · Cerebras · OpenRouter) | Generation + chat | One wire format → drop-in providers; pooled across **independent rate buckets** for throughput. |

---

## System Design Deep Dive

### Data flow, input → output
1. **Ingest** (`POST /api/repositories/ingest`) creates a repo row (`PENDING`), then a
   **background task** clones + parses (`INGESTING → PARSING`), persists `SourceFile` +
   `CodeEntity` rows, and writes a **baseline `Snapshot`** (per-entity `structure_hash` +
   `body_hash`) → `READY`. Frontend polls repo status via TanStack Query.
2. **Generate** (`POST /api/generate-docs`) selects entities, splits into batches, fans
   batches across the provider pool (`asyncio.gather` + semaphore), splits each batched
   response per entity, persists `Documentation` (DB + disk), then **re-indexes** the repo
   into ChromaDB.
3. **Detect** (`/api/detect-changes` or `/api/sync-and-detect` or the poller) re-parses the
   working tree, diffs vs baseline, and **recreates** the `StalenessFlag` set.
4. **Draft** (`POST /api/draft-update`) returns drafted Markdown + doc diff + code diff.
5. **Accept** (`POST /api/stale-docs/{id}/resolve`) applies the draft, re-indexes,
   **re-baselines the entity**, resolves the flag.
6. **Chat** (`POST /api/chat`) embeds the question locally, retrieves top-k chunks from the
   repo's collection, reranks, and answers with a grounded LLM call + sources.

### How components talk
- Frontend → backend: typed REST/JSON; `services/docengine.ts` is the single API surface,
  wrapped by TanStack Query hooks.
- Routers → services: thin HTTP/validation layer delegates to stateless services; services
  own all logic and DB access via a per-request `Session`.
- Services → LLMs: everything goes through one `AIService` (provider pool); nothing calls a
  provider directly → provider/model is configurable in one place.
- Services → vector store: only `RAGService` touches ChromaDB; embeddings are local by
  default.

### Scalability considerations
- **LLM throughput** scales by adding providers/keys to the pool (more independent buckets)
  or a paid tier (one large bucket).
- **DB**: SQLite is the MVP bottleneck for concurrent writes; swap `DATABASE_URL` to
  Postgres (SQLAlchemy abstracts it) for real concurrency.
- **Vector store**: per-repo collections shard naturally; Chroma can run as a server, or
  swap to a managed store behind the same `vector_store` interface.
- **Workers**: ingestion/generation can move from FastAPI `BackgroundTasks` to a real queue
  (Celery/RQ/Arq) for horizontal scale and retries.
- **Stateless services** → the API tier scales horizontally behind a load balancer.

### Failure handling / edge cases
- **Provider failure / 429**: cross-provider + cross-model fallback; backoff capped — a long
  cooldown triggers immediate failover instead of blocking.
- **No LLM key**: deterministic doc fallback + excerpt-based chat answer (product still works).
- **Embedding dimension mismatch**: vector store self-heals by rebuilding the index.
- **Local edits vs remote sync**: hard-reset only when remote HEAD actually advanced.
- **Idempotent detection**: flags always equal "current tree vs baseline" (recreated each run).
- **Schema evolution**: lightweight startup migration adds missing columns to existing SQLite.
- **Untrusted repos**: URL validated, size-bounded, vendored dirs skipped, **code never run**.

---

## Key Engineering Decisions (with trade-offs)

- **AST over text diff** — exact, semantic change classification (drives severity); cost: a
  parser per language (mitigated by a `BaseParser` abstraction; MVP scoped to Python).
- **Fixed baseline + recreate flags** — deterministic, cumulative detection; trade-off:
  resolution must *advance the baseline* (we built exactly that) or changes never clear.
- **Batching + provider pool** — beats free-tier rate limits and cuts latency; trade-off:
  batched responses need a delimiter contract + fallback parsing; pooling adds config.
- **Local embedder by default** — free, fixed-dim, no rate limit; trade-off: weaker
  semantics → mitigated by **lexical reranking** and remote-embedding opt-in.
- **Synchronous generate endpoint** — simpler; progress observable via `documented_count`;
  trade-off: long HTTP request (acceptable for an MVP; a queue is the scale path).
- **SQLite + WAL** — zero infra; trade-off: single-writer (commit-per-write, don't hold the
  lock across AI calls); Postgres is the documented upgrade.
- **Client-side fallback over provider-native `models[]`** — portable across any
  OpenAI-compatible endpoint; trade-off: we manage the retry loop ourselves.

---

## Techniques Used (interview-focused)

### LLM Provider Pool
- **What:** a configurable list of OpenAI-compatible providers (`LLM_POOL` JSON), each with
  its own models.
- **Why:** free-tier limits are **per provider/account, not per model** — so pooling across
  Groq/Cerebras/OpenRouter gives **independent, parallel rate buckets**.
- **How:** bulk generation **round-robins batches by provider** (balanced bucket split);
  **rotates models within a provider** so all are used; **cross-provider + cross-model
  fallback**; **429 backoff capped** so a long cooldown fails over instantly. Chat uses the
  primary provider (1 call) with the same fallback chain.

### RAG
- **Chunking:** entity-first (whole entity if ≤1800 chars, else paragraph splits with
  200-char overlap), each chunk prefixed with its qualified name + metadata.
- **Embedding:** deterministic local hashing embedder (MD5 bag-of-words → 384-dim,
  L2-normalized); fixed dimension; remote embeddings opt-in.
- **Vector store:** ChromaDB, one cosine collection per repo; self-healing on dim mismatch.
- **Retrieval + rerank:** retrieve a wide candidate set (`max(top_k*6, 24)`), then rerank by
  blending vector similarity with a **lexical/name score** (camelCase/snake_case aware) so
  identifier queries hit the right entity; lenient threshold filters noise; empty → honest
  "not found."
- **Answer:** grounded prompt over top-k chunks; cites sources; tuned to *explain*, not just
  echo signatures.

### Staleness Detection
- **Triggers:** manual sync-and-detect, the 120s poller, or the GitHub webhook.
- **Logic:** parse → `EntityState` (structure + body hashes) → diff vs baseline → classify →
  severity (`BROKEN`/`POTENTIALLY_OUTDATED`/`REVIEW_RECOMMENDED`) → recreate flags.
- **Durability:** only **accepting a flag** (re-baseline that entity, with `renamed_from`
  handling) or re-ingesting clears it — so resolved flags don't reappear on the next cycle.

### Code Ingestion
- `clone (shallow) → scan *.py (skip/size-bound) → ast.parse → extract structured entities →
  persist → baseline snapshot`. Static-only; never executes code.

---

## API Design

Base path `/api`. Errors are uniform: `{ "error": { "code", "message" } }`.

| Method | Route | Purpose |
|---|---|---|
| `POST` | `/repositories/ingest` | Queue clone + parse (async). Body `{ url }`. |
| `GET` | `/repositories` | List repositories. |
| `GET` | `/repositories/{id}` | Repo detail + file tree. |
| `GET` | `/repositories/{id}/entities` | List parsed entities (optional `?file_id=`). |
| `GET` | `/repositories/entities/{entity_id}` | Full entity detail. |
| `POST` | `/generate-docs` | `{ repository_id, entity_ids?, force? }` → `{ generated, skipped, failed, generator }`. |
| `GET` | `/docs/{entity_id}` | Documentation for an entity. |
| `POST` | `/detect-changes` | `{ repository_id }` → changes + flags (parses local tree). |
| `POST` | `/sync-and-detect` | Pull latest commits, then detect. |
| `GET` | `/stale-docs` | List flags (`?repository_id=`, `?include_resolved=`). Includes `old_source`/`new_source`. |
| `POST` | `/draft-update` | `{ flag_id }` → `{ drafted_markdown, unified_diff, code_diff, old_source, new_source, generator }`. |
| `POST` | `/stale-docs/{flag_id}/resolve` | Optional `{ drafted_markdown }` → apply + re-baseline + resolve. |
| `POST` | `/chat` | `{ repository_id, message, top_k? }` → `{ answer, sources[], grounded }`. |
| `POST` | `/github/webhook` | HMAC-verified push → sync + detect. |
| `GET` | `/stats` · `/config` · `/health` | Dashboard stats · AI config · health. |

**Example — chat:**
```jsonc
// POST /api/chat
{ "repository_id": 1, "message": "What does ConversationRepairEnv do?", "top_k": 8 }
// → 200
{ "answer": "`ConversationRepairEnv` is a concrete EnvClient ...",
  "sources": [{ "qualified_name": "...", "relative_path": "...", "kind": "class",
                "score": 0.91, "excerpt": "..." }],
  "grounded": true }
```

---

## Database Schema

```mermaid
erDiagram
  repositories ||--o{ source_files : has
  repositories ||--o{ code_entities : has
  repositories ||--o{ snapshots : has
  repositories ||--o{ staleness_flags : has
  source_files ||--o{ code_entities : contains
  code_entities ||--o| documentation : documented_by
  snapshots ||--o{ entity_snapshots : captures
```

- **repositories** — `id, name, full_name, url, default_branch, local_path, description,
  status, error_message, file_count, entity_count, documented_count,
  polling_enabled, last_commit_sha, last_polled_at, created_at, updated_at`.
  Indexes: `name`, `status`.
- **source_files** — `id, repository_id (FK, idx), relative_path (idx), module_path,
  content_hash, line_count`.
- **code_entities** — `id, repository_id, source_file_id, kind, name, qualified_name,
  parent_name, signature, return_type, docstring, source_code, relative_path, is_async,
  line_start, line_end, parameters_json, decorators_json, imports_json, structure_hash`.
- **documentation** — `id, repository_id, entity_id (unique), content_markdown, summary,
  generator, storage_path, version, created_at, updated_at`. (1:1 with entity.)
- **snapshots** — `id, repository_id (idx), commit_sha, label, entity_count, created_at`.
- **entity_snapshots** — `id, snapshot_id (idx), qualified_name (idx), kind, signature,
  return_type, parameters_json, docstring, source_code, structure_hash (idx), body_hash`.
- **staleness_flags** — `id, repository_id (idx), entity_id (FK, idx), qualified_name (idx),
  change_type, severity (idx), reason, renamed_from, old_source, new_source,
  original_doc_markdown, resolved (idx), created_at`.

**Why two hashes per entity snapshot:** `structure_hash` = the public contract (name,
params, return, decorators) → drives BROKEN severity; `body_hash` = full source → drives
"implementation changed" and the rename heuristic.

---

## How to Run Locally

**Prereqs:** Python 3.11+, Node 18+, git.

```bash
# Backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # configure LLM_POOL or OPENROUTER_* (optional)
uvicorn app.main:app --reload --reload-dir app --port 8000
# API → http://localhost:8000  · docs → http://localhost:8000/docs

# Frontend
cd frontend
npm install
cp .env.example .env.local      # NEXT_PUBLIC_API_URL=http://localhost:8000
npm run dev                     # http://localhost:3000
```

**LLM config (`backend/.env`):** set `LLM_POOL` to a JSON array of providers
(`{name, base_url, api_key, models[]}`) for the multi-provider pool, **or** the single
`OPENROUTER_*` vars. With no key, the engine runs in deterministic fallback mode. Embeddings
are local by default (`USE_OPENROUTER_EMBEDDINGS=false`).

---

## What I Would Improve / Scale Differently

- **Postgres + pgvector** (or a managed vector DB) to remove the SQLite single-writer limit
  and unify relational + vector storage.
- **Job queue** (Arq/Celery) for ingestion/generation with retries, progress events
  (SSE/websocket), and horizontal workers.
- **Stronger embeddings** (a real sentence-transformer or remote model) behind the existing
  interface, plus a cross-encoder reranker for semantic queries.
- **Multi-language** parsers (tree-sitter) behind `BaseParser`.
- **Per-entity incremental indexing** instead of full re-index on accept.
- **Auth + multi-tenancy**, per-repo provider keys, and usage metering.
- **Eval harness** for doc quality and chat groundedness (regression gating).
- **Observability**: request tracing, per-provider latency/error dashboards, token cost.

---

## Potential Interview Questions & Answers

**1. Why AST parsing instead of diffing text or asking the LLM to parse?**
AST gives exact, structured facts (param kinds, defaults, return types, decorators) and
never executes untrusted code. It lets change detection say *what* changed (signature vs
body vs docstring), which a text diff can't. The LLM is reserved for prose generation, not
parsing, so results are deterministic and cheap.

**2. How does change detection avoid false positives/negatives?**
It compares structured `EntityState`s, not text: separate `structure_hash` (contract) and
`body_hash` (implementation). It diffs against a **fixed baseline** so results are stable
and cumulative, and uses a body-hash rename heuristic so a moved function is one `RENAMED`
flag, not a delete+add.

**3. Why a fixed baseline rather than diffing against the last run?**
Determinism. A fixed baseline means detecting twice yields the same flags (changes aren't
"consumed"), and the set always equals "current vs baseline." Resolution then explicitly
*advances* the baseline for an accepted entity.

**4. A user drafts/resolves a change but it keeps reappearing — why, and how did you fix it?**
Originally, resolving only set `resolved=True`, but every detect/poll cycle **recreated**
all flags from the unchanged baseline, so it returned within ≤2 min. Fix: **Accept & apply**
re-baselines that entity (updates its snapshot fingerprint to current, with `renamed_from`
handling), applies the drafted doc, and re-indexes — so the structural diff no longer sees a
change. Verified: a resolved flag does not reappear on re-detect.

**5. What exactly is the LLM pool and what problem does it solve?**
Free LLM tiers rate-limit **per provider/account**. Bulk generation is bursty and trips one
provider instantly. The pool spreads batches across multiple providers (independent buckets)
that run in parallel, with cross-provider/model fallback and capped backoff. It turns a
rate-limited 5-minute run into ~1–2 minutes and survives any one provider being down.

**6. Why is splitting one provider's 3 models into 3 pool slots a mistake?**
Because those 3 models share one account bucket. Round-robin would send 75% of load to that
one bucket and overload it. We balance by **bucket** (round-robin providers) and **rotate
models within** a provider to spread per-model sub-limits — not the same as adding buckets.

**7. Walk me through the RAG pipeline.**
Generated docs are chunked entity-first (≤1800 chars, 200 overlap, qualified-name prefix +
metadata), embedded with a local hashing embedder (384-dim, fixed), and stored in a per-repo
ChromaDB cosine collection. On a query: embed locally → retrieve a wide candidate set →
rerank by blending vector similarity with a lexical/name score → keep top-k above a lenient
threshold → grounded LLM answer with cited sources, or "not found" if nothing is relevant.

**8. Why a local embedder, and what's the downside?**
Free, no rate limit, and a guaranteed fixed dimension (a fixed-dim store can't mix
embedders). Downside: it's lexical, weak on paraphrase/synonyms. Mitigated by lexical
reranking (great for identifier queries) and a remote-embedding opt-in. Long-term I'd use a
sentence-transformer + cross-encoder reranker.

**9. Why ChromaDB over Pinecone/Weaviate/FAISS?**
Embedded (no server/account), persistent, per-collection isolation, cosine + metadata out of
the box — ideal for an MVP. FAISS lacks persistence/metadata; Pinecone/Weaviate need infra.
The `vector_store` wrapper makes swapping later straightforward.

**10. How do you prevent the chatbot from hallucinating?**
Retrieval-grounding + prompt contract: answer only from provided context, cite qualified
names, and reply exactly "Information not found in documentation" when retrieval is empty.
Sources and a `grounded` flag are returned so the UI can show provenance.

**11. How is doc generation made fast without hitting limits?**
Three layers: (a) **concurrency** — `asyncio.gather` + semaphore instead of a serial loop;
(b) **batching** — N entities per LLM call via a delimiter contract (110 → ~22 calls);
(c) **provider pool** — batches fan across parallel buckets. Plus tuned token budgets.

**12. How does polling work, and why `ls-remote` first?**
An asyncio loop (started in the FastAPI lifespan) runs every 120s; for each ready repo it
reads the remote HEAD via `git ls-remote` (refs-only, cheap) and only fetches + re-detects
when the SHA advanced. This avoids pulling objects when nothing changed and keeps polling
inexpensive. `sync_from_remote` only hard-resets when the remote actually moved, so local
edits aren't clobbered.

**13. Why FastAPI BackgroundTasks for ingestion but a synchronous generate endpoint?**
Ingestion is fire-and-forget with a status machine the frontend polls. Generation returns a
summary the UI needs immediately and exposes progress via `documented_count`. For scale I'd
move both to a real queue with progress events.

**14. How do you handle SQLite concurrency (poller writing while UI reads)?**
WAL journal mode + `busy_timeout`, and commit-after-each-write so the write lock is never
held across slow AI calls. The clean upgrade is Postgres — only `DATABASE_URL` changes
because SQLAlchemy abstracts the dialect.

**15. How do you evolve the schema on an existing SQLite DB?**
`create_all` never alters existing tables, so a lightweight startup migration introspects
each table and `ALTER TABLE ADD COLUMN`s any missing fields (e.g. `last_commit_sha`,
`renamed_from`). For production I'd adopt Alembic migrations.

**16. How are providers kept swappable / vendor-neutral?**
Everything goes through one `AIService` speaking the OpenAI `/chat/completions` format, so
any compatible provider is base-URL + key + model config. Fallback is client-side (not a
provider-proprietary `models[]` param), so it works identically across Groq, Cerebras,
OpenRouter, etc.

**17. What was the worst bug and how did you find it?**
A request hung for ~85 minutes. Logs showed `groq rate limited — retrying in 5093s`: we were
honoring a daily-quota `Retry-After` literally. Fix: cap backoff (`_MAX_BACKOFF`) so a long
cooldown triggers **immediate failover** to the next provider instead of sleeping.

**18. How would you scale this to thousands of repos and concurrent users?**
Postgres + pgvector, a job queue with workers for ingest/generate, per-repo vector shards,
caching of embeddings/results, stateless API tier behind a load balancer, paid LLM tiers or
a larger provider pool, and observability (tracing + per-provider dashboards). Auth +
multi-tenancy with per-tenant keys and quotas.

**19. How do you keep the chat index consistent with the docs?**
Index after generation, after "Accept & apply", and lazily on first chat if empty. The store
self-heals on embedding-dimension mismatch by rebuilding. Future: per-entity incremental
upserts instead of full re-index.

**20. Is parsing untrusted repos safe?**
Yes — URLs are validated to public GitHub HTTP(S), git runs via GitPython's argument API (no
shell injection), files are size-bounded and vendored/hidden dirs skipped, and **only the
AST is analyzed — code is never imported or executed.**

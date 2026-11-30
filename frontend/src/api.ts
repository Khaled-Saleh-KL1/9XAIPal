import type { BackpressureCode } from './views/UploadNotice';
import { withBusy } from './pwa/busy';
/**
 * API client for 9XAIPal backend.
 *
 * Base URL resolution:
 *  - Local dev: leave VITE_API_BASE_URL unset: requests stay relative
 *    ('/api/v1') and Vite proxies them to the backend on http://localhost:8000.
 *  - Hosted frontend: set VITE_API_BASE_URL to the backend's public origin.
 *    Otherwise the static host has no /api and every call 404s.
 */
import type { ContextType, User } from './types';

// Trailing slashes trimmed so `${API_ORIGIN}/api/v1` never doubles up.
const API_ORIGIN = (import.meta.env.VITE_API_BASE_URL ?? '').replace(/\/+$/, '');
const BASE = `${API_ORIGIN}/api/v1`;

/** Every API call carries the session cookie, including a hosted SPA/API pair. */
const fetch = (input: RequestInfo | URL, init: RequestInit = {}) =>
  globalThis.fetch(input, { ...init, credentials: 'include' });

/** Turn an API-relative media path into the configured backend origin. */
export function getApiMediaUrl(url: string): string {
  return url.startsWith('/api/') ? `${API_ORIGIN}${url}` : url;
}

function withApiImageUrl<T extends { image_url: string | null }>(item: T): T {
  return item.image_url ? { ...item, image_url: getApiMediaUrl(item.image_url) } : item;
}

/**
 * Whether there is a backend to talk to at all: either an explicit origin was
 * configured, or we're on localhost where Vite proxies /api during dev. When
 * false, meaning a hosted frontend with no backend configured, API calls would hit a
 * static host and 404, so callers should surface NO_BACKEND_MESSAGE instead.
 */
export const HAS_BACKEND =
  API_ORIGIN !== '' ||
  (typeof window !== 'undefined' &&
    ['localhost', '127.0.0.1'].includes(window.location.hostname));

export const NO_BACKEND_MESSAGE =
  'No backend connected. This is a UI preview: run 9XAIPal locally, or set ' +
  'VITE_API_BASE_URL to a reachable backend (see the README).';

export type ArabicWritingStyle = 'printed' | 'handwritten';

export interface PaperMeta {
  id: string;
  filename: string;
  original_filename: string;
  /** Reader-chosen display name. null = no override, fall back to the filename. */
  title?: string | null;
  file_size_bytes: number | null;
  page_count: number | null;
  status: string;
  error_message: string | null;
  error_code?: string | null;
  action_required?: string | null;
  allowed_actions?: ArabicWritingStyle[];
  detected_language?: string | null;
  detected_writing_style?: string | null;
  text_direction?: string | null;
  classifier_model?: string | null;
  classification_confidence?: number | null;
  classification_source?: string | null;
  ocr_provider_summary?: Array<{ provider: string; pages: number[] }> | null;
  created_at: string;
  updated_at: string | null;
  extractor?: string | null;            // "mineru" | "pymupdf_fallback" | "trafilatura" | "tavily-extract"
  doc_kind?: string | null;             // "book" | "paper" | "article"
  /** Cover file mtime for article-thumbnail cache busting; null until generated. */
  cover_version?: number | null;
  /** The page a doc_kind='article' row was imported from. null otherwise. */
  source_url?: string | null;
  reading_order?: number[] | null;
  // Fine-grained pipeline stage for in-flight papers (queued | extracting |
  // chunking | embedding | complete | failed). Drives the library's live
  // progress bar without an N+1 poll per card.
  job_status?: string | null;
  // Real progress *within* job_status (e.g. pages extracted / total while
  // extracting). null/undefined when nothing finer than the status exists.
  job_progress_fraction?: number | null;
  // Raw HTML snapshot crawl for a doc_kind='article' import — see
  // ProgressResponse above for the same fields' meaning.
  raw_snapshot_status?: string | null;
  raw_page_count?: number | null;
  /** Whether this document's own reading chat may answer from outside what
   * it itself says. true (the default) keeps it scoped to this document; a
   * comparison or an explicit "search the web" in the question still gets
   * through either way. Irrelevant to the Desk, which is cross-paper by
   * design. Defaults true client-side too, matching the column's own
   * default, for a row read before this field existed. */
  strict_scope?: boolean;
  /** "Done reading": set when the reader shelved this document in the
   *  library's Done area (optionally in `done_folder`); null/absent while
   *  it is still on the reading shelf. A shelf label, not a status — the
   *  document stays fully readable and the Desk still sees it. */
  done_at?: string | null;
  done_folder?: string | null;
}

export interface ChunkData {
  id: string;
  paper_id: string;
  sequence_order: number;
  content_markdown: string;
  structural_type: string;
  plain_text: string;
  page_start: number | null;
  page_end: number | null;
  heading_path: string[] | null;
  image_url: string | null;
  image_refs?: string[] | null;
}

export interface Citation {
  chunk_id?: string;
  sequence_id?: number;
  page?: number;
  text_snippet?: string;
  url?: string;
  source?: string;
}

/**
 * The evidence check behind an answer (backend `chat/grounding.py`).
 *
 * Runs after every answer on every surface: the answer is split into claims,
 * each claim is judged against the passages it cited (and the ones the agent
 * read), and the verdicts come back as one trailing `grounding` SSE event, then
 * persist on the note or turn. The judge annotates — it never rewrites or hides
 * anything — and when it cannot run the report says so (`unavailable`) rather
 * than pretending everything checked out.
 */
export type GroundingVerdict = 'supported' | 'partial' | 'unsupported' | 'uncited';

export interface GroundingClaim {
  /** The sentence as the reader sees it, markers stripped. */
  text: string;
  /** What the answer cited for it: [document_id | null, sequence_id]. */
  refs: [string | null, number][];
  verdict: GroundingVerdict;
  /** The passage the judge tied the claim to; null when it found none. */
  evidence: { document_id: string; sequence_id: number; page: number | null } | null;
  /** The judge's quote from that passage — the evidence, shown beside the claim. */
  quote: string;
  /** One line from the judge on a partial/unsupported/uncited verdict. */
  note: string;
}

export interface GroundingReport {
  status: 'verified' | 'unavailable';
  /** Why, when `unavailable`. */
  reason?: string;
  /** The judge model, when it ran. */
  model?: string | null;
  claims: GroundingClaim[];
  summary: Partial<Record<GroundingVerdict, number>>;
}

export interface AskResponse {
  answer: string;
  context_type: ContextType | string; // ContextType for known values, string for forward compatibility
  router_reason: string;
  citations: Citation[];
  model: string;
  conversation_id: string | null;
  // New research capability signals (from hybrid research agent)
  research_performed?: boolean;
  research_summary?: string | null;
  /** The persisted assistant turn, so the evidence check can be matched to it. */
  turn_id?: string | null;
  /** The evidence check; undefined until it arrives, absent when turned off. */
  grounding?: GroundingReport | null;
}

export interface ChatTurn {
  id: string;
  conversation_id: string | null;
  role: 'user' | 'assistant' | 'compaction';
  content: string;
  context_type: ContextType | string | null;
  citations: Citation[] | null;
  /** The agent's tool trail, when an agent answered this turn (books). */
  agent_steps?: AgentStep[] | null;
  /** The evidence check; null for turns answered before it existed or with it off. */
  grounding?: GroundingReport | null;
  created_at: string | null;

  // === Sub-thread (nested tangent) support ===
  parent_turn_id?: string | null;
  // Only present on assistant turns in main chat responses: the user turn that
  // is the root of the sub-thread (pass this as thread_root_turn_id when entering).
  thread_root_turn_id?: string | null;
}

export interface ConversationSummary {
  conversation_id: string;
  turn_count: number;
  started_at: string | null;
  last_at: string | null;
  first_user_message: string | null;
}

export interface ProgressResponse {
  paper_id: string;
  status: string;
  job_status?: string | null;   // finer stage: extracting | chunking | embedding | ...
  // Real progress *within* job_status (e.g. pages extracted / total while
  // extracting). null when there's nothing finer than the status.
  progress_fraction?: number | null;
  // 1-based position among still-queued jobs while job_status is 'queued'
  // (this box's Celery worker runs at --concurrency=1, so this is a real
  // wait, not decoration); null once extraction actually starts.
  queue_position?: number | null;
  page_count: number | null;
  error_message?: string | null;
  error_code?: string | null;
  action_required?: string | null;
  allowed_actions?: ArabicWritingStyle[];
  detected_language?: string | null;
  detected_writing_style?: string | null;
  text_direction?: string | null;
  classifier_model?: string | null;
  classification_confidence?: number | null;
  classification_source?: string | null;
  ocr_provider_summary?: Array<{ provider: string; pages: number[] }> | null;
  extractor?: string | null;    // "mineru" | "pymupdf_fallback"
  // Raw HTML snapshot crawl for a doc_kind='article' import (see backend
  // services/article_crawl.py). 'none' for anything that isn't an article.
  // Independent of `status` above — a failed/pending snapshot never means
  // the article itself failed to import.
  raw_snapshot_status?: string | null;  // "none" | "pending" | "complete" | "failed"
  raw_page_count?: number | null;
}

export async function reextractPaper(paperId: string): Promise<{ paper_id: string; status: string; job_id: string; message: string }> {
  const res = await fetch(`${BASE}/papers/${paperId}/reextract`, { method: 'POST' });
  if (!res.ok) {
    let detail = `Re-extract failed: ${res.status}`;
    try { const body = await res.json(); if (body?.detail) detail = body.detail; } catch {}
    throw new Error(detail);
  }
  return res.json();
}

/**
 * Re-run only the chunker on the cached MinerU output (fast, no re-extraction).
 * Use after improving the chunker to apply it to a paper already on disk.
 */
export async function rechunkPaper(paperId: string): Promise<{ paper_id: string; status: string; chunks_total: number; message: string }> {
  const res = await fetch(`${BASE}/papers/${paperId}/rechunk`, { method: 'POST' });
  if (!res.ok) {
    let detail = `Re-chunk failed: ${res.status}`;
    try { const body = await res.json(); if (body?.detail) detail = body.detail; } catch {}
    throw new Error(detail);
  }
  return res.json();
}

// ── Papers ────────────────────────────────────────────────────────────────────

export async function listPapers(): Promise<PaperMeta[]> {
  const res = await fetch(`${BASE}/papers`);
  if (!res.ok) throw new Error(`Failed to list papers: ${res.status}`);
  const data = await res.json();
  return data.documents;
}

/**
 * Semantic search over the library (title + lead excerpt) — finds a
 * document by what it's about, not just a title substring. Meant to be
 * unioned with the library's own local keyword filter, not to replace it.
 */
export async function searchPapersSemantic(query: string, limit = 20): Promise<string[]> {
  const res = await fetch(`${BASE}/papers/search?q=${encodeURIComponent(query)}&limit=${limit}`);
  if (!res.ok) throw new Error(`Semantic search failed: ${res.status}`);
  const data = await res.json();
  return (data.results as { id: string }[]).map((r) => r.id);
}

export type DocKind = 'book' | 'paper';

/**
 * The server declined to take the document because its processing queue is
 * at its ceiling (HTTP 429, `code: "QUEUE_FULL"` — see backend
 * api/errors.py and services/ingestion.py). Nothing was stored, so the
 * right response is to wait and resubmit the same file, which is why this is
 * its own error type rather than a message: the overlay keys a distinct
 * state and a retry off it, instead of painting a pipeline failure.
 */
export class QueueFullError extends Error {
  readonly status = 429;
  constructor(readonly queued: number, readonly limit: number, message: string, readonly code: BackpressureCode = 'queue_full', readonly retryAfter: number = 120) {
    super(message);
    this.name = 'QueueFullError';
  }
}

async function throwForUploadResponse(res: Response, fallback: string): Promise<never> {
  let detail = fallback;
  let body: { detail?: string; message?: string; code?: string; queued?: number; limit?: number } | null = null;
  try {
    body = await res.json();
    // FastAPI sends a list for a body that failed validation; only a sentence is worth showing.
    if (typeof body?.detail === 'string' && body.detail) detail = body.detail;
    else if (Array.isArray(body?.detail)) detail = 'Please check the details and try again.';
  } catch {
    // body not JSON or no detail; keep status-only message
  }
  const code = body?.code === 'QUEUE_FULL' ? 'queue_full' : body?.code;
  if (code && ['queue_full','user_queue_full','storage_full','service_unavailable'].includes(code)) {
    const wait = Math.max(30, Math.min(600, Number(res.headers.get('Retry-After')) || 120));
    throw new QueueFullError(Number(body?.queued) || 0, Number(body?.limit) || 0, body?.message || detail, code as BackpressureCode, wait);
  }
  throw new Error(res.status === 413 ? 'This file is too large. Please choose a smaller PDF.' : 'The document could not be uploaded. Please try again.');
}

const uploadKeys = new WeakMap<File, string>();

async function uploadPaperImpl(file: File, kind: DocKind = 'paper'): Promise<{ id: string; status: string; duplicate?: boolean }> {
  if (!HAS_BACKEND) throw new Error(NO_BACKEND_MESSAGE);
  let key = uploadKeys.get(file);
  if (!key) { key = crypto.randomUUID(); uploadKeys.set(file, key); }
  const form = new FormData();
  form.append('file', file);
  form.append('kind', kind);
  const res = await fetch(`${BASE}/papers/upload`, {
    method: 'POST',
    body: form,
    headers: { 'Idempotency-Key': key },
  });
  if (!res.ok) await throwForUploadResponse(res, `Upload failed: ${res.status}`);
  return res.json();
}

/**
 * Import a web article by URL: the third ingestion pipeline, alongside
 * uploadPaper. `kind` is set when the link was pasted through the "Book" or
 * "Research paper" picker rather than the generic "Article by URL" one —
 * it only takes effect on the backend if the link turns out to be a PDF;
 * otherwise the document still becomes doc_kind='article' regardless.
 */
export async function importArticleUrl(
  url: string,
  kind?: 'book' | 'paper' | null,
): Promise<{ id: string; status: string; duplicate?: boolean }> {
  if (!HAS_BACKEND) throw new Error(NO_BACKEND_MESSAGE);
  const res = await fetch(`${BASE}/papers/import-url`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(kind ? { url, kind } : { url }),
  });
  if (!res.ok) await throwForUploadResponse(res, `Import failed: ${res.status}`);
  return res.json();
}

export async function getPaperProgress(paperId: string): Promise<ProgressResponse> {
  const res = await fetch(`${BASE}/papers/${paperId}/progress`);
  if (!res.ok) throw new Error(`Progress check failed: ${res.status}`);
  return res.json();
}

export interface ArabicWritingStyleResponse {
  paper_id: string;
  job_id: string;
  status: string;
  error_code?: string | null;
  message: string;
}

export async function confirmArabicWritingStyle(
  paperId: string,
  writingStyle: ArabicWritingStyle,
): Promise<ArabicWritingStyleResponse> {
  const res = await fetch(`${BASE}/papers/${paperId}/arabic-writing-style`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ writing_style: writingStyle }),
  });
  let body: Record<string, unknown> | null = null;
  try {
    body = await res.json();
  } catch {
    // Keep a status-based message for non-JSON error responses.
  }
  if (!res.ok) {
    const detail = body?.detail;
    const message = typeof detail === 'string'
      ? detail
      : detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string'
        ? detail.message
        : typeof body?.message === 'string'
          ? body.message
          : `Could not confirm Arabic writing style (${res.status}).`;
    throw new Error(message);
  }
  return body as unknown as ArabicWritingStyleResponse;
}

// ── Chunks ────────────────────────────────────────────────────────────────────

export async function getChunk(paperId: string, sequenceOrder: number): Promise<ChunkData> {
  const res = await fetch(`${BASE}/papers/${paperId}/chunks/${sequenceOrder}`);
  if (!res.ok) throw new Error(`Chunk fetch failed: ${res.status}`);
  return withApiImageUrl(await res.json());
}

/**
 * Fetch the next chunk whose sequence is strictly greater than `afterSequence`.
 * Pass 0 for the first chunk. Returns null when there is no further chunk.
 * Advancing this way is gap-tolerant: a missing sequence number can never
 * truncate the document mid-read.
 */
export async function getNextChunk(paperId: string, afterSequence: number): Promise<ChunkData | null> {
  const res = await fetch(`${BASE}/papers/${paperId}/chunks/after/${afterSequence}`);
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`Chunk fetch failed: ${res.status}`);
  return withApiImageUrl(await res.json());
}

/**
 * Bulk, gap-tolerant fetch of every chunk after `afterSequence`, up to `limit`.
 * Used to fast-forward to a saved reading position in one request instead of
 * one `getNextChunk` round trip per chunk.
 */
export async function getChunksRange(
  paperId: string,
  afterSequence: number,
  limit = 500,
): Promise<ChunkData[]> {
  const res = await fetch(`${BASE}/papers/${paperId}/chunks/range?after=${afterSequence}&limit=${limit}`);
  if (!res.ok) throw new Error(`Chunk range fetch failed: ${res.status}`);
  const data = await res.json();
  return (data.chunks as ChunkData[]).map(withApiImageUrl);
}

// ── Whole document (article reader) ──────────────────────────────────────────

export interface DocBlock {
  id: string;
  sequence_order: number;
  structural_type: string;
  content_markdown: string;
  plain_text: string;
  heading_path: string[] | null;
  page_start: number | null;
  page_end: number | null;
  table_json?: { headers?: string[]; rows?: string[][] } | null;
  image_url: string | null;
}

export interface OutlineEntry {
  sequence_order: number;
  text: string;
  level: number;
}

export interface FullDocument {
  paper_id: string;
  title: string;
  doc_kind: string | null;
  status: string;
  page_count: number | null;
  extractor: string | null;
  error_code?: string | null;
  error_message?: string | null;
  action_required?: string | null;
  allowed_actions?: ArabicWritingStyle[];
  detected_language?: string | null;
  detected_writing_style?: string | null;
  text_direction?: string | null;
  classifier_model?: string | null;
  classification_confidence?: number | null;
  classification_source?: string | null;
  ocr_provider_summary?: Array<{ provider: string; pages: number[] }> | null;
  /** The page a doc_kind='article' row was imported from. null otherwise. */
  source_url: string | null;
  /** See PaperMeta.strict_scope. */
  strict_scope?: boolean;
  blocks: DocBlock[];
  outline: OutlineEntry[];
  total: number;
}

/**
 * Fetch the entire paper in one request. The article reader renders all of it;
 * there is no paging, so there is no reason to make N round-trips for it.
 */
/**
 * `[sequence_id, page]` for every block of this document that has a printed
 * page. Empty for a document that has none (an imported article, or a PDF that
 * fell back to markdown chunking) — which is an answer, not a failure.
 *
 * The article reader does not need this: `getFullDocument` already gives it
 * every block, pages included. The book reader does, because it holds only one
 * chapter's window and the agent cites outside it.
 */
export async function getPageIndex(paperId: string): Promise<[number, number][]> {
  const res = await fetch(`${BASE}/papers/${paperId}/pages`);
  if (!res.ok) throw new Error(`Page index fetch failed: ${res.status}`);
  return (await res.json()).pages || [];
}

export async function getFullDocument(paperId: string): Promise<FullDocument> {
  const res = await fetch(`${BASE}/papers/${paperId}/document`);
  if (!res.ok) throw new Error(`Document fetch failed: ${res.status}`);
  const document = await res.json() as FullDocument;
  return { ...document, blocks: document.blocks.map(withApiImageUrl) };
}

// ── Bibliography citations (clickable "[12]" markers, papers only) ──────────

export type ReferenceCitationStyle = 'numeric' | 'author_year';

export interface ReferenceEntry {
  number: number;
  raw_text: string;
  resolve_status: 'pending' | 'resolved' | 'no_match' | 'unavailable';
  first_author?: string | null;
  year?: number | null;
  resolved_title?: string | null;
  resolved_authors?: string | null;
  resolved_year?: number | null;
  resolved_pdf_url?: string | null;
  /** The title to search for by hand (resolved, or the resolver's own guess) —
   *  never the whole citation string, which finds nothing anywhere. */
  search_query?: string | null;
  /** Landing pages for a match that has no fetchable PDF. */
  s2_url?: string | null;
  arxiv_url?: string | null;
  already_in_library: boolean;
  existing_document_id?: string | null;
}

export interface AddReferenceResult {
  id: string;
  filename: string;
  status: string;
  message: string;
  already_existed: boolean;
}

/** A paper's own bibliography, parsed and cached server-side on first call.
 * Cheap — no external lookup happens here, see resolveReference. */
export async function getReferences(paperId: string): Promise<{
  references: ReferenceEntry[];
  citation_style: ReferenceCitationStyle;
}> {
  const res = await fetch(`${BASE}/papers/${paperId}/references`);
  if (!res.ok) throw new Error(`References fetch failed: ${res.status}`);
  const list = await res.json();
  return {
    references: list.references || [],
    citation_style: list.citation_style === 'author_year' ? 'author_year' : 'numeric',
  };
}

/** Resolve one bibliography entry against Semantic Scholar — the call that
 * leaves the box. Lazy: call this only when a citation chip is actually
 * opened, not for every entry up front. */
export async function resolveReference(paperId: string, number: number): Promise<ReferenceEntry> {
  const res = await fetch(`${BASE}/papers/${paperId}/references/${number}/resolve`);
  if (!res.ok) throw new Error(`Reference resolve failed: ${res.status}`);
  return res.json();
}

/** The reader's place in the Semantic Scholar line: the box is allowed one
 * request per second in total, so simultaneous lookups are served in
 * arrival order. `position` counts the slots ahead (1 = next). */
export interface ResolveQueueState {
  position: number;
  wait_seconds: number;
}

/** `resolveReference` as a stream: same result, but `onQueued` fires first
 * whenever the lookup has to wait its turn, so the chip can say "opens
 * shortly" instead of sitting on a spinner for several seconds. Never fires
 * when the line is empty — the common case is indistinguishable from the
 * JSON route. */
async function resolveReferenceStreamImpl(
  paperId: string,
  number: number,
  onQueued?: (state: ResolveQueueState) => void,
): Promise<ReferenceEntry> {
  const res = await fetch(`${BASE}/papers/${paperId}/references/${number}/resolve/stream`);
  if (!res.ok || !res.body) throw new Error(`Reference resolve failed: ${res.status}`);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let entry: ReferenceEntry | null = null;
  let streamError: string | null = null;

  const handleEvent = (raw: string) => {
    let ev: Record<string, unknown>;
    try { ev = JSON.parse(raw); } catch { return; }
    switch (ev.type) {
      case 'queued':
        onQueued?.({ position: Number(ev.position) || 0, wait_seconds: Number(ev.wait_seconds) || 0 });
        break;
      case 'resolved':
        entry = ev.entry as ReferenceEntry;
        break;
      case 'error':
        streamError = String(ev.detail || 'Could not resolve this reference');
        break;
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buf.indexOf('\n\n')) !== -1) {
      const frame = buf.slice(0, sep);
      buf = buf.slice(sep + 2);
      for (const line of frame.split('\n')) {
        if (line.startsWith('data:')) handleEvent(line.slice(5).trim());
      }
    }
  }

  if (streamError) throw new Error(streamError);
  if (!entry) throw new Error('Reference resolve ended unexpectedly');
  return entry;
}

/** Queue a resolved reference for ingestion. Returns immediately (the same
 * shape importArticleUrl's response has) — poll getPaperProgress(id) for
 * status, same as any other import. */
export async function addReferenceToLibrary(paperId: string, number: number): Promise<AddReferenceResult> {
  const res = await fetch(`${BASE}/papers/${paperId}/references/${number}/add`, { method: 'POST' });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json()).detail || detail; } catch { /* keep the status */ }
    throw new Error(detail);
  }
  return res.json();
}

export interface FindReferenceResult {
  found: boolean;
  /** What was searched — shown either way so a miss is not a mystery. */
  query: string;
  entry: ReferenceEntry;
  added?: AddReferenceResult | null;
}

/**
 * Second attempt when Semantic Scholar has nothing (or nothing fetchable):
 * search the web for the paper's PDF and, if a copy is found, add it to the
 * library as a research paper in the same call.
 */
export async function findReferenceOnWeb(paperId: string, number: number): Promise<FindReferenceResult> {
  const res = await fetch(`${BASE}/papers/${paperId}/references/${number}/find-web`, { method: 'POST' });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json()).detail || detail; } catch { /* keep the status */ }
    throw new Error(detail);
  }
  return res.json();
}

// ── Library export ────────────────────────────────────────────────────────


export type ExportFormat = 'bibtex' | 'markdown' | 'anki' | 'csv';

const EXPORT_FILENAMES: Record<ExportFormat, string> = {
  bibtex: 'library.bib',
  markdown: 'notes.zip',
  anki: 'flashcards.txt',
  csv: 'library.csv',
};

function filenameFromDisposition(value: string | null, fallback: string): string {
  if (!value) return fallback;
  const utf8 = value.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  const plain = value.match(/filename="?([^";]+)"?/i)?.[1];
  const encoded = utf8 || plain;
  if (!encoded) return fallback;
  try {
    return decodeURIComponent(encoded.replace(/^"|"$/g, '')) || fallback;
  } catch {
    return encoded.replace(/^"|"$/g, '') || fallback;
  }
}

/**
 * Build the export on the backend and save the returned bytes through a
 * temporary object URL. A browser navigation cannot attach the explicit
 * credentials needed when the frontend and API have different origins, and
 * it also turns a 401/500 JSON response into a page that looks like a failed
 * download. Reading the response here fixes both cases and lets the caller
 * show real download progress when the response has a content length.
 */
async function downloadExportImpl(
  format: ExportFormat,
  documentIds: string[],
  onProgress?: (fraction: number) => void,
  /** Abort the request mid-flight — the wizard's Cancel button. Rejects
   * with a DOMException named 'AbortError', which the caller treats as
   * "cancelled", not "failed". */
  signal?: AbortSignal,
  /** Resolves to the filename the file was saved as — read from the
   * server's Content-Disposition, since it varies: a single paper's
   * Markdown export is `<title-slug>.md`, several papers' is `notes.zip`. */
): Promise<string> {
  if (!HAS_BACKEND) throw new Error(NO_BACKEND_MESSAGE);

  onProgress?.(0.04);
  const res = await fetch(`${BASE}/export`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ format, document_ids: documentIds }),
    signal,
  });

  if (!res.ok) {
    let detail = `Export failed: ${res.status}`;
    try {
      const body = await res.json();
      // FastAPI sends a list for a body that failed validation; only a sentence is worth showing.
    if (typeof body?.detail === 'string' && body.detail) detail = body.detail;
    else if (Array.isArray(body?.detail)) detail = 'Please check the details and try again.';
    } catch {
      // Keep the status-only message when the response is not JSON.
    }
    throw new Error(detail);
  }

  onProgress?.(0.72);
  const reader = res.body?.getReader();
  const chunks: BlobPart[] = [];
  const total = Number(res.headers.get('content-length')) || 0;
  let received = 0;

  if (reader) {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      chunks.push(value);
      received += value.byteLength;
      onProgress?.(total ? 0.72 + (received / total) * 0.24 : 0.84);
    }
  } else {
    chunks.push(await res.blob());
  }

  const blob = new Blob(chunks, { type: res.headers.get('content-type') || 'application/octet-stream' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  const filename = filenameFromDisposition(
    res.headers.get('content-disposition'),
    EXPORT_FILENAMES[format],
  );
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  onProgress?.(1);
  return filename;
}

// ── Notes (anchored margin annotations) ──────────────────────────────────────

/**
 * What a note hangs off.
 *
 * `document` is the holistic level: the question is about the paper as a
 * whole, asked from the assistant panel rather than from a selection. The
 * server derives the note's `scope` from this, so the two can never disagree.
 */
export type AnchorKind =
  | 'text'
  | 'figure'
  | 'equation'
  | 'table'
  | 'block'
  | 'document';
export type MarginSide = 'left' | 'right';

// ── Model catalog ────────────────────────────────────────────────────────────

export interface ModelInfo {
  name: string;
  /** Run on Ollama's infrastructure rather than from local weights. */
  is_cloud: boolean;
  size_bytes: number;
  available: boolean;
  unavailable_reason: string | null;
}

export interface ModelCatalog {
  models: ModelInfo[];
  /** The model used when none is chosen explicitly. */
  default: string;
}

/** Models available to answer a question, local first and cloud-hosted last. */
export async function listModels(): Promise<ModelCatalog> {
  const res = await fetch(`${BASE}/models`);
  if (!res.ok) throw new Error(`Model list failed: ${res.status}`);
  return res.json();
}

export interface NoteAnchor {
  kind: AnchorKind;
  sequence_id: number;
  chunk_id?: string | null;
  quote?: string | null;
  image_url?: string | null;
}

/** A source the agent found on the web, listed under its WEB step. */
export interface AgentSource {
  title: string;
  url: string;
}

/**
 * One tool call the agent made, as the reader sees it.
 *
 * Arrives twice while streaming: `running` when the agent announces the call
 * and `done` when it returns, keyed by `id` so the row updates in place.
 * The observation itself (the blocks the model actually read) is deliberately
 * not here: it is thousands of characters the card renders one line of.
 */
export interface AgentStep {
  id: string;
  /** Which tool round this call belonged to, 1-based. */
  n: number;
  /** `NOTE` and `REMEMBER` are writes, not fetches: they pin to a board / to memory. */
  tool: 'SECTION' | 'SEARCH' | 'READ' | 'WEB' | 'NOTE' | 'REMEMBER';
  arg: string;
  state: 'running' | 'done';
  /** The model's own one-line reason, on the first call of each round. */
  think: string | null;
  label: string;
  /** A short summary of what came back ("12 blocks · ¶31–¶48"). */
  result: string;
  /** Block numbers this call pulled in, so the reader can jump to them. */
  seqs: number[];
  sources: AgentSource[];
}

export interface PaperNote {
  id: string;
  anchor_sequence_id: number;
  anchor_chunk_id: string | null;
  anchor_kind: AnchorKind;
  anchor_quote: string | null;
  anchor_image_path: string | null;
  question: string;
  answer: string;
  cited_sequence_ids: number[];
  retrieval_mode: string | null;
  /** 'anchor' = a margin card. 'document' = asked about the whole paper. */
  scope: 'anchor' | 'document';
  /** How the answer was reached. Empty for notes written before this existed. */
  agent_steps: AgentStep[];
  /** The evidence check; null for notes written before it existed or with it off. */
  grounding: GroundingReport | null;
  /** What the provider reported answering. Shown on the card. */
  model: string | null;
  /** What the reader picked. Follow-ups inherit this, never override it. */
  requested_model: string | null;
  margin_side: MarginSide;
  parent_note_id: string | null;
  created_at: string | null;
}

/** Move a note to the other margin. */
export async function moveNote(
  paperId: string,
  noteId: string,
  side: MarginSide,
): Promise<void> {
  const res = await fetch(`${BASE}/papers/${paperId}/notes/${noteId}/margin`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ margin_side: side }),
  });
  if (!res.ok) throw new Error(`Move failed: ${res.status}`);
}

export async function listNotes(paperId: string): Promise<PaperNote[]> {
  const res = await fetch(`${BASE}/papers/${paperId}/notes`);
  if (!res.ok) throw new Error(`Notes fetch failed: ${res.status}`);
  const body = await res.json();
  return body.notes || [];
}

export async function deleteNote(paperId: string, noteId: string): Promise<void> {
  const res = await fetch(`${BASE}/papers/${paperId}/notes/${noteId}`, { method: 'DELETE' });
  if (!res.ok && res.status !== 404) throw new Error(`Note delete failed: ${res.status}`);
}

export interface NoteStreamHandlers {
  /** The note row exists, so render the card now, before any answer arrives. */
  onCreated: (noteId: string) => void;
  /** The phase the agent is in ("Reading the passage…", "Writing the answer…"). */
  onStatus: (message: string) => void;
  /** The selected model failed; the notice names the default that answered. */
  onNotice?: (message: string) => void;
  /** One tool call, announced then completed. Upsert by `step.id`. */
  onStep: (step: AgentStep) => void;
  /** Answer text, token by token. */
  onToken: (text: string) => void;
  /** Clear a streamed draft when an agent switches to a tool round. */
  onReplace?: () => void;
  /**
   * The answer is complete and the evidence check is running. The stream
   * stays open until the check's `grounding` event (or closes at once when
   * the check is off), so the promise below resolves only after it.
   */
  onVerifying?: () => void;
}

export interface NoteResult {
  note_id: string;
  answer: string;
  model: string;
  retrieval_mode: string | null;
  cited_sequence_ids: number[];
  agent_steps: AgentStep[];
  /** Undefined when the check is off; `unavailable` when it could not run. */
  grounding?: GroundingReport;
}

/**
 * Ask a question anchored to a place in the paper. The note row is created
 * server-side first (so a failed generation still leaves a visible, retryable
 * card), then the answer streams in.
 */
async function askNoteStreamImpl(
  paperId: string,
  question: string,
  anchor: NoteAnchor,
  parentNoteId: string | null,
  handlers: NoteStreamHandlers,
  signal?: AbortSignal,
  /** Omit to let the server balance the two margins. */
  marginSide?: MarginSide | null,
  /** Omit for the configured default. Ignored by the server on follow-ups. */
  model?: string | null,
  /**
   * The last block the reader has been shown, when the paper is being read in
   * stepped mode. Clamps everything the agent may reach to what they have
   * actually seen. Omit — as every other caller does — to answer from the
   * whole document, which is the long-standing behaviour for a paper.
   */
  maxSequenceId?: number | null,
): Promise<NoteResult> {
  const res = await fetch(`${BASE}/papers/${paperId}/notes/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal,
    body: JSON.stringify({
      question,
      anchor,
      parent_note_id: parentNoteId,
      margin_side: marginSide ?? null,
      model: model ?? null,
      max_sequence_id: maxSequenceId ?? null,
    }),
  });
  if (!res.ok || !res.body) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      // FastAPI sends a list for a body that failed validation; only a sentence is worth showing.
    if (typeof body?.detail === 'string' && body.detail) detail = body.detail;
    else if (Array.isArray(body?.detail)) detail = 'Please check the details and try again.';
    } catch {
      // body not JSON; keep the status-only detail
    }
    throw new Error(detail);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let result: NoteResult | null = null;
  let streamError: string | null = null;

  const handleEvent = (raw: string) => {
    let ev: Record<string, unknown>;
    try {
      ev = JSON.parse(raw);
    } catch {
      return;
    }
    switch (ev.type) {
      case 'created':
        handlers.onCreated(String(ev.note_id ?? ''));
        break;
      case 'status':
        handlers.onStatus(String(ev.message ?? ''));
        break;
      case 'notice':
        handlers.onNotice?.(String(ev.message ?? ''));
        break;
      case 'step':
        handlers.onStep(ev as unknown as AgentStep);
        break;
      case 'token':
        handlers.onToken(String(ev.text ?? ''));
        break;
      case 'replace':
        handlers.onReplace?.();
        break;
      case 'error':
        streamError = String(ev.detail || 'Note generation failed');
        break;
      case 'done':
        result = {
          note_id: String(ev.note_id ?? ''),
          answer: String(ev.answer ?? ''),
          model: String(ev.model ?? ''),
          retrieval_mode: (ev.retrieval_mode as string) ?? null,
          cited_sequence_ids: (ev.cited_sequence_ids as number[]) || [],
          agent_steps: (ev.agent_steps as AgentStep[]) || [],
        };
        handlers.onVerifying?.();
        break;
      case 'grounding':
        if (result) result.grounding = ev.grounding as GroundingReport;
        break;
    }
  };

  // SSE framing: events separated by a blank line, each one `data: {json}`.
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buf.indexOf('\n\n')) !== -1) {
      const frame = buf.slice(0, sep);
      buf = buf.slice(sep + 2);
      for (const line of frame.split('\n')) {
        if (line.startsWith('data:')) handleEvent(line.slice(5).trim());
      }
    }
  }

  if (streamError) throw new Error(streamError);
  if (!result) throw new Error('Note stream ended unexpectedly');
  return result;
}

export interface Chapter {
  index: number;
  title: string;
  start_sequence: number;
  end_sequence: number;
  chunk_count: number;
  /** Outline depth, 1 = top-level chapter. Used to indent nested sections. */
  level?: number;
}

/** Fetch the chapter list (derived from top-level headings) for book navigation. */
export async function getChapters(
  paperId: string,
): Promise<{ doc_kind: string | null; source: string; chapters: Chapter[] }> {
  const res = await fetch(`${BASE}/papers/${paperId}/chapters`);
  if (!res.ok) {
    if (res.status === 404) return { doc_kind: null, source: 'none', chapters: [] };
    throw new Error(`Chapters fetch failed: ${res.status}`);
  }
  const body = await res.json();
  return {
    doc_kind: body.doc_kind ?? null,
    // "pdf_outline" (the publisher's own bookmarks) or "headings" (derived).
    source: body.source ?? 'headings',
    chapters: body.chapters || [],
  };
}

/**
 * The sequence_order to land on for a given raw-PDF page — lets the raw
 * viewer and the structured reader jump to the same position in either
 * direction. null only for a document with no paginated chunks at all.
 */
export async function pageToSequence(paperId: string, page: number): Promise<number | null> {
  const res = await fetch(`${BASE}/papers/${paperId}/page-to-sequence?page=${page}`);
  if (!res.ok) throw new Error(`Page lookup failed: ${res.status}`);
  const data = await res.json();
  return data.sequence_order ?? null;
}

/** Fetch the total chunk count for a paper (and an optional first page). */
export async function getChunkCount(paperId: string): Promise<number> {
  const res = await fetch(`${BASE}/papers/${paperId}/chunks?limit=1`);
  if (!res.ok) throw new Error(`Chunk count failed: ${res.status}`);
  const data = await res.json();
  return data.total as number;
}

/** Fetch paper metadata (status, page_count, etc.). */
export async function getPaper(paperId: string): Promise<PaperMeta> {
  const res = await fetch(`${BASE}/papers/${paperId}`);
  if (!res.ok) throw new Error(`Paper fetch failed: ${res.status}`);
  return res.json();
}

/** Delete a paper (DB cascade + on-disk cleanup): 204 on success. */
/**
 * Rename a paper.
 *
 * Sets a display title used everywhere a name is shown. Passing an empty
 * string clears it and restores the uploaded filename: the server treats
 * blank as "no override" rather than storing an empty name.
 */
export async function renamePaper(paperId: string, title: string): Promise<PaperMeta> {
  const res = await fetch(`${BASE}/papers/${paperId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: title.trim() || null }),
  });
  if (!res.ok) throw new Error(`Rename failed: ${res.status}`);
  return res.json();
}

/**
 * Shelve a paper as "done reading" — into `folder`, or at the top of the Done
 * area when null — or bring it back to the reading shelf (done=false, which
 * also clears its folder). Returns the fresh row. See PaperMeta.done_at.
 */
export async function setPaperDone(
  paperId: string,
  done: boolean,
  folder: string | null = null,
): Promise<PaperMeta> {
  const res = await fetch(`${BASE}/papers/${paperId}/done`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ done, folder: folder?.trim() || null }),
  });
  if (!res.ok) throw new Error(`Could not update the shelf: ${res.status}`);
  return res.json();
}

/**
 * Rename a folder in the Done area. Folders are implicit — the set of done
 * papers naming them — so this renames it on every paper at once and returns
 * how many moved.
 */
export async function renameDoneFolder(from: string, to: string): Promise<number> {
  const res = await fetch(`${BASE}/papers/done-folders`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ from, to: to.trim() }),
  });
  if (!res.ok) throw new Error(`Could not rename the folder: ${res.status}`);
  return (await res.json()).moved as number;
}

/**
 * URL of a paper's first-page thumbnail.
 *
 * ⚠ Served as 204 No Content when the page cannot be rendered, which an
 * <img> reports as a load error, so every caller needs an onError fallback.
 * A 404 would be worse: the library requests one per card, and a console full
 * of them makes a working library look broken.
 */
export function getCoverUrl(paperId: string, version?: number | null): string {
  const url = `${BASE}/papers/${paperId}/cover`;
  return version == null ? url : `${url}?v=${encodeURIComponent(String(version))}`;
}

export async function deletePaper(paperId: string): Promise<void> {
  const res = await fetch(`${BASE}/papers/${paperId}`, { method: 'DELETE' });
  if (!res.ok) throw new Error(`Delete failed: ${res.status}`);
}

// ── Ask ───────────────────────────────────────────────────────────────────────

export async function askPaper(
  paperId: string,
  query: string,
  currentSequenceOrder: number | null,
  conversationId: string | null = null,
  options?: {
    visibleSequenceOrders?: number[];
    /** Furthest sequence the reader has revealed. Clamps retrieval server-side
     *  so an answer cannot contain material they have not read yet. */
    maxSequenceId?: number | null;
    focusedElement?: string | null;
    imagesB64?: string[];   // raw base64, no data: prefix; sent to multimodal model
    // Sub-thread support
    parentTurnId?: string | null;
    threadRootTurnId?: string | null;
  },
  signal?: AbortSignal,
): Promise<AskResponse> {
  const res = await fetch(`${BASE}/papers/${paperId}/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal,
    body: JSON.stringify({
      query,
      current_sequence_order: currentSequenceOrder,
      conversation_id: conversationId,
      visible_sequence_orders: options?.visibleSequenceOrders ?? null,
      max_sequence_id: options?.maxSequenceId ?? null,
      focused_element: options?.focusedElement ?? null,
      images_b64: options?.imagesB64 ?? null,
      parent_turn_id: options?.parentTurnId ?? null,
      thread_root_turn_id: options?.threadRootTurnId ?? null,
    }),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      // FastAPI sends a list for a body that failed validation; only a sentence is worth showing.
    if (typeof body?.detail === 'string' && body.detail) detail = body.detail;
    else if (Array.isArray(body?.detail)) detail = 'Please check the details and try again.';
    } catch {
      // body not JSON; keep status-only detail
    }
    throw new Error(detail);
  }
  return res.json();
}

export interface AskStreamHandlers {
  /** Called per generated token: append to the in-progress answer. */
  onToken: (text: string) => void;
  /** Transient status line (e.g. "Researching the web…"). */
  onStatus?: (message: string) => void;
  /** Discard the buffered answer: a research synthesis pass restreams it. */
  onReplace?: () => void;
  /** One tool call from the agent (books). Emitted twice: running → done. */
  onStep?: (step: AgentStep) => void;
  /** The answer is complete; the evidence check is running (see NoteStreamHandlers). */
  onVerifying?: () => void;
}

/**
 * Streaming variant of askPaper using Server-Sent Events. Tokens arrive via
 * `handlers` as they are generated; resolves with the final AskResponse
 * (whose `answer` is authoritative, since the backend may rewrite image URLs after
 * streaming completes).
 */
async function askPaperStreamImpl(
  paperId: string,
  query: string,
  currentSequenceOrder: number | null,
  conversationId: string | null = null,
  options:
    | {
        visibleSequenceOrders?: number[];
        maxSequenceId?: number | null;
        focusedElement?: string | null;
        imagesB64?: string[];
        parentTurnId?: string | null;
        threadRootTurnId?: string | null;
      }
    | undefined,
  handlers: AskStreamHandlers,
  signal?: AbortSignal,
): Promise<AskResponse> {
  const res = await fetch(`${BASE}/papers/${paperId}/ask/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal,
    body: JSON.stringify({
      query,
      current_sequence_order: currentSequenceOrder,
      conversation_id: conversationId,
      visible_sequence_orders: options?.visibleSequenceOrders ?? null,
      max_sequence_id: options?.maxSequenceId ?? null,
      focused_element: options?.focusedElement ?? null,
      images_b64: options?.imagesB64 ?? null,
      parent_turn_id: options?.parentTurnId ?? null,
      thread_root_turn_id: options?.threadRootTurnId ?? null,
    }),
  });
  if (!res.ok || !res.body) {
    let detail = `HTTP ${res.status}`;
    try {
      const body = await res.json();
      // FastAPI sends a list for a body that failed validation; only a sentence is worth showing.
    if (typeof body?.detail === 'string' && body.detail) detail = body.detail;
    else if (Array.isArray(body?.detail)) detail = 'Please check the details and try again.';
    } catch {
      // body not JSON; keep status-only detail
    }
    throw new Error(detail);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let result: AskResponse | null = null;

  const handleEvent = (raw: string) => {
    let ev: Record<string, unknown>;
    try {
      ev = JSON.parse(raw);
    } catch {
      return;
    }
    switch (ev.type) {
      case 'token':
        handlers.onToken(String(ev.text ?? ''));
        break;
      case 'status':
        handlers.onStatus?.(String(ev.message ?? ''));
        break;
      case 'step':
        handlers.onStep?.(ev as unknown as AgentStep);
        break;
      case 'replace':
        handlers.onReplace?.();
        break;
      case 'error':
        throw new Error(String(ev.detail || 'Answer stream failed'));
      case 'done':
        result = {
          answer: String(ev.answer ?? ''),
          context_type: String(ev.context_type ?? ''),
          router_reason: String(ev.router_reason ?? ''),
          citations: (ev.citations as Citation[]) || [],
          model: String(ev.model ?? ''),
          conversation_id: (ev.conversation_id as string) ?? null,
          research_performed: Boolean(ev.research_performed),
          research_summary: (ev.research_summary as string) ?? null,
          turn_id: (ev.turn_id as string) ?? null,
        };
        handlers.onVerifying?.();
        break;
      case 'grounding':
        if (result) result.grounding = ev.grounding as GroundingReport;
        break;
    }
  };

  // SSE framing: events are separated by a blank line; each carries one
  // `data: {json}` line.
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buf.indexOf('\n\n')) !== -1) {
      const frame = buf.slice(0, sep);
      buf = buf.slice(sep + 2);
      for (const line of frame.split('\n')) {
        if (line.startsWith('data:')) handleEvent(line.slice(5).trim());
      }
    }
  }

  if (!result) throw new Error('Answer stream ended unexpectedly');
  return result;
}

export interface ChatHistoryResponse {
  turns: ChatTurn[];
  isSubThread: boolean;
  /** Sub-thread depth: 0 = main, 1..MAX = sub-thread layers. */
  depth: number;
  /** Cap on sub-thread nesting reported by the backend (currently 3). */
  maxDepth: number;
}

export async function getPaperChat(
  paperId: string,
  conversationId?: string | null,
  threadRootTurnId?: string | null,
  signal?: AbortSignal,
): Promise<ChatHistoryResponse> {
  const params = new URLSearchParams();
  if (conversationId) params.set('conversation_id', conversationId);
  if (threadRootTurnId) params.set('thread_root_turn_id', threadRootTurnId);
  const qs = params.toString() ? `?${params}` : '';
  const res = await fetch(`${BASE}/papers/${paperId}/chat${qs}`, { signal });
  if (!res.ok) throw new Error(`Chat history fetch failed: ${res.status}`);
  const body = await res.json();
  return {
    turns: body.turns || [],
    isSubThread: !!body.is_sub_thread,
    depth: typeof body.depth === 'number' ? body.depth : 0,
    maxDepth: typeof body.max_depth === 'number' ? body.max_depth : 3,
  };
}

export async function listPaperConversations(paperId: string): Promise<ConversationSummary[]> {
  const res = await fetch(`${BASE}/papers/${paperId}/conversations`);
  if (!res.ok) throw new Error(`Conversations fetch failed: ${res.status}`);
  const body = await res.json();
  return body.conversations || [];
}

export async function triggerReadingOrderReconstruction(paperId: string) {
  const res = await fetch(`${BASE}/papers/${paperId}/reconstruct-reading-order`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error(`Failed to trigger reading order reconstruction: ${res.status}`);
  return res.json();
}

// ── Health ────────────────────────────────────────────────────────────────────

export async function checkHealth(): Promise<{ status: string; database: string }> {
  const res = await fetch(`${BASE}/health`);
  if (!res.ok) throw new Error(`Health check failed: ${res.status}`);
  return res.json();
}

// ── Raw Files ─────────────────────────────────────────────────────────────────

/** URL to view/download the raw copy of a document: the original PDF for a
 * paper/book, or a sanitized raw HTML snapshot of the imported page for an
 * article — the backend branches on doc_kind, this URL is the same either
 * way. */
export function getRawFileUrl(paperId: string): string {
  return BASE + "/papers/" + paperId + "/raw";
}

/** URL to the authenticated raw PDF (for embedding in the PDF viewer). */
export function getStaticPdfUrl(paperId: string): string {
  return getRawFileUrl(paperId);
}

/** URL to one authenticated, extracted image/table/equation asset. */
export function getDocumentAssetUrl(paperId: string, filePath: string): string {
  const encodedPath = filePath
    .split('/')
    .map((segment) => encodeURIComponent(segment))
    .join('/');
  return BASE + "/papers/" + paperId + "/assets/" + encodedPath;
}

// ── Personal reading state (bookmarks, own notes, decks) ──────────────────────
//
// Everything in the reader that belongs to the person rather than the paper.
// Server-owned since it moved out of localStorage: marks made on the desktop
// have to be there when the same paper is opened from the LAN server on
// another device, and clearing site data must not destroy them.

export interface WireBookmark {
  id: string;
  sequence_id: number;
  snippet: string | null;
  kind: 'text' | 'figure' | 'equation' | 'table' | 'block';
  page: number | null;
  progress: number;
  label: string | null;
  updated_at: string | null;
}

export interface WirePersonalNote {
  id: string;
  anchor_sequence_id: number;
  anchor_chunk_id: string | null;
  anchor_quote: string | null;
  body: string;
  margin_side: MarginSide;
  created_at: string | null;
  updated_at: string | null;
}

export interface WireDeckMember {
  kind: 'ai' | 'personal';
  id: string;
}

export interface WireDeck {
  id: string;
  label: string | null;
  top: number;
  margin_side: MarginSide;
  study: boolean;
  members: WireDeckMember[];
}

export interface WirePersonalState {
  bookmarks: WireBookmark[];
  notes: WirePersonalNote[];
  decks: WireDeck[];
}

/**
 * All three collections in one request.
 *
 * Decks reference the other two, so fetching them separately can produce a
 * deck describing a note a concurrent delete already removed.
 */
export async function getPersonalState(paperId: string): Promise<WirePersonalState> {
  const res = await fetch(`${BASE}/papers/${paperId}/personal`);
  if (!res.ok) throw new Error(`Personal state fetch failed: ${res.status}`);
  return res.json();
}

export interface BookmarkInput {
  sequence_id: number;
  snippet?: string | null;
  kind?: string;
  page?: number | null;
  progress?: number;
  label?: string | null;
}

export async function createBookmark(
  paperId: string,
  input: BookmarkInput,
): Promise<WireBookmark> {
  const res = await fetch(`${BASE}/papers/${paperId}/bookmarks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(`Bookmark save failed: ${res.status}`);
  return res.json();
}

export async function deleteBookmark(paperId: string, bookmarkId: string): Promise<void> {
  const res = await fetch(`${BASE}/papers/${paperId}/bookmarks/${bookmarkId}`, {
    method: 'DELETE',
  });
  if (!res.ok && res.status !== 404) throw new Error(`Bookmark delete failed: ${res.status}`);
}

export async function renameBookmark(
  paperId: string,
  bookmarkId: string,
  label: string | null,
): Promise<WireBookmark> {
  const res = await fetch(`${BASE}/papers/${paperId}/bookmarks/${bookmarkId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ label }),
  });
  if (!res.ok) throw new Error(`Bookmark rename failed: ${res.status}`);
  return res.json();
}

export interface PersonalNoteInput {
  anchor_sequence_id: number;
  body: string;
  anchor_quote?: string | null;
  margin_side?: MarginSide;
}

export async function createPersonalNote(
  paperId: string,
  input: PersonalNoteInput,
): Promise<WirePersonalNote> {
  const res = await fetch(`${BASE}/papers/${paperId}/personal-notes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(`Note save failed: ${res.status}`);
  return res.json();
}

export async function updatePersonalNote(
  paperId: string,
  noteId: string,
  patch: { body?: string; margin_side?: MarginSide },
): Promise<WirePersonalNote> {
  const res = await fetch(`${BASE}/papers/${paperId}/personal-notes/${noteId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Note update failed: ${res.status}`);
  return res.json();
}

export async function deletePersonalNote(paperId: string, noteId: string): Promise<void> {
  const res = await fetch(`${BASE}/papers/${paperId}/personal-notes/${noteId}`, {
    method: 'DELETE',
  });
  if (!res.ok && res.status !== 404) throw new Error(`Note delete failed: ${res.status}`);
}

/**
 * Replace the whole deck arrangement for a paper.
 *
 * One drag can dissolve a deck, create another, and move a card between two
 * more. That is a single arrangement, so it travels as one request rather
 * than an ordered sequence of calls with a half-applied state between each.
 */
export async function putDecks(paperId: string, decks: WireDeck[]): Promise<WireDeck[]> {
  const res = await fetch(`${BASE}/papers/${paperId}/decks`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ decks }),
  });
  if (!res.ok) throw new Error(`Deck save failed: ${res.status}`);
  return (await res.json()).decks || [];
}

// ── The desk: studies, their chats, and sticky notes ─────────────────────────

/**
 * The path segment that means "every paper" rather than a saved group.
 *
 * ⚠ A real scope, not a null. The server stores `study_id IS NULL` for its
 * turns, and both are the library-wide chat: treating either as "unset" loses
 * the reader's main conversation.
 */
export const LIBRARY_SCOPE = 'library';

export interface Study {
  id: string;
  name: string;
  description: string | null;
  paper_count: number;
  created_at: string | null;
  updated_at: string | null;
}

/** A paper as the desk sees it: identity, and the P-number the agent cites it by. */
export interface StudyPaper {
  id: string;
  title: string;
  page_count: number | null;
  status: string;
  paper: number;
}

/** One `[[P2:41]]` an answer used, resolved to something openable. */
export interface StudyCitation {
  paper: number;
  document_id: string;
  label: string;
  sequence_id: number;
  /**
   * The printed page the cited block sits on.
   *
   * Optional, and null far more often than it is wrong: a document extracted
   * without `content_list.json` carries no pages at all, and a turn stored
   * before this field existed has none either. Absent means "show the block
   * number", never "page 1".
   */
  page?: number | null;
}

export interface StudyTurn {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  model: string | null;
  cited: StudyCitation[];
  agent_steps: AgentStep[];
  /** The evidence check; null for turns answered before it existed or with it off. */
  grounding: GroundingReport | null;
  created_at: string | null;
}

export async function listStudies(): Promise<Study[]> {
  const res = await fetch(`${BASE}/studies`);
  if (!res.ok) throw new Error(`Studies fetch failed: ${res.status}`);
  return (await res.json()).studies || [];
}

export async function getStudy(
  studyId: string,
): Promise<{ study: Study; papers: StudyPaper[] }> {
  const res = await fetch(`${BASE}/studies/${studyId}`);
  if (!res.ok) throw new Error(`Study fetch failed: ${res.status}`);
  return res.json();
}

export async function createStudy(name: string): Promise<Study> {
  const res = await fetch(`${BASE}/studies`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) throw new Error(`Could not create the study (${res.status})`);
  return res.json();
}

export async function renameStudy(studyId: string, name: string): Promise<Study> {
  const res = await fetch(`${BASE}/studies/${studyId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  if (!res.ok) throw new Error(`Rename failed: ${res.status}`);
  return res.json();
}

export async function deleteStudy(studyId: string): Promise<void> {
  const res = await fetch(`${BASE}/studies/${studyId}`, { method: 'DELETE' });
  if (!res.ok && res.status !== 404) throw new Error(`Delete failed: ${res.status}`);
}

/**
 * Replace a study's papers. List order sets citation order.
 *
 * ⚠ Whole-collection on purpose: the P-numbers the reader is looking at come
 * from this order, so a partial update could repoint citations already on screen.
 */
export async function setStudyPapers(
  studyId: string,
  documentIds: string[],
): Promise<StudyPaper[]> {
  const res = await fetch(`${BASE}/studies/${studyId}/papers`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ document_ids: documentIds }),
  });
  if (!res.ok) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json())?.detail || detail; } catch { /* not JSON */ }
    throw new Error(detail);
  }
  return (await res.json()).papers || [];
}

/**
 * One conversation of a study: the one named, else the scope's most recent.
 * `conversation_id` in the reply says which (null when the scope has none
 * yet), so the caller knows what to continue with.
 */
export async function getStudyChat(
  studyId: string,
  conversationId?: string | null,
): Promise<{ conversation_id: string | null; turns: StudyTurn[] }> {
  const q = conversationId ? `?conversation_id=${encodeURIComponent(conversationId)}` : '';
  const res = await fetch(`${BASE}/studies/${studyId}/chat${q}`);
  if (!res.ok) throw new Error(`Chat fetch failed: ${res.status}`);
  const body = await res.json();
  return { conversation_id: body.conversation_id ?? null, turns: body.turns || [] };
}

/** Every conversation a study has had, most recent first — the desk's "Chats · N". */
export async function listStudyConversations(studyId: string): Promise<ConversationSummary[]> {
  const res = await fetch(`${BASE}/studies/${studyId}/conversations`);
  if (!res.ok) throw new Error(`Conversations fetch failed: ${res.status}`);
  return (await res.json()).conversations || [];
}

/** Delete one conversation of a study, or every conversation when none is named. */
export async function clearStudyChat(studyId: string, conversationId?: string | null): Promise<void> {
  const q = conversationId ? `?conversation_id=${encodeURIComponent(conversationId)}` : '';
  const res = await fetch(`${BASE}/studies/${studyId}/chat${q}`, { method: 'DELETE' });
  if (!res.ok && res.status !== 404) throw new Error(`Clear failed: ${res.status}`);
}

export interface StudyStreamHandlers {
  /** The user turn is stored; says which conversation it went into (a new
   *  id when the ask started a fresh conversation). */
  onCreated?: (conversationId: string) => void;
  onStatus: (message: string) => void;
  /** The selected model failed; the notice names the default that answered. */
  onNotice?: (message: string) => void;
  onStep: (step: AgentStep) => void;
  onToken: (text: string) => void;
  /** Clear a streamed draft when an agent switches to a tool round. */
  onReplace?: () => void;
  /** The answer is complete; the evidence check is running (see NoteStreamHandlers). */
  onVerifying?: () => void;
}

export interface StudyResult {
  turn_id: string;
  answer: string;
  model: string;
  cited: StudyCitation[];
  agent_steps: AgentStep[];
  /** Undefined when the check is off; `unavailable` when it could not run. */
  grounding?: GroundingReport;
}

/**
 * Ask the study a question. Same SSE shapes as `askNoteStream`, so the trail
 * component renders both.
 */
async function askStudyStreamImpl(
  studyId: string,
  question: string,
  handlers: StudyStreamHandlers,
  model?: string | null,
  signal?: AbortSignal,
  conversation?: {
    /** Continue this conversation. */
    id?: string | null;
    /** Start a fresh one (ignored when `id` is set). With neither, the
     *  scope's most recent conversation is continued. */
    fresh?: boolean;
  },
): Promise<StudyResult> {
  const res = await fetch(`${BASE}/studies/${studyId}/chat/stream`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    signal,
    body: JSON.stringify({
      question,
      model: model ?? null,
      conversation_id: conversation?.id ?? null,
      new_conversation: !conversation?.id && Boolean(conversation?.fresh),
    }),
  });
  if (!res.ok || !res.body) {
    let detail = `HTTP ${res.status}`;
    try { detail = (await res.json())?.detail || detail; } catch { /* not JSON */ }
    throw new Error(detail);
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let result: StudyResult | null = null;
  let streamError: string | null = null;

  const handleEvent = (raw: string) => {
    let ev: Record<string, unknown>;
    try { ev = JSON.parse(raw); } catch { return; }
    switch (ev.type) {
      case 'created':
        if (ev.conversation_id) handlers.onCreated?.(String(ev.conversation_id));
        break;
      case 'status':
        handlers.onStatus(String(ev.message ?? ''));
        break;
      case 'notice':
        handlers.onNotice?.(String(ev.message ?? ''));
        break;
      case 'step':
        handlers.onStep(ev as unknown as AgentStep);
        break;
      case 'token':
        handlers.onToken(String(ev.text ?? ''));
        break;
      case 'replace':
        handlers.onReplace?.();
        break;
      case 'error':
        streamError = String(ev.detail || 'Could not answer that');
        break;
      case 'done':
        result = {
          turn_id: String(ev.turn_id ?? ''),
          answer: String(ev.answer ?? ''),
          model: String(ev.model ?? ''),
          cited: (ev.cited as StudyCitation[]) || [],
          agent_steps: (ev.agent_steps as AgentStep[]) || [],
        };
        handlers.onVerifying?.();
        break;
      case 'grounding':
        if (result) result.grounding = ev.grounding as GroundingReport;
        break;
    }
  };

  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buf.indexOf('\n\n')) !== -1) {
      const frame = buf.slice(0, sep);
      buf = buf.slice(sep + 2);
      for (const line of frame.split('\n')) {
        if (line.startsWith('data:')) handleEvent(line.slice(5).trim());
      }
    }
  }

  if (streamError) throw new Error(streamError);
  if (!result) throw new Error('The answer stream ended unexpectedly');
  return result;
}

// ── Sticky notes: two boards ─────────────────────────────────────────────────

export type StickyColor = 'yellow' | 'blue' | 'green' | 'pink' | 'orange' | 'plain';

/**
 * Which board a note lives on.
 *
 * ⚠ `board` is not redundant with `scope`. `scope: 'library'` already means the
 * library-wide *chat*, so without the board a note beside that chat and a note
 * on the universal board would be the same thing.
 */
export type StickyBoard = 'chat' | 'universal';

export interface Sticky {
  id: string;
  body: string;
  color: StickyColor;
  pinned: boolean;
  board: StickyBoard;
  /** Study id, or `library`. Meaningless when `board === 'universal'`. */
  scope: string;
  /** Who wrote it. Assistant notes are badged and an edit cannot launder that. */
  origin: 'user' | 'assistant';
  author_model: string | null;
  /** Papers this note references, if any. */
  papers: { document_id: string; label: string }[];
  created_at: string | null;
  updated_at: string | null;
}

/** One board's notes, pinned first then newest. */
export async function listStickies(
  board: StickyBoard,
  scope?: string,
): Promise<Sticky[]> {
  const qs = new URLSearchParams({ board });
  if (board === 'chat') qs.set('scope', scope || LIBRARY_SCOPE);
  const res = await fetch(`${BASE}/stickies?${qs}`);
  if (!res.ok) throw new Error(`Notes fetch failed: ${res.status}`);
  return (await res.json()).stickies || [];
}

export async function createSticky(input: {
  body?: string;
  color?: StickyColor;
  pinned?: boolean;
  board: StickyBoard;
  scope?: string;
  document_ids?: string[];
}): Promise<Sticky> {
  const res = await fetch(`${BASE}/stickies`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(input),
  });
  if (!res.ok) throw new Error(`Could not create the note (${res.status})`);
  return res.json();
}

/**
 * Edit a note, or move it between boards.
 *
 * ⚠ Send `board` **and** `scope` together to move one. `board` alone is not
 * enough: `scope: 'library'` is a real destination, not "unset".
 *
 * ⚠ `origin` is not patchable. A note the assistant wrote stays badged as the
 * assistant's however often it is edited: the badge records where the claim
 * came from, and an edit that launders it makes the badge worthless.
 */
export async function updateSticky(
  stickyId: string,
  patch: {
    body?: string;
    color?: StickyColor;
    pinned?: boolean;
    board?: StickyBoard;
    scope?: string;
    document_ids?: string[];
  },
): Promise<Sticky> {
  const res = await fetch(`${BASE}/stickies/${stickyId}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!res.ok) throw new Error(`Save failed: ${res.status}`);
  return res.json();
}

/** ⚠ Reader-only. The assistant writes and edits notes but never removes one. */
export async function deleteSticky(stickyId: string): Promise<void> {
  const res = await fetch(`${BASE}/stickies/${stickyId}`, { method: 'DELETE' });
  if (!res.ok && res.status !== 404) throw new Error(`Delete failed: ${res.status}`);
}

// ── Auth ─────────────────────────────────────────────────────────────────────
//
// The session is an httponly cookie: nothing here reads or stores a token.
// `credentials: 'include'` is explicit (not just relying on fetch's
// same-origin default) so these calls stay correct even if this app is ever
// served from a different origin than the API. The other ~50 functions in
// this file don't need it: this deployment is same-origin, so the browser
// already sends the cookie for them without asking.

async function _authError(res: Response, fallback: string): Promise<never> {
  let detail = fallback;
  try {
    const body = await res.json();
    // FastAPI sends a list for a body that failed validation; only a sentence is worth showing.
    if (typeof body?.detail === 'string' && body.detail) detail = body.detail;
    else if (Array.isArray(body?.detail)) detail = 'Please check the details and try again.';
  } catch {
    // non-JSON error body, so fall back to the generic message
  }
  throw new Error(detail);
}

export interface MeResponse {
  user: User | null;
  /** False when the site is at its concurrent-active-user cap and this
   * session hasn't been let in yet (see backend app/core/capacity.py).
   * Meaningless when `user` is null. */
  admitted: boolean;
  /** 1-based place in line while `admitted` is false, else null. */
  queuePosition: number | null;
}

export async function getMe(): Promise<MeResponse> {
  const res = await fetch(`${BASE}/auth/me`, { credentials: 'include' });
  if (!res.ok) return { user: null, admitted: true, queuePosition: null };
  const data = await res.json();
  return { user: data.user, admitted: data.admitted, queuePosition: data.queue_position ?? null };
}

export interface AuthConfig {
  turnstileSiteKey: string | null;
  /** `firebase`: create-account takes a name and an email and sends a link to
   * choose the password. `local`: email + password both ways, as ever. */
  mode: 'firebase' | 'local';
  forgotPassword: boolean;
  google: boolean;
}

const DEFAULT_AUTH_CONFIG: AuthConfig = { turnstileSiteKey: null, mode: 'local', forgotPassword: false, google: false };

/** What the sign-in screens need before anyone is logged in. `turnstileSiteKey`
 * is null when the server is not enforcing the human check. Without a `signin`
 * block the server is in its plain email + password mode. Never throws: a
 * failed lookup just means no widget and the plain form, and the server decides
 * what it requires. */
export async function getAuthConfig(): Promise<AuthConfig> {
  try {
    const res = await fetch(`${BASE}/auth/config`, { credentials: 'include' });
    if (!res.ok) return DEFAULT_AUTH_CONFIG;
    const data = await res.json();
    const signin = data.signin ?? {};
    return {
      turnstileSiteKey: data.turnstile_site_key || null,
      mode: signin.mode === 'firebase' ? 'firebase' : 'local',
      forgotPassword: signin.forgot_password === true,
      google: signin.google === true,
    };
  } catch {
    return DEFAULT_AUTH_CONFIG;
  }
}

/** Where the "Continue with Google" button sends the whole page. */
export const googleStartUrl = `${BASE}/auth/google/start`;

/** Create-account in the Firebase mode: a name and an email. The answer never
 * says whether the email already had an account. */
export async function registerAccount(email: string, displayName?: string, turnstileToken?: string): Promise<void> {
  const res = await fetch(`${BASE}/auth/register`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, display_name: displayName || undefined, turnstile_token: turnstileToken || undefined }),
  });
  if (!res.ok) return _authError(res, 'Could not create the account');
}

export async function requestPasswordReset(email: string, turnstileToken?: string): Promise<void> {
  const res = await fetch(`${BASE}/auth/forgot`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, turnstile_token: turnstileToken || undefined }),
  });
  if (!res.ok) return _authError(res, 'Could not send the email');
}

export async function login(email: string, password: string, turnstileToken?: string): Promise<User> {
  const res = await fetch(`${BASE}/auth/login`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password, turnstile_token: turnstileToken || undefined }),
  });
  if (!res.ok) return _authError(res, 'Login failed');
  return res.json();
}

export async function signup(
  email: string,
  password: string,
  displayName?: string,
  turnstileToken?: string,
): Promise<User> {
  const res = await fetch(`${BASE}/auth/signup`, {
    method: 'POST',
    credentials: 'include',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      email,
      password,
      display_name: displayName || undefined,
      turnstile_token: turnstileToken || undefined,
    }),
  });
  if (!res.ok) return _authError(res, 'Sign up failed');
  return res.json();
}

export async function logout(): Promise<void> {
  await fetch(`${BASE}/auth/logout`, { method: 'POST', credentials: 'include' });
}

// Long-running work registers as busy so a service worker update never reloads mid-task.
export const uploadPaper: typeof uploadPaperImpl = (...args) => withBusy(uploadPaperImpl(...args));
export const resolveReferenceStream: typeof resolveReferenceStreamImpl = (...args) => withBusy(resolveReferenceStreamImpl(...args));
export const askNoteStream: typeof askNoteStreamImpl = (...args) => withBusy(askNoteStreamImpl(...args));
export const askPaperStream: typeof askPaperStreamImpl = (...args) => withBusy(askPaperStreamImpl(...args));
export const askStudyStream: typeof askStudyStreamImpl = (...args) => withBusy(askStudyStreamImpl(...args));
export const downloadExport: typeof downloadExportImpl = (...args) => withBusy(downloadExportImpl(...args));

import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Page, Route } from '@playwright/test';

const here = dirname(fileURLToPath(import.meta.url));
const fixture = <T>(name: string): T =>
  JSON.parse(readFileSync(resolve(here, 'fixtures', name), 'utf8')) as T;
const SAMPLE_PDF = resolve(here, '../../samples/resnet-1512.03385.pdf');

type Json = Record<string, unknown>;

export interface MockState {
  signedIn: boolean;
  papers: Json[];
  personal: Record<string, { bookmarks: Json[]; notes: Json[]; decks: Json[] }>;
  /** AI margin notes per paper id (what GET /papers/{id}/notes returns). */
  aiNotes: Record<string, Json[]>;
  stickies: Json[];
  studies: Json[];
  /** Study/library chat turns per scope (one conversation, id `c1`, once anything is asked). */
  chatTurns: Record<string, Json[]>;
  /** Requests no handler claimed (answered 404). A walkthrough may assert it stays empty. */
  unmocked: string[];
  /** GET /papers/{id}/progress calls seen per id: the first reports work in progress. */
  progressCalls: Record<string, number>;
}

const USER = fixture<Json>('user.json');

const json = (route: Route, body: unknown, status = 200) =>
  route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) });

const sse = (route: Route, frames: Json[]) =>
  route.fulfill({
    status: 200,
    contentType: 'text/event-stream',
    body: frames.map((f) => `data: ${JSON.stringify(f)}\n\n`).join(''),
  });

export async function mockApi(page: Page): Promise<MockState> {
  const state: MockState = {
    signedIn: false,
    papers: fixture<Json[]>('papers.json'),
    personal: {},
    aiNotes: {},
    stickies: [],
    studies: [],
    chatTurns: {},
    unmocked: [],
    progressCalls: {},
  };
  const articleDoc = fixture<Json>('article-document.json');
  const bookChunks = fixture<Json[]>('book-chunks.json');
  const bookChapters = fixture<Json>('book-chapters.json');
  const models = fixture<Json>('models.json');
  const articleRaw = readFileSync(resolve(here, 'fixtures', 'article-raw.html'), 'utf8');
  let nextId = 1;

  const personalOf = (id: string) =>
    (state.personal[id] ??= { bookmarks: [], notes: [], decks: [] });
  const paperOf = (id: string) => state.papers.find((p) => p.id === id);
  const addPaper = (docKind: string, filename: string): Json => {
    const paper: Json = {
      id: `new-${nextId++}`, filename, original_filename: filename, title: null,
      file_size_bytes: 1000, page_count: 3, status: 'complete', error_message: null,
      created_at: new Date().toISOString(), updated_at: null, extractor: 'mineru',
      doc_kind: docKind, source_url: null, job_status: 'complete', strict_scope: true,
      done_at: null, done_folder: null,
    };
    state.papers = [paper, ...state.papers];
    return paper;
  };
  const patchIn = (list: Json[], id: string, patch: Json) => {
    const item = list.find((x) => x.id === id);
    if (item) Object.assign(item, patch, { updated_at: new Date().toISOString() });
    return item;
  };

  await page.route('**/api/v1/**', async (route) => {
    const req = route.request();
    const method = req.method();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^.*\/api\/v1/, '');
    const body = (): Json => {
      try { return (req.postDataJSON() as Json) ?? {}; } catch { return {}; }
    };
    let m: RegExpMatchArray | null;

    // ── auth ──
    if (path === '/auth/me') {
      return state.signedIn
        ? json(route, { user: USER, admitted: true, queue_position: null })
        : json(route, { detail: 'Not authenticated' }, 401);
    }
    if (path === '/auth/login' && method === 'POST') { state.signedIn = true; return json(route, USER); }
    if (path === '/auth/signup' && method === 'POST') { state.signedIn = true; return json(route, USER); }
    if (path === '/auth/logout' && method === 'POST') { state.signedIn = false; return route.fulfill({ status: 204 }); }

    // ── papers: list / ingest ──
    if (path === '/papers' && method === 'GET') return json(route, { documents: state.papers, total: state.papers.length });
    if (path === '/papers/search') return json(route, { document_ids: [] });
    if (path === '/papers/upload' && method === 'POST') {
      const p = addPaper('paper', 'uploaded.pdf');
      return json(route, { id: p.id, status: 'processing' });
    }
    if (path === '/papers/import-url' && method === 'POST') {
      const p = addPaper('article', 'imported.html');
      p.source_url = String(body().url ?? '');
      return json(route, { id: p.id, status: 'processing' });
    }

    // ── one paper ──
    if ((m = path.match(/^\/papers\/([^/]+)\/progress$/))) {
      const id = m[1];
      const seen = (state.progressCalls[id] = (state.progressCalls[id] ?? 0) + 1);
      const paper = paperOf(id);
      // First poll reports work in progress so a walkthrough can see the processing overlay.
      return seen === 1
        ? json(route, { paper_id: id, status: 'processing', job_status: 'extracting', progress_fraction: 0.4, queue_position: null, page_count: null })
        : json(route, { paper_id: id, status: 'complete', job_status: 'complete', progress_fraction: 1, queue_position: null, page_count: paper?.page_count ?? 3, raw_snapshot_status: 'none' });
    }
    if ((m = path.match(/^\/papers\/([^/]+)\/document$/))) return json(route, { ...articleDoc, paper_id: m[1] });
    if (/^\/papers\/[^/]+\/pages$/.test(path)) return json(route, { pages: [] });
    if (/^\/papers\/[^/]+\/chapters$/.test(path)) return json(route, bookChapters);
    if (/^\/papers\/[^/]+\/page-to-sequence$/.test(path)) return json(route, { sequence_order: 0 });
    if (/^\/papers\/[^/]+\/references$/.test(path)) return json(route, { references: [], citation_style: 'numeric' });
    if (/^\/papers\/[^/]+\/chunks$/.test(path)) return json(route, { chunks: bookChunks, total: bookChunks.length });
    if (/^\/papers\/[^/]+\/chunks\/range$/.test(path)) return json(route, { chunks: bookChunks, total: bookChunks.length });
    if ((m = path.match(/^\/papers\/[^/]+\/chunks\/after\/(-?\d+)$/))) {
      const next = bookChunks.find((c) => (c.sequence_order as number) > Number(m![1]));
      return next ? json(route, next) : json(route, { detail: 'none' }, 404);
    }
    if ((m = path.match(/^\/papers\/[^/]+\/chunks\/(\d+)$/))) {
      const chunk = bookChunks.find((c) => c.sequence_order === Number(m![1]));
      return chunk ? json(route, chunk) : json(route, { detail: 'none' }, 404);
    }
    if (/^\/papers\/[^/]+\/cover$/.test(path)) {
      return route.fulfill({ status: 200, contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="3" height="4"><rect width="3" height="4" fill="#ddd"/></svg>' });
    }
    if ((m = path.match(/^\/papers\/([^/]+)\/raw$/))) {
      return paperOf(m[1])?.doc_kind === 'article'
        ? route.fulfill({ status: 200, contentType: 'text/html', body: articleRaw })
        : route.fulfill({ status: 200, contentType: 'application/pdf', body: readFileSync(SAMPLE_PDF) });
    }
    if ((m = path.match(/^\/papers\/([^/]+)\/notes$/))) return json(route, { notes: state.aiNotes[m[1]] ?? [] });
    if ((m = path.match(/^\/papers\/([^/]+)\/notes\/([^/]+)$/)) && method === 'DELETE') {
      state.aiNotes[m[1]] = (state.aiNotes[m[1]] ?? []).filter((n) => n.id !== m![2]);
      return route.fulfill({ status: 204 });
    }
    if (/^\/papers\/[^/]+\/chat$/.test(path)) return json(route, { turns: [], is_sub_thread: false, depth: 0, max_depth: 3 });
    if (/^\/papers\/[^/]+\/conversations$/.test(path)) return json(route, { conversations: [] });
    if ((m = path.match(/^\/papers\/([^/]+)\/(notes|ask)\/stream$/)) && method === 'POST') {
      const noteId = `n${nextId++}`;
      if (m[2] === 'notes') {
        // The reader refetches GET /notes once the stream is done, so keep the note.
        const b = body();
        const anchor = (b.anchor ?? {}) as Json;
        (state.aiNotes[m[1]] ??= []).push({
          id: noteId, anchor_sequence_id: anchor.sequence_id ?? 0, anchor_chunk_id: anchor.chunk_id ?? null,
          anchor_kind: anchor.kind ?? 'block', anchor_quote: anchor.quote ?? null, anchor_image_path: null,
          question: String(b.question ?? ''), answer: 'A canned answer.', cited_sequence_ids: [],
          retrieval_mode: 'local', scope: 'anchor', agent_steps: [], grounding: null, model: 'test-model',
          requested_model: null, margin_side: b.margin_side ?? 'right', parent_note_id: null,
          created_at: new Date().toISOString(),
        });
      }
      return sse(route, [
        { type: 'created', note_id: noteId },
        { type: 'token', text: 'A canned ' },
        { type: 'token', text: 'answer.' },
        { type: 'done', note_id: noteId, answer: 'A canned answer.', model: 'test-model', retrieval_mode: 'local', cited_sequence_ids: [], agent_steps: [], context_type: 'LOCAL', router_reason: '', citations: [], conversation_id: 'c1', turn_id: 't1' },
      ]);
    }
    if ((m = path.match(/^\/papers\/([^/]+)$/))) {
      const paper = paperOf(m[1]);
      if (method === 'DELETE') {
        state.papers = state.papers.filter((p) => p.id !== m![1]);
        return route.fulfill({ status: 204 });
      }
      if (method === 'PATCH') return json(route, Object.assign(paper ?? {}, body()));
      return paper ? json(route, paper) : json(route, { detail: 'Not found' }, 404);
    }

    // ── personal state (bookmarks, notes, decks): echo and keep in memory ──
    if ((m = path.match(/^\/papers\/([^/]+)\/personal$/))) return json(route, personalOf(m[1]));
    if ((m = path.match(/^\/papers\/([^/]+)\/(bookmarks|personal-notes)(?:\/([^/]+))?$/))) {
      const store = personalOf(m[1]);
      const list = m[2] === 'bookmarks' ? store.bookmarks : store.notes;
      if (method === 'POST') {
        const item = { id: `${m[2]}-${nextId++}`, ...body(), created_at: new Date().toISOString(), updated_at: null };
        list.push(item);
        return json(route, item);
      }
      if (method === 'PATCH') return json(route, patchIn(list, m[3], body()) ?? {});
      if (method === 'DELETE') {
        list.splice(0, list.length, ...list.filter((x) => x.id !== m![3]));
        return route.fulfill({ status: 204 });
      }
    }
    if ((m = path.match(/^\/papers\/([^/]+)\/decks$/)) && method === 'PUT') {
      personalOf(m[1]).decks = (body().decks as Json[]) ?? [];
      return json(route, { decks: personalOf(m[1]).decks });
    }

    // ── stickies ──
    if (path === '/stickies' && method === 'GET') {
      const board = url.searchParams.get('board');
      return json(route, { stickies: state.stickies.filter((s) => s.board === board) });
    }
    if (path === '/stickies' && method === 'POST') {
      const b = body();
      const sticky = {
        id: `sticky-${nextId++}`, body: '', color: 'yellow', pinned: false, scope: 'library',
        origin: 'user', author_model: null, papers: [], created_at: new Date().toISOString(),
        updated_at: null, ...b,
      };
      state.stickies.push(sticky);
      return json(route, sticky);
    }
    if ((m = path.match(/^\/stickies\/([^/]+)$/))) {
      if (method === 'PATCH') return json(route, patchIn(state.stickies, m[1], body()) ?? {});
      if (method === 'DELETE') {
        state.stickies = state.stickies.filter((s) => s.id !== m![1]);
        return route.fulfill({ status: 204 });
      }
    }

    // ── studies ──
    if (path === '/studies' && method === 'GET') return json(route, { studies: state.studies });
    if (path === '/studies' && method === 'POST') {
      const study = { id: `study-${nextId++}`, name: String(body().name ?? ''), description: null, paper_count: 0, created_at: new Date().toISOString(), updated_at: null };
      state.studies.push(study);
      return json(route, study);
    }
    if ((m = path.match(/^\/studies\/([^/]+)\/(chat|conversations|papers)(\/stream)?$/))) {
      const turns = (state.chatTurns[m[1]] ??= []);
      if (m[2] === 'chat' && m[3]) {
        const now = new Date().toISOString();
        const answer = 'A canned answer.';
        turns.push(
          { id: `turn-${nextId++}`, role: 'user', content: String(body().question ?? ''), model: null, cited: [], agent_steps: [], grounding: null, created_at: now },
          { id: `turn-${nextId++}`, role: 'assistant', content: answer, model: 'test-model', cited: [], agent_steps: [], grounding: null, created_at: now },
        );
        return sse(route, [
          { type: 'created', conversation_id: 'c1' },
          { type: 'token', text: 'A canned ' },
          { type: 'token', text: 'answer.' },
          { type: 'done', turn_id: 't1', answer, model: 'test-model', cited: [], agent_steps: [] },
        ]);
      }
      if (m[2] === 'chat') return json(route, { conversation_id: turns.length ? 'c1' : null, turns });
      if (m[2] === 'conversations') {
        return json(route, {
          conversations: turns.length
            ? [{ conversation_id: 'c1', turn_count: turns.length, started_at: null, last_at: null, first_user_message: String(turns[0].content) }]
            : [],
        });
      }
      return json(route, { papers: [] });
    }
    if (path === '/studies/library' && method === 'GET') {
      // The "whole library" scope: every paper, numbered in list order.
      const papers = state.papers.map((p, i) => ({ id: p.id, title: p.title ?? p.filename, page_count: p.page_count, status: p.status, paper: i + 1 }));
      return json(route, { study: { id: 'library', name: 'Whole library', description: null, paper_count: papers.length, created_at: null, updated_at: null }, papers });
    }
    if ((m = path.match(/^\/studies\/([^/]+)$/))) {
      const study = state.studies.find((s) => s.id === m![1]);
      if (method === 'DELETE') {
        state.studies = state.studies.filter((s) => s.id !== m![1]);
        return route.fulfill({ status: 204 });
      }
      if (method === 'PATCH') return json(route, Object.assign(study ?? {}, body()));
      return study ? json(route, { study, papers: [] }) : json(route, { detail: 'Not found' }, 404);
    }

    // ── misc ──
    if (path === '/models') return json(route, models);
    if (path === '/health') return json(route, { status: 'ok', database: 'ok' });
    if (path === '/export' && method === 'POST') {
      return route.fulfill({
        status: 200,
        contentType: 'text/markdown',
        headers: { 'Content-Disposition': 'attachment; filename="notes.md"' },
        body: '# Notes\n',
      });
    }

    state.unmocked.push(`${method} ${path}`);
    return json(route, { detail: `Unmocked: ${method} ${path}` }, 404);
  });

  return state;
}

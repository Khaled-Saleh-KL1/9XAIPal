import { useEffect, useRef, useState, type ReactNode } from 'react';
import { AnimatePresence, m, useReducedMotion } from 'motion/react';
import { resolveReferenceStream, addReferenceToLibrary, getPaperProgress, type ReferenceEntry, type ResolveQueueState, findReferenceOnWeb } from '../api';
import type { ReferenceIndex } from '../lib/references';
import { useLayer } from '../keyboard/hooks';
import { Pressable, gentle, reducedMotionFade } from '../motion';

interface RowState {
  entry: ReferenceEntry;
  resolving: boolean;
  /** Set while the lookup is waiting its turn in the shared 1 req/s line;
   * null once it fires (or when there was no wait). */
  queue: ResolveQueueState | null;
  adding: boolean;
  /** The web attempt: in flight, or its outcome (the query, and a miss). */
  finding: boolean;
  findMiss: string | null;
  error: string | null;
  addResult: { id: string; status: string; already_existed: boolean } | null;
  progress: { status: string; job_status?: string | null } | null;
}

/**
 * A "[12]" (or "[5, 2, 35]") marker from the paper's OWN bibliography,
 * expandable in place — distinct from CitationRef.tsx, which resolves an
 * AI answer's own `[[P2:41]]` citation into a block this app already has.
 * This one resolves the paper's citation into a DIFFERENT paper the app may
 * not have yet, via Semantic Scholar, and can queue it for ingestion.
 *
 * Reuses the .cite-wrap/.cite-chip/.cite-peek shell CitationRef established
 * (same click-to-toggle interaction, same visual language) — only the peek
 * body differs, since each number in a multi-citation bracket is its own
 * independent lookup + add.
 */
export function BibCitationRef({
  paperId,
  numbers,
  refIndex,
  onOpenPaper,
  label,
}: {
  paperId: string;
  numbers: number[];
  refIndex: ReferenceIndex;
  /** What the chip shows. Omitted for numbered bibliographies, where the
   * paper's own "[12]" is the label; an author–year paper passes its own
   * citation text ("Abdelali et al., 2024") so the reader never sees a
   * number the paper doesn't use. */
  label?: ReactNode;
  /** Switches the reader to a different paper — undefined only when the
   * reader shell hasn't wired one in, in which case "Open" simply doesn't
   * render rather than being a dead button. */
  onOpenPaper?: (documentId: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLSpanElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const reducedMotion = useReducedMotion();
  // Seeded once from refIndex at mount. Safe: a BibCitationRef only ever
  // exists because remarkCitationRefs already required every number in
  // `numbers` to be in refIndex.numbers, and refIndex.byNumber is built from
  // the exact same fetch — so every number here has an entry from the start.
  const [rows, setRows] = useState<Map<number, RowState>>(() => {
    const m = new Map<number, RowState>();
    for (const n of numbers) {
      const entry = refIndex.byNumber.get(n);
      if (entry) m.set(n, { entry, resolving: false, queue: null, adding: false, finding: false, findMiss: null, error: null, addResult: null, progress: null });
    }
    return m;
  });

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: PointerEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener('pointerdown', onPointerDown);
    return () => document.removeEventListener('pointerdown', onPointerDown);
  }, [open]);
  useLayer(open, () => {
    setOpen(false);
    triggerRef.current?.focus();
  });

  const patchRow = (n: number, patch: Partial<RowState>) =>
    setRows((prev) => {
      const cur = prev.get(n);
      if (!cur) return prev;
      const next = new Map(prev);
      next.set(n, { ...cur, ...patch });
      return next;
    });

  const resolveOne = async (n: number) => {
    const row = rows.get(n);
    // 'resolved' and 'no_match' are final (see resolve_reference's own
    // docstring); 'unavailable' and the initial 'pending' both mean "worth
    // trying" — the same distinction the backend makes about what to cache.
    if (!row || row.resolving || row.entry.resolve_status === 'resolved' || row.entry.resolve_status === 'no_match') return;
    patchRow(n, { resolving: true, queue: null, error: null });
    try {
      const updated = await resolveReferenceStream(paperId, n, (queue) => patchRow(n, { queue }));
      patchRow(n, { resolving: false, queue: null, entry: updated });
    } catch (e) {
      patchRow(n, { resolving: false, queue: null, error: (e as Error).message || 'Could not resolve this reference' });
    }
  };

  const toggle = () => {
    if (open) { setOpen(false); return; }
    setOpen(true);
    for (const n of numbers) resolveOne(n);
  };

  // Local to this chip, not the app-wide upload overlay: adding a cited
  // paper is a background action taken while still reading THIS paper, not
  // a navigation away from it (see BibCitationRef's own design note in the
  // implementation plan on why handleArticleImport/submitImportUrl in
  // App.tsx are the wrong thing to reuse here).
  const pollAdded = (n: number, docId: string) => {
    const tick = async () => {
      try {
        const p = await getPaperProgress(docId);
        patchRow(n, { progress: { status: p.status, job_status: p.job_status } });
        if (p.status !== 'complete' && p.status !== 'failed') setTimeout(tick, 2000);
      } catch {
        // Stop polling silently. The document still exists and finishes (or
        // fails) server-side either way; the reader can check the library.
      }
    };
    tick();
  };

  const findOne = async (n: number) => {
    const row = rows.get(n);
    if (!row || row.finding) return;
    patchRow(n, { finding: true, findMiss: null, error: null });
    try {
      const result = await findReferenceOnWeb(paperId, n);
      if (!result.found || !result.added) {
        patchRow(n, { finding: false, entry: result.entry, findMiss: result.query });
        return;
      }
      patchRow(n, { finding: false, entry: result.entry, addResult: result.added });
      if (!result.added.already_existed && result.added.status !== 'failed') pollAdded(n, result.added.id);
    } catch (e) {
      patchRow(n, { finding: false, error: (e as Error).message || 'Could not search the web for this reference' });
    }
  };

  const addOne = async (n: number) => {
    const row = rows.get(n);
    if (!row || row.adding) return;
    patchRow(n, { adding: true, error: null });
    try {
      const result = await addReferenceToLibrary(paperId, n);
      patchRow(n, { adding: false, addResult: result });
      if (!result.already_existed && result.status !== 'failed') pollAdded(n, result.id);
    } catch (e) {
      patchRow(n, { adding: false, error: (e as Error).message || 'Could not add this reference' });
    }
  };

  return (
    <span
      className="cite-wrap"
      ref={wrapRef}
      onBlur={(e) => {
        const next = e.relatedTarget as Element | null;
        // The lightbox opened from an image in the popover takes focus; the popover stays open under it.
        if (next && !wrapRef.current?.contains(next) && !next.closest('.lightbox-backdrop')) setOpen(false);
      }}
    >
      <Pressable
        ref={triggerRef}
        as="button"
        type="button"
        intensity="citation"
        className={`cite-chip${open ? ' is-open' : ''}`}
        onClick={toggle}
        aria-expanded={open}
        title={numbers.length === 1 ? `Reference [${numbers[0]}]` : `References [${numbers.join(', ')}]`}
      >
        {label ?? `[${numbers.join(', ')}]`}
      </Pressable>
      <AnimatePresence initial={false}>
        {open && (
        <m.span
          key="bib-ref-peek"
          className="cite-peek bib-ref-peek"
          initial={reducedMotion ? { opacity: 0 } : { opacity: 0, scale: 0.9, y: 4 }}
          animate={reducedMotion ? { opacity: 1 } : { opacity: 1, scale: 1, y: 0 }}
          exit={reducedMotion ? { opacity: 0 } : { opacity: 0, scale: 0.96, y: 2, pointerEvents: 'none' }}
          transition={reducedMotion ? reducedMotionFade : gentle}
        >
          {[...rows.entries()].map(([n, row]) => (
            <BibRefRow key={n} number={n} row={row} onResolve={() => resolveOne(n)} onAdd={() => addOne(n)} onFind={() => findOne(n)} onOpenPaper={onOpenPaper} />
          ))}
        </m.span>
        )}
      </AnimatePresence>
    </span>
  );
}

function BibRefRow({
  number, row, onResolve, onAdd, onFind, onOpenPaper,
}: {
  number: number;
  row: RowState;
  onResolve: () => void;
  onAdd: () => void;
  onFind: () => void;
  onOpenPaper?: (documentId: string) => void;
}) {
  const { entry } = row;
  const alreadyThere = entry.already_in_library || row.addResult?.already_existed;
  const openId = entry.existing_document_id || row.addResult?.id;

  return (
    <span className="bib-ref-row">
      <span className="bib-ref-num">[{number}]</span>
      <span className="bib-ref-body">
        <span className="cite-peek-muted">{entry.raw_text}</span>
        {row.resolving && (
          row.queue ? (
            // Semantic Scholar allows the whole box one lookup per second, so
            // simultaneous readers are served in order. Say so, with the
            // place in line, rather than leaving a spinner that looks stuck.
            <span className="bib-ref-status bib-ref-queued">
              In the queue: {row.queue.position === 1 ? 'next up' : `#${row.queue.position}`}, the link will open shortly…
            </span>
          ) : (
            <span className="bib-ref-status">Looking it up…</span>
          )
        )}
        {row.error && <span className="cite-peek-error">{row.error}</span>}
        {entry.resolve_status === 'no_match' && !row.resolving && !row.addResult && (
          <span className="bib-ref-status">
            No confident match.{' '}
            <WebFind row={row} onFind={onFind} />
            {' '}Or search for it: <ManualSearchLinks query={entry.search_query || entry.raw_text} />
          </span>
        )}
        {entry.resolve_status === 'unavailable' && !row.resolving && (
          <span className="bib-ref-status">
            Resolution unavailable right now.{' '}
            <button type="button" className="bib-ref-retry" onClick={onResolve}>Retry</button>
          </span>
        )}
        {entry.resolve_status === 'resolved' && (
          <span className="bib-ref-resolved">
            → {entry.resolved_title}
            {entry.resolved_authors ? ` · ${entry.resolved_authors}` : ''}
            {entry.resolved_year ? ` (${entry.resolved_year})` : ''}
            {entry.resolved_pdf_url && (
              <a
                className="bib-ref-link"
                href={entry.resolved_pdf_url}
                target="_blank" rel="noopener noreferrer"
                title="Open the open-access PDF Semantic Scholar found"
              >
                PDF ↗
              </a>
            )}
            {/* A match with nothing to fetch (no open-access PDF and no
                arXiv id) cannot be added — say so and hand over the landing
                pages, instead of an "Add to library" that always refuses. */}
            {!entry.resolved_pdf_url && !alreadyThere && !row.addResult && (
              <span className="bib-ref-status">
                No open-access PDF to add.{' '}
                <WebFind row={row} onFind={onFind} />
                {' '}
                {entry.s2_url && (
                  <a href={entry.s2_url} target="_blank" rel="noopener noreferrer">Semantic Scholar ↗</a>
                )}
                {entry.s2_url && ' · '}
                <ManualSearchLinks query={entry.search_query || entry.resolved_title || entry.raw_text} />
              </span>
            )}
            {alreadyThere ? (
              <span className="bib-ref-status">
                Already in your library.
                {openId && onOpenPaper && (
                  <button type="button" className="bib-ref-open" onClick={() => onOpenPaper(openId)}>Open →</button>
                )}
              </span>
            ) : row.addResult ? (
              <span className="bib-ref-status">
                {row.progress?.status === 'complete'
                  ? 'Added.'
                  : row.progress?.status === 'failed'
                    ? 'Failed to process. Check the library for details.'
                    : `${row.progress?.job_status || row.addResult.status}…`}
                {row.progress?.status === 'complete' && onOpenPaper && (
                  <button type="button" className="bib-ref-open" onClick={() => onOpenPaper(row.addResult!.id)}>Open →</button>
                )}
              </span>
            ) : entry.resolved_pdf_url ? (
              <button type="button" className="bib-ref-add" onClick={onAdd} disabled={row.adding}>
                {row.adding ? 'Adding…' : 'Add to library'}
              </button>
            ) : null}
          </span>
        )}
      </span>
    </span>
  );
}

/** Google Scholar first — it is the search that finds a paper from a bare
 *  title nearly every time — then Semantic Scholar. Both get the title, never
 *  the whole citation: the site search answered "No Papers Found" to that. */
function ManualSearchLinks({ query }: { query: string }) {
  const q = encodeURIComponent(query);
  return (
    <>
      <a href={`https://scholar.google.com/scholar?q=${q}`} target="_blank" rel="noopener noreferrer">Google Scholar ↗</a>
      {' · '}
      <a href={`https://www.semanticscholar.org/search?q=${q}`} target="_blank" rel="noopener noreferrer">Semantic Scholar ↗</a>
    </>
  );
}

/** The web attempt: a button, then "Searching…", then either the add flow
 *  takes over (handled by the row) or the miss says what was searched. */
function WebFind({ row, onFind }: { row: RowState; onFind: () => void }) {
  if (row.finding) return <span className="bib-ref-status">Searching the web for it…</span>;
  if (row.findMiss) {
    return (
      <span className="bib-ref-status">
        Nothing fetchable on the web for “{row.findMiss.replace(/^"|" pdf$/g, '')}”.{' '}
        <button type="button" className="bib-ref-retry" onClick={onFind}>Try again</button>
      </span>
    );
  }
  return (
    <button type="button" className="bib-ref-add" onClick={onFind} title="Search the web for this paper's PDF and add it to the library as a research paper">
      Find on the web &amp; add
    </button>
  );
}

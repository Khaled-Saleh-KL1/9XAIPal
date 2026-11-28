import { useEffect, useMemo, useRef, useState, type RefObject } from 'react';
import { AnimatePresence, m, useReducedMotion } from 'motion/react';
import { formatRelativeTime } from '../lib/time';
import type { NoteGroup } from './NoteCard';
import type { NoteDeck, PersonalBookmark, PersonalNote } from '../lib/personalNotes';
import type { OutlineEntry } from '../api';
import { focusAfterRemoval } from '../keyboard/focus';
import { useShortcut } from '../keyboard/hooks';
import { restoreFocus, useFocusTrap } from '../motion/useFocusTrap';
import { calm, gentle, reducedMotionFade } from '../motion/springs';

/**
 * One panel that answers "what is in this paper, and what have I done to it?"
 *
 * The reader used to have a Contents overlay and nothing else: bookmarks and
 * notes existed only where they happened to sit in the margin, so finding the
 * thing you wrote an hour ago meant scrolling for it. Structure, marks, and
 * annotations are the same question asked three ways, so they share one
 * surface with one search box over all of them.
 */

type Tab = 'contents' | 'bookmarks' | 'notes';

export interface MarginaliaRow {
  key: string;
  seq: number;
  tone: 'ai' | 'personal';
  /** The passage the note is about, when there is one. */
  quote: string | null;
  /** The question asked, or the note written. */
  text: string;
  at: number | null;
  deckLabel: string | null;
}

/**
 * Flatten markdown to something readable in a one-line preview.
 *
 * The list shows note bodies as plain text, and a personal note is written in
 * markdown, so without this the reader's own emphasis comes back at them as
 * literal asterisks.
 */
function plainPreview(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/`([^`]*)`/g, '$1')
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s{0,3}#{1,6}\s+/gm, '')
    .replace(/^\s{0,3}>\s?/gm, '')
    .replace(/(\*\*|__)(.*?)\1/g, '$2')
    .replace(/(\*|_)(.*?)\1/g, '$2')
    .replace(/\s+/g, ' ')
    .trim();
}

/** What a note is anchored to, in words rather than raw LaTeX. */
function anchorLabel(kind: string, quote: string | null): string | null {
  if (kind === 'figure') return 'On a figure';
  if (kind === 'equation') return 'On an equation';
  if (kind === 'table') return 'On a table';
  return quote;
}

/** Flatten AI note threads and personal notes into one sorted list. */
export function buildMarginaliaRows(
  groups: NoteGroup[],
  personalNotes: PersonalNote[],
  decks: NoteDeck[],
): MarginaliaRow[] {
  const deckOf = new Map<string, string>();
  decks.forEach((d, i) =>
    d.members.forEach((m) => deckOf.set(m.id, d.label ?? `Deck ${i + 1}`)),
  );

  const rows: MarginaliaRow[] = [
    ...groups.map((g) => ({
      key: g.root.id,
      seq: g.root.anchor_sequence_id,
      tone: 'ai' as const,
      quote: anchorLabel(g.root.anchor_kind, g.root.anchor_quote),
      text: g.root.question,
      at: g.root.created_at ? Date.parse(g.root.created_at) || null : null,
      deckLabel: deckOf.get(g.root.id) ?? null,
    })),
    ...personalNotes.map((n) => ({
      key: n.id,
      seq: n.anchorSequenceId,
      tone: 'personal' as const,
      quote: n.quote,
      text: plainPreview(n.body),
      at: n.updatedAt,
      deckLabel: deckOf.get(n.id) ?? null,
    })),
  ];
  return rows.sort((a, b) => a.seq - b.seq);
}

function matches(query: string, ...fields: (string | null | undefined)[]): boolean {
  if (!query) return true;
  const q = query.toLowerCase();
  return fields.some((f) => f && f.toLowerCase().includes(q));
}

export function MarginaliaPanel({
  open,
  tab,
  onTabChange,
  onClose,
  outline,
  bookmarks,
  rows,
  onJump,
  onRemoveBookmark,
  onAddBookmark,
  currentSeq,
  returnFocusRef,
}: {
  open: boolean;
  tab: Tab;
  onTabChange: (tab: Tab) => void;
  onClose: () => void;
  outline: OutlineEntry[];
  bookmarks: PersonalBookmark[];
  rows: MarginaliaRow[];
  onJump: (seq: number) => void;
  onRemoveBookmark: (id: string) => void;
  onAddBookmark: () => void;
  /** The block currently at the top of the viewport, highlighted in the list. */
  currentSeq: number | null;
  returnFocusRef?: RefObject<HTMLElement | null>;
}) {
  const [query, setQuery] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);
  const panelRef = useRef<HTMLElement>(null);
  // The panel is gone by onExitComplete, so remember it while it is open.
  const closingPanel = useRef<HTMLElement | null>(null);
  const reducedMotion = useReducedMotion();
  const handlePanelKeyDown = useFocusTrap({
    active: open,
    containerRef: panelRef,
    initialFocusRef: searchRef,
    returnFocusRef,
    onEscape: onClose,
    lockScroll: true,
    layerScope: 'marginalia',
  });
  useShortcut('marginalia.close', onClose, open);
  useEffect(() => {
    if (open) closingPanel.current = panelRef.current;
  }, [open]);

  useEffect(() => {
    if (open) searchRef.current?.focus({ preventScroll: true });
    else setQuery('');
  }, [open, tab]);

  const shownOutline = useMemo(
    () => outline.filter((e) => matches(query, e.text)),
    [outline, query],
  );
  const shownBookmarks = useMemo(
    () =>
      [...bookmarks]
        .sort((a, b) => a.sequenceId - b.sequenceId)
        .filter((b) => matches(query, b.snippet, b.label)),
    [bookmarks, query],
  );
  const shownRows = useMemo(
    () => rows.filter((r) => matches(query, r.text, r.quote, r.deckLabel)),
    [rows, query],
  );

  const go = (seq: number) => {
    onJump(seq);
    onClose();
  };

  const counts: Record<Tab, number> = {
    contents: outline.length,
    bookmarks: bookmarks.length,
    notes: rows.length,
  };

  return (
    <AnimatePresence onExitComplete={() => restoreFocus(returnFocusRef?.current, closingPanel.current)}>
      {open && (
      <m.div
        key="marginalia-scrim"
        className="marg-scrim"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0, pointerEvents: 'none' }}
        transition={reducedMotion ? reducedMotionFade : calm}
        onClick={onClose}
      >
      <m.aside
        ref={panelRef}
        className="marg-panel thin-scroll"
        initial={reducedMotion ? { opacity: 0 } : { x: 28, opacity: 0 }}
        animate={reducedMotion ? { opacity: 1 } : { x: 0, opacity: 1 }}
        exit={reducedMotion
          ? { opacity: 0, pointerEvents: 'none' }
          : { x: 18, opacity: 0, pointerEvents: 'none', transition: calm }}
        transition={reducedMotion ? reducedMotionFade : gentle}
        onClick={(e) => e.stopPropagation()}
        onKeyDown={handlePanelKeyDown}
        role="dialog"
        aria-modal="true"
        aria-label="Contents, bookmarks and notes"
        tabIndex={-1}
      >
        <div className="marg-head">
          <div className="marg-tabs">
            {(['contents', 'bookmarks', 'notes'] as Tab[]).map((t) => (
              <button
                key={t}
                type="button"
                className={`marg-tab${tab === t ? ' is-on' : ''}`}
                onClick={() => onTabChange(t)}
              >
                {t === 'contents' ? 'Contents' : t === 'bookmarks' ? 'Bookmarks' : 'Notes'}
                {counts[t] > 0 && <span className="marg-badge">{counts[t]}</span>}
              </button>
            ))}
          </div>
          <button type="button" className="marg-close" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>

        <input
          dir="auto"
          ref={searchRef}
          className="marg-search"
          value={query}
          placeholder={
            tab === 'contents' ? 'Find a section…' : tab === 'bookmarks' ? 'Find a mark…' : 'Find a note…'
          }
          onChange={(e) => setQuery(e.target.value)}
        />

        <div className="marg-list">
          {tab === 'contents' && (
            shownOutline.length === 0 ? (
              <p className="marg-empty">No headings match.</p>
            ) : (
              shownOutline.map((entry) => {
                /**
                 * Depth as a custom property, not a class per level.
                 *
                 * ⚠ It was `outline-l${min(level, 4)}` against four hand-written
                 * rules, which silently flattened anything deeper: a paper
                 * numbering "2.1.1.1" rendered it level with "2.1.1". One
                 * calc() handles any depth.
                 *
                 * ⚠ Still capped, at 6: the cap is now about the panel being
                 * 300px wide, not about how many rules were written. Past that
                 * the text has nowhere left to go.
                 */
                const depth = Math.min(Math.max(entry.level, 1), 6);
                return (
                  <button
                    key={entry.sequence_order}
                    type="button"
                    className={[
                      'marg-row outline-row',
                      depth > 1 ? 'is-nested' : '',
                      depth >= 3 ? 'is-deep' : '',
                      entry.sequence_order === currentSeq ? 'is-current' : '',
                    ].filter(Boolean).join(' ')}
                    style={{ '--depth': depth } as React.CSSProperties}
                    onClick={() => go(entry.sequence_order)}
                  >
                    <span className="marg-row-text">{entry.text}</span>
                  </button>
                );
              })
            )
          )}

          {tab === 'bookmarks' && (
            shownBookmarks.length === 0 ? (
              <div className="marg-empty">
                <p>{bookmarks.length ? 'No marks match.' : 'No bookmarks in this paper yet.'}</p>
                {!bookmarks.length && (
                  <button type="button" className="marg-cta" onClick={onAddBookmark}>
                    Bookmark where you are
                  </button>
                )}
                {!bookmarks.length && (
                  <p className="marg-hint">
                    Or press <span className="kbd">B</span> while reading: with text selected it
                    marks that passage.
                  </p>
                )}
              </div>
            ) : (
              shownBookmarks.map((b) => (
                <div
                  key={b.id}
                  className={`marg-row is-bookmark${b.sequenceId === currentSeq ? ' is-current' : ''}`}
                >
                  <button type="button" className="marg-row-main" onClick={() => go(b.sequenceId)}>
                    <svg className="marg-row-flag" viewBox="0 0 12 16" width="9" height="12" aria-hidden="true">
                      <path d="M1 1h10v14l-5-4-5 4z" />
                    </svg>
                    <span className="marg-row-body">
                      <span className="marg-row-text">
                        {b.label || b.snippet || `¶${b.sequenceId}`}
                      </span>
                      <span className="marg-row-meta">
                        {b.page != null && <>p.{b.page} · </>}
                        {b.updatedAt ? formatRelativeTime(b.updatedAt) : `¶${b.sequenceId}`}
                      </span>
                    </span>
                  </button>
                  <button
                    type="button"
                    className="marg-row-drop"
                    onClick={(e) => {
                      const restore = focusAfterRemoval(
                        e.currentTarget, '.marg-row.is-bookmark',
                        () => panelRef.current?.querySelector<HTMLElement>('.marg-close')?.focus(),
                      );
                      onRemoveBookmark(b.id);
                      restore();
                    }}
                    title="Remove this bookmark"
                    aria-label="Remove this bookmark"
                  >
                    ×
                  </button>
                </div>
              ))
            )
          )}

          {tab === 'notes' && (
            shownRows.length === 0 ? (
              <div className="marg-empty">
                <p>{rows.length ? 'No notes match.' : 'No notes in this paper yet.'}</p>
                {!rows.length && (
                  <p className="marg-hint">
                    Select a passage and press <span className="kbd">A</span> to ask about it, or{' '}
                    <span className="kbd">N</span> to write your own note.
                  </p>
                )}
              </div>
            ) : (
              shownRows.map((r) => (
                <button
                  key={r.key}
                  type="button"
                  className={`marg-row is-note tone-${r.tone}${
                    r.seq === currentSeq ? ' is-current' : ''
                  }`}
                  onClick={() => go(r.seq)}
                >
                  <span className="card-dot" aria-hidden="true" />
                  <span className="marg-row-body">
                    <span className="marg-row-text">{r.text}</span>
                    {r.quote && <span className="marg-row-quote">“{r.quote}”</span>}
                    <span className="marg-row-meta">
                      ¶{r.seq}
                      {r.deckLabel && <> · in {r.deckLabel}</>}
                      {r.at && <> · {formatRelativeTime(r.at)}</>}
                    </span>
                  </span>
                </button>
              ))
            )
          )}
        </div>
      </m.aside>
      </m.div>
      )}
    </AnimatePresence>
  );
}

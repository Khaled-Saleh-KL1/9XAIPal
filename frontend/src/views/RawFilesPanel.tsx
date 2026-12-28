import { useState, useMemo, useRef, useLayoutEffect } from 'react';
import { AnimatePresence, m, useReducedMotion } from 'motion/react';
import type { PaperMeta } from '../api';
import { getRawFileUrl } from '../api';
import { IconSearch, IconDoc } from '../components/Icons';
import { displayTitle } from '../lib/titles';
import { Pressable, calm, gentle, reducedMotionFade, useFocusTrap } from '../motion';
import { restoreFocus } from '../motion/useFocusTrap';

interface Props {
  papers: PaperMeta[];
  open: boolean;
  onClose: () => void;
  onOpenPdf: (paper: PaperMeta) => void;
}

export function RawFilesPanel({ papers, open, onClose, onOpenPdf }: Props) {
  const [query, setQuery] = useState('');
  const panelRef = useRef<HTMLDivElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  // The panel is gone by onExitComplete, so remember it while it is open.
  const closingPanel = useRef<HTMLDivElement | null>(null);
  const reducedMotion = useReducedMotion();
  useLayoutEffect(() => {
    if (open) {
      returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      closingPanel.current = panelRef.current;
    }
  }, [open]);
  const handleKeyDown = useFocusTrap({
    active: open,
    containerRef: panelRef,
    initialFocusRef: searchRef,
    returnFocusRef,
    onEscape: onClose,
    lockScroll: true,
  });

  // Every document has a raw copy now: the original PDF for a paper/book,
  // or a sanitized raw HTML snapshot for an imported article (see backend
  // services/article_crawl.py) — nothing left to exclude.
  const rawPapers = papers;

  const filtered = useMemo(() => {
    if (!query) return rawPapers;
    const q = query.toLowerCase();
    // Match the renamed title (what's actually shown below) as well as the
    // original filename, since a reader searching after a rename types the name
    // they see, but one who still remembers the arXiv id should find it too.
    return rawPapers.filter(
      (p) =>
        displayTitle(p).toLowerCase().includes(q) ||
        p.original_filename.toLowerCase().includes(q),
    );
  }, [rawPapers, query]);

  return (
    <AnimatePresence onExitComplete={() => restoreFocus(returnFocusRef.current, closingPanel.current)}>
      {open && (
    <m.div
      key="raw-files-panel"
      className="fixed inset-0 z-40 flex justify-end"
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0, pointerEvents: 'none' }}
      transition={reducedMotion ? reducedMotionFade : calm}
    >
      {/* backdrop */}
      <m.div
        className="absolute inset-0"
        style={{ background: 'rgba(0,0,0,0.2)', backdropFilter: 'blur(2px)' }}
        onClick={onClose}
      />

      {/* panel */}
      <m.div
        ref={panelRef}
        className="relative w-full max-w-[480px] h-full flex flex-col overflow-hidden"
        style={{ background: 'var(--bg)', borderLeft: '1px solid var(--border)' }}
        role="dialog"
        aria-modal="true"
        aria-labelledby="raw-files-title"
        tabIndex={-1}
        onKeyDown={handleKeyDown}
        initial={reducedMotion ? { opacity: 0 } : { x: '100%' }}
        animate={reducedMotion ? { opacity: 1 } : { x: 0 }}
        exit={reducedMotion ? { opacity: 0, pointerEvents: 'none' } : { x: '100%', pointerEvents: 'none' }}
        transition={reducedMotion ? reducedMotionFade : gentle}
      >
        {/* header */}
        <div
          className="px-6 py-4 flex items-center gap-3 shrink-0"
          style={{ borderBottom: '1px solid var(--border)' }}
        >
          <IconDoc className="w-4 h-4" style={{ color: 'var(--muted)' }} />
          <h2 id="raw-files-title" className="font-serif text-[16px] tracking-tight" style={{ color: 'var(--fg)' }}>
            Raw Files
          </h2>
          <span
            className="text-[11px] font-mono px-1.5 py-0.5 rounded"
            style={{ color: 'var(--muted)', background: 'var(--bg-2)', border: '1px solid var(--border)' }}
          >
            {filtered.length} / {rawPapers.length}
          </span>
          <Pressable
            type="button"
            intensity="calm"
            aria-label="Close raw files"
            onClick={onClose}
            className="ml-auto w-7 h-7 rounded flex items-center justify-center text-[16px]"
            style={{ color: 'var(--muted)' }}
            onMouseEnter={(e) => (e.currentTarget.style.color = 'var(--fg)')}
            onMouseLeave={(e) => (e.currentTarget.style.color = 'var(--muted)')}
          >
            ×
          </Pressable>
        </div>

        {/* search */}
        <div className="px-6 py-3 shrink-0">
          <div className="relative">
            <IconSearch
              className="absolute left-3 top-1/2 -translate-y-1/2 w-3.5 h-3.5"
              style={{ color: 'var(--muted)' }}
            />
            <input
              ref={searchRef}
              dir="auto"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search by title, author, or venue…"
              className="w-full pl-8 pr-3 py-2 rounded-md text-[12.5px]"
              style={{
                background: 'var(--bg-2)',
                border: '1px solid var(--border)',
                color: 'var(--fg)',
              }}
            />
          </div>
        </div>

        {/* storage info */}
        <div className="px-6 pb-2 flex items-center justify-between shrink-0">
          <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
            Stored at ~/.scholarflow/raw/
          </span>
          <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
            {formatTotalSize(rawPapers)}
          </span>
        </div>

        {/* file list */}
        <div className="flex-1 overflow-y-auto thin-scroll px-6 pb-6">
          <div className="space-y-3">
            {filtered.map((p) => (
              <RawFileCard key={p.id} paper={p} onOpen={() => onOpenPdf(p)} />
            ))}
          </div>
        </div>

        {/* footer */}
        <div
          className="px-6 py-3 shrink-0 flex items-center gap-2"
          style={{ borderTop: '1px solid var(--border)' }}
        >
          <span className="text-[11px]" style={{ color: 'var(--muted)' }}>
            ⓘ Files are stored locally and never uploaded.
          </span>
          <span className="ml-auto text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
            <kbd className="kbd">Esc</kbd> to close.
          </span>
        </div>
      </m.div>
    </m.div>
      )}
    </AnimatePresence>
  );
}

function RawFileCard({ paper, onOpen }: { paper: PaperMeta; onOpen: () => void }) {
  const isArticle = paper.doc_kind === 'article';
  const progress = paper.status === 'complete' ? 1 : paper.status === 'processing' ? 0.5 : 0;
  const added = new Date(paper.created_at).toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
  const sizeMB = paper.file_size_bytes ? (paper.file_size_bytes / (1024 * 1024)).toFixed(1) : '?';
  const hasRawSnapshot = (paper.raw_page_count ?? 0) > 0;

  return (
    <div
      className="rounded-lg p-4"
      style={{ background: 'var(--bg-2)', border: '1px solid var(--border)' }}
    >
      <div className="flex gap-3">
        {/* File-type icon */}
        <div
          className="w-10 h-12 rounded flex items-center justify-center shrink-0"
          style={{ background: 'var(--bg)', border: '1px solid var(--border)' }}
        >
          <span
            className="text-[9px] font-mono font-bold"
            style={{ color: isArticle ? 'var(--info)' : 'var(--danger)' }}
          >
            {isArticle ? 'HTML' : 'PDF'}
          </span>
        </div>

        <div className="flex-1 min-w-0">
          <div
            className="text-[13px] font-medium truncate"
            style={{ color: 'var(--fg)' }}
            // The rename wins here too: a reader who renamed a book expects
            // to see that name everywhere, "raw" or not. The real on-disk
            // filename stays reachable on hover, same as the PDF viewer.
            title={paper.original_filename}
          >
            {displayTitle(paper)}
          </div>
          {paper.title && paper.title.trim() && (
            <div
              className="text-[10.5px] font-mono truncate mt-0.5"
              style={{ color: 'var(--muted)' }}
            >
              {paper.original_filename}
            </div>
          )}
          <div className="flex items-center gap-2 mt-1">
            {isArticle ? (
              // File size / PDF page count don't apply to an imported web
              // page — show whether a raw copy of it actually saved instead
              // (see services/article_crawl.py; a failed save never blocks
              // reading the article itself, so this can legitimately read "no
              // raw copy" for an otherwise-fine article).
              <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
                {hasRawSnapshot ? 'raw copy saved' : 'no raw copy'}
              </span>
            ) : (
              <>
                <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
                  {sizeMB} MB
                </span>
                <span className="text-[11px]" style={{ color: 'var(--muted)' }}>·</span>
                <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
                  {paper.page_count || '?'}p
                </span>
              </>
            )}
            <span className="text-[11px]" style={{ color: 'var(--muted)' }}>·</span>
            <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
              {added}
            </span>
          </div>

          {/* progress bar */}
          <div className="mt-2 flex items-center gap-2">
            <div
              className="flex-1 h-[3px] rounded-full overflow-hidden"
              style={{ background: 'var(--bg)' }}
            >
              <div
                className="h-full rounded-full transition-[width] duration-300"
                style={{
                  width: `${progress * 100}%`,
                  background: progress >= 1 ? 'var(--accent)' : 'var(--warn)',
                }}
              />
            </div>
            {progress >= 1 && (
              <span className="text-[10px] font-mono" style={{ color: 'var(--accent)' }}>
                indexed
              </span>
            )}
            {progress > 0 && progress < 1 && (
              <span className="text-[10px] font-mono" style={{ color: 'var(--warn)' }}>
                {Math.round(progress * 100)}%
              </span>
            )}
          </div>

          {/* action buttons */}
          <div className="flex items-center gap-2 mt-3">
            <button
              onClick={onOpen}
              className="text-[11.5px] px-3 py-1.5 rounded-md flex items-center gap-1.5"
              style={{ border: '1px solid var(--border)', color: 'var(--fg)', background: 'var(--bg)' }}
            >
              <span>👁</span> Open
            </button>
            <a
              href={getRawFileUrl(paper.id)}
              // Just a hint: for a PDF, the server has the last word via its
              // own Content-Disposition header, which agrees with this. An
              // article's raw snapshot has no such header (it's served as
              // an ordinary HTMLResponse so "Open" can view it inline too),
              // so this attribute is what actually triggers a save for it.
              download={
                isArticle
                  ? `${(paper.title?.trim() || paper.original_filename).replace(/\.html?$/i, '')}.html`
                  : paper.title?.trim() ? `${paper.title.trim()}.pdf` : paper.original_filename
              }
              className="text-[11.5px] px-3 py-1.5 rounded-md flex items-center gap-1.5 no-underline"
              style={{ border: '1px solid var(--border)', color: 'var(--fg)', background: 'var(--bg)' }}
            >
              <span>↓</span> Download
            </a>
          </div>
        </div>
      </div>
    </div>
  );
}

function formatTotalSize(papers: PaperMeta[]): string {
  const totalBytes = papers.reduce((sum, p) => sum + (p.file_size_bytes || 0), 0);
  if (totalBytes > 1024 * 1024 * 1024) {
    return `${(totalBytes / (1024 * 1024 * 1024)).toFixed(1)} GB total`;
  }
  return `${(totalBytes / (1024 * 1024)).toFixed(0)} MB total`;
}

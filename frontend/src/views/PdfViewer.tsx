import { useState, useCallback, useEffect, useMemo, useRef } from 'react';
import { Document, Page, pdfjs } from 'react-pdf';
import 'react-pdf/dist/Page/AnnotationLayer.css';
import 'react-pdf/dist/Page/TextLayer.css';
import pdfWorkerSrc from 'pdfjs-dist/build/pdf.worker.min.mjs?url';
import { getStaticPdfUrl } from '../api';
import { displayTitle } from '../lib/titles';
import type { PaperMeta } from '../api';
import { IconBack } from '../components/Icons';
import { UserMenuInline } from '../components/UserMenu';
import { useScreenRegion } from '../keyboard/hooks';
import { KeyboardButton } from '../keyboard/KeyboardButton';
import { isTypingTarget } from '../keyboard/dom';

// ⚠ Bundled from the installed pdfjs-dist, not fetched from unpkg on every
// open. A live CDN round-trip on the render path added latency to every
// single open and, worse, occasionally left the viewer blank with no error
// (a slow/blocked fetch to a third-party host, not a PDF parsing failure the
// Document `error` prop below ever sees) until a page refresh warmed the
// browser's cache. Same-origin and build-pinned removes both failure modes.
pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerSrc;

interface Props {
  paper: PaperMeta;
  onBack: () => void;
  onReadStructured: (paper: PaperMeta, page: number) => void;
  /** Land on this page instead of 1 — set when arriving from the structured
   * reader's own "Raw file" button, so the two views stay in step. */
  initialPage?: number | null;
}

export function PdfViewer({ paper, onBack, onReadStructured, initialPage }: Props) {
  const contentRef = useRef<HTMLDivElement>(null);
  useScreenRegion('raw', contentRef);
  const [numPages, setNumPages] = useState<number>(0);
  const [currentPage, setCurrentPage] = useState(initialPage || 1);
  const [scale, setScale] = useState(1.0);
  const [pageInputValue, setPageInputValue] = useState(String(initialPage || 1));

  const onDocumentLoadSuccess = useCallback(({ numPages: n }: { numPages: number }) => {
    setNumPages(n);
    // Clamp once the real page count is known — an initialPage computed from
    // stale metadata (or past the end) should still land somewhere real.
    setCurrentPage((p) => Math.max(1, Math.min(p, n)));
  }, []);

  // paper.id, not just initialPage: opening a second PDF while this one is
  // still mounted (paper swapped under an unchanged route) must re-seek too.
  useEffect(() => {
    const p = Math.max(1, initialPage || 1);
    setCurrentPage(p);
    setPageInputValue(String(p));
  }, [paper.id, initialPage]);

  const goToPage = (page: number) => {
    const p = Math.max(1, Math.min(page, numPages));
    setCurrentPage(p);
    setPageInputValue(String(p));
  };

  const handlePageInput = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      const val = parseInt(pageInputValue, 10);
      if (!isNaN(val)) goToPage(val);
    }
  };

  const zoomIn = () => setScale((s) => Math.min(s + 0.25, 3.0));
  const zoomOut = () => setScale((s) => Math.max(s - 0.25, 0.5));

  // The PDF is the authenticated /raw route, not a public file. pdf.js loads
  // it with its own fetch, which — unlike the app's fetch wrapper in api.ts —
  // defaults to same-origin credentials, so a hosted SPA on another origin
  // would get a 401 from the API with no cookie attached. withCredentials
  // sends it. Memoised because react-pdf compares `file` by identity and
  // would otherwise reload the document on every render.
  const pdfFile = useMemo(
    () => ({ url: getStaticPdfUrl(paper.id), withCredentials: true }),
    [paper.id],
  );

  return (
    <div
      className="h-screen flex flex-col overflow-hidden"
      style={{ background: 'var(--bg)' }}
      onKeyDown={(e) => {
        if (isTypingTarget(e.target) || e.ctrlKey || e.altKey || e.metaKey) return;
        if (e.key === 'PageUp') {
          e.preventDefault();
          goToPage(currentPage - 1);
        } else if (e.key === 'PageDown') {
          e.preventDefault();
          goToPage(currentPage + 1);
        }
      }}
    >
      {/* ── Top bar ── */}
      <header
        className="shrink-0 px-3 sm:px-6 h-13 py-2.5 flex items-center gap-2 sm:gap-4"
        style={{ borderBottom: '1px solid var(--border)' }}
      >
        <button
          onClick={onBack}
          className="shrink-0 flex items-center gap-1.5 px-2 py-1.5 rounded-md text-[12.5px]"
          style={{ color: 'var(--muted)' }}
          onMouseEnter={(e) => (e.currentTarget.style.color = 'var(--fg)')}
          onMouseLeave={(e) => (e.currentTarget.style.color = 'var(--muted)')}
        >
          <IconBack className="w-3.5 h-3.5" />
          <span>Library</span>
        </button>
        <span className="hidden sm:block shrink-0 h-4 w-px" style={{ background: 'var(--border)' }} />
        <span
          className="hidden sm:inline font-serif text-[14px] tracking-tight truncate"
          style={{ color: 'var(--fg)' }}
          // The name the reader gave it, with the real filename on hover:
          // this view is about the file, so the filename stays reachable.
          title={paper.original_filename}
        >
          {displayTitle(paper)}
        </span>
        {paper.page_count && (
          <span className="hidden sm:inline shrink-0 text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
            {paper.page_count}p
          </span>
        )}

        {/*
          Prev/next, page input, zoom, "Read structured", and the user menu:
          more controls than a phone is wide. min-w-0 + overflow-x-auto turns
          the overflow into a swipe instead of a silent clip that leaves the
          rightmost buttons (usually "Read structured" and log-out) unreachable.
        */}
        <div className="ml-auto min-w-0 flex items-center gap-2 overflow-x-auto no-scrollbar hdr-scroll">
          <span className="sm:hidden font-serif text-[13px] truncate max-w-[80px]" style={{ color: 'var(--fg)' }}>
            {displayTitle(paper)}
          </span>
          <button
            onClick={() => goToPage(currentPage - 1)}
            disabled={currentPage <= 1}
            className="w-7 h-7 rounded flex items-center justify-center text-[14px]"
            style={{ color: currentPage <= 1 ? 'var(--bg-3)' : 'var(--muted)', border: '1px solid var(--border)' }}
          >
            ‹
          </button>
          <input
            dir="auto"
            value={pageInputValue}
            onChange={(e) => setPageInputValue(e.target.value)}
            onKeyDown={handlePageInput}
            onBlur={() => {
              const val = parseInt(pageInputValue, 10);
              if (!isNaN(val)) goToPage(val);
            }}
            className="w-8 text-center text-[12px] font-mono py-1 rounded"
            style={{ background: 'var(--bg-2)', border: '1px solid var(--border)', color: 'var(--fg)' }}
          />
          <span className="text-[12px] font-mono" style={{ color: 'var(--muted)' }}>
            / {numPages || paper.page_count || '?'}
          </span>
          <button
            onClick={() => goToPage(currentPage + 1)}
            disabled={currentPage >= numPages}
            className="w-7 h-7 rounded flex items-center justify-center text-[14px]"
            style={{ color: currentPage >= numPages ? 'var(--bg-3)' : 'var(--muted)', border: '1px solid var(--border)' }}
          >
            ›
          </button>

          <span className="mx-1 h-4 w-px" style={{ background: 'var(--border)' }} />

          {/* zoom */}
          <button
            onClick={zoomOut}
            className="w-7 h-7 rounded flex items-center justify-center text-[14px]"
            style={{ color: 'var(--muted)', border: '1px solid var(--border)' }}
          >
            −
          </button>
          <span className="text-[11px] font-mono w-10 text-center" style={{ color: 'var(--muted)' }}>
            {Math.round(scale * 100)}%
          </span>
          <button
            onClick={zoomIn}
            className="w-7 h-7 rounded flex items-center justify-center text-[14px]"
            style={{ color: 'var(--muted)', border: '1px solid var(--border)' }}
          >
            +
          </button>

          <span className="mx-1 h-4 w-px" style={{ background: 'var(--border)' }} />

          {/* Read structured */}
          <button
            onClick={() => onReadStructured(paper, currentPage)}
            className="text-[12.5px] px-3.5 py-1.5 rounded-md flex items-center gap-1.5"
            style={{ background: 'var(--accent)', color: 'var(--accent-fg)' }}
          >
            <span className="text-[11px]">☐</span> Read structured
          </button>
          <KeyboardButton />
          <span className="mx-1 h-4 w-px" style={{ background: 'var(--border)' }} />
          <UserMenuInline />
        </div>
      </header>

      {/* ── PDF content ── */}
      <div ref={contentRef} tabIndex={0} className="flex-1 overflow-auto flex justify-center" style={{ background: 'var(--bg-3)' }}>
        <div className="py-8">
          <Document
            file={pdfFile}
            onLoadSuccess={onDocumentLoadSuccess}
            loading={
              <div className="flex items-center justify-center h-96">
                <span className="text-[13px] font-mono" style={{ color: 'var(--muted)' }}>
                  Loading PDF…
                </span>
              </div>
            }
            error={
              <div className="flex items-center justify-center h-96">
                <span className="text-[13px] font-mono" style={{ color: 'var(--danger)' }}>
                  Failed to load PDF.
                </span>
              </div>
            }
          >
            <Page
              pageNumber={currentPage}
              scale={scale}
              className="shadow-lg"
            />
          </Document>
        </div>
      </div>

      {/* ── Bottom navigation bar ── */}
      <div
        className="shrink-0 px-6 py-2.5 flex items-center justify-center gap-3"
        style={{ borderTop: '1px solid var(--border)' }}
      >
        {/* page dots */}
        <div className="flex items-center gap-1.5">
          {Array.from({ length: Math.min(numPages, 12) }, (_, i) => (
            <button
              key={i}
              onClick={() => goToPage(i + 1)}
              className="w-2 h-2 rounded-full transition-colors"
              style={{
                background: i + 1 === currentPage ? 'var(--accent)' : 'var(--bg-3)',
              }}
            />
          ))}
          {numPages > 12 && (
            <span className="text-[10px] font-mono ml-1" style={{ color: 'var(--muted)' }}>
              +{numPages - 12} more
            </span>
          )}
        </div>
        <span className="mx-2 h-4 w-px" style={{ background: 'var(--border)' }} />
        <span className="text-[11px] font-mono" style={{ color: 'var(--muted)' }}>
          ← → navigate · + − zoom
        </span>
      </div>
    </div>
  );
}

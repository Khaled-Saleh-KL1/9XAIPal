interface Region { el: HTMLElement; placeholder: boolean }

let regions: Region[] = [];
let pending = false;
let scheduled = false;

function flush() {
  scheduled = false;
  if (!pending) return;
  const current = regions[regions.length - 1];
  // No region yet: keep the request, so the next one to register receives it.
  if (!current || !current.el.isConnected) return;
  current.el.focus({ preventScroll: true });
  pending = false;
}

function schedule() {
  if (scheduled) return;
  scheduled = true;
  requestAnimationFrame(flush);
}

export function registerMainRegion(el: HTMLElement, opts?: { placeholder?: boolean }): () => void {
  const region: Region = { el, placeholder: !!opts?.placeholder };
  el.setAttribute('data-screen-region', '');
  regions.push(region);
  if (pending) schedule();
  return () => {
    const i = regions.indexOf(region);
    if (i < 0) return;
    regions.splice(i, 1);
    if (region.placeholder && document.activeElement === el) {
      pending = true;
      schedule();
    }
  };
}

export function focusMain(): boolean {
  const current = regions[regions.length - 1];
  if (!current || !current.el.isConnected) return false;
  current.el.focus({ preventScroll: true });
  return true;
}

export function requestRouteFocus(): void {
  pending = true;
  schedule();
}

/** Mouse/touch users must not see the page jump to wherever focus lands; keyboard users follow focus. */
export function programmaticFocusOptions(): FocusOptions | undefined {
  return document.documentElement.dataset.modality === 'keyboard' ? undefined : { preventScroll: true };
}

export function neighbourFor(el: Element, itemSelector: string): HTMLElement | null {
  const all = Array.from(document.querySelectorAll<HTMLElement>(itemSelector)).filter(
    (n) => n !== el && !el.contains(n) && !n.contains(el),
  );
  const next = all.find((n) => el.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING);
  if (next) return next;
  const prev = all.filter((n) => el.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_PRECEDING);
  return prev[prev.length - 1] ?? null;
}

const FOCUSABLE = 'button:not([disabled]), a[href], input:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * Call before removing an item; call the result after. Focus then lands on the
 * first focusable thing in the neighbouring item, else on `fallback` (the main
 * region by default), so deleting never drops focus to <body>.
 */
export function focusAfterRemoval(
  from: Element | null,
  itemSelector: string,
  fallback: () => unknown = focusMain,
): () => void {
  const item = from?.closest(itemSelector) ?? null;
  const next = item ? neighbourFor(item, itemSelector) : null;
  return () => {
    requestAnimationFrame(() => {
      const target = next?.isConnected ? (next.matches(FOCUSABLE) ? next : next.querySelector<HTMLElement>(FOCUSABLE)) : null;
      // For mouse/touch the neighbour can be far off-screen; focusing it must not scroll the reader.
      if (target) target.focus(programmaticFocusOptions());
      else fallback();
    });
  };
}

/** Tests only. */
export function __resetFocus(): void {
  regions = [];
  pending = false;
  scheduled = false;
}

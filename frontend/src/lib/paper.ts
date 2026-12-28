/**
 * The tone under PDF pages, figures and raw snapshots in the light theme: sand
 * by default, or the original white. index.css reads it from
 * <html data-paper>; the choice is per browser and followed by its other tabs.
 */
const KEY = '9xaipal-paper';

export const isWhitePaper = () => document.documentElement.dataset.paper === 'white';

function apply(white: boolean): void {
  if (white) document.documentElement.dataset.paper = 'white';
  else delete document.documentElement.dataset.paper;
}

export function setWhitePaper(white: boolean): void {
  apply(white);
  // Storage can be blocked; the choice then lasts until the page is closed.
  try { localStorage.setItem(KEY, white ? 'white' : 'sand'); } catch { /* ignore */ }
}

export function initPaper(): void {
  try {
    apply(localStorage.getItem(KEY) === 'white');
  } catch { /* ignore */ }
  // Fires for changes made in other tabs. A null key is localStorage.clear().
  window.addEventListener('storage', (e) => {
    if (e.key === KEY || e.key === null) apply(e.newValue === 'white');
  });
}

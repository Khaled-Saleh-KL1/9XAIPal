/**
 * The tone under PDF pages, figures and raw snapshots in the light theme: sand
 * by default, or the original white. index.css reads it from
 * <html data-paper>; the choice is per browser.
 */
const KEY = '9xaipal-paper';

export const isWhitePaper = () => document.documentElement.dataset.paper === 'white';

export function setWhitePaper(white: boolean): void {
  if (white) document.documentElement.dataset.paper = 'white';
  else delete document.documentElement.dataset.paper;
  // Storage can be blocked; the choice then lasts until the page is closed.
  try { localStorage.setItem(KEY, white ? 'white' : 'sand'); } catch { /* ignore */ }
}

export function initPaper(): void {
  try {
    if (localStorage.getItem(KEY) === 'white') document.documentElement.dataset.paper = 'white';
  } catch { /* ignore */ }
}

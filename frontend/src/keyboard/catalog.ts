export type ScreenScope = 'landing' | 'auth' | 'waiting' | 'library' | 'reader' | 'book' | 'raw' | 'desk';
export type LayerScope = 'marginalia';
export type Scope = 'global' | ScreenScope | LayerScope;
export interface CatalogEntry {
  id: string;
  scope: Scope;
  kind: 'shortcut' | 'howto';
  /** A `KeyboardEvent.key` value, or the chord `held+key`. */
  key?: string;
  keys: string;
  description: string;
}

export const CATALOG = [
  { id: 'global.tab', scope: 'global', kind: 'howto', keys: 'Tab / Shift+Tab', description: 'Move between items' },
  { id: 'global.activate', scope: 'global', kind: 'howto', keys: 'Enter / Space', description: 'Press / open' },
  { id: 'global.arrows', scope: 'global', kind: 'howto', keys: 'Arrow keys', description: 'Move inside lists and menus (arrows follow the screen, also in Arabic text)' },
  { id: 'global.scroll', scope: 'global', kind: 'howto', keys: '↑ ↓ / PgUp PgDn / Space / Home End', description: 'Scroll the page or reading area' },
  { id: 'global.escape', scope: 'global', kind: 'howto', keys: 'Esc', description: 'Close / go back' },
  { id: 'global.guide', scope: 'global', kind: 'shortcut', key: '?', keys: '?', description: 'Open this guide' },
  { id: 'library.open', scope: 'library', kind: 'howto', keys: 'Enter', description: 'Open the focused paper (card or list row)' },
  { id: 'library.actions', scope: 'library', kind: 'howto', keys: 'Tab', description: "Reach a paper's buttons: rename, move to a shelf, delete" },
  { id: 'reader.ask', scope: 'reader', kind: 'shortcut', key: 'a', keys: 'A', description: 'Ask the AI about the selection or this spot' },
  { id: 'reader.note', scope: 'reader', kind: 'shortcut', key: 'n', keys: 'N', description: 'Add your own note' },
  { id: 'reader.bookmark', scope: 'reader', kind: 'shortcut', key: 'b', keys: 'B', description: 'Bookmark this spot' },
  { id: 'reader.contents', scope: 'reader', kind: 'shortcut', key: 'i', keys: 'I', description: 'Show or hide contents, bookmarks and notes' },
  { id: 'reader.desk', scope: 'reader', kind: 'shortcut', key: 'p', keys: 'P', description: 'Open the desk' },
  { id: 'reader.cancel', scope: 'reader', kind: 'shortcut', key: 'Escape', keys: 'Esc', description: 'Close the note or question you are writing' },
  { id: 'reader.reveal', scope: 'reader', kind: 'shortcut', key: 'ArrowRight', keys: '→', description: 'Reveal the next step' },
  { id: 'reader.stack', scope: 'reader', kind: 'howto', keys: 'M, arrows, Enter', description: "Stack note cards: focus a card's grip, press M, pick a card with the arrows, Enter to drop, Esc to cancel" },
  { id: 'marginalia.close', scope: 'marginalia', kind: 'shortcut', key: 'i', keys: 'I', description: 'Close this panel' },
  { id: 'book.reveal', scope: 'book', kind: 'shortcut', key: 'd+ArrowDown', keys: 'Hold D + ↓', description: 'Reveal the next part' },
  { id: 'book.threadUp', scope: 'book', kind: 'shortcut', key: 'Escape', keys: 'Esc', description: 'Go up one sub-thread level' },
  { id: 'book.resize', scope: 'book', kind: 'howto', keys: '← → (Shift = bigger), Home / End', description: 'Resize the chat panel from the divider' },
  { id: 'book.notes', scope: 'book', kind: 'howto', keys: 'M, arrows, Enter', description: 'Move a margin note: focus its icon, press M, move with the arrows (Shift = bigger steps), Enter to drop (drop on another note to stack), Esc to cancel' },
  { id: 'raw.pages', scope: 'raw', kind: 'howto', keys: 'PgUp / PgDn', description: 'Previous / next page (PDF files)' },
  { id: 'raw.frame', scope: 'raw', kind: 'howto', keys: 'Shift+Tab', description: 'Leave the page area of a web page (? and Esc also work inside it)' },
  { id: 'desk.edit', scope: 'desk', kind: 'howto', keys: 'Enter', description: 'Edit the focused sticky note (Esc cancels the changes, Ctrl+Enter saves)' },
  { id: 'desk.move', scope: 'desk', kind: 'howto', keys: 'M, arrows, Enter', description: 'Move a sticky note: select it, press M, use arrows, Enter to drop (it springs back, like dragging)' },
] as const satisfies readonly CatalogEntry[];

export type ShortcutId = Extract<(typeof CATALOG)[number], { kind: 'shortcut' }>['id'];

export const SCOPE_LABELS: Record<Scope, string> = {
  global: 'Everywhere',
  landing: 'On the home page',
  auth: 'On the sign-in pages',
  waiting: 'In the waiting room',
  library: 'In the library',
  reader: 'In the reader',
  book: 'In the book reader',
  raw: 'In the original file view',
  desk: 'On the desk',
  marginalia: 'In the contents panel',
};

export function catalogEntry(id: string): CatalogEntry | undefined {
  return (CATALOG as readonly CatalogEntry[]).find((e) => e.id === id);
}

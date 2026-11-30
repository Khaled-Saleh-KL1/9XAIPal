import { describe, expect, it } from 'vitest';
import { CATALOG, SCOPE_LABELS, catalogEntry } from './catalog';

describe('catalog', () => {
  it('ids are unique and every shortcut entry has a key', () => {
    const ids = CATALOG.map((e) => e.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const e of CATALOG as readonly { id: string; kind: string; key?: string }[]) {
      if (e.kind === 'shortcut') expect(e.key, e.id).toBeTruthy();
    }
    expect(catalogEntry('reader.ask')?.key).toBe('a');
    expect(catalogEntry('nope')).toBeUndefined();
  });

  it('every useShortcut call in src uses a catalog shortcut id', () => {
    const files = import.meta.glob('../**/*.{ts,tsx}', { query: '?raw', import: 'default', eager: true }) as Record<string, string>;
    const shortcutIds = new Set(CATALOG.filter((e) => e.kind === 'shortcut').map((e) => e.id as string));
    const bad: string[] = [];
    for (const [file, src] of Object.entries(files)) {
      if (file.endsWith('.test.ts') || file.endsWith('.test.tsx')) continue;
      for (const m of src.matchAll(/useShortcut\(\s*'([^']+)'/g)) {
        if (!shortcutIds.has(m[1])) bad.push(`${file}: ${m[1]}`);
      }
    }
    expect(bad).toEqual([]);
  });

  it('every scope has a label', () => {
    const scopes = new Set(CATALOG.map((e) => e.scope));
    for (const s of scopes) expect(SCOPE_LABELS[s], s).toBeTruthy();
    expect(Object.keys(SCOPE_LABELS)).toHaveLength(10);
  });

  it('guide copy matches what the app does', () => {
    expect(catalogEntry('raw.pages')?.description).toBe('Previous / next page (PDF files)');
    expect(catalogEntry('raw.frame')?.description).toBe('Leave the page area of a web page (? and Esc also work inside it)');
    expect(catalogEntry('desk.edit')?.description).toBe('Edit the focused sticky note (Esc cancels the changes, Ctrl+Enter saves)');
    expect(catalogEntry('desk.move')?.description).toBe('Move a sticky note: select it, press M, use arrows, Enter to drop (it springs back, like dragging)');
  });
});

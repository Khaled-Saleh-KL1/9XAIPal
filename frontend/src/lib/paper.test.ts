import { expect, it } from 'vitest';
import css from '../index.css?raw';
import { initPaper } from './paper';

const storage = (key: string | null, newValue: string | null) =>
  window.dispatchEvent(new StorageEvent('storage', { key, newValue }));

it('follows a paper choice made in another tab', () => {
  initPaper();
  storage('9xaipal-paper', 'white');
  expect(document.documentElement.dataset.paper).toBe('white');
  storage('something-else', 'x');
  expect(document.documentElement.dataset.paper).toBe('white');
  storage('9xaipal-paper', 'sand');
  expect(document.documentElement.dataset.paper).toBeUndefined();
  storage('9xaipal-paper', 'white');
  storage(null, null);
  expect(document.documentElement.dataset.paper).toBeUndefined();
});

it('turns the paper blend off in forced colours', () => {
  expect(css).toMatch(/@media \(forced-colors: active\) \{\s*:root \{ --paper-blend: normal; \}/);
});

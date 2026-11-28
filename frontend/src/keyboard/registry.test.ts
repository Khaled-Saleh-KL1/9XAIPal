import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  __resetRegistry, layerDepth, normalizeKey, pushLayer, registerShortcut, registeredIds, setScreen, getScreen,
} from './registry';

function keyDown(target: Element, init: KeyboardEventInit): KeyboardEvent {
  const e = new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init });
  target.dispatchEvent(e);
  return e;
}
const keyUp = (target: Element, init: KeyboardEventInit) =>
  target.dispatchEvent(new KeyboardEvent('keyup', { bubbles: true, cancelable: true, ...init }));

afterEach(() => {
  __resetRegistry();
  document.body.innerHTML = '';
});

describe('non-Latin layouts', () => {
  it('Arabic Shift+/ (؟) opens the guide', () => {
    const spy = vi.fn();
    registerShortcut('global.guide', spy);
    keyDown(document.body, { key: '؟', code: 'Slash', shiftKey: true });
    expect(spy).toHaveBeenCalledOnce();
  });

  it('a multi-character key (the لا ligature) falls back to the physical letter', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.bookmark', spy);
    keyDown(document.body, { key: 'لا', code: 'KeyB' });
    expect(spy).toHaveBeenCalledOnce();
  });

  it('Unidentified falls back to the physical letter', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.bookmark', spy);
    keyDown(document.body, { key: 'Unidentified', code: 'KeyB' });
    expect(spy).toHaveBeenCalledOnce();
  });

  it('a dead key does not become a letter', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    keyDown(document.body, { key: 'Dead', code: 'KeyA' });
    expect(spy).not.toHaveBeenCalled();
  });

  it('normalizeKey keeps ASCII keys, including punctuation on KeyM', () => {
    expect(normalizeKey({ key: ',', code: 'KeyM' })).toBe(',');
    expect(normalizeKey({ key: 'ي', code: 'KeyM' })).toBe('m');
  });
});

describe('registry', () => {
  it('runs a screen shortcut for its key and prevents default', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    const e = keyDown(document.body, { key: 'a' });
    expect(spy).toHaveBeenCalledOnce();
    expect(e.defaultPrevented).toBe(true);
  });

  it('ignores bare keys while typing in input, textarea, select and contenteditable', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    const ce = document.createElement('div');
    Object.defineProperty(ce, 'isContentEditable', { value: true });
    const els = [document.createElement('input'), document.createElement('textarea'), document.createElement('select'), ce];
    els.forEach((el) => document.body.appendChild(el));
    els.forEach((el) => keyDown(el, { key: 'a' }));
    expect(spy).not.toHaveBeenCalled();
  });

  it('Escape while typing still reaches the top layer', () => {
    const onEscape = vi.fn();
    pushLayer({ onEscape });
    const ta = document.createElement('textarea');
    document.body.appendChild(ta);
    keyDown(ta, { key: 'Escape' });
    expect(onEscape).toHaveBeenCalledOnce();
  });

  it('ignores events already defaultPrevented by a focused widget', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    const btn = document.createElement('button');
    btn.addEventListener('keydown', (ev) => ev.preventDefault());
    document.body.appendChild(btn);
    keyDown(btn, { key: 'a' });
    expect(spy).not.toHaveBeenCalled();
  });

  it('ignores ctrl/meta/alt combinations and IME composition', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    keyDown(document.body, { key: 'a', ctrlKey: true });
    keyDown(document.body, { key: 'a', metaKey: true });
    keyDown(document.body, { key: 'a', altKey: true });
    keyDown(document.body, { key: 'a', isComposing: true });
    expect(spy).not.toHaveBeenCalled();
  });

  it('suppresses screen and global shortcuts while a layer is open; layer-scoped ones run', () => {
    setScreen('reader');
    const guide = vi.fn();
    const ask = vi.fn();
    const close = vi.fn();
    registerShortcut('global.guide', guide);
    registerShortcut('reader.ask', ask);
    registerShortcut('marginalia.close', close);
    pushLayer({ onEscape: () => {}, scope: 'marginalia' });
    keyDown(document.body, { key: '?' });
    keyDown(document.body, { key: 'a' });
    expect(guide).not.toHaveBeenCalled();
    expect(ask).not.toHaveBeenCalled();
    keyDown(document.body, { key: 'i' });
    expect(close).toHaveBeenCalledOnce();
  });

  it('Escape closes only the most recently pushed layer', () => {
    const first = vi.fn();
    const second = vi.fn();
    pushLayer({ onEscape: first });
    const pop = pushLayer({ onEscape: second });
    keyDown(document.body, { key: 'Escape' });
    expect(second).toHaveBeenCalledOnce();
    expect(first).not.toHaveBeenCalled();
    pop();
    keyDown(document.body, { key: 'Escape' });
    expect(first).toHaveBeenCalledOnce();
    expect(layerDepth()).toBe(1);
  });

  it('popping a layer restores screen shortcuts', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    const pop = pushLayer({ onEscape: () => {} });
    keyDown(document.body, { key: 'a' });
    expect(spy).not.toHaveBeenCalled();
    pop();
    keyDown(document.body, { key: 'a' });
    expect(spy).toHaveBeenCalledOnce();
  });

  it('only the current screen and global shortcuts run; screen beats global', () => {
    const ask = vi.fn();
    const bookEsc = vi.fn();
    registerShortcut('reader.ask', ask);
    registerShortcut('book.threadUp', bookEsc);
    setScreen('book');
    keyDown(document.body, { key: 'a' });
    expect(ask).not.toHaveBeenCalled();
    keyDown(document.body, { key: 'Escape' });
    expect(bookEsc).toHaveBeenCalledOnce();
    expect(registeredIds('reader')).toEqual(['reader.ask']);
    expect(getScreen()).toBe('book');
  });

  it('a handler returning false lets the next candidate run and leaves defaultPrevented false', () => {
    setScreen('reader');
    const older = vi.fn();
    registerShortcut('reader.ask', older);
    const newer = vi.fn(() => false as const);
    registerShortcut('reader.ask', newer);
    const e = keyDown(document.body, { key: 'a' });
    expect(newer).toHaveBeenCalledOnce();
    expect(older).toHaveBeenCalledOnce();
    expect(e.defaultPrevented).toBe(true);

    const only = vi.fn(() => false as const);
    registerShortcut('reader.note', only);
    const e2 = keyDown(document.body, { key: 'n' });
    expect(only).toHaveBeenCalledOnce();
    expect(e2.defaultPrevented).toBe(false);
  });

  it('d+ArrowDown fires only while d is held; keyup and window blur clear it; d typed in a field does not count', () => {
    setScreen('book');
    const spy = vi.fn();
    registerShortcut('book.reveal', spy);
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).not.toHaveBeenCalled();

    keyDown(document.body, { key: 'd' });
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).toHaveBeenCalledTimes(1);

    keyUp(document.body, { key: 'd' });
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).toHaveBeenCalledTimes(1);

    keyDown(document.body, { key: 'd' });
    window.dispatchEvent(new Event('blur'));
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).toHaveBeenCalledTimes(1);

    const input = document.createElement('input');
    document.body.appendChild(input);
    keyDown(input, { key: 'd' });
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('d held on a non-Latin layout is tracked and released via event.code', () => {
    setScreen('book');
    const spy = vi.fn();
    registerShortcut('book.reveal', spy);
    keyDown(document.body, { key: 'ي', code: 'KeyD' });
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).toHaveBeenCalledTimes(1);
    keyUp(document.body, { key: 'ي', code: 'KeyD' });
    keyDown(document.body, { key: 'ArrowDown' });
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it('letter shortcuts work on a non-Latin layout via event.code', () => {
    setScreen('reader');
    const spy = vi.fn();
    registerShortcut('reader.ask', spy);
    keyDown(document.body, { key: 'ش', code: 'KeyA' });
    expect(spy).toHaveBeenCalledOnce();
  });

  it('registerShortcut throws for an unknown id; the unregister function removes it', () => {
    expect(() => registerShortcut('nope.x' as never, () => {})).toThrow('Unknown shortcut: nope.x');
    setScreen('reader');
    const spy = vi.fn();
    const off = registerShortcut('reader.ask', spy);
    off();
    keyDown(document.body, { key: 'a' });
    expect(spy).not.toHaveBeenCalled();
  });

  it('setScreen release only clears if still current', () => {
    const offReader = setScreen('reader');
    setScreen('book');
    offReader();
    expect(getScreen()).toBe('book');
  });
});

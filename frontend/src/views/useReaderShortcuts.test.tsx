import { render } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useLayer } from '../keyboard/hooks';
import { __resetRegistry, setScreen } from '../keyboard/registry';
import { useReaderShortcuts, type ReaderShortcutActions } from './useReaderShortcuts';

afterEach(__resetRegistry);

function makeActions(over: Partial<ReaderShortcutActions> = {}) {
  return {
    ask: vi.fn(),
    note: vi.fn(),
    bookmark: vi.fn(),
    toggleContents: vi.fn(),
    openDesk: vi.fn(),
    cancel: vi.fn(),
    revealNext: null,
    ...over,
  } as ReaderShortcutActions & Record<string, ReturnType<typeof vi.fn>>;
}

function Harness({ actions, layer }: { actions: ReaderShortcutActions; layer?: () => void }) {
  useReaderShortcuts(actions);
  useLayer(!!layer, layer ?? (() => {}));
  return <textarea data-testid="ta" />;
}

function press(key: string, target: EventTarget = window) {
  const code = key.length === 1 ? `Key${key.toUpperCase()}` : key;
  target.dispatchEvent(new KeyboardEvent('keydown', { key, code, bubbles: true, cancelable: true }));
}

describe('useReaderShortcuts', () => {
  it('a, n, b, i, p and Escape call their actions on the reader screen', () => {
    setScreen('reader');
    const a = makeActions();
    render(<Harness actions={a} />);
    for (const k of ['a', 'n', 'b', 'i', 'p', 'Escape']) press(k);
    expect(a.ask).toHaveBeenCalledOnce();
    expect(a.note).toHaveBeenCalledOnce();
    expect(a.bookmark).toHaveBeenCalledOnce();
    expect(a.toggleContents).toHaveBeenCalledOnce();
    expect(a.openDesk).toHaveBeenCalledOnce();
    expect(a.cancel).toHaveBeenCalledOnce();
  });

  it('letters do nothing while typing in a textarea; Escape still cancels', () => {
    setScreen('reader');
    const a = makeActions();
    const { getByTestId } = render(<Harness actions={a} />);
    const ta = getByTestId('ta');
    ta.focus();
    press('a', ta);
    press('i', ta);
    expect(a.ask).not.toHaveBeenCalled();
    expect(a.toggleContents).not.toHaveBeenCalled();
    press('Escape', ta);
    expect(a.cancel).toHaveBeenCalledOnce();
  });

  it('nothing fires while a layer is open; Escape closes the layer instead of cancelling', () => {
    setScreen('reader');
    const a = makeActions();
    const onLayerEscape = vi.fn();
    render(<Harness actions={a} layer={onLayerEscape} />);
    press('a');
    press('i');
    press('Escape');
    expect(a.ask).not.toHaveBeenCalled();
    expect(a.toggleContents).not.toHaveBeenCalled();
    expect(a.cancel).not.toHaveBeenCalled();
    expect(onLayerEscape).toHaveBeenCalledOnce();
  });

  it('ArrowRight reveals only while stepping, and not when a focused widget prevented it', () => {
    setScreen('reader');
    const reveal = vi.fn();
    const { rerender, getByTestId } = render(<Harness actions={makeActions()} />);
    press('ArrowRight');
    expect(reveal).not.toHaveBeenCalled();

    rerender(<Harness actions={makeActions({ revealNext: reveal })} />);
    press('ArrowRight');
    expect(reveal).toHaveBeenCalledOnce();

    const widget = getByTestId('ta').parentElement ?? document.body;
    const btn = document.createElement('button');
    btn.addEventListener('keydown', (e) => e.preventDefault());
    widget.appendChild(btn);
    press('ArrowRight', btn);
    expect(reveal).toHaveBeenCalledOnce();
  });

  it('Escape in a field that handles Escape itself (and prevents it) does not cancel', () => {
    setScreen('reader');
    const a = makeActions();
    const { getByTestId } = render(<Harness actions={a} />);
    const ta = getByTestId('ta');
    ta.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') e.preventDefault();
    });
    ta.focus();
    press('Escape', ta);
    expect(a.cancel).not.toHaveBeenCalled();
  });
});

import { act, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useRegistryVersion, useLayer, useShortcut } from './hooks';
import { __resetRegistry, layerDepth, pushLayer, registeredIds, setScreen } from './registry';

afterEach(__resetRegistry);

function Shortcut({ handler, enabled }: { handler: () => void; enabled?: boolean }) {
  useShortcut('reader.ask', handler, enabled);
  return null;
}

function Layer({ active, onEscape }: { active: boolean; onEscape: () => void }) {
  useLayer(active, onEscape);
  return null;
}

function press(key: string) {
  window.dispatchEvent(new KeyboardEvent('keydown', { key, code: key.length === 1 ? `Key${key.toUpperCase()}` : key, bubbles: true, cancelable: true }));
}

describe('useShortcut', () => {
  it('registers on mount and unregisters on unmount', () => {
    const { unmount } = render(<Shortcut handler={() => {}} />);
    expect(registeredIds('reader')).toContain('reader.ask');
    unmount();
    expect(registeredIds('reader')).not.toContain('reader.ask');
  });

  it('calls the latest handler without re-registering', () => {
    const first = vi.fn();
    const second = vi.fn();
    setScreen('reader');
    const { rerender } = render(<Shortcut handler={first} />);
    rerender(<Shortcut handler={second} />);
    expect(registeredIds('reader').filter((id) => id === 'reader.ask')).toHaveLength(1);
    press('a');
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledOnce();
  });

  it('registers nothing when enabled is false', () => {
    render(<Shortcut handler={() => {}} enabled={false} />);
    expect(registeredIds('reader')).not.toContain('reader.ask');
  });
});

describe('useLayer', () => {
  it('pushes while active and pops when deactivated and when unmounted while active', () => {
    const { rerender, unmount } = render(<Layer active onEscape={() => {}} />);
    expect(layerDepth()).toBe(1);
    rerender(<Layer active={false} onEscape={() => {}} />);
    expect(layerDepth()).toBe(0);
    rerender(<Layer active onEscape={() => {}} />);
    expect(layerDepth()).toBe(1);
    unmount();
    expect(layerDepth()).toBe(0);
  });

  it('keeps its stack position across re-renders', () => {
    const lower = vi.fn();
    const upper = vi.fn();
    const { rerender } = render(<Layer active onEscape={lower} />);
    const pop = pushLayer({ onEscape: upper });
    rerender(<Layer active onEscape={lower} />);
    expect(layerDepth()).toBe(2);
    press('Escape');
    expect(upper).toHaveBeenCalledOnce();
    expect(lower).not.toHaveBeenCalled();
    pop();
  });
});

describe('useRegistryVersion', () => {
  it('re-renders when the registry changes', () => {
    function Probe() {
      return <span data-testid="v">{useRegistryVersion()}</span>;
    }
    render(<Probe />);
    const before = screen.getByTestId('v').textContent;
    let pop = () => {};
    act(() => { pop = pushLayer({ onEscape: () => {} }); });
    expect(screen.getByTestId('v').textContent).not.toBe(before);
    act(pop);
  });
});

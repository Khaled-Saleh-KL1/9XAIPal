import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { usePickup, type PickupHandlers } from './usePickup';
import { __resetRegistry, pushLayer } from './registry';

function Grip({ h, extra }: { h: Omit<PickupHandlers, 'extraPickUpKeys'>; extra?: string[] }) {
  const p = usePickup({ ...h, extraPickUpKeys: extra });
  return (
    <div>
      <button data-testid="grip" data-active={String(p.active)} onKeyDown={p.onKeyDown} onBlur={p.onBlur}>
        grip
      </button>
      <input data-testid="field" onKeyDown={p.onKeyDown} />
    </div>
  );
}

function setup(extra?: string[]) {
  const h = { onPickUp: vi.fn(), onMove: vi.fn(), onDrop: vi.fn(), onCancel: vi.fn() };
  render(<Grip h={h} extra={extra} />);
  const grip = screen.getByTestId('grip');
  grip.focus();
  return { h, grip };
}

describe('usePickup', () => {
  beforeEach(() => __resetRegistry());
  afterEach(cleanup);

  it('M picks up, arrows move (Shift = big), Enter drops', () => {
    const { h, grip } = setup();
    expect(fireEvent.keyDown(grip, { key: 'm' })).toBe(false);
    expect(h.onPickUp).toHaveBeenCalledTimes(1);
    expect(grip.dataset.active).toBe('true');
    expect(fireEvent.keyDown(grip, { key: 'ArrowLeft' })).toBe(false);
    fireEvent.keyDown(grip, { key: 'ArrowDown', shiftKey: true });
    expect(h.onMove).toHaveBeenNthCalledWith(1, 'left', false);
    expect(h.onMove).toHaveBeenNthCalledWith(2, 'down', true);
    expect(fireEvent.keyDown(grip, { key: 'Enter' })).toBe(false);
    expect(h.onDrop).toHaveBeenCalledTimes(1);
    expect(grip.dataset.active).toBe('false');
    fireEvent.keyDown(grip, { key: 'ArrowRight' });
    expect(h.onMove).toHaveBeenCalledTimes(2);
  });

  it('does not pick up on the comma key of a layout that puts it on KeyM (AZERTY)', () => {
    const { h, grip } = setup();
    fireEvent.keyDown(grip, { key: ',', code: 'KeyM' });
    expect(h.onPickUp).not.toHaveBeenCalled();
  });

  it('works when the layout gives a non-Latin key with code KeyM', () => {
    const { h, grip } = setup();
    fireEvent.keyDown(grip, { key: 'ئ', code: 'KeyM' });
    expect(h.onPickUp).toHaveBeenCalledTimes(1);
    expect(grip.dataset.active).toBe('true');
  });

  it('extraPickUpKeys also pick up; modifiers do not', () => {
    const { h, grip } = setup(['Enter', ' ']);
    fireEvent.keyDown(grip, { key: 'm', ctrlKey: true });
    fireEvent.keyDown(grip, { key: 'm', metaKey: true });
    fireEvent.keyDown(grip, { key: 'm', altKey: true });
    expect(h.onPickUp).not.toHaveBeenCalled();
    fireEvent.keyDown(grip, { key: ' ' });
    expect(h.onPickUp).toHaveBeenCalledTimes(1);
    expect(grip.dataset.active).toBe('true');
  });

  it('Escape cancels and never reaches an open layer', () => {
    const onEscape = vi.fn();
    const release = pushLayer({ onEscape });
    const { h, grip } = setup();
    fireEvent.keyDown(grip, { key: 'm' });
    fireEvent.keyDown(grip, { key: 'Escape' });
    expect(h.onCancel).toHaveBeenCalledTimes(1);
    expect(onEscape).not.toHaveBeenCalled();
    expect(grip.dataset.active).toBe('false');
    release();
  });

  it('Tab or blur while picked up cancels, once', () => {
    const { h, grip } = setup();
    fireEvent.keyDown(grip, { key: 'm' });
    expect(fireEvent.keyDown(grip, { key: 'Tab' })).toBe(true);
    expect(h.onCancel).toHaveBeenCalledTimes(1);
    fireEvent.blur(grip);
    expect(h.onCancel).toHaveBeenCalledTimes(1);
    expect(grip.dataset.active).toBe('false');

    fireEvent.keyDown(grip, { key: 'm' });
    fireEvent.blur(grip);
    expect(h.onCancel).toHaveBeenCalledTimes(2);
    expect(grip.dataset.active).toBe('false');
    fireEvent.blur(grip);
    expect(h.onCancel).toHaveBeenCalledTimes(2);
  });

  it('M while typing in a field does nothing; arrows before pick-up are not intercepted', () => {
    const { h, grip } = setup();
    const field = screen.getByTestId('field');
    expect(fireEvent.keyDown(field, { key: 'm' })).toBe(true);
    expect(h.onPickUp).not.toHaveBeenCalled();
    expect(fireEvent.keyDown(grip, { key: 'ArrowLeft' })).toBe(true);
    expect(fireEvent.keyDown(grip, { key: 'Enter' })).toBe(true);
    expect(fireEvent.keyDown(grip, { key: 'Escape' })).toBe(true);
    expect(h.onMove).not.toHaveBeenCalled();
    expect(h.onDrop).not.toHaveBeenCalled();
    expect(h.onCancel).not.toHaveBeenCalled();
  });
});

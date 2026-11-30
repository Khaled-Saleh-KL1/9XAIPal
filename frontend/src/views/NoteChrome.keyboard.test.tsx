import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { CardGrip, useCardDrag, type CardDrag } from './NoteChrome';
import { __resetRegistry, handleKeydown, layerDepth, pushLayer } from '../keyboard/registry';

function Zone({ drag }: { drag: CardDrag }) {
  const { zoneProps, gripProps, isDropTarget } = useCardDrag(drag);
  return (
    <article {...zoneProps} data-testid={`zone-${drag.id}`} className={isDropTarget ? 'is-drop-target' : ''}>
      <CardGrip {...gripProps} />
    </article>
  );
}

function setup() {
  Element.prototype.scrollIntoView = vi.fn(); // jsdom has none
  document.elementFromPoint = vi.fn(() => null);
  const spies = { onStart: vi.fn(), onHover: vi.fn(), onEnd: vi.fn(), onDrop: vi.fn() };
  const ids: [string, 'ai' | 'personal'][] = [['a', 'ai'], ['b', 'ai'], ['c', 'personal']];
  render(
    <div>
      {ids.map(([id, kind]) => (
        <Zone key={id} drag={{ id, kind, activeId: null, hoverId: null, ...spies }} />
      ))}
    </div>,
  );
  const grips = screen.getAllByRole('button', { name: 'Move this card (M)' });
  return { spies, grips };
}

afterEach(() => { cleanup(); __resetRegistry(); });

describe('keyboard card stacking', () => {
  it('the grip is focusable; Enter picks up, ArrowDown targets the next card, Enter stacks onto it', () => {
    const { spies, grips } = setup();
    grips[0].focus();
    fireEvent.keyDown(grips[0], { key: 'Enter' });
    expect(spies.onStart).toHaveBeenCalledWith('a', 'ai');
    fireEvent.keyDown(grips[0], { key: 'ArrowDown' });
    expect(spies.onHover).toHaveBeenLastCalledWith('b');
    fireEvent.keyDown(grips[0], { key: 'Enter' });
    expect(spies.onDrop).toHaveBeenCalledWith('b', 'ai');
    expect(spies.onEnd).toHaveBeenCalledTimes(1);
  });

  it('Escape cancels: onHover(null) and onEnd, no onDrop', () => {
    const { spies, grips } = setup();
    grips[0].focus();
    fireEvent.keyDown(grips[0], { key: 'm' });
    fireEvent.keyDown(grips[0], { key: 'ArrowDown' });
    fireEvent.keyDown(grips[0], { key: 'Escape' });
    expect(spies.onHover).toHaveBeenLastCalledWith(null);
    expect(spies.onEnd).toHaveBeenCalledTimes(1);
    expect(spies.onDrop).not.toHaveBeenCalled();
  });

  it('Tab away while picked up cancels', () => {
    const { spies, grips } = setup();
    grips[0].focus();
    fireEvent.keyDown(grips[0], { key: 'm' });
    fireEvent.keyDown(grips[0], { key: 'Tab' });
    expect(spies.onEnd).toHaveBeenCalledTimes(1);
    expect(spies.onDrop).not.toHaveBeenCalled();
  });

  it('Escape during a pointer drag cancels only the drag', () => {
    const { spies, grips } = setup();
    const other = vi.fn();
    pushLayer({ onEscape: other });
    const g = grips[0];
    g.setPointerCapture = vi.fn();
    fireEvent.pointerDown(g, { clientX: 0, clientY: 0, pointerId: 1, pointerType: 'touch' });
    fireEvent.pointerMove(g, { clientX: 40, clientY: 0, pointerId: 1, pointerType: 'touch' });
    expect(spies.onStart).toHaveBeenCalledWith('a', 'ai');
    const ev = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    handleKeydown(ev);
    expect(spies.onEnd).toHaveBeenCalledTimes(1);
    expect(spies.onDrop).not.toHaveBeenCalled();
    expect(other).not.toHaveBeenCalled();
  });

  it('a second pointer-down during a drag (multi-touch) does not leak the pushed layer', () => {
    const { spies, grips } = setup();
    const g = grips[0];
    g.setPointerCapture = vi.fn();
    fireEvent.pointerDown(g, { clientX: 0, clientY: 0, pointerId: 1, pointerType: 'touch' });
    fireEvent.pointerMove(g, { clientX: 40, clientY: 0, pointerId: 1, pointerType: 'touch' });
    expect(layerDepth()).toBe(1);
    fireEvent.pointerDown(g, { clientX: 5, clientY: 5, pointerId: 2, pointerType: 'touch' });
    expect(layerDepth()).toBe(0);
    expect(spies.onEnd).toHaveBeenCalledTimes(1);
    fireEvent.pointerUp(g, { pointerId: 2, pointerType: 'touch' });
    expect(layerDepth()).toBe(0);
  });
});

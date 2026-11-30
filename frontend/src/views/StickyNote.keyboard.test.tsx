import { useState } from 'react';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Sticky } from '../api';
import { MotionRoot } from '../motion';
import { __resetRegistry, pushLayer } from '../keyboard/registry';

// jsdom does not paint motion-value transforms, so read the note's x/y values off the wrapper's props.
const seen = vi.hoisted(() => ({ styles: [] as Array<{ x: { get(): number }; y: { get(): number } }> }));
vi.mock('motion/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('motion/react')>();
  const React = await import('react');
  const Spy = React.forwardRef<HTMLDivElement, Record<string, any>>((props, ref) => {
    if (props['data-testid'] === 'sticky-motion-wrapper') {
      const i = props['data-motion-key'] === 'a' ? 0 : 1;
      seen.styles[i] = props.style;
    }
    return React.createElement(actual.m.div, { ...props, ref });
  });
  return {
    ...actual,
    m: new Proxy(actual.m, { get: (t, k, r) => (k === 'div' ? Spy : Reflect.get(t, k, r)) }),
  };
});

import { StickyNote } from './StickyNote';

const note = (id: string, body: string): Sticky => ({
  id, body, color: 'yellow', pinned: false, board: 'chat', scope: 's', origin: 'user',
  author_model: null, created_at: '', updated_at: '',
} as unknown as Sticky);

const later = (ms = 60) => act(() => new Promise<void>((r) => setTimeout(r, ms)));

function Wall({ onSave = vi.fn() }: { onSave?: (p: unknown) => void }) {
  const [rows, setRows] = useState([note('a', 'first'), note('b', 'second')]);
  return (
    <MotionRoot>
      {rows.map((n) => (
        <StickyNote
          key={n.id}
          note={n}
          onSave={onSave}
          onDelete={() => setRows((r) => r.filter((x) => x.id !== n.id))}
        />
      ))}
    </MotionRoot>
  );
}

const bodies = () => Array.from(document.querySelectorAll<HTMLElement>('.sticky-body'));

describe('StickyNote keyboard', () => {
  beforeEach(() => __resetRegistry());
  afterEach(cleanup);

  it('Enter on the note body starts editing with the textarea focused', () => {
    render(<Wall />);
    const body = bodies()[0];
    body.focus();
    fireEvent.keyDown(body, { key: 'Enter' });
    expect(document.activeElement).toBe(document.querySelector('textarea.sticky-input'));
  });

  it('Escape cancels editing, keeps the old text, returns focus to the body, and does not close an enclosing layer', async () => {
    const close = vi.fn();
    pushLayer({ onEscape: close });
    render(<Wall />);
    const body = bodies()[0];
    fireEvent.keyDown(body, { key: 'Enter' });
    const ta = document.querySelector('textarea.sticky-input') as HTMLTextAreaElement;
    fireEvent.change(ta, { target: { value: 'changed' } });
    const notPrevented = fireEvent.keyDown(ta, { key: 'Escape' });
    expect(notPrevented).toBe(false);
    expect(document.querySelector('textarea')).toBeNull();
    await later();
    expect(close).not.toHaveBeenCalled();
    expect(bodies()[0].textContent).toContain('first');
    expect(document.activeElement).toBe(bodies()[0]);
  });

  it('Ctrl+Enter saves and returns focus to the body', async () => {
    const onSave = vi.fn();
    render(<Wall onSave={onSave} />);
    fireEvent.keyDown(bodies()[0], { key: 'Enter' });
    const ta = document.querySelector('textarea.sticky-input') as HTMLTextAreaElement;
    fireEvent.change(ta, { target: { value: 'changed' } });
    fireEvent.keyDown(ta, { key: 'Enter', ctrlKey: true });
    await later();
    expect(onSave).toHaveBeenCalledWith({ body: 'changed' });
    expect(document.activeElement).toBe(bodies()[0]);
  });

  it('Space while the note is lifted does not open the editor', () => {
    render(<Wall />);
    const body = bodies()[0];
    body.focus();
    fireEvent.keyDown(body, { key: 'm' });
    fireEvent.keyDown(body, { key: ' ' });
    expect(document.querySelector('textarea')).toBeNull();
    expect(body.closest('.sticky')!.classList.contains('is-lifted')).toBe(true);
  });

  it('M on a focused link inside the note body does not lift the note', () => {
    render(<Wall />);
    const body = bodies()[0];
    const link = document.createElement('a');
    link.href = '#x';
    link.textContent = 'link';
    body.appendChild(link);
    fireEvent.keyDown(link, { key: 'm' });
    expect(body.closest('.sticky')!.classList.contains('is-lifted')).toBe(false);
  });

  it('M lifts the note, arrows move it, Enter puts it back; onSave not called', async () => {
    const onSave = vi.fn();
    render(<Wall onSave={onSave} />);
    const body = bodies()[0];
    body.focus();
    const article = body.closest('.sticky') as HTMLElement;
    const pos = () => seen.styles[0];
    fireEvent.keyDown(body, { key: 'm' });
    expect(article.classList.contains('is-lifted')).toBe(true);
    fireEvent.keyDown(body, { key: 'ArrowRight' });
    fireEvent.keyDown(body, { key: 'ArrowDown', shiftKey: true });
    expect(pos().x.get()).toBe(10);
    expect(pos().y.get()).toBe(40);
    fireEvent.keyDown(body, { key: 'Enter' });
    expect(article.classList.contains('is-lifted')).toBe(false);
    expect(document.querySelector('textarea')).toBeNull();
    await waitFor(() => {
      expect(pos().x.get()).toBeCloseTo(0, 0);
      expect(pos().y.get()).toBeCloseTo(0, 0);
    }, { timeout: 3000 });
    expect(onSave).not.toHaveBeenCalled();
  });

  it('confirming delete moves focus to the next note body', async () => {
    render(<Wall />);
    bodies()[0].focus();
    fireEvent.click(screen.getAllByLabelText('Delete this note')[0]);
    fireEvent.click(screen.getByLabelText('Confirm delete'));
    await later();
    expect(bodies()).toHaveLength(1);
    expect(document.activeElement).toBe(bodies()[0]);
    expect(bodies()[0].textContent).toContain('second');
  });
});

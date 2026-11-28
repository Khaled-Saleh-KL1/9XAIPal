import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BookNotes } from './BookNotes';
import { ConfirmProvider } from '../components/ConfirmDialog';
import { __resetRegistry } from '../keyboard/registry';
import { __resetFocus } from '../keyboard/focus';

const apiMocks = vi.hoisted(() => ({
  getPersonalState: vi.fn(),
  deletePersonalNote: vi.fn(),
  createPersonalNote: vi.fn(),
  updatePersonalNote: vi.fn(),
  putDecks: vi.fn(),
}));
vi.mock('../api', () => apiMocks);

const wire = (id: string, body: string) => ({
  id, anchor_sequence_id: 1, anchor_chunk_id: null, anchor_quote: null, body,
  margin_side: 'left', created_at: 1, updated_at: 1,
});

function renderNotes() {
  return render(
    <ConfirmProvider>
      <BookNotes paperId="p1" currentSeq={1} currentQuote={null} onJump={() => {}} />
    </ConfirmProvider>,
  );
}

beforeEach(() => {
  HTMLElement.prototype.setPointerCapture = vi.fn();
  HTMLElement.prototype.releasePointerCapture = vi.fn();
  apiMocks.getPersonalState.mockResolvedValue({
    notes: [wire('n1', 'first note'), wire('n2', 'second note')],
    decks: [],
  });
  apiMocks.deletePersonalNote.mockResolvedValue(undefined);
  apiMocks.putDecks.mockResolvedValue(undefined);
});
afterEach(() => {
  __resetRegistry();
  __resetFocus();
  vi.clearAllMocks();
});

describe('BookNotes keyboard', () => {
  it('Enter on a note icon opens its box with focus inside; Escape closes it and focus returns to the icon', async () => {
    const user = userEvent.setup();
    renderNotes();
    const icon = await screen.findByRole('button', { name: /Note: first note/ });
    icon.focus();
    await user.keyboard('{Enter}');
    const box = await screen.findByRole('dialog', { name: 'Note' });
    expect(box.contains(document.activeElement)).toBe(true);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Note' })).toBeNull();
    expect(document.activeElement).toBe(icon);
  });

  it('Escape in a text field outside the open box closes the box without taking focus from the field', async () => {
    const user = userEvent.setup();
    render(
      <ConfirmProvider>
        <input aria-label="outside" />
        <BookNotes paperId="p1" currentSeq={1} currentQuote={null} onJump={() => {}} />
      </ConfirmProvider>,
    );
    const icon = await screen.findByRole('button', { name: /Note: first note/ });
    icon.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog', { name: 'Note' });
    const outside = screen.getByLabelText('outside');
    outside.focus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'Note' })).toBeNull();
    expect(outside).toHaveFocus();
  });

  it('Tab stays inside an open note box', async () => {
    const user = userEvent.setup();
    renderNotes();
    const icon = await screen.findByRole('button', { name: /Note: first note/ });
    icon.focus();
    await user.keyboard('{Enter}');
    const box = await screen.findByRole('dialog', { name: 'Note' });
    for (let i = 0; i < 8; i++) {
      await user.tab();
      expect(box.contains(document.activeElement)).toBe(true);
    }
    for (let i = 0; i < 8; i++) {
      await user.tab({ shift: true });
      expect(box.contains(document.activeElement)).toBe(true);
    }
  });

  it('Escape closes the composing box and focus returns to the add button', async () => {
    const user = userEvent.setup();
    renderNotes();
    await screen.findByRole('button', { name: /Note: first note/ });
    const add = document.querySelector<HTMLElement>('.bnotes-add')!;
    add.focus();
    await user.keyboard('{Enter}');
    expect(await screen.findByRole('dialog', { name: 'New note' })).toBeTruthy();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog', { name: 'New note' })).toBeNull();
    expect(document.activeElement).toBe(add);
  });

  it('a pointer click toggles the box exactly once', async () => {
    renderNotes();
    const icon = await screen.findByRole('button', { name: /Note: first note/ });
    fireEvent.pointerDown(icon, { clientX: 10, clientY: 10, button: 0 });
    fireEvent.pointerUp(icon, { clientX: 10, clientY: 10 });
    fireEvent.click(icon, { detail: 1 });
    expect(await screen.findByRole('dialog', { name: 'Note' })).toBeTruthy();
  });

  it('deleting a note focuses the next icon, else the add button', async () => {
    const user = userEvent.setup();
    renderNotes();
    const first = await screen.findByRole('button', { name: /Note: first note/ });
    first.focus();
    await user.keyboard('{Enter}');
    await user.click(await screen.findByRole('button', { name: 'Delete' }));
    const confirmBtn = document.querySelector<HTMLElement>('.confirm-go')!;
    await user.click(confirmBtn);
    const second = screen.getByRole('button', { name: /Note: second note/ });
    await waitFor(() => expect(document.activeElement).toBe(second));
    await new Promise((r) => setTimeout(r, 400));
    expect(document.activeElement).toBe(second);

    await user.keyboard('{Enter}');
    await user.click(await screen.findByRole('button', { name: 'Delete' }));
    await user.click(document.querySelector<HTMLElement>('.confirm-go')!);
    await waitFor(() => expect(document.activeElement).toBe(document.querySelector('.bnotes-add')));
    await new Promise((r) => setTimeout(r, 400));
    expect(document.activeElement).toBe(document.querySelector('.bnotes-add'));
  });

  describe('moving and stacking by keyboard', () => {
    const posOf = () => JSON.parse(localStorage.getItem('pal:booknotes:p1:pos') ?? '{}');
    const widthDesc = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientWidth');
    const heightDesc = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight');
    beforeEach(() => {
      localStorage.clear();
      apiMocks.updatePersonalNote.mockResolvedValue(undefined);
      apiMocks.putDecks.mockImplementation(async (_id: string, wires: unknown[]) => wires);
      Object.defineProperty(HTMLElement.prototype, 'clientWidth', { configurable: true, get: () => 300 });
      Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get: () => 600 });
    });
    afterEach(() => {
      if (widthDesc) Object.defineProperty(HTMLElement.prototype, 'clientWidth', widthDesc);
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientWidth;
      if (heightDesc) Object.defineProperty(HTMLElement.prototype, 'clientHeight', heightDesc);
      else delete (HTMLElement.prototype as unknown as Record<string, unknown>).clientHeight;
    });

    it('M, ArrowRight x2, Enter moves the icon 16px right and saves it', async () => {
      const user = userEvent.setup();
      renderNotes();
      const icon = await screen.findByRole('button', { name: /Note: first note/ });
      await waitFor(() => expect(icon.style.left).toBe('12px'));
      icon.focus();
      await user.keyboard('m{ArrowRight}{ArrowRight}');
      expect(icon.style.left).toBe('28px');
      expect(icon.className).toContain('is-dragging');
      await user.keyboard('{Enter}');
      expect(posOf().n1).toEqual({ x: 28, y: 68 });
      expect(icon.className).not.toContain('is-dragging');
      expect(screen.queryByRole('dialog', { name: 'Note' })).toBeNull();
      expect(document.activeElement).toBe(icon);
    });

    it('Shift+Arrow moves 40px and stops at the layer edge', async () => {
      const user = userEvent.setup();
      renderNotes();
      const icon = await screen.findByRole('button', { name: /Note: first note/ });
      await waitFor(() => expect(icon.style.left).toBe('12px'));
      icon.focus();
      await user.keyboard('m{Shift>}{ArrowRight}{/Shift}');
      expect(icon.style.left).toBe('52px');
      await user.keyboard('{Shift>}{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}{ArrowRight}{/Shift}');
      expect(icon.style.left).toBe('258px');
      await user.keyboard('{Enter}');
      expect(posOf().n1.x).toBe(258);
    });

    it('dropping onto another icon stacks them', async () => {
      const user = userEvent.setup();
      renderNotes();
      const icon = await screen.findByRole('button', { name: /Note: first note/ });
      await waitFor(() => expect(icon.style.left).toBe('12px'));
      icon.focus();
      await user.keyboard('m{Shift>}{ArrowDown}{/Shift}');
      expect(document.querySelector('.bnotes-icon.is-target')).not.toBeNull();
      await user.keyboard('{Enter}');
      expect(apiMocks.putDecks).toHaveBeenCalledTimes(1);
      await waitFor(() => expect(document.querySelectorAll('.bnotes-icon').length).toBe(1));
      const stack = screen.getByRole('button', { name: /Stack of 2 notes/ });
      await waitFor(() => expect(document.activeElement).toBe(stack));
    });

    it('Space while picked up does not open the note box or cancel the pick-up', async () => {
      const user = userEvent.setup();
      renderNotes();
      const icon = await screen.findByRole('button', { name: /Note: first note/ });
      await waitFor(() => expect(icon.style.left).toBe('12px'));
      icon.focus();
      await user.keyboard('m{ArrowRight}');
      await user.keyboard(' ');
      expect(screen.queryByRole('dialog', { name: 'Note' })).toBeNull();
      expect(icon.className).toContain('is-dragging');
      expect(document.activeElement).toBe(icon);
    });

    it('Escape leaves the icon where it was', async () => {
      const user = userEvent.setup();
      renderNotes();
      const icon = await screen.findByRole('button', { name: /Note: first note/ });
      await waitFor(() => expect(icon.style.left).toBe('12px'));
      icon.focus();
      await user.keyboard('m{ArrowRight}{ArrowRight}{Escape}');
      expect(icon.style.left).toBe('12px');
      expect(icon.className).not.toContain('is-dragging');
      expect(posOf().n1).toBeUndefined();
      expect(apiMocks.putDecks).not.toHaveBeenCalled();
    });
  });
});

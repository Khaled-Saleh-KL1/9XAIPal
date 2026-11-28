import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MotionRoot } from '../motion';
import { __resetRegistry, setScreen } from '../keyboard/registry';

const mocks = vi.hoisted(() => ({
  askPaperStream: vi.fn(),
  getPaperChat: vi.fn(),
  listPaperConversations: vi.fn(),
}));

vi.mock('../api', () => ({
  askPaperStream: mocks.askPaperStream,
  getPaperChat: mocks.getPaperChat,
  listPaperConversations: mocks.listPaperConversations,
}));

import { ChatPane } from './ChatPane';

const turns = [
  { id: 'old-user', conversation_id: 'conv-1', role: 'user', content: 'Old question', context_type: null, citations: null, created_at: null },
  { id: 'old-answer', conversation_id: 'conv-1', role: 'assistant', content: 'Old answer', thread_root_turn_id: 'old-answer', context_type: null, citations: null, created_at: null },
];

const conversations = [
  { conversation_id: 'conv-1', turn_count: 2, started_at: null, last_at: null, first_user_message: 'Old question' },
  { conversation_id: 'conv-2', turn_count: 4, started_at: null, last_at: null, first_user_message: 'Other question' },
];

function renderPane() {
  return render(
    <MotionRoot>
      <ChatPane paperId="paper-1" currentSequenceOrder={1} revealedCount={1} />
    </MotionRoot>,
  );
}

describe('ChatPane keyboard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    setScreen('book');
    mocks.listPaperConversations.mockResolvedValue(conversations);
    mocks.getPaperChat.mockResolvedValue({ turns, maxDepth: 3, depth: 0 });
  });
  afterEach(() => {
    __resetRegistry();
  });

  async function openThreadWithEnter() {
    renderPane();
    const bubble = (await screen.findByText('Old question')).closest('[role="button"]') as HTMLElement;
    expect(bubble).not.toBeNull();
    expect(bubble).toHaveAttribute('tabindex', '0');
    fireEvent.keyDown(bubble, { key: 'Enter' });
    await waitFor(() => expect(mocks.getPaperChat).toHaveBeenCalledWith('paper-1', 'conv-1', 'old-answer'));
  }

  it('a user bubble opens its sub-thread with Enter', async () => {
    await openThreadWithEnter();
  });

  it('Escape goes up one sub-thread level, also from the composer textarea', async () => {
    await openThreadWithEnter();
    mocks.getPaperChat.mockClear();
    const composer = screen.getByPlaceholderText(/why is τ so small here/);
    composer.focus();
    fireEvent.keyDown(composer, { key: 'Escape' });
    await waitFor(() => expect(mocks.getPaperChat).toHaveBeenCalledWith('paper-1', 'conv-1', undefined));
  });

  it('Escape outside a sub-thread does nothing (book.threadUp not registered)', async () => {
    renderPane();
    await screen.findByText('Old answer');
    mocks.getPaperChat.mockClear();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    await act(async () => { await Promise.resolve(); });
    expect(mocks.getPaperChat).not.toHaveBeenCalled();
  });

  it('conversation picker: opens with first row focused, arrows move, Escape returns focus to its trigger', async () => {
    const user = userEvent.setup();
    renderPane();
    const trigger = await screen.findByRole('button', { name: /Chats · 2/ });
    await user.click(trigger);
    const items = await screen.findAllByRole('menuitem');
    expect(items).toHaveLength(2);
    await waitFor(() => expect(items[0]).toHaveFocus());
    await user.keyboard('{ArrowDown}');
    expect(items[1]).toHaveFocus();
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    expect(trigger).toHaveFocus();
  });
});

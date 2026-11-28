import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import type { StudyPaper } from '../api';
import { MotionRoot } from '../motion';
import { StudyChat, type PendingTurn } from './StudyChat';

const papers: StudyPaper[] = [
  { id: 'paper-1', title: 'Paper One', page_count: 4, status: 'complete', paper: 1 },
];

const pendingTurn: PendingTurn = {
  clientId: 'pending-1', question: 'Q', answer: '', status: null, steps: [], error: null, verifying: false,
};

function chat(pending: PendingTurn | null) {
  return (
    <MotionRoot>
      <StudyChat
        scopeName="Study"
        papers={papers}
        turns={[]}
        pending={pending}
        onAsk={vi.fn()}
        onRetry={vi.fn()}
        onClear={vi.fn()}
        conversations={[]}
        conversationId={null}
        onSelectConversation={vi.fn()}
        onNewChat={vi.fn()}
        catalog={null}
        model=""
        onModelChange={vi.fn()}
      />
    </MotionRoot>
  );
}

describe('StudyChat focus', () => {
  it('gives the question box focus back when the answer lands (it is disabled while pending)', () => {
    const { rerender } = render(chat(null));
    const box = screen.getByRole('textbox');
    box.focus();
    // A disabled field cannot keep focus; jsdom does not blur it, so do what browsers do.
    box.blur();
    rerender(chat(pendingTurn));
    expect(document.activeElement).toBe(document.body);
    rerender(chat(null));
    expect(box).toHaveFocus();
  });

  it('leaves focus alone when the reader moved elsewhere while waiting', () => {
    const { rerender } = render(chat(null));
    rerender(chat(pendingTurn));
    const other = document.createElement('button');
    document.body.appendChild(other);
    other.focus();
    rerender(chat(null));
    expect(other).toHaveFocus();
    other.remove();
  });
});

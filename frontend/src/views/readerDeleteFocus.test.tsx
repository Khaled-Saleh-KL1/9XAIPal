import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { MotionRoot } from '../motion';
import { __resetFocus, registerMainRegion } from '../keyboard/focus';
import { __resetRegistry } from '../keyboard/registry';
import type { PaperNote } from '../api';
import type { PersonalBookmark, PersonalNote } from '../lib/personalNotes';
import { NoteCardView } from './NoteCard';
import { PersonalNoteCard } from './PersonalNoteCard';
import { MarginaliaPanel } from './MarginaliaPanel';

afterEach(() => {
  __resetFocus();
  __resetRegistry();
});

const frame = () => act(async () => { await new Promise((r) => requestAnimationFrame(() => r(null))); });

const aiNote = (id: string): PaperNote => ({
  id, anchor_sequence_id: 1, anchor_chunk_id: null, anchor_kind: 'text', anchor_quote: null,
  anchor_image_path: null, question: `Q ${id}`, answer: `A ${id}`, cited_sequence_ids: [], retrieval_mode: null,
  scope: 'anchor', agent_steps: [], grounding: null, model: null, requested_model: null,
  margin_side: 'right', parent_note_id: null, created_at: null,
});
const personal = (id: string): PersonalNote => ({
  id, anchorSequenceId: 1, anchorChunkId: null, quote: null, body: `body ${id}`, marginSide: 'right', createdAt: 1, updatedAt: 1,
});

function Region({ children }: { children: React.ReactNode }) {
  return (
    <main tabIndex={-1} data-testid="region" ref={(el) => { if (el) registerMainRegion(el); }}>
      {children}
    </main>
  );
}

function AiHarness() {
  const [ids, setIds] = useState(['a', 'b']);
  return (
    <MotionRoot><Region>
      {ids.map((id) => (
        <NoteCardView key={id} group={{ root: aiNote(id), replies: [] }} active={false} onFocus={() => {}} onJump={() => {}}
          onDelete={(nid) => setIds((p) => p.filter((x) => x !== nid))} onFollowUp={() => {}} onFlip={null} />
      ))}
    </Region></MotionRoot>
  );
}

function PersonalHarness() {
  const [ids, setIds] = useState(['a']);
  return (
    <MotionRoot><Region>
      {ids.map((id) => (
        <PersonalNoteCard key={id} note={personal(id)} active={false} onFocus={() => {}}
          onDelete={(nid) => setIds((p) => p.filter((x) => x !== nid))} onEdit={() => {}} onFlip={null} />
      ))}
    </Region></MotionRoot>
  );
}

describe('deleting reader items keeps focus', () => {
  it('AI note: after Delete + Really?, focus lands on the next card, then the reader region', async () => {
    const user = userEvent.setup();
    render(<AiHarness />);
    const first = document.querySelectorAll('.note-card')[0] as HTMLElement;
    const second = document.querySelectorAll('.note-card')[1] as HTMLElement;
    const del = first.querySelector('.note-actions-quiet button:nth-child(2)') as HTMLElement;
    del.focus();
    await user.keyboard('{Enter}');
    await user.keyboard('{Enter}');
    await frame();
    expect(document.querySelectorAll('.note-card')).toHaveLength(1);
    expect(second.contains(document.activeElement)).toBe(true);
    expect(document.activeElement).not.toBe(document.body);
  });

  it('AI note: deleting the only card focuses the reader region', async () => {
    const user = userEvent.setup();
    render(<AiHarness />);
    for (let i = 0; i < 2; i++) {
      const card = document.querySelector('.note-card') as HTMLElement;
      (card.querySelector('.note-actions-quiet button:nth-child(2)') as HTMLElement).focus();
      await user.keyboard('{Enter}{Enter}');
      await frame();
    }
    expect(screen.getByTestId('region')).toHaveFocus();
  });

  it('personal note: Delete moves focus to the reader region when it was the last card', async () => {
    const user = userEvent.setup();
    render(<PersonalHarness />);
    screen.getByRole('button', { name: 'Delete' }).focus();
    await user.keyboard('{Enter}');
    await frame();
    expect(document.querySelector('.note-card')).toBeNull();
    expect(screen.getByTestId('region')).toHaveFocus();
  });

  it('bookmark ×: focus moves to the next bookmark row inside the panel, then Close', async () => {
    const user = userEvent.setup();
    const bm = (id: string, seq: number): PersonalBookmark => ({ id, sequenceId: seq, progress: 0, updatedAt: 1, snippet: `s${id}`, label: null, page: null } as unknown as PersonalBookmark);
    function Panel() {
      const [list, setList] = useState([bm('a', 1), bm('b', 2)]);
      return (
        <MotionRoot>
          <MarginaliaPanel open tab="bookmarks" onTabChange={() => {}} onClose={() => {}} outline={[]} bookmarks={list} rows={[]}
            onJump={() => {}} onRemoveBookmark={(id) => setList((p) => p.filter((x) => x.id !== id))} onAddBookmark={() => {}} currentSeq={null} />
        </MotionRoot>
      );
    }
    render(<Panel />);
    const drops = () => screen.getAllByRole('button', { name: 'Remove this bookmark' });
    drops()[0].focus();
    await user.keyboard('{Enter}');
    await frame();
    expect(drops()).toHaveLength(1);
    expect(document.activeElement).toBe(drops()[0].closest('.marg-row')!.querySelector('.marg-row-main'));
    drops()[0].focus();
    await user.keyboard('{Enter}');
    await frame();
    expect(screen.getByRole('button', { name: 'Close' })).toHaveFocus();
  });
});

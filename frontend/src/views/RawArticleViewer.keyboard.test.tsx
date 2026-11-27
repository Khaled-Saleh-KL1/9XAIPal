import { act, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { PaperMeta } from '../api';
import { MotionRoot } from '../motion';
import { closeGuide } from '../keyboard/guide';
import { KeyboardGuideHost } from '../keyboard/KeyboardGuide';
import { __resetRegistry } from '../keyboard/registry';
import { RawArticleViewer } from './RawArticleViewer';

vi.mock('../components/UserMenu', () => ({ UserMenuInline: () => null }));

afterEach(() => {
  act(() => closeGuide());
  __resetRegistry();
});

const paper = { id: 'p1', original_filename: 'a.html', title: 'Article' } as unknown as PaperMeta;

function setup() {
  render(
    <MotionRoot>
      <RawArticleViewer paper={paper} onBack={() => {}} onReadStructured={() => {}} />
      <KeyboardGuideHost />
    </MotionRoot>,
  );
  return screen.getByTitle(/Raw snapshot/) as HTMLIFrameElement;
}

describe('RawArticleViewer keyboard forwarding', () => {
  it('? pressed inside the same-origin page frame opens the keyboard guide', async () => {
    const frame = setup();
    fireEvent.load(frame);
    const doc = frame.contentDocument!;
    act(() => {
      doc.dispatchEvent(new KeyboardEvent('keydown', { key: '?', bubbles: true, cancelable: true }));
    });
    expect(await screen.findByRole('dialog', { name: 'Keyboard controls' })).toBeInTheDocument();
  });

  it('a frame whose contentDocument throws is ignored without errors', () => {
    const frame = setup();
    Object.defineProperty(frame, 'contentDocument', {
      get() {
        throw new Error('cross-origin');
      },
    });
    expect(() => fireEvent.load(frame)).not.toThrow();
  });
});

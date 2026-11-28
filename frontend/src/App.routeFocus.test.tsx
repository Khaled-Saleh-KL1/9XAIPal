import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useRef } from 'react';
import { MotionRoot } from './motion';
import { useScreenRegion } from './keyboard/hooks';
import { __resetFocus } from './keyboard/focus';
import { __resetRegistry } from './keyboard/registry';

const authState = vi.hoisted(() => ({
  user: { id: 'u', email: 'a@b.co' } as any,
  loading: false,
  admitted: true,
  queuePosition: null as number | null,
  login: vi.fn(), signup: vi.fn(), logout: vi.fn(),
  refreshAdmission: vi.fn(),
}));

vi.mock('./contexts/AuthContext', () => ({
  useAuth: () => authState,
  AuthProvider: ({ children }: { children: React.ReactNode }) => children,
}));
vi.mock('./views/LibraryView', () => ({
  LibraryView: ({ onUpload }: { onUpload: (file?: File) => void }) => {
    const ref = useRef<HTMLElement>(null);
    useScreenRegion('library', ref);
    return (
      <main ref={ref} tabIndex={-1} data-testid="lib">
        <button>lib button</button>
        <button onClick={() => onUpload()}>open picker</button>
        <button onClick={() => onUpload(new File(['%PDF-1.4'], 'a.pdf', { type: 'application/pdf' }))}>start upload</button>
      </main>
    );
  },
}));
vi.mock('./views/DeskView', () => ({
  DeskView: () => {
    const ref = useRef<HTMLElement>(null);
    useScreenRegion('desk', ref);
    return <main ref={ref} tabIndex={-1} data-testid="desk">DESK</main>;
  },
}));
vi.mock('./views/ReadingView', () => ({ ReadingView: () => <div>READING</div> }));
vi.mock('./views/ProcessingOverlay', () => ({
  ProcessingOverlay: ({ onClose }: { onClose: () => void }) => <button onClick={onClose}>Back to library</button>,
}));
vi.mock('./views/RawFilesPanel', () => ({ RawFilesPanel: () => null }));
vi.mock('./views/RawArticleViewer', () => ({ RawArticleViewer: () => null }));
vi.mock('./api', () => ({
  uploadPaper: vi.fn().mockResolvedValue({ id: 'p1', status: 'processing' }), importArticleUrl: vi.fn(), getPaperProgress: vi.fn().mockResolvedValue({ paper_id: 'p1', status: 'processing', page_count: null }),
  listPapers: vi.fn().mockResolvedValue([]),
  getPaper: vi.fn().mockRejectedValue(new Error('missing')),
  deletePaper: vi.fn(), pageToSequence: vi.fn(), confirmArabicWritingStyle: vi.fn(),
  QueueFullError: class QueueFullError extends Error { queued = 0; limit = 0; },
}));

import { App } from './App';

beforeEach(() => { window.history.replaceState(null, '', '#/library'); });
afterEach(() => { __resetFocus(); __resetRegistry(); });

describe('route focus', () => {
  it('the first screen after load does not take focus', async () => {
    render(<MotionRoot><App /></MotionRoot>);
    await screen.findByTestId('lib');
    await new Promise((r) => requestAnimationFrame(() => r(null)));
    expect(document.activeElement).toBe(document.body);
  });

  it('changing the hash moves focus to the new screen region', async () => {
    render(<MotionRoot><App /></MotionRoot>);
    await userEvent.click(await screen.findByRole('button', { name: 'lib button' }));
    act(() => {
      window.location.hash = '#/desk';
      window.dispatchEvent(new HashChangeEvent('hashchange'));
    });
    const desk = await screen.findByTestId('desk');
    await waitFor(() => expect(document.activeElement).toBe(desk));
  });

  it('closing the processing overlay moves focus to the library region, not body', async () => {
    render(<MotionRoot><App /></MotionRoot>);
    await userEvent.click(await screen.findByRole('button', { name: 'start upload' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Upload as research paper' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Back to library' }));
    const lib = await screen.findByTestId('lib');
    await waitFor(() => expect(document.activeElement).toBe(lib));
  });

  it('Enter in the URL field is consumed, so it cannot also press the overlay button that takes focus', async () => {
    render(<MotionRoot><App /></MotionRoot>);
    await userEvent.click(await screen.findByRole('button', { name: 'open picker' }));
    await userEvent.click(await screen.findByRole('button', { name: /Article by URL/ }));
    const input = await screen.findByPlaceholderText('https://example.com/an-article');
    await userEvent.type(input, 'https://example.com/an-article');
    // fireEvent returns false when a listener called preventDefault.
    expect(fireEvent.keyDown(input, { key: 'Enter' })).toBe(false);
  });
});

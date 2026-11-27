import { act, render, screen, waitFor } from '@testing-library/react';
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
  LibraryView: () => {
    const ref = useRef<HTMLElement>(null);
    useScreenRegion('library', ref);
    return <main ref={ref} tabIndex={-1} data-testid="lib"><button>lib button</button></main>;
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
vi.mock('./views/ProcessingOverlay', () => ({ ProcessingOverlay: () => null }));
vi.mock('./views/RawFilesPanel', () => ({ RawFilesPanel: () => null }));
vi.mock('./views/RawArticleViewer', () => ({ RawArticleViewer: () => null }));
vi.mock('./api', () => ({
  uploadPaper: vi.fn(), importArticleUrl: vi.fn(), getPaperProgress: vi.fn(),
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
});

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { __resetFocus } from '../keyboard/focus';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { PaperMeta } from '../api';
import { MotionRoot } from '../motion';

const mocks = vi.hoisted(() => ({
  listPapers: vi.fn(),
  deletePaper: vi.fn(),
  renamePaper: vi.fn(),
  setPaperDone: vi.fn(),
  renameDoneFolder: vi.fn(),
  searchPapersSemantic: vi.fn(),
  confirmArabicWritingStyle: vi.fn(),
  getCoverUrl: vi.fn((id: string) => `/cover/${id}`),
  confirm: vi.fn(),
  reducedMotion: false,
  paperMotionProps: new Map<string, Record<string, unknown>>(),
}));

vi.mock('motion/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('motion/react')>();
  const React = await import('react');
  const InspectableMotionDiv = React.forwardRef<HTMLDivElement, Record<string, any>>((props, ref) => {
    if (props['data-testid'] === 'paper-motion-item') {
      const paperChild = React.Children.toArray(props.children)
        .find((child) => React.isValidElement(child) && (child.props as any).paper);
      const paperId = React.isValidElement(paperChild) ? (paperChild.props as any).paper?.id : undefined;
      if (paperId) mocks.paperMotionProps.set(paperId, props);
    }
    if (props['data-testid'] === 'paper-arrival-glow') {
      mocks.paperMotionProps.set(`arrival-glow:${props['data-paper-id']}`, props);
    }
    if (props['data-testid'] === 'library-motion-layout') mocks.paperMotionProps.set('layout', props);
    if (props.className === 'paper-cover-motion') mocks.paperMotionProps.set('cover-hover', props);
    return React.createElement(actual.m.div, { ...props, ref });
  });
  const inspectedM = new Proxy(actual.m, {
    get(target, key, receiver) {
      return key === 'div' ? InspectableMotionDiv : Reflect.get(target, key, receiver);
    },
  });
  return { ...actual, m: inspectedM, useReducedMotion: () => mocks.reducedMotion };
});

vi.mock('../api', () => ({
  listPapers: mocks.listPapers,
  deletePaper: mocks.deletePaper,
  renamePaper: mocks.renamePaper,
  setPaperDone: mocks.setPaperDone,
  renameDoneFolder: mocks.renameDoneFolder,
  searchPapersSemantic: mocks.searchPapersSemantic,
  confirmArabicWritingStyle: mocks.confirmArabicWritingStyle,
  getCoverUrl: mocks.getCoverUrl,
}));
vi.mock('../components/ConfirmDialog', () => ({ useConfirm: () => mocks.confirm }));
vi.mock('../components/UserMenu', () => ({ UserMenuInline: () => null }));
vi.mock('../components/ExportWizard', () => ({ ExportWizard: () => null }));

import { LibraryView } from './LibraryView';

const meta = (id: string, title: string, status = 'complete'): PaperMeta => ({
  id,
  filename: `${id}.pdf`,
  original_filename: `${id}.pdf`,
  title,
  file_size_bytes: 1000,
  page_count: 4,
  status,
  error_message: null,
  created_at: '2026-01-01T00:00:00.000Z',
  updated_at: null,
  job_status: status === 'complete' ? 'complete' : 'extracting',
});

function renderLibrary(layout: 'grid' | 'list' = 'list') {
  const props = {
    onOpenPaper: vi.fn(),
    onUpload: vi.fn(),
    onOpenRawFiles: vi.fn(),
    onOpenDesk: vi.fn(),
    layout,
    setLayout: vi.fn(),
    refreshToken: 0,
  };
  const view = render(<MotionRoot><LibraryView {...props} /></MotionRoot>);
  return {
    ...view,
    props,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  mocks.paperMotionProps.clear();
  mocks.deletePaper.mockResolvedValue(undefined);
  mocks.renamePaper.mockResolvedValue({});
  mocks.setPaperDone.mockResolvedValue({});
  mocks.renameDoneFolder.mockResolvedValue(undefined);
  mocks.searchPapersSemantic.mockResolvedValue([]);
  mocks.confirmArabicWritingStyle.mockResolvedValue({ message: 'Saved' });
  mocks.confirm.mockResolvedValue(true);
  mocks.reducedMotion = false;
  __resetFocus();
});

afterEach(() => {
  vi.useRealTimers();
  mocks.reducedMotion = false;
});

describe('LibraryView keyboard', () => {
  it('list row opens the paper with Enter and with Space', async () => {
    mocks.listPapers.mockResolvedValue([meta('alpha', 'Alpha paper')]);
    const { props, container } = renderLibrary();
    await screen.findByText('Alpha paper');
    const row = container.querySelector('.paper-row') as HTMLElement;
    expect(row).toHaveAttribute('tabindex', '0');
    row.focus();
    await userEvent.keyboard('{Enter}');
    expect(props.onOpenPaper).toHaveBeenCalledTimes(1);
    await userEvent.keyboard(' ');
    expect(props.onOpenPaper).toHaveBeenCalledTimes(2);
  });

  it('Enter on a row action button does not open the paper', async () => {
    mocks.listPapers.mockResolvedValue([meta('alpha', 'Alpha paper')]);
    const { props } = renderLibrary();
    const rename = await screen.findByRole('button', { name: 'Rename this paper' });
    rename.focus();
    await userEvent.keyboard('{Enter}');
    expect(props.onOpenPaper).not.toHaveBeenCalled();
  });

  it.each([
    ['first', 0, 1],
    ['last', 2, 1],
  ])('deleting the %s paper moves focus to its neighbour', async (_n, index, expected) => {
    mocks.listPapers.mockResolvedValue([meta('a', 'Alpha'), meta('b', 'Bravo'), meta('c', 'Charlie')]);
    const { container } = renderLibrary();
    await screen.findByText('Bravo');
    const rowsBefore = Array.from(container.querySelectorAll('.paper-row')) as HTMLElement[];
    const titles = rowsBefore.map((r) => r.querySelector('.paper-row-title')?.textContent);
    const del = within(rowsBefore[index]).getByRole('button', { name: 'Delete this paper' });
    del.focus();
    await userEvent.keyboard('{Enter}');
    await waitFor(() => expect(mocks.deletePaper).toHaveBeenCalled());
    await waitFor(() => {
      const active = document.activeElement as HTMLElement;
      expect(active.classList.contains('paper-row')).toBe(true);
      expect(active.querySelector('.paper-row-title')?.textContent).toBe(titles[expected]);
    });
  });

  it.each(['{Control>}k{/Control}', '{Meta>}k{/Meta}'])('%s goes to the search box, as the hint says', async (chord) => {
    mocks.listPapers.mockResolvedValue([meta('alpha', 'Alpha paper')]);
    renderLibrary();
    await screen.findByText('Alpha paper');
    await userEvent.keyboard(chord);
    expect(document.activeElement).toBe(screen.getByPlaceholderText(/Search by title/));
  });
});

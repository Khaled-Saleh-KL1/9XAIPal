import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MotionRoot } from '../motion';
import { __resetRegistry, layerDepth } from '../keyboard/registry';

const mocks = vi.hoisted(() => ({ getChunk: vi.fn(), resolveReferenceStream: vi.fn() }));

vi.mock('../api', async (importOriginal) => ({
  ...await importOriginal<typeof import('../api')>(),
  getChunk: mocks.getChunk,
  resolveReferenceStream: mocks.resolveReferenceStream,
}));

import { CitationRef } from './CitationRef';
import { ImageLightbox } from '../components/ImageLightbox';
import { BibCitationRef } from './BibCitationRef';
import type { ReferenceEntry } from '../api';

const cite = { paper: 2, document_id: 'paper-2', label: 'Paper Two', sequence_id: 41 };

describe('CitationRef keyboard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.getChunk.mockResolvedValue({ content_markdown: 'Quoted passage.' });
  });
  afterEach(() => __resetRegistry());

  it('Escape closes the popover and returns focus to its trigger', async () => {
    render(<MotionRoot><CitationRef cite={cite} onOpenPaper={() => {}} /></MotionRoot>);
    const chip = screen.getByRole('button', { name: 'P2:41' });
    fireEvent.click(chip);
    await screen.findByText('Quoted passage.');
    screen.getByRole('button', { name: 'open in reader →' }).focus();

    fireEvent.keyDown(document, { key: 'Escape' });

    await waitFor(() => expect(screen.queryByText('Quoted passage.')).not.toBeInTheDocument());
    expect(chip).toHaveFocus();
  });

  it('Tab reaches the popover links; tabbing past them closes the popover', async () => {
    const user = userEvent.setup();
    render(
      <MotionRoot>
        <CitationRef cite={cite} onOpenPaper={() => {}} />
        <button type="button">After</button>
      </MotionRoot>,
    );
    const chip = screen.getByRole('button', { name: 'P2:41' });
    await user.click(chip);
    await screen.findByText('Quoted passage.');
    chip.focus();

    await user.tab();
    expect(screen.getByRole('button', { name: 'open in reader →' })).toHaveFocus();

    await user.tab();
    expect(screen.getByRole('button', { name: 'After' })).toHaveFocus();
    await waitFor(() => expect(screen.queryByText('Quoted passage.')).not.toBeInTheDocument());
  });

  it('a lightbox opened from an image in the popover takes focus without closing the popover', async () => {
    mocks.getChunk.mockResolvedValueOnce({ content_markdown: '![Cited figure](/figure.png)' });
    render(<MotionRoot><ImageLightbox /><CitationRef cite={cite} /></MotionRoot>);
    fireEvent.click(screen.getByRole('button', { name: 'P2:41' }));
    const image = await screen.findByAltText('Cited figure');
    Object.defineProperty(image, 'naturalWidth', { configurable: true, value: 120 });
    fireEvent.load(image);
    expect(image).toHaveAttribute('tabindex', '0');
    image.focus();

    fireEvent.keyDown(image, { key: 'Enter' });
    expect(await screen.findByRole('dialog', { name: 'Cited figure' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'P2:41' })).toHaveAttribute('aria-expanded', 'true');

    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(document.querySelector('.lightbox-backdrop')).toBeNull());
    expect(screen.getByRole('button', { name: 'P2:41' })).toHaveAttribute('aria-expanded', 'true');
    await waitFor(() => expect(image).toHaveFocus());
  });

  it('unmounting an open popover restores screen shortcuts', async () => {
    const { unmount } = render(<MotionRoot><CitationRef cite={cite} /></MotionRoot>);
    fireEvent.click(screen.getByRole('button', { name: 'P2:41' }));
    await screen.findByText('Quoted passage.');
    expect(layerDepth()).toBe(1);
    unmount();
    expect(layerDepth()).toBe(0);
  });

  it('BibCitationRef: Escape closes and returns focus to its trigger', async () => {
    const entry: ReferenceEntry = { number: 3, raw_text: 'Some ref text', resolve_status: 'no_match', already_in_library: false };
    const refIndex = { citationStyle: 'numeric' as const, numbers: new Set([3]), byNumber: new Map([[3, entry]]) };
    render(<MotionRoot><BibCitationRef paperId="p" numbers={[3]} refIndex={refIndex} /></MotionRoot>);
    const chip = screen.getByRole('button', { name: '[3]' });
    fireEvent.click(chip);
    await screen.findByText('Some ref text');
    screen.getAllByRole('link', { name: /Google Scholar/ })[0].focus();

    fireEvent.keyDown(document, { key: 'Escape' });

    await waitFor(() => expect(screen.queryByText('Some ref text')).not.toBeInTheDocument());
    expect(chip).toHaveFocus();
  });
});

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { MotionRoot } from '../motion';
import { layerDepth, __resetRegistry } from '../keyboard/registry';
import { ProcessingOverlay } from './ProcessingOverlay';

const file = { name: 'a.pdf', size: '1 MB', pages: 0 };

afterEach(() => __resetRegistry());

describe('ProcessingOverlay keyboard', () => {
  it('keeps Tab inside its card', async () => {
    render(
      <MotionRoot>
        <button>outside</button>
        <ProcessingOverlay file={file} status="extracting" onClose={() => {}} onCancel={() => {}} />
      </MotionRoot>,
    );
    const card = screen.getByTestId('processing-card');
    const cancel = screen.getByRole('button', { name: 'Cancel' });
    expect(card).toHaveAttribute('tabindex', '-1');
    expect(cancel).toHaveFocus();
    await userEvent.tab();
    expect(card.contains(document.activeElement)).toBe(true);
    await userEvent.tab({ shift: true });
    expect(card.contains(document.activeElement)).toBe(true);
  });

  it('is a layer, and Escape does not cancel processing', async () => {
    const onCancel = vi.fn();
    const onClose = vi.fn();
    render(
      <MotionRoot>
        <ProcessingOverlay file={file} status="extracting" onClose={onClose} onCancel={onCancel} />
      </MotionRoot>,
    );
    expect(layerDepth()).toBe(1);
    await userEvent.keyboard('{Escape}');
    expect(onCancel).not.toHaveBeenCalled();
    expect(onClose).not.toHaveBeenCalled();
    expect(layerDepth()).toBe(1);
  });

  it('moves focus to Back to library when the focused Cancel button goes away on completion', () => {
    const ui = (status: 'extracting' | 'complete') => (
      <MotionRoot>
        <ProcessingOverlay file={file} status={status} onClose={() => {}} onCancel={() => {}} />
      </MotionRoot>
    );
    const { rerender } = render(ui('extracting'));
    expect(screen.getByRole('button', { name: 'Cancel' })).toHaveFocus();
    rerender(ui('complete'));
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Back to library' })).toHaveFocus();
  });
});

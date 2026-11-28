import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { AskComposer } from './AskComposer';

describe('AskComposer Escape', () => {
  it('cancels itself and marks the event handled so window shortcuts leave it alone', () => {
    const onCancel = vi.fn();
    render(
      <AskComposer
        target={{ sequenceId: 1, chunkId: 'c', kind: 'block', quote: null, imageUrl: null, marginSide: 'right' } as never}
        onSubmit={() => {}}
        onCancel={onCancel}
        onFlip={null}
        catalog={null}
        model=""
        onModelChange={() => {}}
      />,
    );
    const notPrevented = fireEvent.keyDown(screen.getByRole('textbox'), { key: 'Escape' });
    expect(onCancel).toHaveBeenCalledOnce();
    expect(notPrevented).toBe(false);
  });
});

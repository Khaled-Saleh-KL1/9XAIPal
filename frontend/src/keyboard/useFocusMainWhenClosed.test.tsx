import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { __resetFocus, registerMainRegion } from './focus';
import { useFocusMainWhenClosed } from './hooks';

afterEach(() => {
  __resetFocus();
  document.body.innerHTML = '';
});

function Harness({ open }: { open: boolean }) {
  useFocusMainWhenClosed(open);
  return (
    <div>
      <div
        ref={(el) => { if (el) registerMainRegion(el); }}
        tabIndex={0}
        data-testid="main"
      />
      {open && <textarea aria-label="field" />}
    </div>
  );
}

describe('useFocusMainWhenClosed', () => {
  it('focuses the main region when the field that had focus unmounts', () => {
    const { rerender } = render(<Harness open />);
    screen.getByLabelText('field').focus();
    rerender(<Harness open={false} />);
    expect(screen.getByTestId('main')).toHaveFocus();
  });

  it('leaves focus alone when it already moved somewhere real', () => {
    const { rerender } = render(<Harness open />);
    const other = document.createElement('button');
    document.body.appendChild(other);
    other.focus();
    rerender(<Harness open={false} />);
    expect(other).toHaveFocus();
  });

  it('does nothing on first render while closed', () => {
    render(<Harness open={false} />);
    expect(document.activeElement).toBe(document.body);
  });
});

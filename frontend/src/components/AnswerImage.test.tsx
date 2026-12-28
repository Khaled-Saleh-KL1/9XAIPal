import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { AnswerImage } from './AnswerImage';

// The token is white in the light theme, so "Use white paper" leaves a
// transparent figure on white rather than on sand.
it('composes a transparent figure on the image background token', () => {
  render(<AnswerImage src="/f.png" alt="figure" />);
  expect(screen.getByRole('img').style.background).toBe('var(--image-bg)');
});

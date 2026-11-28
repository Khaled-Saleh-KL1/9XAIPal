import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { MotionRoot } from '../motion';
import { ImageLightbox } from './ImageLightbox';

describe('ImageLightbox motion', () => {
  it('keeps the backdrop through the open state and exits after Escape', async () => {
    const user = userEvent.setup();
    render(
      <MotionRoot>
        <ImageLightbox />
        <img data-testid="large-image" src="/figure.png" alt="A plotted figure" />
      </MotionRoot>,
    );
    const image = screen.getByTestId('large-image');
    Object.defineProperty(image, 'naturalWidth', { configurable: true, value: 120 });
    fireEvent.click(image);

    const backdrop = await screen.findByRole('dialog', { name: 'A plotted figure' });
    expect(backdrop).toHaveClass('lightbox-backdrop');
    expect(backdrop).toHaveStyle({ opacity: '0' });
    await user.keyboard('{Escape}');
    await waitFor(() => expect(document.querySelector('.lightbox-backdrop')).toBeNull());
  });

  function renderPage(extra?: React.ReactNode) {
    return render(
      <MotionRoot>
        <ImageLightbox />
        <img data-testid="big" src="/big.png" alt="Big figure" />
        {extra}
      </MotionRoot>,
    );
  }
  function setWidth(el: HTMLElement, w: number) {
    Object.defineProperty(el, 'naturalWidth', { configurable: true, value: w });
    Object.defineProperty(el, 'complete', { configurable: true, value: true });
  }

  it('an eligible image is a Tab stop; Enter opens the lightbox with focus on "Close image"', async () => {
    const user = userEvent.setup();
    renderPage();
    const image = screen.getByTestId('big');
    setWidth(image, 120);
    fireEvent.load(image);
    expect(image).toHaveAttribute('tabindex', '0');

    image.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog', { name: 'Big figure' });
    expect(screen.getByRole('button', { name: 'Close image' })).toHaveFocus();
  });

  it('Escape closes the lightbox and returns focus to the image', async () => {
    const user = userEvent.setup();
    renderPage();
    const image = screen.getByTestId('big');
    setWidth(image, 120);
    fireEvent.load(image);
    image.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(document.querySelector('.lightbox-backdrop')).toBeNull());
    expect(image).toHaveFocus();
  });

  it('Tab stays inside the lightbox', async () => {
    const user = userEvent.setup();
    renderPage(<button type="button">Outside</button>);
    const image = screen.getByTestId('big');
    setWidth(image, 120);
    fireEvent.load(image);
    image.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog');
    await user.tab();
    expect(screen.getByRole('button', { name: 'Close image' })).toHaveFocus();
    await user.tab({ shift: true });
    expect(screen.getByRole('button', { name: 'Close image' })).toHaveFocus();
  });

  it('small (<80px) or excluded images get no tabindex', () => {
    renderPage(
      <>
        <img data-testid="small" src="/s.png" alt="" />
        <img data-testid="excluded" data-no-lightbox src="/e.png" alt="" />
      </>,
    );
    const small = screen.getByTestId('small');
    const excluded = screen.getByTestId('excluded');
    setWidth(small, 40);
    setWidth(excluded, 200);
    fireEvent.load(small);
    fireEvent.load(excluded);
    expect(small).not.toHaveAttribute('tabindex');
    expect(excluded).not.toHaveAttribute('tabindex');
  });

  it('returns focus to the image once on close and never yanks it back after the user moved on', async () => {
    const user = userEvent.setup();
    renderPage(<input aria-label="elsewhere" />);
    const image = screen.getByTestId('big');
    setWidth(image, 120);
    fireEvent.load(image);
    image.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog');
    await user.keyboard('{Escape}');
    const elsewhere = screen.getByRole('textbox', { name: 'elsewhere' });
    elsewhere.focus();
    await waitFor(() => expect(document.querySelector('.lightbox-backdrop')).toBeNull());
    await new Promise((r) => setTimeout(r, 50));
    expect(elsewhere).toHaveFocus();
  });

  it('closing with Escape returns focus to the image', async () => {
    const user = userEvent.setup();
    renderPage();
    const image = screen.getByTestId('big');
    setWidth(image, 120);
    fireEvent.load(image);
    image.focus();
    await user.keyboard('{Enter}');
    await screen.findByRole('dialog');
    await user.keyboard('{Escape}');
    await waitFor(() => expect(document.querySelector('.lightbox-backdrop')).toBeNull());
    expect(image).toHaveFocus();
  });
});

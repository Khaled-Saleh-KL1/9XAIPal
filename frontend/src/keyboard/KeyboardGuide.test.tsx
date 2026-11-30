import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { MotionRoot } from '../motion';
import { closeGuide } from './guide';
import { KeyboardButton } from './KeyboardButton';
import { KeyboardGuideHost } from './KeyboardGuide';
import { useShortcut } from './hooks';
import { __resetRegistry, layerDepth, pushLayer, setScreen } from './registry';

afterEach(() => {
  act(() => closeGuide());
  __resetRegistry();
});

function Reg({ ids }: { ids: ('reader.ask' | 'reader.note')[] }) {
  useShortcut('reader.ask', () => {}, ids.includes('reader.ask'));
  useShortcut('reader.note', () => {}, ids.includes('reader.note'));
  return null;
}

function App({ children }: { children?: React.ReactNode }) {
  return (
    <MotionRoot>
      <KeyboardButton />
      <input aria-label="field" />
      {children}
      <KeyboardGuideHost />
    </MotionRoot>
  );
}

function press(key: string, target: EventTarget = window) {
  target.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));
}

describe('Keyboard guide', () => {
  it('the Keyboard button opens the guide; Escape closes it and returns focus to the button', async () => {
    render(<App />);
    const button = screen.getByRole('button', { name: 'Keyboard' });
    button.focus();
    fireEvent.click(button);
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText('Keyboard controls')).toBeInTheDocument();
    fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape' });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(button).toHaveFocus();
  });

  it('? opens the guide when not typing, and not while typing in an input', async () => {
    render(<App />);
    const input = screen.getByLabelText('field');
    input.focus();
    act(() => press('?', input));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    input.blur();
    act(() => press('?'));
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('lists exactly the registered shortcuts for the current screen', async () => {
    setScreen('reader');
    render(<App><Reg ids={['reader.ask', 'reader.note']} /></App>);
    fireEvent.click(screen.getByRole('button', { name: 'Keyboard' }));
    await screen.findByRole('dialog');
    expect(screen.getByText('In the reader')).toBeInTheDocument();
    expect(screen.getByText(/Ask the AI about/)).toBeInTheDocument();
    expect(screen.getByText('Add your own note')).toBeInTheDocument();
    expect(screen.queryByText('Bookmark this spot')).not.toBeInTheDocument();
    expect(screen.getByText(/Stack note cards/)).toBeInTheDocument();
  });

  it('Show all screens lists every scope heading', async () => {
    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: 'Keyboard' }));
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByRole('button', { name: 'Show all screens' }));
    // The landing and waiting scopes have no catalog entries, so they show no section.
    for (const label of ['Everywhere', 'In the library', 'In the reader', 'In the book reader', 'In the original file view', 'On the desk']) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.getByRole('button', { name: 'Show this screen only' })).toBeInTheDocument();
  });

  it('? does nothing while another layer is open', () => {
    render(<App />);
    let release = () => {};
    act(() => { release = pushLayer({ onEscape: () => {} }); });
    act(() => press('?'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    act(() => release());
    expect(layerDepth()).toBe(0);
  });

  it('closes on hashchange', async () => {
    render(<App />);
    fireEvent.click(screen.getByRole('button', { name: 'Keyboard' }));
    await screen.findByRole('dialog');
    act(() => { window.dispatchEvent(new HashChangeEvent('hashchange')); });
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });
});

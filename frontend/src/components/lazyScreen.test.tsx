import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { LazyScreen, preloadable } from './lazyScreen';

function Counter({ label }: { label: string }) {
  const [n, setN] = useState(0);
  return <button onClick={() => setN(n + 1)}>{label} {n}</button>;
}

afterEach(() => vi.restoreAllMocks());

describe('preloadable', () => {
  it('renders in the same pass once the code has been fetched', async () => {
    const Screen = preloadable(async () => Counter);
    await Screen.preload();
    render(<LazyScreen><Screen label="count" /></LazyScreen>);
    expect(screen.getByRole('button', { name: 'count 0' })).toBeInTheDocument();
  });

  it('keeps the screen mounted when a later render finds the code loaded', async () => {
    const Screen = preloadable(async () => Counter);
    const view = render(<LazyScreen><Screen label="count" /></LazyScreen>);
    await userEvent.click(await screen.findByRole('button', { name: 'count 0' }));
    view.rerender(<LazyScreen><Screen label="again" /></LazyScreen>);
    expect(screen.getByRole('button', { name: 'again 1' })).toBeInTheDocument();
  });

  it('fetches again after a failed fetch', async () => {
    const load = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue(Counter);
    const Screen = preloadable<{ label: string }>(load);
    await expect(Screen.preload()).rejects.toThrow('offline');
    await Screen.preload();
    expect(load).toHaveBeenCalledTimes(2);
  });

  it('offers a reload instead of a blank page when the code cannot be fetched', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    const Screen = preloadable<{ label: string }>(() => Promise.reject(new Error('gone')));
    render(<LazyScreen><Screen label="count" /></LazyScreen>);
    expect(await screen.findByRole('button', { name: 'Reload' })).toBeInTheDocument();
  });
});

import { afterEach, describe, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.resetModules();
  delete window.turnstile;
  document.head.querySelectorAll('script').forEach((s) => s.remove());
  delete document.documentElement.dataset.theme;
});

describe('loadTurnstile', () => {
  it('adds one explicit-render script from challenges.cloudflare.com and resolves once it loads', async () => {
    const { loadTurnstile, TURNSTILE_SCRIPT_URL } = await import('./turnstile');
    expect(TURNSTILE_SCRIPT_URL).toBe('https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit');
    const first = loadTurnstile();
    const second = loadTurnstile();
    const scripts = document.head.querySelectorAll('script');
    expect(scripts).toHaveLength(1);
    expect(scripts[0].src).toBe(TURNSTILE_SCRIPT_URL);
    const api = { render: vi.fn(), reset: vi.fn(), remove: vi.fn() };
    window.turnstile = api;
    scripts[0].onload?.(new Event('load'));
    await expect(first).resolves.toBe(api);
    await expect(second).resolves.toBe(api);
  });

  it('rejects when the script is blocked, and a later call tries again', async () => {
    const { loadTurnstile } = await import('./turnstile');
    const failed = loadTurnstile();
    document.head.querySelector('script')!.onerror?.(new Event('error'));
    await expect(failed).rejects.toThrow();
    loadTurnstile().catch(() => {});
    expect(document.head.querySelectorAll('script')).toHaveLength(1);
  });

  it('follows the app theme when it has one, else the OS', async () => {
    const { turnstileTheme } = await import('./turnstile');
    expect(turnstileTheme()).toBe('auto');
    document.documentElement.dataset.theme = 'dark';
    expect(turnstileTheme()).toBe('dark');
  });
});

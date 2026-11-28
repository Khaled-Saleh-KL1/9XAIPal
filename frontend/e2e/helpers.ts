import type { Page } from '@playwright/test';
import { expect } from '@playwright/test';

/** Accessible-ish name of the focused element: aria-label, else trimmed text, else title. */
const ACTIVE_NAME = () => {
  const el = document.activeElement as HTMLElement | null;
  if (!el || el === document.body) return '';
  return (el.getAttribute('aria-label') || el.textContent || el.getAttribute('title') || '')
    .replace(/\s+/g, ' ')
    .trim();
};

const matches = (name: string, want: string | RegExp) =>
  typeof want === 'string' ? name === want : want.test(name);

/**
 * Presses Tab (Shift+Tab with `reverse`) until the focused element's name matches.
 * Fails after `max` presses, which also proves focus is not trapped.
 */
export async function tabTo(
  page: Page,
  name: string | RegExp,
  opts: { max?: number; reverse?: boolean } = {},
): Promise<void> {
  const max = opts.max ?? 80;
  const key = opts.reverse ? 'Shift+Tab' : 'Tab';
  const seen: string[] = [];
  for (let i = 0; i < max; i++) {
    await page.keyboard.press(key);
    const current = await page.evaluate(ACTIVE_NAME);
    if (matches(current, name)) return;
    seen.push(current);
  }
  throw new Error(`tabTo: no element named ${String(name)} within ${max} ${key} presses. Visited: ${seen.join(' | ')}`);
}

/**
 * The focused element shows a ring and nothing clips it: focus is not on body, the
 * element matches :focus-visible, its outline is drawn, and the outline's rectangle
 * (inflated by outline width + offset) lies inside every ancestor with a non-visible overflow.
 */
export async function expectFocusVisible(page: Page): Promise<void> {
  const result = await page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body) return { ok: false, why: 'focus is on body' };
    const label = `<${el.tagName.toLowerCase()}> "${(el.getAttribute('aria-label') || el.textContent || '').trim().slice(0, 40)}"`;
    if (!el.matches(':focus-visible')) return { ok: false, why: `${label} does not match :focus-visible` };
    const cs = getComputedStyle(el);
    if (cs.outlineStyle === 'none') return { ok: false, why: `${label} has outline-style none` };
    const grow = (parseFloat(cs.outlineWidth) || 0) + (parseFloat(cs.outlineOffset) || 0);
    const r = el.getBoundingClientRect();
    const ring = { l: r.left - grow, t: r.top - grow, r: r.right + grow, b: r.bottom + grow };
    for (let a = el.parentElement; a; a = a.parentElement) {
      const s = getComputedStyle(a);
      if (s.overflowX === 'visible' && s.overflowY === 'visible') continue;
      const ar = a.getBoundingClientRect();
      const clipX = s.overflowX !== 'visible' && (ring.l < ar.left - 0.5 || ring.r > ar.right + 0.5);
      const clipY = s.overflowY !== 'visible' && (ring.t < ar.top - 0.5 || ring.b > ar.bottom + 0.5);
      if (clipX || clipY) {
        const tag = `<${a.tagName.toLowerCase()}${a.className && typeof a.className === 'string' ? '.' + a.className.trim().split(/\s+/).join('.') : ''}>`;
        return { ok: false, why: `${label} focus ring is clipped by ${tag}` };
      }
    }
    return { ok: true, why: '' };
  });
  expect(result.ok, result.why).toBe(true);
}

/**
 * Counts trusted pointerdown/mousedown events from now on (also after navigations).
 * Call before page.goto; the returned function reads the count.
 */
export async function noPointerEvents(page: Page): Promise<() => Promise<number>> {
  await page.addInitScript(() => {
    const w = window as unknown as { __pointerEvents: number };
    w.__pointerEvents = 0;
    for (const type of ['pointerdown', 'mousedown']) {
      // Only real input counts: motion's press animation fires an untrusted pointerdown
      // on the focused button when Enter or Space is pressed.
      window.addEventListener(type, (e) => { if (e.isTrusted) w.__pointerEvents += 1; }, true);
    }
  });
  return () => page.evaluate(() => (window as unknown as { __pointerEvents: number }).__pointerEvents);
}

/**
 * Waits until the focused element has stopped moving (smooth scroll-into-view,
 * slide-in transitions), so a ring measured next is measured at rest.
 */
export async function waitForFocusSettled(page: Page): Promise<void> {
  const rect = () =>
    page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      return el ? JSON.stringify(el.getBoundingClientRect()) : '';
    });
  // Margin cards are re-laid out after they mount, so a single quiet interval is not
  // enough: require the rectangle to stay put across three samples, 120ms apart.
  await expect
    .poll(async () => {
      const first = await rect();
      for (let i = 0; i < 3; i++) {
        await page.waitForTimeout(120);
        if ((await rect()) !== first) return false;
      }
      return true;
    })
    .toBe(true);
}

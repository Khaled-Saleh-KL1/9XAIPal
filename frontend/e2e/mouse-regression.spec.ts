import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mockApi } from './mockApi';
import type { MockState } from './mockApi';

// Mouse only: nothing here presses a key, so the page stays in pointer modality.

/** True when the focused element shows a ring: :focus-visible with an outline that is drawn. */
const ringShown = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    return !!el && el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none';
  });

const SEEDED_NOTE = {
  id: 'sticky-seed', body: 'seeded note', color: 'yellow', pinned: false, board: 'chat', scope: 'library',
  origin: 'user', author_model: null, papers: [], created_at: '2026-02-01T10:00:00Z', updated_at: null,
};

test.describe('mouse regression', () => {
  let state: MockState;

  test.beforeEach(async ({ page }) => {
    state = await mockApi(page);
    state.signedIn = true;
    state.stickies.push({ ...SEEDED_NOTE });
    await page.addInitScript(() => {
      (window as unknown as { __keys: number }).__keys = 0;
      window.addEventListener('keydown', () => { (window as unknown as { __keys: number }).__keys += 1; }, true);
    });
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();
  });

  test('clicking buttons, a paper card, the search input and a sticky textarea never shows a focus ring', async ({ page }) => {
    // A button, then the search input (text fields match :focus-visible even on click).
    await page.getByRole('button', { name: 'Books', exact: true }).click();
    expect(await ringShown(page)).toBe(false);
    await page.getByPlaceholder("Search by title, or what it's about…").click();
    await expect(page.getByPlaceholder("Search by title, or what it's about…")).toBeFocused();
    expect(await ringShown(page)).toBe(false);

    // The user menu: clicking the avatar focuses the first item programmatically, with no ring.
    await page.getByRole('button', { name: 'Reader' }).click();
    await expect(page.getByRole('menuitem', { name: 'About 9XAIPal' })).toBeFocused();
    expect(await ringShown(page)).toBe(false);
    await page.getByRole('heading', { name: 'Your library.' }).click(); // click away on inert text to close it
    await expect(page.getByRole('menu')).toHaveCount(0);

    // A paper card: the reader's main region takes focus programmatically, with no ring.
    await page.getByRole('button', { name: 'Books', exact: true }).click(); // clear the filter
    await page.getByRole('button', { name: /Open A Short Article/ }).click();
    const reader = page.locator('.reader-scroll');
    await expect(reader).toBeFocused();
    expect(await ringShown(page)).toBe(false);
    expect(await page.evaluate(() => getComputedStyle(document.activeElement as HTMLElement).outlineStyle)).toBe('none');

    // The desk, then a sticky note's textarea.
    await page.getByRole('button', { name: /Desk/ }).first().click();
    await expect(page.locator('article.sticky')).toBeVisible();
    expect(await ringShown(page)).toBe(false);
    // A resting note sways, so Playwright never sees it as stable: click it regardless.
    await page.getByRole('button', { name: /seeded note/ }).click({ force: true });
    const textarea = page.locator('textarea.sticky-input');
    await expect(textarea).toBeFocused();
    await textarea.click();
    expect(await ringShown(page)).toBe(false);
  });

  test.afterEach(async ({ page }) => {
    // The spec is mouse only: no key was pressed, so the page never left pointer modality.
    expect(await page.evaluate(() => (window as unknown as { __keys: number }).__keys)).toBe(0);
    expect(state.unmocked).toEqual([]);
  });

  test('mouse drag on a sticky note still snaps back; the divider still resizes by drag', async ({ page }) => {
    // Sticky: drag it sideways, release, it springs back and nothing is saved.
    await page.getByRole('button', { name: /Desk/ }).first().click();
    const wrapper = page.getByTestId('sticky-motion-wrapper');
    await expect(wrapper).toBeVisible();
    const shift = () =>
      wrapper.evaluate((el) => {
        const t = getComputedStyle(el).transform;
        return t === 'none' ? 0 : new DOMMatrix(t).m41;
      });
    const box = (await wrapper.boundingBox())!;
    const x = box.x + box.width / 2;
    const y = box.y + 12;
    await page.mouse.move(x, y);
    await page.mouse.down();
    await page.mouse.move(x - 40, y, { steps: 6 });
    await page.mouse.move(x - 80, y, { steps: 6 });
    await expect.poll(async () => Math.abs((await shift()))).toBeGreaterThan(20);
    await page.mouse.up();
    await expect.poll(async () => Math.abs(await shift())).toBeLessThan(1);
    expect(state.stickies[0].body).toBe('seeded note');
    expect(state.stickies).toHaveLength(1);

    // Divider: back to the library, open the book, drag the divider left to widen the chat.
    await page.getByRole('button', { name: 'Library', exact: true }).click();
    await page.getByRole('button', { name: /Open A Small Book/ }).click();
    const divider = page.getByRole('separator', { name: 'Resize chat panel' });
    await expect(divider).toHaveAttribute('aria-valuenow', '40');
    // The reader slides in and the layout keeps shifting for a few frames: take the divider's box only
    // once its x has held still for several animation frames (frames stall with the main thread under
    // load, so this cannot be fooled by two quick reads that both happen before the next frame).
    await divider.evaluate((el) => new Promise<void>((resolve) => {
      let last = Number.NaN;
      let still = 0;
      const tick = () => {
        const x = el.getBoundingClientRect().x;
        still = x === last ? still + 1 : 0;
        last = x;
        if (still >= 8) resolve();
        else requestAnimationFrame(tick);
      };
      tick();
    }));
    const d = (await divider.boundingBox())!;
    await page.mouse.move(d.x + d.width / 2, d.y + d.height / 2);
    await page.mouse.down();
    await page.mouse.move(d.x - 150, d.y + d.height / 2, { steps: 8 });
    await page.mouse.up();
    await expect.poll(async () => Number(await divider.getAttribute('aria-valuenow'))).toBeGreaterThan(40);
  });
});

import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mockApi } from './mockApi';
import type { MockState } from './mockApi';
import { expectFocusVisible, noPointerEvents, tabTo, waitForFocusSettled } from './helpers';

const SAMPLE_PDF = '../samples/resnet-1512.03385.pdf';

const activeName = (page: Page) =>
  page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    return (el?.getAttribute('aria-label') || el?.textContent || '').replace(/\s+/g, ' ').trim();
  });

/** Press a key, then check the focus ring is visible and not clipped. */
async function press(page: Page, key: string) {
  await page.keyboard.press(key);
  await expectFocusVisible(page);
}

async function expectLibraryMainFocused(page: Page) {
  await expect(page.locator('[data-screen-region]:focus')).toHaveCount(1);
  await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();
}

test.describe('keyboard-only walkthrough', () => {
  let state: MockState;
  let pointerEvents: () => Promise<number>;

  test.beforeEach(async ({ page }) => {
    state = await mockApi(page);
    pointerEvents = await noPointerEvents(page);
  });

  test('part 1: landing, sign in, library, upload, import by URL', async ({ page }) => {
    // Subscribe to the file chooser before anything else: enabling interception is
    // asynchronous, and under load a late subscription misses the chooser that Enter opens.
    const chooser = page.waitForEvent('filechooser', { timeout: 0 });

    // 1. Landing: the first Tab lands on "Skip to content".
    await page.goto('/');
    await press(page, 'Tab');
    expect(await activeName(page)).toBe('Skip to content');

    // 2. Reach "Keyboard", open the guide with ?, close it with Esc.
    await tabTo(page, 'Keyboard');
    await expectFocusVisible(page);
    await page.keyboard.press('?');
    const guide = page.getByRole('dialog', { name: 'Keyboard controls' });
    await expect(guide).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(guide).toHaveCount(0);
    await expectFocusVisible(page);
    expect(await activeName(page)).toBe('Keyboard');

    // 3. Sign in: Enter on "Sign in" opens the sign-in page; email, Tab, password, Enter.
    await tabTo(page, 'Sign in');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { level: 1, name: 'Welcome back' })).toBeVisible();
    await expect(page.getByLabel('Email')).toBeFocused();
    await page.keyboard.type('reader@example.com');
    await press(page, 'Tab');
    await expect(page.getByLabel('Password', { exact: true })).toBeFocused();
    await page.keyboard.type('correct horse battery');
    await page.keyboard.press('Enter');
    expect(state.signedIn).toBe(true);

    // 4. The library's main region is focused.
    await expect(page.getByRole('button', { name: 'Add paper' })).toBeVisible();
    await expectLibraryMainFocused(page);

    // 5. Upload: open the sheet, pick a file with the file picker, then the kind.
    await tabTo(page, 'Add paper');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    const uploadSheet = page.getByRole('dialog');
    await expect(uploadSheet).toBeVisible();
    await expectFocusVisible(page);
    await tabTo(page, 'Drop a PDF here, or browse', { reverse: true });
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await (await chooser).setFiles(SAMPLE_PDF);
    await expect(page.getByTestId('upload-file-chip')).toBeVisible();
    await tabTo(page, 'Upload as research paper');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');

    // Processing overlay: focus stays trapped inside it while it is up.
    const overlay = page.getByTestId('processing-overlay');
    await expect(overlay).toBeVisible();
    // The upload sheet finishes closing ~300ms after the overlay opens; it must not take
    // focus back to "Add paper" (behind the overlay). Wait past that, then check.
    await page.waitForTimeout(1000);
    expect(await overlay.evaluate((el) => el.contains(document.activeElement))).toBe(true);
    await expectFocusVisible(page);
    for (let i = 0; i < 6; i++) {
      await press(page, 'Tab');
      expect(await overlay.evaluate((el) => el.contains(document.activeElement))).toBe(true);
    }
    for (let i = 0; i < 3; i++) {
      await press(page, 'Shift+Tab');
      expect(await overlay.evaluate((el) => el.contains(document.activeElement))).toBe(true);
    }
    // ...then it hands focus back to the library.
    await expect(page.getByText('complete', { exact: true })).toBeVisible();
    await tabTo(page, 'Back to library');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(overlay).toHaveCount(0);
    await expectLibraryMainFocused(page);

    // 5b. A delete confirm opened by keyboard: Enter on "Cancel" cancels, it never confirms.
    const papersBefore = state.papers.length;
    await tabTo(page, 'Delete this paper');
    await expectFocusVisible(page);
    const deleteButton = await page.evaluate(() => (document.activeElement as HTMLElement).getAttribute('aria-label'));
    await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog', { name: /Delete/ })).toBeVisible();
    await press(page, 'Shift+Tab');
    expect(await activeName(page)).toBe('Cancel');
    await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog')).toHaveCount(0);
    expect(state.papers).toHaveLength(papersBefore);
    // Focus is back on the delete button it came from, ring visible.
    expect(await page.evaluate(() => (document.activeElement as HTMLElement).getAttribute('aria-label'))).toBe(deleteButton);
    await expectFocusVisible(page);

    // 6. Import by URL: "or paste a link" under Research paper.
    await tabTo(page, 'Add paper');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('dialog')).toBeVisible();
    await tabTo(page, /or paste a link/);
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByPlaceholder('https://example.com/a-book.pdf')).toBeFocused();
    await page.keyboard.type('https://example.com/an-article');
    await page.keyboard.press('Enter');
    await expect(page.getByTestId('processing-overlay')).toBeVisible();
    expect(state.papers.some((p) => p.source_url === 'https://example.com/an-article')).toBe(true);

    // 7. Nothing used the pointer, and every request had a mock.
    expect(await pointerEvents()).toBe(0);
    expect(state.unmocked).toEqual([]);
  });

  test('part 2: article reader, ask, note, bookmark, stacking, desk, stickies', async ({ page }) => {
    // Part 1 ends signed in at the library; start here already signed in.
    state.signedIn = true;
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();

    // 1. Open the article with Enter on its card: the reader region is focused.
    await tabTo(page, /Open A Short Article/);
    // By design (index.css) the open target has no outline: the ring is drawn on its
    // .paper-card as a border colour change plus a box-shadow halo, so check that instead.
    const cardRing = () => page.evaluate(() => {
      const el = document.activeElement as HTMLElement;
      const card = el.closest('.paper-card');
      if (!card || !el.matches(':focus-visible')) return null;
      const cs = getComputedStyle(card);
      const ring = getComputedStyle(document.documentElement).getPropertyValue('--focus-ring').trim();
      const probe = Object.assign(document.createElement('i'), { style: `color:${ring}` });
      document.body.appendChild(probe);
      const want = getComputedStyle(probe).color;
      probe.remove();
      return { border: cs.borderTopColor === want, halo: cs.boxShadow !== 'none' };
    });
    // The border colour transitions over 160ms, so poll.
    await expect.poll(cardRing).toEqual({ border: true, halo: true });
    await page.keyboard.press('Enter');
    const reader = page.locator('.reader-scroll');
    await expect(reader).toBeFocused();
    // The reader slides in; measure the ring only once the page has stopped moving.
    await waitForFocusSettled(page);
    await expectFocusVisible(page);
    const scrollTop = () => reader.evaluate((el) => el.scrollTop);
    const top0 = await scrollTop();
    await page.keyboard.press('PageDown');
    await expect.poll(scrollTop).toBeGreaterThan(top0);
    const top1 = await scrollTop();
    await page.keyboard.press('ArrowDown');
    await expect.poll(scrollTop).toBeGreaterThan(top1);
    await expectFocusVisible(page);

    // 2. Ask: `a`, type, Enter. The streamed AI note appears.
    await page.keyboard.press('a');
    await expectFocusVisible(page);
    await page.keyboard.type('What is this about?');
    await page.keyboard.press('Enter');
    await expect(page.getByText('A canned answer.')).toBeVisible();
    await expect(page.locator('textarea')).toHaveCount(0);
    await expect(reader).toBeFocused(); // the closed composer hands focus back
    await waitForFocusSettled(page);
    await expectFocusVisible(page);

    // 3. Personal note: `n`, type, Ctrl+Enter.
    await page.keyboard.press('n');
    await expectFocusVisible(page);
    await page.keyboard.type('My own thought');
    await page.keyboard.press('Control+Enter');
    await expect(page.getByText('My own thought')).toBeVisible();
    await expect(page.locator('textarea')).toHaveCount(0);
    await expect(reader).toBeFocused(); // the closed composer hands focus back
    await waitForFocusSettled(page);
    await expectFocusVisible(page);
    expect(state.personal['article-1'].notes).toHaveLength(1);

    // 4. Bookmark: `b`.
    await page.keyboard.press('b');
    await expect.poll(() => state.personal['article-1'].bookmarks.length).toBe(1);

    // 4b. Delete the bookmark from the Contents panel: focus stays inside the panel.
    await page.keyboard.press('i');
    const marg = page.getByRole('dialog', { name: 'Contents, bookmarks and notes' });
    await expect(marg).toBeVisible();
    await tabTo(page, /^Bookmarks/);
    await waitForFocusSettled(page); // the panel slides in
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await tabTo(page, 'Remove this bookmark');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect.poll(() => state.personal['article-1'].bookmarks.length).toBe(0);
    await expect.poll(() => activeName(page)).toBe('Close'); // no next row: the panel's Close button
    await expect(marg).toBeVisible();
    await expectFocusVisible(page);
    await page.keyboard.press('Escape');
    await expect(marg).toHaveCount(0);
    await expectFocusVisible(page);

    // 4c. Ask a second question, then delete that AI note: focus lands on a card or the reader.
    await page.keyboard.press('a');
    await page.keyboard.type('And a second question?');
    await page.keyboard.press('Enter');
    await expect(page.locator('.note-card.is-ai')).toHaveCount(2);
    await expect(page.locator('textarea')).toHaveCount(0);
    await waitForFocusSettled(page);
    for (let i = 0; i < 80; i++) {
      await page.keyboard.press('Tab');
      if (await page.evaluate(() => {
        const el = document.activeElement as HTMLElement;
        return !!el.closest('.note-card.is-ai') && el.textContent?.trim() === 'Delete';
      })) break;
    }
    await waitForFocusSettled(page);
    await expectFocusVisible(page);
    await press(page, 'Enter');
    expect(await activeName(page)).toBe('Really?');
    await page.keyboard.press('Enter');
    await expect(page.locator('.note-card.is-ai')).toHaveCount(1);
    await expect.poll(() => page.evaluate(() => document.activeElement !== document.body)).toBe(true);
    await waitForFocusSettled(page);
    await expectFocusVisible(page);

    // 5. Card stacking: grip, M, ArrowDown, Enter.
    await tabTo(page, 'Move this card (M)');
    await waitForFocusSettled(page); // Tab scrolls the card into view smoothly
    await expectFocusVisible(page);
    await press(page, 'm');
    await press(page, 'ArrowDown');
    await expect(page.locator('.is-drop-target')).toHaveCount(1);
    await page.keyboard.press('Enter');
    await expect.poll(() => state.personal['article-1'].decks.length).toBe(1);
    expect((state.personal['article-1'].decks[0] as { members: unknown[] }).members).toHaveLength(2);
    await expect.poll(() => activeName(page)).toBe('Move this card (M)');
    await expect(page.locator('.card-grip:focus')).toHaveCount(1);
    await waitForFocusSettled(page);
    await expectFocusVisible(page);

    // 6. Desk: `p`, the main region is focused.
    await page.keyboard.press('p');
    await expect(page.locator('[data-screen-region]:focus')).toHaveCount(1);
    await waitForFocusSettled(page);
    await expectFocusVisible(page);

    // 7. Study chat: type, Enter, the streamed answer appears.
    await tabTo(page, /^What would I read first/); // the last suggestion chip
    await expectFocusVisible(page);
    await press(page, 'Tab');
    await expect(page.locator('.chat-composer textarea')).toBeFocused();
    await page.keyboard.type('Summarise everything');
    await page.keyboard.press('Enter');
    await expect(page.getByText('A canned answer.')).toBeVisible();
    await expect(page.locator('.chat-composer textarea')).toBeEnabled();
    await expectFocusVisible(page);

    // 8. Conversation list: Enter opens it with the first item focused, ArrowDown moves,
    //    Escape closes it and returns focus to the toggle.
    await tabTo(page, /^Chats · 1/, { reverse: true });
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('menu')).toBeVisible();
    await expect.poll(() => activeName(page)).toMatch(/Summarise everything/);
    await expectFocusVisible(page);
    await press(page, 'ArrowDown');
    await page.keyboard.press('Escape');
    await expect(page.getByRole('menu')).toHaveCount(0);
    await expect.poll(() => activeName(page)).toMatch(/^Chats · 1/);
    await expectFocusVisible(page);

    // 8b. Choose a chat from the list: the menu closes and focus returns to the toggle (not body).
    await page.keyboard.press('Enter');
    await expect(page.getByRole('menu')).toBeVisible();
    await expect.poll(() => activeName(page)).toMatch(/Summarise everything/);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('menu')).toHaveCount(0);
    await expect.poll(() => activeName(page)).toMatch(/^Chats · 1/);
    await expectFocusVisible(page);

    // 9. Sticky note: create, edit (Esc keeps the old text), move, delete.
    await tabTo(page, '+');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect.poll(() => state.stickies.length).toBe(1);
    await expect(page.locator('textarea.sticky-input')).toBeFocused();
    await expectFocusVisible(page);
    await page.keyboard.type('first draft');
    await page.keyboard.press('Control+Enter');
    const body = page.getByRole('button', { name: /first draft/ });
    await expect(body).toBeFocused();
    await expectFocusVisible(page);
    expect(state.stickies[0].body).toBe('first draft');

    // Edit: Enter on the body, change the text, Esc keeps the old text.
    await page.keyboard.press('Enter');
    await expect(page.locator('textarea.sticky-input')).toBeFocused();
    await expectFocusVisible(page);
    await page.keyboard.press('Control+a');
    await page.keyboard.type('discarded');
    await page.keyboard.press('Escape');
    await expect(page.locator('textarea.sticky-input')).toHaveCount(0);
    await expect(body).toBeFocused();
    await expectFocusVisible(page);
    expect(state.stickies[0].body).toBe('first draft');
    // ...then edit again and save with Ctrl+Enter.
    await page.keyboard.press('Enter');
    await expect(page.locator('textarea.sticky-input')).toBeFocused();
    await page.keyboard.press('Control+a');
    await page.keyboard.type('second draft');
    await page.keyboard.press('Control+Enter');
    const saved = page.getByRole('button', { name: /second draft/ });
    await expect(saved).toBeFocused();
    await expectFocusVisible(page);
    expect(state.stickies[0].body).toBe('second draft');

    // Move: M lifts, ArrowRight x3 moves it, Enter springs it back (nothing is saved).
    const sticky = page.locator('article.sticky');
    // The resting note sways (rotation, scale), so read its translateX, not its rect.
    const shift = () =>
      page.getByTestId('sticky-motion-wrapper').evaluate((el) => {
        const t = getComputedStyle(el).transform;
        return t === 'none' ? 0 : new DOMMatrix(t).m41;
      });
    const home = await shift();
    expect(Math.abs(home)).toBeLessThan(1);
    await press(page, 'm');
    await expect(sticky).toHaveClass(/is-lifted/);
    // Arrows move the lifted note, not focus. The ring is not checked mid-flight: the
    // note leaves the board column's scroller exactly as a mouse drag does (owner decision:
    // keyboard move = mouse move), so its ring is cut off there by design.
    for (let i = 0; i < 3; i++) await page.keyboard.press('ArrowRight');
    await expect.poll(shift).toBeGreaterThan(home + 29);
    await page.keyboard.press('Enter');
    await expect(sticky).not.toHaveClass(/is-lifted/);
    await expect.poll(async () => Math.abs((await shift()) - home)).toBeLessThan(1);
    await expect(saved).toBeFocused();
    await expectFocusVisible(page); // (a resting note sways, so there is no "settled" rect to wait for)
    expect(state.stickies[0].body).toBe('second draft');

    // Delete: Tab to "Delete this note", Enter arms it, Enter on "Confirm delete" removes it.
    await tabTo(page, 'Delete this note', { reverse: true });
    await expectFocusVisible(page);
    await press(page, 'Enter');
    expect(await activeName(page)).toBe('Confirm delete');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect.poll(() => state.stickies.length).toBe(0);
    await expect(page.locator('article.sticky')).toHaveCount(0);
    // Not on <body>, and not on the removed note: with no note left, the desk region has it.
    await expect(page.locator('[data-screen-region]:focus')).toHaveCount(1);
    await waitForFocusSettled(page);
    await expectFocusVisible(page);

    // Nothing used the pointer, and every request had a mock.
    expect(await pointerEvents()).toBe(0);
    expect(state.unmocked).toEqual([]);
  });
  test('part 3: book reader, raw PDF, export, sign out, phone width', async ({ page }) => {
    state.signedIn = true;
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();

    // 1. Open the book paper with Enter on its card.
    await tabTo(page, /Open A Small Book/);
    await page.keyboard.press('Enter');
    const divider = page.getByRole('separator', { name: 'Resize chat panel' });
    await expect(divider).toBeVisible();

    // 2. The divider: ArrowLeft x2 widens the chat by 4 (40 -> 44), End jumps to 75.
    await tabTo(page, 'Resize chat panel');
    await waitForFocusSettled(page);
    await expectFocusVisible(page);
    await expect(divider).toHaveAttribute('aria-valuenow', '40');
    await page.keyboard.press('ArrowLeft');
    await page.keyboard.press('ArrowLeft');
    await expect(divider).toHaveAttribute('aria-valuenow', '44');
    await page.keyboard.press('End');
    await expect(divider).toHaveAttribute('aria-valuenow', '75');
    await expectFocusVisible(page);

    // 3. D + ArrowDown reveals the next part.
    const chunkCount = async () =>
      Number(/chunk (\d+) \//.exec((await page.locator('text=/chunk \\d+ \\//').first().textContent()) ?? '')?.[1]);
    const before = await chunkCount();
    await page.keyboard.down('d');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.up('d');
    await expect.poll(chunkCount).toBeGreaterThan(before);

    // 4. "Raw file": Enter opens the PDF viewer; PageDown goes to page 2, PageUp back to 1.
    await tabTo(page, 'Raw file');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    const pageInput = page.locator('header input').first();
    await expect(pageInput).toBeVisible();
    await expect(pageInput).toHaveValue(/^\d+$/);
    await expect(page.locator('.react-pdf__Page canvas')).toBeVisible(); // lazy chunk + document loaded
    const startPage = Number(await pageInput.inputValue());
    // Focus the viewer's scroll region (tabIndex 0) by keyboard, never by click.
    const onViewer = () => page.evaluate(() => {
      const el = document.activeElement as HTMLElement | null;
      return !!el && el.tabIndex === 0 && el.classList.contains('overflow-auto');
    });
    for (let i = 0; i < 30 && !(await onViewer()); i++) await page.keyboard.press('Tab');
    expect(await onViewer()).toBe(true);
    await expectFocusVisible(page);
    await page.keyboard.press('PageDown');
    await expect(pageInput).toHaveValue(String(startPage + 1));
    await page.keyboard.press('PageUp');
    await expect(pageInput).toHaveValue(String(startPage));

    // 5. Back to the library, then Export: wizard by keyboard, ends in a download.
    await tabTo(page, 'Library', { reverse: true });
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();
    await tabTo(page, /Export$/);
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    const wizard = page.getByRole('dialog');
    await expect(wizard).toBeVisible();
    await expect(page.getByPlaceholder('Search by title…')).toBeFocused();
    await expectFocusVisible(page);
    // Select a paper with Space on its checkbox, then Next.
    await expect(wizard.locator('.export-row')).toHaveCount(3);
    await tabTo(page, 'Articles'); // the kind filters come first
    await press(page, 'Tab'); // "select all"
    await expect(wizard.locator('.export-list-head input')).toBeFocused(); // checkboxes have no accessible text for tabTo
    await press(page, 'Tab'); // the first paper's checkbox
    await expect(wizard.locator('.export-row').first().locator('input')).toBeFocused();
    await page.keyboard.press('Space');
    await expect(wizard.locator('input[type="checkbox"]:checked')).toHaveCount(1);
    await tabTo(page, 'Next');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('button', { name: /^BibTeX/ })).toBeVisible();
    await tabTo(page, /^BibTeX/);
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('button', { name: /^BibTeX/ })).toHaveAttribute('aria-pressed', 'true');
    await tabTo(page, 'Export');
    await expectFocusVisible(page);
    const download = page.waitForEvent('download');
    await page.keyboard.press('Enter');
    await download;
    await expect(page.getByText(/has been saved to your downloads/)).toBeVisible();
    await tabTo(page, 'Done');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(wizard).toHaveCount(0);

    // 6. User menu: Enter on the avatar, About is focused, ArrowDown to Sign out, Enter.
    await tabTo(page, 'Reader');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    await expect(page.getByRole('menu')).toBeVisible();
    await expect.poll(() => activeName(page)).toBe('About 9XAIPal');
    await expectFocusVisible(page);
    await press(page, 'ArrowDown');
    expect(await activeName(page)).toBe('Sign out');
    await page.keyboard.press('Enter');
    expect(state.signedIn).toBe(false);
    await expect(page.locator('[data-screen-region]:focus')).toHaveCount(1);
    await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible();
    await expect(page.locator('main.landing-main')).toBeFocused();
    // The landing <main> is the whole scrolling page, taller than its scroller, so the helper's
    // "ring inside every overflow ancestor" test cannot apply: check the ring is drawn instead.
    expect(await page.evaluate(() => {
      const el = document.activeElement as HTMLElement;
      return el.matches(':focus-visible') && getComputedStyle(el).outlineStyle !== 'none';
    })).toBe(true);

    // 7. Phone width: each top bar fits (no horizontal overflow) and the Keyboard button,
    //    icon-only there, is reachable with a visible ring.
    // The desk bar is the exception: by design (index.css, max-width 640px) it scrolls
    // sideways instead of fitting, so for it we check that it scrolls rather than clips, and
    // that Tab brings Keyboard into view with an unclipped ring.
    const topBarFits = async (selector: string, opts: { scrolls?: boolean } = {}) => {
      // The BETA badge's tooltip (opened by Tab passing over it) is transient: let it finish fading.
      await expect(page.locator('.beta-tooltip')).toHaveCount(0);
      const bar = await page.locator(selector).first().evaluate((h) => ({
        fits: h.scrollWidth <= h.clientWidth, overflowX: getComputedStyle(h).overflowX,
      }));
      if (opts.scrolls) expect(bar.overflowX, selector).toBe('auto');
      else expect(bar.fits, selector).toBe(true);
      await tabTo(page, 'Keyboard');
      await expectFocusVisible(page);
    };
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(page.locator('main.landing-main')).toBeVisible();
    await topBarFits('header.landing-header');
    await page.setViewportSize({ width: 360, height: 740 });
    await topBarFits('header.landing-header');

    // The counter is an init script that resets on every page load: check before re-entering.
    expect(await pointerEvents()).toBe(0);
    state.signedIn = true;
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto('/');
    await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();
    await topBarFits('header');

    // Book reader (narrow: no divider).
    await tabTo(page, /Open A Small Book/);
    await page.keyboard.press('Enter');
    await expect(page.getByText('Unit One').first()).toBeVisible();
    await topBarFits('header');
    // PDF viewer, via "Raw file".
    await tabTo(page, 'Raw file');
    await page.keyboard.press('Enter');
    await expect(page.locator('.react-pdf__Page canvas')).toBeVisible();
    await topBarFits('header');
    await tabTo(page, 'Library', { reverse: true });
    await page.keyboard.press('Enter');
    await expect(page.getByRole('heading', { name: 'Your library.' })).toBeVisible();

    // Article reader, then the desk.
    await tabTo(page, /Open A Short Article/);
    await page.keyboard.press('Enter');
    await expect(page.locator('.reader-scroll')).toBeFocused();
    await topBarFits('header.reader-bar');
    await page.locator('.reader-scroll').focus();
    await page.keyboard.press('p');
    await expect(page.locator('header.desk-bar')).toBeVisible();
    // The desk bar already overflowed at 390px before the Keyboard button existed (it scrolls by
    // design). Check on both desk pages that the button adds no more than its own width + gap.
    const deskOverflow = (hideKeyboard: boolean) => page.evaluate((hide) => {
      const style = document.createElement('style');
      style.textContent = hide ? '.kbd-guide-btn{display:none!important}' : '';
      document.head.appendChild(style);
      const h = document.querySelector('header.desk-bar') as HTMLElement;
      const out = { sw: h.scrollWidth, btn: (document.querySelector('.kbd-guide-btn') as HTMLElement).offsetWidth };
      style.remove();
      return out;
    }, hideKeyboard);
    for (const tab of ['Studies', 'Notes']) {
      await tabTo(page, tab);
      await page.keyboard.press('Enter');
      await expect(page.locator(`.desk-tab.is-on`, { hasText: tab })).toHaveCount(1);
      const without = await deskOverflow(true);
      const withBtn = await deskOverflow(false);
      expect(withBtn.sw - without.sw, `${tab}: the Keyboard button's added width`).toBeLessThanOrEqual(withBtn.btn + 12);
      await topBarFits('header.desk-bar', { scrolls: true });
    }

    expect(await pointerEvents()).toBe(0);
    expect(state.unmocked).toEqual([]);
  });
});

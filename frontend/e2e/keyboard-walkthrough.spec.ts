import { expect, test } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mockApi } from './mockApi';
import type { MockState } from './mockApi';
import { expectFocusVisible, noPointerEvents, tabTo } from './helpers';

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

    // 3. Sign in: Enter on "Sign in" opens the sheet; email, Tab, password, Enter.
    await tabTo(page, 'Sign in');
    await expectFocusVisible(page);
    await page.keyboard.press('Enter');
    const signIn = page.getByRole('dialog');
    await expect(signIn).toBeVisible();
    await expect(page.getByPlaceholder('Email')).toBeFocused();
    await page.keyboard.type('reader@example.com');
    await press(page, 'Tab');
    await expect(page.getByPlaceholder('Password')).toBeFocused();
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
});

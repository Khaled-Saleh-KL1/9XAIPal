# Keyboard-only Control Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every screen and action of the web app (`frontend/`) can be done from the keyboard alone. Mouse behaviour stays exactly as it is, and a visible **Keyboard** guide explains the keys.

**Architecture:** A small in-house module, `frontend/src/keyboard/`, owns one `window` keydown listener. It holds a catalog of every shortcut, a list of registered handlers, and a stack of open layers (dialogs, menus, popovers). Components register handlers and layers through hooks, so registration follows mount and unmount. `useFocusTrap`/`Sheet` join the layer stack automatically. Focus visibility comes from one global `:focus-visible` rule plus an input-modality flag. Route-change focus and the skip link use a "main region" that each screen registers. Each drag gets a keyboard equivalent through one shared pick-up hook (`M` / arrows / Enter / Esc).

**Tech Stack:** React 19, TypeScript 5.7, Vite 6, vitest 5 + jsdom + Testing Library, motion 12, Tailwind 3 with hand-written `src/index.css`. Playwright (`@playwright/test`, devDependency only) runs the walkthrough.

**Spec:** `docs/superpowers/specs/2026-11-27-keyboard-control-design.md`

## Global Constraints

- No new runtime dependencies, and no UI, a11y or hotkey libraries. `@playwright/test` is allowed as a **devDependency** only.
- No router. Routing stays the hand-rolled `location.hash` state machine in `src/App.tsx`.
- Dialogs build on `src/motion/Sheet.tsx` and `src/motion/useFocusTrap.ts`.
- Use `:focus-visible`, never `:focus`, for rings. Mouse users never see a focus ring on click, and nothing about the mouse flow changes. Touch and mobile behaviour must not change.
- The focus ring has at least 3:1 contrast against the background next to it, in both themes (`:root` light, `.dark`).
- Bare-key shortcuts never fire while focus is in an input, textarea, select or contenteditable.
- While a layer is open, only that layer's shortcuts and Escape are active. Escape closes the topmost layer only.
- Existing shortcuts keep their meaning: `a` ask, `n` note, `b` bookmark, `i` contents, `p` desk, ArrowRight step-reveal, D+ArrowDown in the book reader, and all existing Escape behaviours.
- `?` is the only new global shortcut. The only new letter is `M` (pick up), and it is handled by the focused widget.
- **Keyboard** button: a keyboard icon plus the word "Keyboard", placed in **each screen's own top bar**. No shared header and no floating button. It must not reflow or hide other top-bar controls, including at phone width.
- No screen-reader pass. Don't break existing ARIA.
- Existing tests may change only where they assert DOM shape. Every behaviour they assert must still hold. Keep all `data-testid`s, the two-step sticky delete ("Delete this note" → "Confirm delete"), LibraryView's root as `container.firstElementChild`, and `.desk-grid > .board`. Do not wrap StickyNote or paper cards in new elements.
- Never push. `feat/keyboard-control` is local only. Every commit message ends with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

- **A non-Latin keyboard layout is active (Arabic readers).** The letter shortcuts (`a n b i p`, `d`, `m`) must still work. The registry falls back to `event.code` (`KeyA`…) when `event.key` is not an ASCII letter. Tests: Task 2 and Task 14.
- **A layer's component unmounts while it is open** (route change with a menu or popover open, paper deleted). Its layer must leave the stack, or every shortcut stays dead. Tests: Task 3 and Task 9.
- **A gesture is abandoned halfway.** Alt-Tab while holding D, or Tab/blur with a note picked up. The held-key state and pick-up state must reset, so there is no phantom reveal on a later plain ↓ and no note left floating. Tests: Task 2 and Task 14.
- **A mouse user clicks into a text field and types.** Browsers match `:focus-visible` on text fields even on click, so no ring may appear. Tests: Task 1 and Task 21.
- **The focus ring is clipped by an overflow container** (library header `.hdr-scroll`, card gutters, board lists, phone width), making focus invisible. Test: the Task 19 helper `expectFocusVisible`, used at every walkthrough step, plus the 390px pass in Task 21.

---

## Established facts (2026-11-27, on this branch)

| Question | Answer |
|---|---|
| Install | `frontend/node_modules` was incomplete (missing vitest, jsdom, motion, testing-library). **Run `cd frontend && npm ci` first.** |
| Unit tests | `cd frontend && npx vitest run` (a single file: `npx vitest run src/keyboard/registry.test.ts`). Baseline: **55 files, 286 tests, all passing. No pre-existing failures.** |
| Typecheck | `cd frontend && npx tsc --noEmit`. Clean on the baseline. |
| Build (what CI runs) | `cd frontend && npm run build` (`tsc && vite build`). CI runs only `npm ci` and the build. It does not run vitest. |
| Lint | None. There is no eslint, prettier or biome config. |
| Playwright | Not installed (not in `package.json` or `node_modules`, no config). Browsers are cached in `~/.cache/ms-playwright` (chromium-1228, firefox-1532). |
| Raw iframe origin | **Same-origin.** `getRawFileUrl` (`api.ts:1417`) is `${VITE_API_BASE_URL ?? ''}/api/v1/papers/{id}/raw`. The variable is unset in dev, where the Vite proxy forwards `/api` → `:8000`. Production nginx and compose serve the SPA and `/api` on one host. The iframe has `sandbox="allow-same-origin"` and gets `X-Frame-Options: SAMEORIGIN` and CSP `script-src 'none'`. `lib/rawFrameSync.ts` already reads `contentDocument`. → Use the spec §6 same-origin branch: forward `?`/Escape from the iframe document. |
| Local stack | Not realistic. It needs Postgres+pgvector, Redis, Celery, extraction and LLMs, and nothing is running (no 5432/6379/8000, no redis-server). → Use the spec's fallback: Vite dev server plus Playwright `page.route` canned responses. |
| Test setup | Config lives in `vite.config.ts` under `test: { environment: 'jsdom', setupFiles: ['./src/test/setup.ts'] }`. Globals are off, so import from `vitest`. The setup stubs matchMedia (`motionPrefs`), IntersectionObserver and ResizeObserver. |

## Decisions for "Left to the builder"

1. **Module layout.** Everything lives under `frontend/src/keyboard/`:
   - `dom.ts`, `modality.ts`, `catalog.ts`, `registry.ts`
   - `hooks.ts`: `useShortcut`, `useLayer`, `useScreenRegion`, `useRegistryVersion`
   - `focus.ts`, `SkipLink.tsx`, `guide.ts`, `KeyboardGuide.tsx`, `KeyboardButton.tsx`, `useMenuKeys.ts`, `usePickup.ts`

   The registry is a plain module. Its single `window` listener installs lazily on first use, so no provider is needed.
2. **Focus ring.** `outline: 2px solid var(--focus-ring); outline-offset: 2px`. Screen regions use `outline-offset: -2px`. `--focus-ring` is `oklch(0.48 0.16 38)` in light and `oklch(0.80 0.12 55)` in `.dark`. Text fields show the ring only after keyboard navigation (an `html[data-modality]` flag), so clicking into a field never shows it.
3. **Pick-up key and step sizes.** The pick-up key is **`M`** everywhere. Card grips, which are role=button, also accept Enter and Space.
   - Sticky notes move 10px, or 40px with Shift.
   - BookNotes icons move 8px, or 40px with Shift.
   - The chat divider moves 2 points of chat width, or 10 with Shift. Home sets 20% and End sets 75%.
   - When stacking note cards, the arrows cycle through drop targets in page order.
4. **Keyboard button position.** In each screen it goes just before the user menu or avatar:
   - Library: before the divider at `LibraryView.tsx:~590`.
   - Article reader: before the `reader-sep` near `:2244`, using class `reader-chip`.
   - Book reader, raw viewer, PDF viewer and desk: just before `<UserMenuInline/>`.
   - Landing: first item of `.landing-top-actions`.
   - Auth sheet: right end of the AuthForm title row.
   - Waiting room: first row of the card.
5. **PR split.** Phases 1–5 below, one PR each. Each phase leaves the app working and the test suite green.

Other builder calls, each stated once:
- **RTL:** arrows are physical, with no mirroring. The guide says so.
- **`?` under layers:** `?` is inactive while a dialog or menu is open (spec §3 "only that layer's shortcuts and Escape").
- **Phone width:** the Keyboard label is hidden below 640px. The button keeps its icon and `aria-label="Keyboard"`, so it never reflows the bar.
- **Lightbox:** `ImageLightbox` shows one image, so it gets no arrow keys. Images eligible for the lightbox become Tab stops.
- **Processing overlay:** `ProcessingOverlay`, which covers the whole screen, traps focus.
- **BetaBadge:** its element-level Escape (`BetaBadge.tsx:30`) already wins under rule (2), so it stays unchanged.

## File map

| File | Responsibility |
|---|---|
| `src/keyboard/dom.ts` | `isTypingTarget` (duck-typed, so it also works for iframe documents) |
| `src/keyboard/modality.ts` | Sets `html[data-modality="keyboard" or "pointer"]` |
| `src/keyboard/catalog.ts` | Static catalog of every shortcut and how-to line, with scope labels |
| `src/keyboard/registry.ts` | The single listener: dispatch rules, layer stack, current screen, held keys |
| `src/keyboard/hooks.ts` | React bindings for the registry and the main region |
| `src/keyboard/focus.ts` | Main region registry, route-change focus, `neighbourFor` |
| `src/keyboard/SkipLink.tsx`, `guide.ts`, `KeyboardGuide.tsx`, `KeyboardButton.tsx` | Skip link, guide open state, guide Sheet, top-bar button |
| `src/keyboard/useMenuKeys.ts` | Roving focus for `role="menu"` |
| `src/keyboard/usePickup.ts` | Generic pick-up / move / drop / cancel |
| `src/views/useReaderShortcuts.ts` | ArticleReader key → action map (testable without rendering the 2.4k-line reader) |
| `src/views/chatWidth.ts` | Divider key → width maths |
| `frontend/e2e/*`, `frontend/playwright.config.ts` | Keyboard-only walkthrough and mouse regression |

---

# Phase 1 — Foundation (PR 1)

### Task 1: Global focus ring, input modality, focus-within reveals

**Files:**
- Create: `frontend/src/keyboard/dom.ts`, `frontend/src/keyboard/modality.ts`, `frontend/src/keyboard/modality.test.ts`, `frontend/src/keyboard/focusStyles.test.ts`
- Modify: `frontend/src/index.css`:
  - Token blocks: `:root` 9-33, `.dark` 35-52.
  - `outline: none` at 100, 264, 482, 772, 1104, 1322, 2239, 2301, 2893, 3207, 3389, 3791, 3843, 4178.
  - Rule `.paper-card:has(.paper-open:focus-visible)` at 109.
  - `.card-grip` reveal at 2070-2072.
- Modify: `frontend/src/views/AuthForm.tsx:101,111,129` (drop the `outline-none` class).
- Modify, removing inline `outline: 'none'`: `App.tsx:1245`, `views/RawFilesPanel.tsx:134`, `views/PdfViewer.tsx:138`, `views/ChatPane.tsx:831`, `views/LibraryView.tsx:671`, `components/ExportWizard.tsx:127`.
- Modify: `frontend/src/AppProviders.tsx:15-22` (install the tracker).

**Interfaces:**
- Produces: `isTypingTarget(target: EventTarget | null): boolean` in `dom.ts`.
  - True for TEXTAREA, SELECT and contenteditable, and for INPUT unless its `type` is checkbox, radio, button, submit, reset, range, file, color or image.
  - Uses `tagName` and `isContentEditable` only, never `instanceof`.
- Produces: `installModalityTracker(doc?: Document): () => void` in `modality.ts`.
  - Capture-phase `keydown` sets `data-modality="keyboard"` when `key === 'Tab'` or the target is not a typing target.
  - Capture-phase `pointerdown` sets `"pointer"`.
  - Returns the uninstaller.

- [ ] **Step 1: Write the failing tests**

```ts
// modality.test.ts
it('typing into a field after a click keeps pointer modality', () => {
  installModalityTracker(); fireEvent.pointerDown(input); fireEvent.keyDown(input, { key: 'a' });
  expect(document.documentElement.dataset.modality).toBe('pointer');
});
it('Tab switches to keyboard, also from inside a field', () => { fireEvent.keyDown(input, { key: 'Tab' }); expect(...modality).toBe('keyboard'); });
it('Enter on a button switches to keyboard; pointerdown switches back', ...);
it('uninstall removes the listeners', ...);
it('isTypingTarget: input[type=text|search|email], textarea, select, contenteditable true; checkbox/button false', ...);

// focusStyles.test.ts — import css from '../index.css?raw'; tsx = import.meta.glob('../**/*.tsx', { query: '?raw', import: 'default', eager: true })
it('has no outline:none left except the pointer-modality text-field rule and .paper-open', () => {
  expect(css.match(/outline:\s*(none|0)\b/g)?.length).toBe(2);
});
it('no component sets inline outline none or the outline-none class', () => {
  for (const [path, src] of Object.entries(tsx)) expect(src, path).not.toMatch(/outline:\s*['"]none['"]|\boutline-none\b/);
});
it('--focus-ring has >= 3:1 contrast against --bg, --bg-2, --bg-3 in :root and .dark', ...);
it('every descendant revealed on :hover is also revealed on :focus-within', ...);
// the last one checks rules whose selector has `X:hover Y` and body sets `opacity: 1` or `visibility: visible`:
// each `X:hover Y` must have a matching `X:focus-within Y` in the same file
```

Contrast helper, inside the test file:
1. Convert `oklch(L C H)` to OKLab with `a = C·cos h` and `b = C·sin h`.
2. Compute `l' = L+0.3963377774a+0.2158037573b`, `m' = L−0.1055613458a−0.0638541728b`, `s' = L−0.0894841775a−1.2914855480b`, then cube each one.
3. Convert to linear sRGB: `R = 4.0767416621l−3.3077115913m+0.2309699292s`, `G = −1.2684380046l+2.6097574011m−0.3413193965s`, `B = −0.0041960863l−0.7034186147m+1.7076147010s`. Clamp each to 0..1.
4. `Y = 0.2126R+0.7152G+0.0722B`.
5. The ratio is `(Ymax+0.05)/(Ymin+0.05)`.

Compare only variables the block itself defines.

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/keyboard`
Expected: FAIL. The modules don't exist yet, and the CSS still has 14 `outline: none`.

- [ ] **Step 3: Implement**

`index.css`:
- Add `--focus-ring` to `:root` and `.dark`.
- Right after the `.dark` block (before `html, body, #root` at 54), add:
  - `:focus-visible { outline: 2px solid var(--focus-ring); outline-offset: 2px; }`
  - `html:not([data-modality='keyboard']) :is(input:not([type=checkbox],[type=radio],[type=button],[type=submit],[type=reset],[type=range],[type=file],[type=color],[type=image]), textarea, select, [contenteditable]):focus-visible { outline: none; }`
- Delete the `outline: none` declaration from each of the 13 input rules. Keep their `:focus` border-colour rules.
- Keep `.paper-open { outline: none }` (100). The ring is drawn by rule 109, so change 109's outline colour to `var(--focus-ring)`.
- Add `.deck:focus-within .card-grip` to the 2070 selector list.
- Fix anything else the hover/focus-within test reports.

Other files:
- Remove the 6 inline `outline: 'none'` styles and the 3 AuthForm `outline-none` classes.
- `AppProviders`: `useEffect(() => installModalityTracker(), [])`.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `cd frontend && npx vitest run`
Expected: all pass (286 + new).

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): global focus ring with input modality and focus-within reveals"
```

### Task 2: Shortcut catalog and registry core

**Files:**
- Create: `frontend/src/keyboard/catalog.ts`, `frontend/src/keyboard/registry.ts`, `frontend/src/keyboard/catalog.test.ts`, `frontend/src/keyboard/registry.test.ts`

**Interfaces:**
- Consumes: `isTypingTarget` (Task 1).
- Produces in `catalog.ts`:
```ts
export type ScreenScope = 'landing' | 'waiting' | 'library' | 'reader' | 'book' | 'raw' | 'desk';
export type LayerScope = 'marginalia';
export type Scope = 'global' | ScreenScope | LayerScope;
export interface CatalogEntry { id: string; scope: Scope; kind: 'shortcut' | 'howto'; key?: string; keys: string; description: string }
export const CATALOG /* = [...] as const satisfies readonly CatalogEntry[] */;
export type ShortcutId = Extract<(typeof CATALOG)[number], { kind: 'shortcut' }>['id'];
export const SCOPE_LABELS: Record<Scope, string>;
export function catalogEntry(id: string): CatalogEntry | undefined;
```
- Produces in `registry.ts`:
```ts
export type ShortcutHandler = (e: KeyboardEvent) => boolean | void; // false = not handled, keep looking
export function registerShortcut(id: ShortcutId, handler: ShortcutHandler): () => void; // throws Error(`Unknown shortcut: ${id}`)
export function pushLayer(layer: { onEscape: () => void; scope?: LayerScope }): () => void;
export function setScreen(scope: ScreenScope): () => void;   // release only clears if still current
export function getScreen(): ScreenScope | null;
export function registeredIds(scope: Scope): ShortcutId[];
export function layerDepth(): number;
export function subscribe(fn: () => void): () => void;       // fires on register/unregister/layer/screen change
export function getVersion(): number;
export function handleKeydown(e: KeyboardEvent): void;       // also used by iframe forwarding (Task 13) and useFocusTrap (Task 3)
export function __resetRegistry(): void;                     // tests only: clears state and removes listeners
```

**Catalog (exact copy).** The `key` field is a `KeyboardEvent.key` value, or the chord `held+key`.

| id | scope | kind | key | keys | description |
|---|---|---|---|---|---|
| global.tab | global | howto | | Tab / Shift+Tab | Move between items |
| global.activate | global | howto | | Enter / Space | Press / open |
| global.arrows | global | howto | | Arrow keys | Move inside lists and menus (arrows follow the screen, also in Arabic text) |
| global.scroll | global | howto | | ↑ ↓ / PgUp PgDn / Space / Home End | Scroll the page or reading area |
| global.escape | global | howto | | Esc | Close / go back |
| global.guide | global | shortcut | `?` | ? | Open this guide |
| library.open | library | howto | | Enter | Open the focused paper (card or list row) |
| library.actions | library | howto | | Tab | Reach a paper's buttons: rename, move to a shelf, delete |
| reader.ask | reader | shortcut | `a` | A | Ask the AI about the selection or this spot |
| reader.note | reader | shortcut | `n` | N | Add your own note |
| reader.bookmark | reader | shortcut | `b` | B | Bookmark this spot |
| reader.contents | reader | shortcut | `i` | I | Show or hide contents, bookmarks and notes |
| reader.desk | reader | shortcut | `p` | P | Open the desk |
| reader.cancel | reader | shortcut | `Escape` | Esc | Close the note or question you are writing |
| reader.reveal | reader | shortcut | `ArrowRight` | → | Reveal the next step |
| reader.stack | reader | howto | | M, arrows, Enter | Stack note cards: focus a card's grip, press M, pick a card with the arrows, Enter to drop, Esc to cancel |
| marginalia.close | marginalia | shortcut | `i` | I | Close this panel |
| book.reveal | book | shortcut | `d+ArrowDown` | Hold D + ↓ | Reveal the next part |
| book.threadUp | book | shortcut | `Escape` | Esc | Go up one sub-thread level |
| book.resize | book | howto | | ← → (Shift = bigger), Home / End | Resize the chat panel from the divider |
| book.notes | book | howto | | M, arrows, Enter | Move a margin note: focus its icon, press M, move with the arrows (Shift = bigger steps), Enter to drop (drop on another note to stack), Esc to cancel |
| raw.pages | raw | howto | | PgUp / PgDn | Previous / next PDF page |
| raw.frame | raw | howto | | Shift+Tab | Leave the page area (? and Esc also work inside it) |
| desk.edit | desk | howto | | Enter | Edit the focused sticky note (Esc stops editing, Ctrl+Enter saves) |
| desk.move | desk | howto | | M, arrows, Enter | Move a sticky note: select it, press M, use arrows, Enter to drop |

`SCOPE_LABELS`:

| Scope | Label |
|---|---|
| global | Everywhere |
| landing | On the home page |
| waiting | In the waiting room |
| library | In the library |
| reader | In the reader |
| book | In the book reader |
| raw | In the original file view |
| desk | On the desk |
| marginalia | In the contents panel |

**Dispatch algorithm (`handleKeydown`).** The listeners install on the first `registerShortcut`, `pushLayer` or `setScreen`: `window` keydown → `handleKeydown`, plus keyup and blur for held keys.

1. Return if `e.defaultPrevented`, `e.ctrlKey`, `e.metaKey`, `e.altKey` or `e.isComposing`.
2. Normalise the key. If `e.key` is a single non-ASCII character and `e.code` matches `/^Key([A-Z])$/`, use that letter in lower case.
3. Track held keys. On a letter keydown whose target is not a typing target, add it to `held`. Remove it on keyup. Clear `held` on window blur.
4. If the target is a typing target and the key is not `Escape`, return.
5. If layers are open: on `Escape`, `preventDefault()`, call the top layer's `onEscape()` and return. Otherwise the candidates are shortcuts whose scope equals the top layer's `scope` (none if the layer has no scope).
6. With no layers open, the candidates are shortcuts for `getScreen()` first, then `global`.
7. Matching: entry `key === k`, or for a chord `x+K`, `K === k && held.has(x)`. Try the most recently registered first. If a handler returns anything other than `false`, `preventDefault()` and stop.

- [ ] **Step 1: Write the failing tests** (`registry.test.ts`, `afterEach(__resetRegistry)`)

```ts
it('runs a screen shortcut for its key and prevents default', ...)          // setScreen('reader'); register 'reader.ask'; keyDown(document.body,{key:'a'}) → spy called, event.defaultPrevented
it('ignores bare keys while typing in input, textarea, select and contenteditable', ...)
it('Escape while typing still reaches the top layer', ...)                  // pushLayer({onEscape}); keyDown(textarea,{key:'Escape'}) → onEscape called
it('ignores events already defaultPrevented by a focused widget', ...)
it('ignores ctrl/meta/alt combinations and IME composition', ...)
it('suppresses screen and global shortcuts while a layer is open; layer-scoped ones run', ...) // '?' and 'a' not called; pushLayer({scope:'marginalia'}) + 'marginalia.close' called
it('Escape closes only the most recently pushed layer', ...)               // two layers → only second onEscape; after pop → first
it('popping a layer restores screen shortcuts', ...)
it('only the current screen and global shortcuts run; screen beats global', ...)
it('a handler returning false lets the next candidate run and leaves defaultPrevented false', ...)
it('d+ArrowDown fires only while d is held; keyup and window blur clear it; d typed in a field does not count', ...)
it('letter shortcuts work on a non-Latin layout via event.code', ...)      // {key:'ش', code:'KeyA'} → reader.ask
it('registerShortcut throws for an unknown id; the unregister function removes it', ...)
```

`catalog.test.ts`:
```ts
it('ids are unique and every shortcut entry has a key', ...)
it('every useShortcut call in src uses a catalog shortcut id', ...) // import.meta.glob('../**/*.{ts,tsx}', raw); regex /useShortcut\(\s*'([^']+)'/g
it('every scope has a label', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/keyboard/registry.test.ts src/keyboard/catalog.test.ts`
Expected: FAIL (modules missing).

- [ ] **Step 3: Implement `catalog.ts` and `registry.ts`** as specified above.

- [ ] **Step 4: Run the tests and confirm they pass**

Run: `cd frontend && npx vitest run src/keyboard`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add frontend/src/keyboard && git commit -m "feat(keyboard): shortcut catalog and central registry"
```

### Task 3: React hooks and layer integration in useFocusTrap and Sheet

**Files:**
- Create: `frontend/src/keyboard/hooks.ts`, `frontend/src/keyboard/hooks.test.tsx`
- Modify: `frontend/src/motion/useFocusTrap.ts` (options; Escape branch ~138-144)
- Modify: `frontend/src/motion/motion.test.tsx` (add a nested-Sheet test)

**Interfaces:**
- Consumes: `registerShortcut`, `pushLayer`, `subscribe`, `getVersion`, `handleKeydown` (Task 2).
- Produces:
```ts
export function useShortcut(id: ShortcutId, handler: ShortcutHandler, enabled?: boolean /* default true */): void; // latest handler via ref; registration depends only on [id, enabled]
export function useLayer(active: boolean, onEscape: () => void, scope?: LayerScope): void; // useLayoutEffect on [active, scope]; latest onEscape via ref (stack position stable across re-renders)
export function useRegistryVersion(): number; // useSyncExternalStore(subscribe, getVersion)
```
- `useFocusTrap` gets a new option, `layerScope?: LayerScope`. While `active`, it calls `useLayer(active, () => { if (shouldHandleEscape?.() === false) return; onEscape?.(); }, layerScope)`. Every `Sheet`, `MarginaliaPanel`, `RawFilesPanel` and DeskView drawer is now a layer.
- Change the returned handler's Escape branch to: `if (shouldHandleEscape && !shouldHandleEscape()) return; event.stopPropagation(); handleKeydown(event.nativeEvent); return;`. The `stopPropagation` keeps the not-yet-migrated window listeners from also seeing Escape, as today. Tab wrapping is unchanged. `shouldHandleEscape` stays until Task 8.

- [ ] **Step 1: Write the failing tests**

```ts
// hooks.test.tsx
it('useShortcut registers on mount and unregisters on unmount', ...)        // registeredIds('reader') contains/not contains 'reader.ask'
it('useShortcut calls the latest handler without re-registering', ...)
it('useShortcut with enabled=false registers nothing', ...)
it('useLayer pushes while active and pops when deactivated and when unmounted while active', ...) // layerDepth() 1 → 0 on unmount
it('useLayer keeps its stack position across re-renders', ...)
// motion.test.tsx
it('Escape with two Sheets open closes only the top one', ...)            // both onClose spies; only second called
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/keyboard/hooks.test.tsx src/motion/motion.test.tsx`
Expected: FAIL (hooks missing; nested test fails because both handle Escape independently).

- [ ] **Step 3: Implement `hooks.ts` and the `useFocusTrap` changes**

- [ ] **Step 4: Run the full suite**

Run: `cd frontend && npx vitest run`
Expected: all pass, including the existing Sheet, ConfirmDialog, ReaderPanels, RawFilesPanel and DeskView drawer Escape tests.

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): registry hooks; focus traps join the layer stack"
```

### Task 4: Main regions, skip link, focus on screen change

**Files:**
- Create: `frontend/src/keyboard/focus.ts`, `frontend/src/keyboard/SkipLink.tsx`, `frontend/src/keyboard/focus.test.tsx`, `frontend/src/App.routeFocus.test.tsx`
- Modify: `frontend/src/keyboard/hooks.ts` (add `useScreenRegion`)
- Modify: `frontend/src/AppProviders.tsx:15-22` (put `<SkipLink/>` before `{children}`)
- Modify: `frontend/src/index.css` (`.skip-link`, `[data-screen-region]:focus-visible { outline-offset: -2px }`)
- Modify: `frontend/src/App.tsx`. Move the `pageTransitionKey` expression from `:698` above the first early return at `:672`, and add the screen-key effect there.
- Modify the screens listed in the table below.

**Interfaces:**
- Consumes: `setScreen` (Task 2).
- Produces:
```ts
// focus.ts
export function registerMainRegion(el: HTMLElement, opts?: { placeholder?: boolean }): () => void;
export function focusMain(): boolean;          // focuses current region; false if none
export function requestRouteFocus(): void;     // pending = true; flush on next requestAnimationFrame
export function neighbourFor(el: Element, itemSelector: string): HTMLElement | null; // next match after el (outside el) in document order, else previous, else null
export function __resetFocus(): void;
// hooks.ts
export function useScreenRegion(scope: ScreenScope, ref: RefObject<HTMLElement | null>, opts?: { placeholder?: boolean }): void; // useEffect on mount: setScreen + registerMainRegion; cleanup releases both
// SkipLink.tsx
export function SkipLink(): JSX.Element; // <button type="button" className="skip-link" onClick={() => focusMain()}>Skip to content</button>
```
- How it behaves:
  - `registerMainRegion` sets `data-screen-region` on the element, and the last element registered is the current one. If a route-focus request is pending, it schedules a flush.
  - When a region unregisters while it is a placeholder holding `document.activeElement`, it sets the request to pending, so focus hands off to the region that replaces it.
  - A flush focuses the current region with `{ preventScroll: true }` if it is connected, then clears the pending flag.
  - The skip link is a `<button>`, not `href="#…"`, so it never touches the hash router.
- App: `screenKey` mirrors the branch App renders: `null` while auth loads (:672), `'landing'` (:676), `'welcome'` (:692), `'waiting'` (:695), otherwise `pageTransitionKey`. A `useEffect` on `[screenKey]` calls `requestRouteFocus()` whenever a previous non-null key exists and differs. There is no focus move on first load.
  - `PageTransition` has no AnimatePresence and mounts one screen at a time, so the new region registers before App's effect runs.

| Screen | Where | Element | tabIndex | Scope |
|---|---|---|---|---|
| Landing (signed out and welcome) | `views/LandingView.tsx:56` | `<main className="landing-main">` | -1 | landing |
| Waiting room | `views/WaitingRoomView.tsx:52` | `<section aria-labelledby="waiting-title">` | -1 | waiting |
| Library (and processing) | `views/LibraryView.tsx:754` | `<main …thin-scroll>` | -1 | library |
| Reading, loading | `views/ReadingView.tsx:65-69` | Extract a `ReaderOpening` component in the same file that owns the `.reader-root` div, with `placeholder: true` | -1 | reader |
| Article | `views/ArticleReader.tsx:2282` | `.reader-scroll` (`scrollRef`, :299) | **0** | reader |
| Book | `views/BookReadingView.tsx:983` | `readerRef` div (:164) | **0** | book |
| Raw article | `views/RawArticleViewer.tsx:~110` | the `<iframe>` (`frameRef`) | native | raw |
| Raw PDF | `views/PdfViewer.tsx:~189` | `div.flex-1.overflow-auto` | **0** | raw |
| Desk, study | `views/DeskView.tsx:617` | `.desk-grid` (`mainRef`) | -1 | desk |
| Desk, notes | `views/DeskView.tsx:610` → `views/NoteWall.tsx` | `<section className="wall">`, receiving `mainRef` as the React 19 `ref` prop | -1 | desk |

- [ ] **Step 1: Write the failing tests**

```ts
// focus.test.tsx (afterEach __resetFocus/__resetRegistry)
it('focusMain focuses the latest registered region', ...)
it('a route request focuses the region present on the next frame', ...)    // register A; request; unregister A; register B → waitFor(activeElement === B)
it('registering without a request does not move focus', ...)
it('a focused placeholder hands focus to the region that replaces it', ...)
it('an unfocused placeholder does not hand off', ...)
it('neighbourFor returns the next match, else the previous, else null', ...)
it('SkipLink is the first Tab stop and moves focus to the main region', ...) // render <AppProviders><Stub/></AppProviders>; userEvent.tab() → skip link; Enter → region
// App.routeFocus.test.tsx — mocks as in App.gate.test.tsx; mocked LibraryView/DeskView render <main ref> + useScreenRegion
it('changing the hash moves focus to the new screen region', ...)          // #/library → focus a button → hash '#/desk' + hashchange → desk region focused
it('the first screen after load does not take focus', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/keyboard/focus.test.tsx src/App.routeFocus.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement `focus.ts`, `useScreenRegion`, `SkipLink`, the CSS, the App effect and the regions in the table**

`.skip-link`: `position: fixed; top: 8px; left: 8px; z-index: 1000; transform: translateY(-200%)`, and `transform: none` on `:focus-visible`. Use tokens for colours.

- [ ] **Step 4: Run the full suite**

Run: `cd frontend && npx vitest run`
Expected: all pass. In `AppProviders.test.tsx` and `App.gate.test.tsx`, update only DOM-order assertions, if any.

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): skip link, screen regions and focus on screen change"
```

### Task 5: Keyboard guide, `?`, and the Keyboard button in every top bar

**Files:**
- Create: `frontend/src/keyboard/guide.ts`, `frontend/src/keyboard/KeyboardGuide.tsx`, `frontend/src/keyboard/KeyboardButton.tsx`, `frontend/src/keyboard/KeyboardGuide.test.tsx`
- Modify: `frontend/src/components/Icons.tsx` (add `IconKeyboard`, same `base` props pattern)
- Modify: `frontend/src/AppProviders.tsx` (add `<KeyboardGuideHost/>` after `<ImageLightbox/>`)
- Modify: `frontend/src/index.css` (`.kbd-guide-btn`, `.kbd-guide-label` hidden at `max-width: 639px`, guide table styles using tokens)
- Modify, Keyboard button placement (see Decisions 4):
  - `views/LandingView.tsx:47`
  - `views/AuthForm.tsx` (title row)
  - `views/WaitingRoomView.tsx` (first row inside the section)
  - `views/LibraryView.tsx:~590`
  - `views/ArticleReader.tsx:~2243` (`className="reader-chip"`)
  - `views/BookReadingView.tsx:~948`
  - `views/RawArticleViewer.tsx:~105`
  - `views/PdfViewer.tsx:~183`
  - `views/DeskView.tsx:598`
- Modify tests: add `expect(screen.getByRole('button', { name: 'Keyboard' })).toBeInTheDocument()` to the first test of `views/LibraryView.motion.test.tsx`, `views/DeskView.mobile.motion.test.tsx` and `views/AuthForm.test.tsx`.

**Interfaces:**
- Consumes: `useShortcut`, `useRegistryVersion`, `getScreen`, `registeredIds`, `CATALOG`, `SCOPE_LABELS`, `Sheet`.
- Produces:
```ts
// guide.ts
export function openGuide(): void; export function closeGuide(): void; export function useGuideOpen(): boolean;
// KeyboardGuide.tsx
export function KeyboardGuide(): JSX.Element;      // content only
export function KeyboardGuideHost(): JSX.Element;  // <Sheet open onClose={closeGuide} labelledBy>; useShortcut('global.guide', openGuide); window 'hashchange' → closeGuide
// KeyboardButton.tsx
export function KeyboardButton(props: { className?: string }): JSX.Element;
// <button type="button" aria-label="Keyboard" className={className ?? 'kbd-guide-btn'} onClick={openGuide}><IconKeyboard/><span className="kbd-guide-label">Keyboard</span></button>
```
- Guide content and copy:
  - Heading "Keyboard controls" and a close button "Esc" with `aria-label="Close"`.
  - Section "Everywhere": every `global` entry.
  - Section `SCOPE_LABELS[getScreen()]`: the `shortcut` entries of that scope whose id is in `registeredIds(scope)`, plus all of that scope's `howto` entries. Omit the section when it is empty.
  - Toggle button "Show all screens" / "Show this screen only". The all-screens view lists every scope in `SCOPE_LABELS` order with all its catalog entries.
  - Each row shows `<kbd>{keys}</kbd>` and the description.
- Returning focus is left to `useFocusTrap` (`previouslyFocused`: the button, or where focus was when `?` was pressed).

- [ ] **Step 1: Write the failing tests**

```ts
it('the Keyboard button opens the guide; Escape closes it and returns focus to the button', ...)
it('? opens the guide when not typing, and not while typing in an input', ...)
it('lists exactly the registered shortcuts for the current screen', ...) // setScreen('reader'); register reader.ask + reader.note → rows 'Ask the AI…','Add your own note' present, 'Bookmark this spot' absent, 'Stack note cards…' (howto) present
it('Show all screens lists every scope heading', ...)
it('? does nothing while another layer is open', ...)
it('closes on hashchange', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/keyboard/KeyboardGuide.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement the guide, button and icon, and place the button in all 9 top bars**

- [ ] **Step 4: Run the full suite**

Run: `cd frontend && npx vitest run`
Expected: all pass, including the 3 new "Keyboard" assertions.

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): keyboard guide, ? shortcut and Keyboard button in every top bar"
```

**Phase 1 gate:** `cd frontend && npx vitest run && npx tsc --noEmit && npm run build` must all succeed. Then run `npm run dev`, Tab through landing, library and a reader, and check by eye that the ring is visible in each top bar.

---

# Phase 2 — Library, shared menus, dialogs and popovers (PR 2)

### Task 6: Menu keyboard navigation (UserMenu, StudyChat conversation list)

**Files:**
- Create: `frontend/src/keyboard/useMenuKeys.ts`, `frontend/src/keyboard/useMenuKeys.test.tsx`
- Modify: `frontend/src/components/UserMenu.tsx`:
  - Remove Escape from the window effect at 47-69. Keep mousedown, resize and scroll.
  - Add `onKeyDown` to the `.user-menu-pop` menu at 90.
  - The trigger is `nameRef` (75-87).
- Modify: `frontend/src/views/StudyChat.tsx`, `ConversationSwitch`:
  - Remove Escape from the effect at 502-509.
  - Add a `triggerRef` on the toggle at 514-516.
  - Add `onKeyDown` on the `role="menu"` list at 528.
- Modify: `frontend/src/components/UserMenu.test.tsx` (add a keyboard test)

**Interfaces:**
- Consumes: `useLayer` (Task 3).
- Produces:
```ts
export function useMenuKeys(opts: {
  open: boolean; menuRef: RefObject<HTMLElement | null>; triggerRef: RefObject<HTMLElement | null>; close: () => void;
}): (e: React.KeyboardEvent<HTMLElement>) => void;
```
- How it behaves:
  - When `open` becomes true, focus the first `[role="menuitem"]:not([disabled])` on the next animation frame, because the menus are portaled and animated.
  - While open, call `useLayer(open, closeAndReturn)`, where `closeAndReturn` is `close()` followed by `triggerRef.current?.focus()`.
  - Handler: ArrowDown and ArrowUp move with wrap-around. Home and End jump to the first and last item. Tab and Shift+Tab call `closeAndReturn`. Every handled key calls `preventDefault`. Enter and Space stay native, since the items are buttons.

- [ ] **Step 1: Write the failing tests**

```ts
// useMenuKeys.test.tsx (harness: trigger button + role=menu with 3 role=menuitem buttons)
it('opening focuses the first item', ...)
it('ArrowDown/ArrowUp move with wrap; Home/End jump', ...)
it('Escape closes and returns focus to the trigger', ...)
it('Tab closes the menu and returns focus to the trigger', ...)
it('the guide shortcut ? is suppressed while the menu is open', ...)
// UserMenu.test.tsx
it('keyboard: Enter on the avatar opens the menu with "About 9XAIPal" focused; ArrowDown focuses Sign out; Escape returns to the avatar', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/keyboard/useMenuKeys.test.tsx src/components/UserMenu.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement the hook and wire it into UserMenu and ConversationSwitch**

- [ ] **Step 4: Run the full suite** (`npx vitest run`, all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): arrow-key menus for the user menu and study chat list"
```

### Task 7: Library keyboard gaps (list rows, focus after delete, processing overlay)

**Files:**
- Modify: `frontend/src/views/LibraryView.tsx`:
  - `PaperRow` `m.div` at 1289-1293.
  - `handleDelete` at 321-337.
- Modify: `frontend/src/views/ProcessingOverlay.tsx`:
  - Card `data-testid="processing-card"` at ~222.
  - Cancel button at 254.
- Create: `frontend/src/views/LibraryView.keyboard.test.tsx` (copy the `vi.hoisted` api/motion mocks from `LibraryView.motion.test.tsx`), `frontend/src/views/ProcessingOverlay.keyboard.test.tsx`

**Interfaces:**
- Consumes: `neighbourFor`, `focusMain` (Task 4), `useFocusTrap`.
- PaperRow:
  - Set `tabIndex={renaming ? undefined : 0}`.
  - Add `onKeyDown`: when `e.target === e.currentTarget` and the key is Enter or Space, `preventDefault()` and `onOpen()`.
  - Add no `role`, because the row contains buttons.
- `handleDelete`:
  - Before the confirm, take `item = (document.activeElement as HTMLElement | null)?.closest('.paper-card, .paper-row')` and `next = item ? neighbourFor(item, '.paper-open, .paper-row') : null`.
  - After a successful delete and `setPapers`, run `requestAnimationFrame(() => next?.isConnected ? next.focus() : focusMain())`.
- ProcessingOverlay:
  - Call `useFocusTrap({ active: true, containerRef: cardRef })`.
  - Give the card `tabIndex={-1}` and `onKeyDown={trap}`.
  - It becomes a layer whose Escape does nothing, because cancelling processing stays an explicit button.

- [ ] **Step 1: Write the failing tests**

```ts
it('list row opens the paper with Enter and with Space', ...)
it('Enter on a row action button does not open the paper', ...)
it('deleting a paper moves focus to the next paper, or the previous one when it was last', ...) // confirm mocked true, deletePaper resolves
it('processing overlay keeps Tab inside its card', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/views/LibraryView.keyboard.test.tsx src/views/ProcessingOverlay.keyboard.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass, including `LibraryView.motion.test.tsx` and its `firstElementChild` drop test)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): library rows, focus after delete, trapped processing overlay"
```

### Task 8: ImageLightbox as a layer, keyboard-openable; remove lightbox guards

**Files:**
- Modify: `frontend/src/components/ImageLightbox.tsx`:
  - Delegated click at 48-66.
  - Window Escape effect at 74-76 (delete it).
  - Backdrop at 85-88.
  - The `.lightbox-close` button.
- Modify: `frontend/src/views/MarginaliaPanel.tsx`:
  - Remove `shouldHandleEscape` at 140.
  - Delete the duplicate window Escape listener at 150-155.
- Modify: `frontend/src/motion/useFocusTrap.ts` (delete the now-unused `shouldHandleEscape` option and its two uses from Task 3)
- Modify: `frontend/src/components/ImageLightbox.motion.test.tsx` (add tests)

**Interfaces:**
- Consumes: `useFocusTrap` (a layer since Task 3).
- ImageLightbox:
  - Call `useFocusTrap({ active: open, containerRef: backdropRef, initialFocusRef: closeRef, onEscape: close })`, with `onKeyDown` on the backdrop.
  - Keep its own body-overflow lock and don't pass `lockScroll`.
  - Extract `isEligible(img: HTMLImageElement): boolean`, using the existing `EXCLUDED` selector and `naturalWidth >= 80`. Use it for both paths below.
  - At mount, set `tabIndex = 0` on eligible complete `document.images`. Also listen with `document.addEventListener('load', onImgLoad, true)`, capture phase, because image `load` doesn't bubble.
  - On document `keydown`, Enter or Space on an eligible `IMG` target calls `preventDefault` and opens it.
  - It shows one image only, so there are no arrow keys.

- [ ] **Step 1: Write the failing tests**

```ts
it('an eligible image is a Tab stop; Enter opens the lightbox with focus on "Close image"', ...)
it('Escape closes the lightbox and returns focus to the image', ...)
it('Tab stays inside the lightbox', ...)
it('small (<80px) or excluded images get no tabindex', ...)
```

`ReaderPanels.motion.test.tsx:~119` (lightbox above Marginalia, Escape closes only the lightbox) must keep passing. If that test fakes the lightbox by appending a bare `.lightbox-backdrop` div, change it to open the real `<ImageLightbox/>` by clicking an `<img>` with `naturalWidth` stubbed, as `ImageLightbox.motion.test.tsx` does. The asserted behaviour stays the same.

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/components/ImageLightbox.motion.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement and remove the guards**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): keyboard-openable lightbox as a focus-trapped layer"
```

### Task 9: Citation popovers (CitationRef, BibCitationRef)

**Files:**
- Modify: `frontend/src/views/CitationRef.tsx`:
  - The effect at 35-53: keep the pointerdown outside-click, delete the document Escape listener and the `.lightbox-backdrop` guard at 42/47.
  - `cite-wrap` at 73.
- Modify: `frontend/src/views/BibCitationRef.tsx` (effect at 69-84, same changes; guard at 76/81; wrap at 168)
- Create: `frontend/src/views/CitationRef.keyboard.test.tsx`

**Interfaces:**
- Consumes: `useLayer`.
- In each component:
  - Add `triggerRef` on the `cite-chip` Pressable.
  - Call `useLayer(open, () => { setOpen(false); triggerRef.current?.focus(); })`.
  - On `cite-wrap`, add `onBlur={(e) => { if (e.relatedTarget && !wrapRef.current?.contains(e.relatedTarget as Node)) setOpen(false); }}`.
- The peek renders inside `cite-wrap` after the trigger (not portaled), so Tab reaches its links natively.

- [ ] **Step 1: Write the failing tests**

```ts
it('Escape closes the popover and returns focus to its trigger', ...)
it('Tab reaches the popover links; tabbing past them closes the popover', ...)
it('unmounting an open popover restores screen shortcuts', ...) // layerDepth() back to 0
it('BibCitationRef: Escape closes and returns focus to its trigger', ...)
```

`CitationRef.motion.test.tsx` (lightbox above popover) must keep passing.

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/views/CitationRef.keyboard.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): citation popovers as layers with focus return"
```

**Phase 2 gate:** `npx vitest run && npx tsc --noEmit && npm run build`.

---

# Phase 3 — Readers (PR 3)

### Task 10: ArticleReader shortcuts through the registry

**Files:**
- Create: `frontend/src/views/useReaderShortcuts.ts`, `frontend/src/views/useReaderShortcuts.test.tsx`
- Modify: `frontend/src/views/ArticleReader.tsx`:
  - Delete the listener at 1353-1408 and the ArrowRight listener at 2073-2084.
  - Call the hook once.
- Modify: `frontend/src/views/MarginaliaPanel.tsx:134-141`:
  - Pass `layerScope: 'marginalia'` to `useFocusTrap`.
  - Add `useShortcut('marginalia.close', onClose, open)`.
- Modify: `frontend/src/views/DeckCard.tsx:229`. The ArrowLeft, ArrowRight and Space handler must call `e.preventDefault()` for keys it handles, so it beats `reader.reveal` under rule (2). Add the call if it is missing.
- Modify: `frontend/src/views/ReaderPanels.motion.test.tsx` (add one test)

**Interfaces:**
- Consumes: `useShortcut`.
- Produces:
```ts
export interface ReaderShortcutActions {
  ask(): void; note(): void; bookmark(): void; toggleContents(): void; openDesk(): void; cancel(): void;
  revealNext: (() => void) | null; // null when not stepping
}
export function useReaderShortcuts(actions: ReaderShortcutActions): void;
// reader.ask→ask, reader.note→note, reader.bookmark→bookmark, reader.contents→toggleContents,
// reader.desk→openDesk, reader.cancel→cancel, reader.reveal→revealNext (enabled = revealNext !== null)
```
- ArticleReader moves the bodies from 1353-1408 into the actions verbatim:
  - `ask`: `captureSelection(articleRef.current) ? openComposerFromSelection() : openComposerAtViewport()`.
  - `note`: the same pattern with the personal composer.
  - `bookmark`: `bookmarkFromSelection` or `bookmarkHere`.
  - `toggleContents`: `setPanel(p => p ? null : 'contents')`.
  - `openDesk`: `onOpenDesk?.(deskScopeRef.current ?? 'library')`.
  - `cancel`: clears composer, personalComposer and pill.
  - `revealNext`: `stepping ? revealNext : null`.

- [ ] **Step 1: Write the failing tests**

```ts
it('a, n, b, i, p and Escape call their actions on the reader screen', ...)
it('letters do nothing while typing in a textarea; Escape still cancels', ...)
it('nothing fires while a layer is open; Escape closes the layer instead of cancelling', ...)
it('ArrowRight reveals only while stepping, and not when a focused widget prevented it', ...)
// ReaderPanels.motion.test.tsx
it('i closes the contents panel when focus is on a panel button', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/views/useReaderShortcuts.test.tsx src/views/ReaderPanels.motion.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement and delete both old listeners**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "refactor(keyboard): article reader shortcuts move to the registry"
```

### Task 11: Book reader D+↓ and ChatPane keyboard

**Files:**
- Modify: `frontend/src/views/BookReadingView.tsx`:
  - Delete the listeners at 656-675 and the `dPressed` ref at 165.
  - Replace them with `useShortcut('book.reveal', () => revealNext())`.
- Modify: `frontend/src/views/ChatPane.tsx`:
  - User bubble at 888.
  - Replace the Escape effect at 178-188, including its `.lightbox-backdrop` guard, with `useShortcut('book.threadUp', () => popSubThread(), threadStack.length > 0)`.
  - Picker: trigger at ~565, popup at 598, rows at ~615.
- Create: `frontend/src/views/ChatPane.keyboard.test.tsx` (mocks as in `ChatPane.motion.test.tsx`)

**Interfaces:**
- Consumes: `useShortcut`, `useMenuKeys`.
- User bubble: when `openThread` is defined, add `role="button"` and `tabIndex={0}`, and an `onKeyDown` where Enter or Space calls `preventDefault` and `openThread()`. The assistant bubble already has its "Thread →" button (965-977), so it is unchanged.
- Picker:
  - Add `triggerRef` and `role="menu"` on the popup, and `role="menuitem"` on the rows.
  - Call `const onMenuKey = useMenuKeys({ open: pickerOpen, menuRef, triggerRef, close: () => setPickerOpen(false) })` and put it on the popup. This also adds Escape, which the picker lacks today.

- [ ] **Step 1: Write the failing tests**

```ts
it('a user bubble opens its sub-thread with Enter', ...)       // enterSubThread called with the bubble's root turn id
it('Escape goes up one sub-thread level, also from the composer textarea', ...)
it('Escape outside a sub-thread does nothing (book.threadUp not registered)', ...)
it('conversation picker: opens with first row focused, arrows move, Escape returns focus to its trigger', ...)
```

D+↓ is covered by the Task 2 chord test. The book reader has no test harness.

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/views/ChatPane.keyboard.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass, including `ChatPane.motion.test.tsx`)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): book reader reveal via registry; keyboard chat threads and picker"
```

### Task 12: BookNotes: open by keyboard, trapped boxes, focus after delete

**Files:**
- Modify: `frontend/src/views/BookNotes.tsx`:
  - Icon buttons at 425-445.
  - Add button at 417.
  - Delete the Escape effect at 399-407.
  - `removeNote` at 349-373.
  - `NoteBox` at 499-575 (`.bnotes-box` `role="dialog"` at 526).
- Create: `frontend/src/views/BookNotes.keyboard.test.tsx` (mock the `../api` functions BookNotes imports)

**Interfaces:**
- Consumes: `useFocusTrap`, `neighbourFor`.
- Icon button: add `onClick={(e) => { if (e.detail === 0) { setComposing(false); setOpenId(cur => cur === icon.id ? null : icon.id); } }}`. Keyboard clicks have `detail === 0`; pointer opening stays in `onIconPointerUp` at 272-280.
- `NoteBox` and the composing box:
  - Call `useFocusTrap({ active: true, containerRef: boxRef, onEscape: close })`, where `close` does `setOpenId(null)` and `setComposing(false)`.
  - Set `returnFocusRef` to the icon button that opened the box, or to `.bnotes-add` for composing.
  - Put `onKeyDown` on the box.
- `removeNote`: before deleting, take `next = neighbourFor(iconEl, '.bnotes-icon')`. After the delete, focus `next` or else the `.bnotes-add` button.

- [ ] **Step 1: Write the failing tests**

```ts
it('Enter on a note icon opens its box with focus inside; Escape closes it and focus returns to the icon', ...)
it('Tab stays inside an open note box', ...)
it('a pointer click toggles the box exactly once', ...)          // pointerDown/pointerUp then click({detail:1}) → open
it('deleting a note focuses the next icon, else the add button', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/views/BookNotes.keyboard.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): book notes open by keyboard with trapped boxes"
```

### Task 13: Raw viewer iframe forwarding and PDF page keys

**Files:**
- Modify: `frontend/src/views/RawArticleViewer.tsx` (iframe at ~110)
- Modify: `frontend/src/views/PdfViewer.tsx` (root at ~80, `goToPage` at 50)
- Create: `frontend/src/views/RawArticleViewer.keyboard.test.tsx`, `frontend/src/views/PdfViewer.keyboard.test.tsx` (mock `react-pdf` `Document`/`Page` as plain divs that call `onLoadSuccess({ numPages: 3 })`)

**Interfaces:**
- Consumes: `handleKeydown`, `isTypingTarget`.
- RawArticleViewer: add a module function `attachFrameKeys(frame: HTMLIFrameElement | null): void`.
  - `let doc; try { doc = frame?.contentDocument } catch { return }`.
  - Then `doc?.addEventListener('keydown', (e) => { if (e.key === '?' || e.key === 'Escape') handleKeydown(e); })`.
  - Wire it with `<iframe onLoad={() => attachFrameKeys(frameRef.current)}>`. Each load is a new document, so listeners never duplicate.
- PdfViewer root: `onKeyDown={(e) => { if (isTypingTarget(e.target)) return; if (e.key === 'PageUp') { e.preventDefault(); goToPage(currentPage - 1); } else if (e.key === 'PageDown') { e.preventDefault(); goToPage(currentPage + 1); } }}`.

- [ ] **Step 1: Write the failing tests**

```ts
it('? pressed inside the same-origin page frame opens the keyboard guide', ...) // render with <KeyboardGuideHost/>; fireEvent.load(iframe); dispatch KeyboardEvent('keydown',{key:'?',bubbles:true}) on iframe.contentDocument.body → dialog 'Keyboard controls'
it('a frame whose contentDocument throws is ignored without errors', ...)
it('PageDown/PageUp change page when focus is in the viewer', ...)
it('PageDown in the page-number input does not change page', ...)
```

- [ ] **Step 2: Run and confirm the tests fail**

Run: `cd frontend && npx vitest run src/views/RawArticleViewer.keyboard.test.tsx src/views/PdfViewer.keyboard.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): guide and Escape from the raw page frame; PDF PageUp/PageDown"
```

**Phase 3 gate:** `npx vitest run && npx tsc --noEmit && npm run build`. Then check by hand in an Arabic article: `a`/`n`/`b` work with an Arabic keyboard layout active.

---

# Phase 4 — Drag equivalents and the divider (PR 4)

### Task 14: `usePickup` hook

**Files:**
- Create: `frontend/src/keyboard/usePickup.ts`, `frontend/src/keyboard/usePickup.test.tsx`

**Interfaces:**
- Consumes: `isTypingTarget`.
- Produces:
```ts
export type PickupDir = 'left' | 'right' | 'up' | 'down';
export interface PickupHandlers {
  onPickUp(): void; onMove(dir: PickupDir, big: boolean): void; onDrop(): void; onCancel(): void;
  extraPickUpKeys?: string[];   // e.g. ['Enter', ' '] for role=button grips
}
export function usePickup(h: PickupHandlers): { active: boolean; onKeyDown(e: React.KeyboardEvent): void; onBlur(): void };
```
- How it behaves:
  - **Inactive:** `m`, `M`, or `code === 'KeyM'`, or any of `extraPickUpKeys`, without modifiers and not from a typing target, calls `onPickUp()`, makes it active and calls `preventDefault`.
  - **Active:**
    - Arrows call `onMove(dir, e.shiftKey)` and `preventDefault`.
    - Enter calls `onDrop()` and `preventDefault`.
    - Escape calls `onCancel()` and `preventDefault`, so the registry never sees it.
    - Tab calls `onCancel()` without `preventDefault`, so focus moves on.
  - `onBlur` while active calls `onCancel()`.
  - Handlers are read through a ref.

- [ ] **Step 1: Write the failing tests**

```ts
it('M picks up, arrows move (Shift = big), Enter drops', ...)
it('works when the layout gives a non-Latin key with code KeyM', ...)
it('Escape cancels and never reaches an open layer', ...)   // pushLayer spy not called
it('Tab or blur while picked up cancels', ...)
it('M while typing in a field does nothing; arrows before pick-up are not intercepted', ...)
```

- [ ] **Step 2: Run and confirm the tests fail** (`npx vitest run src/keyboard/usePickup.test.tsx`, FAIL)

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run and confirm the tests pass**

- [ ] **Step 5: Commit**

```bash
git add frontend/src/keyboard && git commit -m "feat(keyboard): shared pick-up/move/drop hook"
```

### Task 15: Stacking note cards by keyboard (NoteChrome, ArticleReader)

**Files:**
- Modify: `frontend/src/views/NoteChrome.tsx`:
  - `useCardDrag` at 66-215.
  - The capture-phase Escape at 128-134 becomes `pushLayer`.
  - `CardGrip` at 216-232.
- Modify: `frontend/src/views/ArticleReader.tsx` (`stackOnto` at 578-590)
- Create: `frontend/src/views/NoteChrome.keyboard.test.tsx` (harness: three zones rendered through `useCardDrag` with a spy `CardDrag`)

**Interfaces:**
- Consumes: `usePickup`, `pushLayer`, `CardDrag` (`NoteChrome.tsx:48`, unchanged).
- `useCardDrag(drag)` still returns `{ dragging, isDropTarget, zoneProps, gripProps }`. When `drag` is non-null, `gripProps` also carries `tabIndex: 0`, `onKeyDown`, `onBlur` and `aria-label: 'Move this card (M)'`. `CardGrip` spreads them. The `is-inert` placeholder stays unfocusable.
- The keyboard path uses `usePickup` with `extraPickUpKeys: ['Enter', ' ']`:
  - **onPickUp:** call `drag.onStart(drag.id, drag.kind)`. Collect targets: `[data-drag-id][data-drag-kind]` elements outside the card's own zone, in document order. Start with `index = -1`.
  - **onMove:** down or right goes to `index + 1`, up or left to `index − 1`, with wrap-around. Call `drag.onHover(targets[index].dataset.dragId)`, which applies the existing `is-drop-target` class, then `targets[index].scrollIntoView({ block: 'nearest' })`.
  - **onDrop:** if `index >= 0`, call `drag.onDrop(id, kind)` with the target's id and kind. Then `drag.onEnd()`.
  - **onCancel:** call `drag.onHover(null)`, then `drag.onEnd()`.
- Pointer drag: `arm()` calls `pushLayer({ onEscape: () => release(false) })` and release pops it. This replaces the window capture listener.
- ArticleReader `stackOnto`: after `commitDecks(next)`, run `requestAnimationFrame` and focus `[data-drag-id="<id of the deck containing targetId>"] .card-grip`. Fall back to `scrollRef.current`.

- [ ] **Step 1: Write the failing tests**

```ts
it('the grip is focusable; Enter picks up, ArrowDown marks the next card is-drop-target, Enter stacks onto it', ...) // onDrop('b','ai')
it('Escape cancels: onHover(null) and onEnd, no onDrop', ...)
it('Tab away while picked up cancels', ...)
it('Escape during a pointer drag cancels only the drag', ...)   // other layer/screen spies untouched
```

- [ ] **Step 2: Run and confirm the tests fail** (`npx vitest run src/views/NoteChrome.keyboard.test.tsx`, FAIL)

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): stack note cards with M, arrows and Enter"
```

### Task 16: Moving and stacking BookNotes icons by keyboard

**Files:**
- Modify: `frontend/src/views/BookNotes.tsx`:
  - `onIconPointerUp` at 272-307.
  - `iconAt` at 232, `savePosition` at 201, `setSide` at 212, `ICON` at 69, `size` at 110.
  - Icon buttons at 425-445.
- Modify: `frontend/src/views/BookNotes.keyboard.test.tsx` (extend it)

**Interfaces:**
- Consumes: `usePickup`.
- Extract `finishMove(icon, pos: Pos, target: Icon | null): void` from `onIconPointerUp`, covering the stack branch (`stackDecks` + `commitDecks`) and the place branch (`savePosition` + `setSide`). The pointer path calls it unchanged.
- Use one `usePickup` at the BookNotes level. Each icon's `onKeyDown` sets `focusedIconRef.current = icon`, then delegates to it.
  - **onPickUp:** set `dragPos` to `{ id, pos: shown }`, which reuses the `is-dragging` visual.
  - **onMove:** step 8px, or 40px with Shift. Clamp to `[8, size.w − ICON − 8] × [8, size.h − ICON − 8]`. Set the drop target with `iconAt(pos)`, which reuses `is-target`.
  - **onDrop:** `finishMove(icon, pos, target)`.
  - **onCancel:** clear `dragPos` and the target.

- [ ] **Step 1: Write the failing tests** (the layer size comes from overriding the ResizeObserver stub to report 300×600)

```ts
it('M, ArrowRight ×2, Enter moves the icon 16px right and saves it under pal:booknotes:<paperId>:pos', ...)
it('Shift+Arrow moves 40px and stops at the layer edge', ...)
it('dropping onto another icon stacks them (putDecks called)', ...)
it('Escape leaves the icon where it was', ...)
```

- [ ] **Step 2: Run and confirm the tests fail** (FAIL)

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): move and stack book margin notes by keyboard"
```

### Task 17: Sticky notes by keyboard (edit, focus return, lift, delete focus)

**Files:**
- Modify: `frontend/src/views/StickyNote.tsx`:
  - Motion wrapper at ~176.
  - Textarea `.sticky-input` at 263-282.
  - `.sticky-body` at 286-292.
  - `openEditor` at ~134.
  - The delete confirm path.
- Modify: `frontend/src/index.css` (`.sticky.is-lifted`: raised shadow, `z-index: 10`)
- Create: `frontend/src/views/StickyNote.keyboard.test.tsx`

**Interfaces:**
- Consumes: `usePickup`, `neighbourFor`, `focusMain`.
- `.sticky-body`: add `role="button"`, `tabIndex={0}`, and `onKeyDown`, where Enter or Space calls `preventDefault` and `openEditor()`. Pick-up keys are delegated to `usePickup`.
- Textarea:
  - Escape calls `e.preventDefault()`. This is rule (1): the field wins, and the DeskView drawer must not close.
  - After an Escape cancel or a Ctrl/Meta+Enter commit, run `requestAnimationFrame(() => bodyRef.current?.focus())`.
  - `onBlur` commits without moving focus.
- Lift. Mouse drag is decorative (`dragSnapToOrigin`, no saved position), so the keyboard mirrors it:
  - The wrapper gets `style={{ x, y }}` with `useMotionValue(0)`.
  - `onPickUp` adds `is-lifted`.
  - `onMove` changes x or y by 10px, or 40px with Shift.
  - `onDrop` and `onCancel` run `animate(x, 0, { type: 'spring', stiffness: 500, damping: 15 })` (and the same for y) and remove `is-lifted`.
  - It is enabled only when `!editing && !reducedMotion`, the same condition as `drag`.
- Delete: on the confirming click, take `next = neighbourFor(rootEl, '.sticky-body')`, call `onDelete()`, then `requestAnimationFrame(() => next?.isConnected ? next.focus() : focusMain())`. The two-step "Delete this note" → "Confirm delete" is unchanged.

- [ ] **Step 1: Write the failing tests**

```ts
it('Enter on the note body starts editing with the textarea focused', ...)
it('Escape cancels editing, keeps the old text, returns focus to the body, and does not close an enclosing focus-trap layer', ...)
it('Ctrl+Enter saves and returns focus to the body', ...)
it('M lifts the note (is-lifted), arrows move it, Enter puts it back; onSave not called', ...)
it('confirming delete moves focus to the next note body', ...)
```

`StickyBoard.motion.test.tsx`, `NoteWall.motion.test.tsx` and `DeskView.*.test.tsx` must still pass (`props.drag`, testids, two-step delete).

- [ ] **Step 2: Run and confirm the tests fail** (`npx vitest run src/views/StickyNote.keyboard.test.tsx`, FAIL)

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): sticky notes editable, liftable and deletable by keyboard"
```

### Task 18: Resizing the chat divider by keyboard

**Files:**
- Create: `frontend/src/views/chatWidth.ts`, `frontend/src/views/chatWidth.test.ts`
- Modify: `frontend/src/views/BookReadingView.tsx` (divider at 1195-1229; `chatWidthPct` at 170)

**Interfaces:**
- Produces:
```ts
export const CHAT_WIDTH_MIN = 20, CHAT_WIDTH_MAX = 75;
export function nextChatWidth(key: string, shift: boolean, current: number): number | null;
// ArrowLeft → +2 (+10 with shift: divider moves left, chat grows); ArrowRight → −2 (−10); Home → MIN; End → MAX; clamped; other keys → null
```
- Divider: add `tabIndex={0}`, `aria-label="Resize chat panel"`, `aria-valuenow={Math.round(chatWidthPct)}`, `aria-valuemin={20}` and `aria-valuemax={75}`.
- Its `onKeyDown`: `const v = nextChatWidth(e.key, e.shiftKey, chatWidthPct); if (v !== null) { e.preventDefault(); setChatWidthPct(v); localStorage.setItem('pal:chat:width', String(v)); }`.
- `preventDefault` means ArrowRight here never reaches any reveal shortcut (rule 2). Mouse and touch handlers are unchanged.

- [ ] **Step 1: Write the failing tests**

```ts
it('ArrowLeft widens the chat by 2, Shift+ArrowLeft by 10', () => { expect(nextChatWidth('ArrowLeft', false, 40)).toBe(42); expect(nextChatWidth('ArrowLeft', true, 40)).toBe(50); });
it('ArrowRight narrows; Home/End go to 20/75', ...)
it('clamps at the bounds', () => { expect(nextChatWidth('ArrowLeft', true, 70)).toBe(75); expect(nextChatWidth('ArrowRight', true, 25)).toBe(20); });
it('other keys return null', ...)
```

- [ ] **Step 2: Run and confirm the tests fail** (FAIL)

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the full suite** (all pass)

- [ ] **Step 5: Commit**

```bash
git add frontend/src && git commit -m "feat(keyboard): resize the book chat panel from the keyboard"
```

**Phase 4 gate:** `npx vitest run && npx tsc --noEmit && npm run build`. Then check by hand in an Arabic book that the divider and note arrows move in the direction shown on screen.

---

# Phase 5 — Keyboard-only walkthrough (PR 5)

### Task 19: Playwright harness with a mocked API; walkthrough part 1

**Files:**
- Modify: `frontend/package.json`:
  - devDependency `@playwright/test` (current 1.x).
  - Script `"e2e": "playwright test"`.
- Modify: `frontend/vite.config.ts`, `test` block (48-51): `exclude: [...configDefaults.exclude, 'e2e/**']`, importing `configDefaults` from `vitest/config`. Without this, vitest would pick up `*.spec.ts`.
- Modify: `.gitignore` (add `frontend/test-results/` and `frontend/playwright-report/`)
- Create: `frontend/playwright.config.ts`, `frontend/e2e/mockApi.ts`, `frontend/e2e/fixtures/` (JSON), `frontend/e2e/helpers.ts`, `frontend/e2e/keyboard-walkthrough.spec.ts`

**Interfaces:**
- `playwright.config.ts`:
  - `testDir: 'e2e'`, `use.baseURL: 'http://localhost:5174'`, a chromium project only.
  - `webServer: { command: 'npx vite --port 5174 --strictPort', url: 'http://localhost:5174', reuseExistingServer: true }`.
  - The Vite `/api` proxy is never hit, because `page.route` answers first. That includes the raw iframe, which stays same-origin.
- `mockApi.ts`: `export async function mockApi(page: Page): Promise<MockState>`. It routes `**/api/v1/**` with in-memory state: `signedIn`, `papers`, `personal` (bookmarks, notes, decks), `stickies`, `studies`. Build fixture shapes from the return types in `src/api.ts` and `src/types.ts`, and keep them minimal.

  | Function (`src/api.ts`) | Route | Canned answer |
  |---|---|---|
  | getMe | GET /auth/me | 401 until login, then `{ user, admitted: true, queue_position: null }` |
  | login / logout | POST /auth/login, /auth/logout | user, setting `signedIn`; then `signedIn = false` |
  | listPapers / getPaper / deletePaper | GET /papers, GET/DELETE /papers/{id} | one article paper, one book paper (doc_kind as the types require), one PDF paper |
  | uploadPaper / importArticleUrl | POST /papers/upload, /papers/import-url | `{ id, status }`; progress at GET /papers/{id}/progress reports done at once |
  | document, pages, chunks, chapters, page-to-sequence, references | GET /papers/{id}/… | 3-block article, 3-unit book |
  | raw | GET /papers/{id}/raw | small HTML for the article; bytes of `samples/resnet-1512.03385.pdf` for the PDF |
  | askNoteStream / askPaperStream / askStudyStream | POST …/notes/stream, …/ask/stream, /studies/{id}/chat/stream | SSE body `data: {"type":"token","text":"…"}\n\n` then a `done` frame with the fields `api.ts` reads |
  | personal, bookmarks, personal-notes, decks | GET /papers/{id}/personal; POST/PATCH/DELETE; PUT /decks | echo and store in memory |
  | stickies | GET/POST/PATCH/DELETE /stickies | in memory |
  | studies, conversations, models, export, health | GET/POST /studies…, GET /models, POST /export, GET /health | minimal; export returns a `.md` blob with Content-Disposition |
- `helpers.ts`:
```ts
export async function tabTo(page: Page, name: string | RegExp, opts?: { max?: number; reverse?: boolean }): Promise<void>;
// presses Tab (Shift+Tab if reverse) until activeElement's name (aria-label || trimmed textContent || title) matches; fails after max (default 80) presses — this also proves there's no trap
export async function expectFocusVisible(page: Page): Promise<void>;
// activeElement !== body; matches(':focus-visible'); outline-style !== 'none'; and its rect inflated by outline-width+outline-offset
// lies inside every ancestor whose overflow is not 'visible' (Review Focus: clipping)
export async function noPointerEvents(page: Page): Promise<() => Promise<number>>; // addInitScript counter of pointerdown/mousedown
```
- Walkthrough part 1. Use only `page.keyboard` (Tab, Enter, Space, arrows, typing) and `fileChooser.setFiles`, and call `expectFocusVisible` after every move.
  1. Landing: the first Tab lands on "Skip to content".
  2. Reach "Keyboard" with `tabTo`. Press `?` and check the guide opens, then Esc.
  3. Sign in: Enter on the "Sign in" button opens the sheet. Type the email, Tab, type the password, Enter.
  4. The library main region is focused.
  5. Upload: `tabTo` the upload control, Enter. In the upload sheet, `page.waitForEvent('filechooser')` while pressing Enter on the file picker, then `setFiles('../samples/resnet-1512.03385.pdf')`. Focus must stay trapped in the processing overlay, then return to the library.
  6. Import by URL ("or paste a link"): type the URL, Enter.
  7. Use the `noPointerEvents` counter to assert 0 pointer events.

- [ ] **Step 1: Write the walkthrough part 1 test** (above) and the helpers

- [ ] **Step 2: Install and run it**

Run:
```bash
cd frontend && npm i -D @playwright/test
npx playwright install chromium   # only if the run reports a missing browser
npx playwright test
```
Expected: part 1 PASS. If a step fails because of an app defect, fix it in the app in this task and add a unit test for it in the owning module.

- [ ] **Step 3: Confirm the unit suite still excludes e2e**

Run: `cd frontend && npx vitest run`
Expected: the same file count as before plus the new unit files, with nothing from `e2e/`.

- [ ] **Step 4: Commit**

```bash
git add frontend/package.json frontend/package-lock.json frontend/vite.config.ts frontend/playwright.config.ts frontend/e2e .gitignore
git commit -m "test(keyboard): Playwright harness with mocked API; walkthrough landing to import"
```

### Task 20: Walkthrough part 2, reader to desk

**Files:**
- Modify: `frontend/e2e/keyboard-walkthrough.spec.ts`, `frontend/e2e/mockApi.ts`, `frontend/e2e/fixtures/*`

Steps to add, continuing from part 1:
1. Open the article paper (Enter on its card). The `.reader-scroll` region is focused. Press PageDown and ArrowDown and check that `scrollTop` increases.
2. Press `a`, type a question, Enter. The streamed AI note appears.
3. Press `n`, type a note, Ctrl+Enter.
4. Press `b`. Check the bookmark count or chip changes.
5. `tabTo` the first card's grip "Move this card (M)". Press M, ArrowDown, Enter, then check that a deck exists (PUT /decks called with 2 members). Focus lands on the deck's grip.
6. Press `p` to open the desk. Its main region is focused.
7. In the chat, type and Enter. Check the streamed answer. Open the conversation list with Enter, ArrowDown, then Esc returns focus to the toggle.
8. Sticky note:
   - Create with "+ New note" Enter, type, Ctrl+Enter.
   - Edit: Enter on the body, type, Esc keeps the old text, then Enter, type, Ctrl+Enter.
   - Move: M, ArrowRight ×3, Enter.
   - Delete: Tab to "Delete this note", Enter, Enter on "Confirm delete". Focus is not on body.

- [ ] **Step 1: Add the steps** (`expectFocusVisible` after each move; 0 pointer events)

- [ ] **Step 2: Run** `cd frontend && npx playwright test`. Expected: PASS. Fix any app defects found and unit-test them in the owning module.

- [ ] **Step 3: Commit**

```bash
git add frontend/e2e && git commit -m "test(keyboard): walkthrough reader, notes, stacking, desk and stickies"
```

### Task 21: Walkthrough part 3 and the mouse regression check

**Files:**
- Modify: `frontend/e2e/keyboard-walkthrough.spec.ts`
- Create: `frontend/e2e/mouse-regression.spec.ts`

Walkthrough steps to add:
1. Back to the library (Esc or the back button), then open the book paper.
2. `tabTo` "Resize chat panel". Press ArrowLeft ×2, then check `aria-valuenow` = 44. Press End, then check it is 75.
3. Press `d`+ArrowDown (keydown d, press ArrowDown, keyup d) and check that the next part is revealed.
4. "Raw file": Enter opens the PDF viewer. Focus the viewer, press PageDown, and check the page number is 2. PageUp goes back to 1.
5. Back to the library. Export: `tabTo` Export, Enter, then go through the wizard by keyboard and expect a `download` event.
6. User menu: `tabTo` the avatar and press Enter. Focus is on "About 9XAIPal". Press ArrowDown, then Enter on "Sign out". The landing main region is focused.
7. Phone-width pass. At 390×844, for the landing, library and reader top bars, check that `header.scrollWidth <= header.clientWidth` and that `tabTo('Keyboard')` + `expectFocusVisible` pass. This covers Review Focus: reflow and clipping.

`mouse-regression.spec.ts` (mouse only):

```ts
test('clicking buttons, a paper card, the search input and a sticky textarea never shows a focus ring', ...)
// after each page.click: expect(await page.evaluate(() => document.activeElement?.matches(':focus-visible') && getComputedStyle(document.activeElement).outlineStyle !== 'none')).toBe(false)
test('mouse drag on a sticky note still snaps back; the divider still resizes by drag', ...)
```

- [ ] **Step 1: Add the steps and the mouse spec**

- [ ] **Step 2: Run** `cd frontend && npx playwright test`. Expected: PASS (both specs).

- [ ] **Step 3: Final gate**

Run: `cd frontend && npx vitest run && npx tsc --noEmit && npm run build && npx playwright test`
Expected: all green.

- [ ] **Step 4: Commit**

```bash
git add frontend/e2e && git commit -m "test(keyboard): walkthrough book, raw PDF, export, sign-out; mouse regression"
```

---

## Notes for executors

- Escape conventions:
  - A focused widget that consumes a key calls `e.preventDefault()`, and the registry ignores prevented events.
  - `useFocusTrap` stops Escape propagation and passes it to `handleKeydown`.
  - Text fields with their own Escape (AskComposer, NoteCard, PersonalNoteCard, DeckCard rename) stay as they are. Their fall-through to the reader's `reader.cancel` repeats today's behaviour exactly. Only the sticky textarea, which sits inside a layer, adds `preventDefault` (Task 17).
- `ArticleReader.tsx:1707` (citation link clicks) and `Journey.tsx:47` (persona radio arrows) are already keyboard-correct. Leave them.
- Observed, not in scope: the `PdfViewer` bottom hint (~204) says "← → navigate · + − zoom", but no such keys exist. Leave it for the owner.

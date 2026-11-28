# Keyboard-only control — design

Date: 2026-11-27
Status: final draft, awaiting owner approval

## Why

Some 9XAIPal members cannot use a mouse. They can see the screen normally; they just need to do everything from the keyboard. Today large parts of the app work by keyboard, but several actions are mouse-only, focus is often invisible, and shortcuts are scattered per screen. The owner considers this a basic expectation ("all websites have it").

## Goal

Every screen and every action in the web app (`frontend/`) can be done with the keyboard alone — Tab / Shift+Tab, Enter, Space, arrow keys, Escape, plus the app's shortcuts — while the mouse keeps working exactly as it does now. A visible **Keyboard** guide button explains how.

Screens in scope: landing, auth sheet, waiting room, library (cards, shelves/folders, upload, import, export wizard), structured reader (`ArticleReader`), book reader (`BookReadingView`, `BookNotes`), raw viewer (`RawArticleViewer`, `PdfViewer`), reader chat (`ChatPane`, sub-threads), desk (`DeskView`, `StudyChat`, `NoteWall`, `StickyBoard`), user menu, and all dialogs/popovers.

## Non-goals

- Screen-reader support (spoken announcements, live regions). Members can see the screen. Don't break existing ARIA, but don't add a screen-reader pass.
- Rebindable/custom shortcuts.
- "Jump mode" (press a key, type a letter tag to click). Possible later, not now.
- Visual redesign. The only visible change for mouse users is the new Keyboard button.

## Anti-goals (failure even if it "works")

- Mouse users see focus rings on click, or anything about the mouse flow changes.
- A shortcut fires while the user is typing (input, textarea, select, contenteditable).
- A shortcut fires on the screen *behind* an open dialog/sheet/menu.
- A keyboard trap: focus gets stuck somewhere with no way out by keyboard.
- Focus is lost (lands on `<body>`) after closing a panel, deleting an item, or changing screens.
- Existing shortcuts members may already know change meaning (`a` ask, `n` note, `b` bookmark, `i` contents, `p` desk, ArrowRight step-reveal, D+ArrowDown in book, Escape behaviours).

## Constraints

- React 19, Vite, TypeScript, Tailwind + hand-written `src/index.css` / `landing.css`, `motion` 12 animations.
- No router: routing is the hand-rolled `location.hash` state machine in `src/App.tsx`.
- Dialogs are custom: `src/motion/Sheet.tsx` + `src/motion/useFocusTrap.ts` (Tab wrap, Escape, initial focus, return focus). Build on these; no new UI/a11y/hotkey libraries (no new runtime dependencies).
- Light and dark themes; Arabic / right-to-left text exists in readers.
- Touch/mobile behaviour must not change.

## Approaches considered

1. **Fix the app in place (chosen).** Make every clickable thing a real, Tab-reachable control; one global focus-visible style; a keyboard alternative for each drag; one small in-house shortcut registry that knows which screen/dialog is active and feeds the guide. Reuses existing Sheet/focus-trap/buttons, no new libraries, mouse flow untouched. Cost: many small fixes spread across ~15 screens/panels.
2. **Rebuild menus/dialogs/popovers on an accessibility library (e.g. React Aria).** Proven behaviour, but rewrites working custom components tied to the animations, adds a large dependency aimed mostly at screen readers (not needed), and still leaves drag and focus visibility unsolved. Rejected: high risk, low gain.
3. **Jump mode (Vimium-style letter tags).** Quick coverage of clicks, but can't drag or resize, doesn't fix invisible focus, and is an unfamiliar system for members. Rejected as the main approach; may be added later on top of 1.

The owner picked approach 1.

## Design

### 1. Always-visible focus
- One global `:focus-visible` ring (high-contrast, theme-token colour, works in light and dark) applied to every focusable element. Remove or override the existing `outline: none` rules (`index.css` ~lines 100, 264, 772, 1104, 1322, 2239, 2301, 2893, 3207, 3389, 3791, 3843, 4178; `AuthForm.tsx` ~101–129) so nothing focusable is ever invisible. Inputs may keep their border-colour focus style but must also be clearly distinguishable.
- `:focus-visible` (not `:focus`) so mouse clicks don't show rings.
- *(Claude's call)* The `outline: none` rules are replaced, not just deleted: each input gets the one global ring (its border-colour change may stay, but the ring is what marks focus, so no double rings). "Clearly visible" is testable: the ring has at least 3:1 contrast against the background next to it, in both themes.
- Anything revealed on hover (e.g. `.paper-actions`, `.card-grip`, `.sticky-colors`, tooltips) is also revealed when it or its container has keyboard focus (`:focus-within`).

### 2. Skip link and focus on screen change
- A "Skip to content" link, hidden until focused, as the first Tab stop on every screen; it moves focus to the screen's main content.
- When the hash route changes (library → paper → desk, etc.), focus moves to the new screen's main region/heading so keyboard users start at the top of the new screen instead of wherever the old focus was.
- Closing a panel/dialog/menu returns focus to the control that opened it; deleting an item moves focus to the next sensible item (next card/note, or the list's container).
- *(Claude's call)* There is no shared layout, so each screen marks its own main region (`<main>` or an element with `id`/ref) and heading; the skip link and route-change focus target "the current screen's main region". If a route changes while a dialog is open, the dialog's own close/return logic runs first, then focus goes to the new screen's main region. If the new screen is still loading, focus goes to its main region container and stays there (no jump when content arrives).

### 3. Shortcut registry (in-house, small)
- One module (e.g. `src/keyboard/`) owns a single `window` keydown listener. Screens and components register shortcuts with: key, scope (e.g. `global`, `library`, `reader`, `book`, `raw`, `desk`, or a dialog), a short human description, and a handler — via a hook so registration follows component mount/unmount.
- Rules enforced centrally:
  - Bare-key shortcuts are ignored while focus is in an input, textarea, select or contenteditable.
  - When a modal layer is open (any `Sheet`, `useFocusTrap` user, lightbox, open menu), only that layer's shortcuts and Escape are active; screen shortcuts behind it are suppressed.
  - Escape closes the topmost layer only.
- Migrate the existing per-view `window` keydown listeners into the registry, keeping their keys and behaviour (`ArticleReader` a/n/b/i/p/Escape and ArrowRight step-reveal; `BookReadingView` D+ArrowDown; Escape handlers in `ChatPane`, `MarginaliaPanel`, `UserMenu`, `StudyChat`, `BookNotes`, `ImageLightbox`, `CitationRef`, `BibCitationRef`, `NoteChrome`, `BetaBadge`). Remove the ad-hoc "is a lightbox open" `querySelector` checks once the registry covers them.
- New letter shortcuts are added only where a mouse-only action has no reasonable Tab-reachable equivalent. `?` (Shift+/) is the one new global shortcut.
- *(Claude's call)* **Layers.** The layer stack is: every `Sheet` and `useFocusTrap` user, the image lightbox, `BookNotes` dialogs, open menus (`UserMenu`, `StudyChat` list) and open popovers (`CitationRef`, `BibCitationRef`). The most recently opened layer is on top, whatever its kind. Escape closes the top layer only.
- *(Claude's call)* **Who wins a key.** (1) A focused text field's own handling wins (e.g. Escape in `AskComposer` keeps cancelling the composer, exactly as today); Escape in a text field with no handling of its own falls through to "close the top layer". (2) A focused widget that uses arrows/Enter/Space itself (menu, separator, picked-up note, card) wins over screen shortcuts, so ArrowRight on the divider resizes instead of step-revealing. (3) Then the top layer's shortcuts, then the current screen's, then global.
- *(Claude's call)* **Guide data.** Shortcut descriptions live in a static catalog covering every scope (so "Show all screens" works even for screens that aren't mounted); live registration attaches the handlers. A test checks that every registered shortcut has a catalog entry.

### 4. The Keyboard guide
- A **Keyboard** button (keyboard icon + the word "Keyboard") visible on every screen, including landing, auth and waiting room. *(Owner's decision)* It goes in **each screen's own top bar**, next to the existing controls there (e.g. just before the avatar / user menu on the library screen). No shared header is introduced and no floating button. It is reached within the first few Tab stops (right after the skip link where possible). Matching each top bar's existing style is fine; the button must not reflow or hide other top-bar controls, including at phone width.
- `?` opens the same guide from anywhere (when not typing).
- The guide opens in the existing `Sheet` (focus trapped, Escape closes, focus returns to the button or to where it was).
- Content is generated from the shortcut registry, so it can't drift from reality:
  - **Everywhere:** Tab / Shift+Tab move, Enter / Space activate, arrows move inside lists/menus, Escape close/back, `?` this guide.
  - **On this screen:** the active scope's shortcuts and the keyboard versions of drag actions (e.g. "Move a sticky note: select it, press M, use arrows, Enter to drop").
  - A way to show all screens' shortcuts, not only the current one.

Rough look:
```
┌ Keyboard controls ─────────────── Esc ┐
│ Everywhere                            │
│  Tab / Shift+Tab   move between items │
│  Enter / Space     press / open       │
│  Esc               close / go back    │
│  ?                 open this guide    │
│ In the reader                         │
│  a ask   n note   b bookmark   i ...  │
│                 [ Show all screens ]  │
└───────────────────────────────────────┘
```

### 5. Mouse-only actions → keyboard equivalents
Known spots (from the 2026-11-27 survey; builder should sweep for others — every `onClick` on a non-interactive element):

| Where | Today | Keyboard version |
|---|---|---|
| `ChatPane.tsx` ~888, ~931 — message bubble opens sub-thread | click only | bubble (or an explicit "Open thread" control) is a focusable button; Enter/Space opens |
| `StickyNote.tsx` ~288 — click to edit | click only | note focusable; Enter edits, Escape leaves editing |
| `LibraryView.tsx` ~1289 — list-row `paper-row` | click only | row opens with Enter like the card view (~1127 already does) |
| `BookNotes.tsx` ~529 | click only | focusable control, Enter/Space |
| Note-card stacking / deck making (`NoteChrome.tsx` grip, `ArticleReader.tsx` ~640) | pointer drag | focus card → a key picks it up → arrows choose target stack/position (target visibly highlighted) → Enter drops, Escape cancels |
| Sticky notes (`StickyBoard`, motion `drag`) | pointer drag | focus note → pick-up key → arrows move it in steps (Shift+arrows for bigger steps) → Enter drops, Escape cancels |
| `BookNotes` icons (pointer capture) | pointer drag | same pick-up / arrows / Enter pattern |
| Chat/reader divider (`BookReadingView.tsx` ~1197, `role="separator"`) | pointer drag | focusable; Left/Right arrows resize (Shift for bigger steps), Home/End to min/max |
| `UserMenu`, `StudyChat` conversation list (`role="menu"`) | Escape + click only | opening focuses first item; Up/Down move, Home/End, Enter activates, Escape closes and returns focus |
| `ImageLightbox` | Escape only | focus trap (use `useFocusTrap`), arrows between images if there are several |
| `BookNotes` dialogs | Escape only | focus trap via `useFocusTrap` |
| `CitationRef` / `BibCitationRef` popovers | Escape + outside click | trigger focusable; popover's links reachable by Tab; Escape returns focus to trigger |

The pick-up key for drag equivalents should be one consistent key across the app (builder's call which; shown in the guide).

*(Claude's call)* Adding wrapper elements or `tabIndex` to make pointer-only components focusable is fine, even if it changes DOM structure. Existing tests may be updated where they assert DOM shape, but every behaviour they assert must still hold, and the motion/drag-by-mouse behaviour must be unchanged.

### 6. Reading by keyboard
- Reader scroll containers (structured reader, book reader, raw viewer) are focusable so arrows, PageUp/PageDown, Space and Home/End scroll them natively; focus lands in the reading area when a paper opens (via §2).
- `PdfViewer`: in addition to the existing prev/next buttons and page-number input, PageUp/PageDown (when focus is in the viewer, not typing) go to previous/next page.
- Existing reader shortcuts stay as they are.
- *(Claude's call)* **Raw viewer iframe** (`RawArticleViewer`, `/papers/{id}/raw`). The iframe is one Tab stop; inside it the browser's own keys scroll the page, and Tab / Shift+Tab leave it (browsers never trap focus in an iframe). If the iframe is same-origin, the parent attaches a keydown listener to the iframe document on load and forwards `?` and Escape to the registry, so the guide and "close" work from inside it too. If it is cross-origin, the builder does not inject scripts; the guide's raw-viewer section says "press Shift+Tab to leave the page area" instead.
- RTL: native scrolling keys are direction-neutral; any new left/right arrow behaviour should be checked in Arabic documents (builder's call on mirroring, recorded in the guide text).

## Verification / success criteria

- **Keyboard-only walkthrough** (done in a real browser with no mouse input, e.g. Playwright keyboard API): from landing → sign in → library → upload PDF and import by URL → open a paper → read and move through it → ask the AI → add a note → bookmark → stack two note cards → open desk → chat → create, edit, move, delete a sticky note → resize the chat panel → open raw PDF and change pages → export → user menu → sign out. Every step possible, focus always visible, never lost, never trapped.
- **Mouse regression:** the same flows by mouse behave as before; no focus rings on click.
- **Unit tests** (vitest + testing-library) for the registry (typing suppression, modal-layer suppression, Escape closes topmost only, register/unregister on mount/unmount), menu arrow navigation, separator arrow resize, and the drag pick-up/move/drop pattern.
- The guide lists exactly the registered shortcuts for the current screen.
- *(Claude's call)* **Where the walkthrough runs.** It runs against the local dev stack if it can be brought up. Otherwise it runs against the Vite dev server with the API mocked through Playwright request interception, using canned responses for auth, library, a paper, chat/AI streaming and export. It is scripted with Playwright's keyboard API (no mouse events) and committed so it can be re-run.

## Left to the builder

- File/module layout of the registry and hook API.
- Exact focus-ring colours/thickness (must be clearly visible in both themes).
- Which key is the drag "pick up" key; step sizes for moving notes and resizing.
- Exact spot of the Keyboard button inside each top bar.
- How to split the work into PRs (suggested: 1 foundation — focus ring, skip link, registry, guide; 2 library + shared menus/dialogs/popovers; 3 readers; 4 desk/notes drag equivalents).

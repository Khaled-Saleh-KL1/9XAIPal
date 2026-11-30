const NON_TEXT_INPUT_TYPES = new Set([
  'checkbox', 'radio', 'button', 'submit', 'reset', 'range', 'file', 'color', 'image',
]);

/**
 * True when the target accepts typed text, so bare-key shortcuts must not fire.
 * Reads `tagName` and `isContentEditable` only, never `instanceof`, so it also
 * works for elements from another realm (iframe, jsdom).
 */
export function isTypingTarget(target: EventTarget | null): boolean {
  const el = target as { tagName?: string; type?: string; isContentEditable?: boolean } | null;
  if (!el || typeof el.tagName !== 'string') return false;
  if (el.isContentEditable) return true;
  switch (el.tagName.toUpperCase()) {
    case 'TEXTAREA':
    case 'SELECT':
      return true;
    case 'INPUT':
      return !NON_TEXT_INPUT_TYPES.has((el.type ?? 'text').toLowerCase());
    default:
      return false;
  }
}

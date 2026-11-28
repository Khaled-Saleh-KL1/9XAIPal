import { useEffect, useRef, type KeyboardEvent, type RefObject } from 'react';
import { useLayer } from './hooks';

const ITEM = '[role="menuitem"]:not([disabled])';

/**
 * Roving focus for a `role="menu"` popup. Focuses the first item when it
 * opens, moves with the arrow keys / Home / End, and closes on Escape or Tab
 * with focus returned to the trigger. Enter/Space stay native (items are buttons).
 */
export function useMenuKeys(opts: {
  open: boolean;
  menuRef: RefObject<HTMLElement | null>;
  triggerRef: RefObject<HTMLElement | null>;
  close: () => void;
}): (e: KeyboardEvent<HTMLElement>) => void {
  const { open, menuRef, triggerRef, close } = opts;
  const closeAndReturn = () => {
    close();
    triggerRef.current?.focus();
  };

  // Menus are portaled and animated, so the first item is not in the DOM yet
  // on the render that flips `open`.
  useEffect(() => {
    if (!open) return;
    const id = requestAnimationFrame(() => {
      menuRef.current?.querySelector<HTMLElement>(ITEM)?.focus();
    });
    return () => cancelAnimationFrame(id);
  }, [open, menuRef]);

  // Choosing an item closes the menu without Escape/Tab, so the focused item
  // vanishes. Return focus to the trigger unless the action moved it elsewhere.
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !open) {
      const active = document.activeElement;
      // The menu may still be in its exit animation, so test for a menu ancestor.
      if (!active || active === document.body || active.closest('[role="menu"]')) {
        triggerRef.current?.focus();
      }
    }
    wasOpen.current = open;
  });
  useLayer(open, closeAndReturn);

  return (e) => {
    const items = Array.from(menuRef.current?.querySelectorAll<HTMLElement>(ITEM) ?? []);
    const at = items.indexOf(document.activeElement as HTMLElement);
    let next: number;
    switch (e.key) {
      case 'ArrowDown': next = at < 0 ? 0 : (at + 1) % items.length; break;
      case 'ArrowUp': next = at < 0 ? items.length - 1 : (at - 1 + items.length) % items.length; break;
      case 'Home': next = 0; break;
      case 'End': next = items.length - 1; break;
      case 'Tab':
        e.preventDefault();
        closeAndReturn();
        return;
      default: return;
    }
    e.preventDefault();
    items[next]?.focus();
  };
}

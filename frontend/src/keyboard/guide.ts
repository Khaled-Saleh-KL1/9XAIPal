import { useSyncExternalStore, type RefObject } from 'react';

let open = false;
const listeners = new Set<() => void>();

function set(next: boolean): void {
  if (open === next) return;
  open = next;
  listeners.forEach((fn) => fn());
}

/** Where focus was when the guide opened: the Keyboard button, or whatever held focus when ? was pressed. */
export const guideOpener: RefObject<HTMLElement | null> = { current: null };

export function openGuide(): void {
  if (!open) guideOpener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  set(true);
}

export function closeGuide(): void {
  set(false);
}

export function useGuideOpen(): boolean {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => {
        listeners.delete(fn);
      };
    },
    () => open,
  );
}

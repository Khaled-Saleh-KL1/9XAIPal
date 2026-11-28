import { useEffect, useLayoutEffect, useRef, useSyncExternalStore, type RefObject } from 'react';
import type { LayerScope, ScreenScope, ShortcutId } from './catalog';
import { focusMain, registerMainRegion, requestRouteFocus } from './focus';
import { getVersion, pushLayer, registerShortcut, setScreen, subscribe } from './registry';
import type { ShortcutHandler } from './registry';

export function useShortcut(id: ShortcutId, handler: ShortcutHandler, enabled = true): void {
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => {
    if (!enabled) return;
    return registerShortcut(id, (e) => ref.current(e));
  }, [id, enabled]);
}

export function useLayer(active: boolean, onEscape: () => void, scope?: LayerScope): void {
  const ref = useRef(onEscape);
  ref.current = onEscape;
  useLayoutEffect(() => {
    if (!active) return;
    return pushLayer({ onEscape: () => ref.current(), scope });
  }, [active, scope]);
}

export function useRegistryVersion(): number {
  return useSyncExternalStore(subscribe, getVersion);
}

export function useScreenRegion(
  scope: ScreenScope,
  ref: RefObject<HTMLElement | null>,
  opts?: { placeholder?: boolean },
): void {
  const placeholder = !!opts?.placeholder;
  // Layout cleanups run before React detaches the node, while it can still
  // hold focus; passive cleanups run after, when activeElement is already body.
  // Any region hands focus on, not only placeholders: a route-focus request can
  // land on the outgoing screen while it animates out, before the next exists.
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    return () => {
      if (document.activeElement === el) requestRouteFocus();
    };
  }, [ref]);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const releaseScreen = setScreen(scope);
    const releaseRegion = registerMainRegion(el, { placeholder });
    return () => {
      releaseRegion();
      releaseScreen();
    };
  }, [scope, ref, placeholder]);
}

/**
 * When `open` goes true to false (a composer submitted or cancelled), its field
 * unmounts and focus falls to <body>, which strands a keyboard user. Hand focus
 * back to the screen's main region, unless it already landed somewhere real.
 */
export function useFocusMainWhenClosed(open: boolean): void {
  const wasOpen = useRef(open);
  useEffect(() => {
    const active = document.activeElement;
    if (wasOpen.current && !open && (!active || active === document.body)) focusMain();
    wasOpen.current = open;
  }, [open]);
}

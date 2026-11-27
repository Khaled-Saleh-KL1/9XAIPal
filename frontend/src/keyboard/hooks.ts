import { useEffect, useLayoutEffect, useRef, useSyncExternalStore, type RefObject } from 'react';
import type { LayerScope, ScreenScope, ShortcutId } from './catalog';
import { registerMainRegion, requestRouteFocus } from './focus';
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
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || !placeholder) return;
    return () => {
      if (document.activeElement === el) requestRouteFocus();
    };
  }, [ref, placeholder]);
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

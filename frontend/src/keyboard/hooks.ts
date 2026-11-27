import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react';
import type { LayerScope, ShortcutId } from './catalog';
import { getVersion, pushLayer, registerShortcut, subscribe } from './registry';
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

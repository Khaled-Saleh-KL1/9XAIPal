import { useCallback, useRef, useState } from 'react';
import type React from 'react';
import { isTypingTarget } from './dom';
import { normalizeKey } from './registry';

export type PickupDir = 'left' | 'right' | 'up' | 'down';

export interface PickupHandlers {
  onPickUp(): void;
  onMove(dir: PickupDir, big: boolean): void;
  onDrop(): void;
  onCancel(): void;
  /** Extra keys that pick up besides M, e.g. ['Enter', ' '] for role=button grips. */
  extraPickUpKeys?: string[];
}

const ARROWS: Record<string, PickupDir> = {
  ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down',
};

/** Shared keyboard pick-up / move / drop / cancel gesture. */
export function usePickup(h: PickupHandlers) {
  const [active, setActive] = useState(false);
  // Mirrors `active` synchronously so Tab-then-blur cancels only once.
  const activeRef = useRef(false);
  const handlers = useRef(h);
  handlers.current = h;

  const set = (v: boolean) => {
    activeRef.current = v;
    setActive(v);
  };

  const onKeyDown = useCallback((e: React.KeyboardEvent) => {
    const h = handlers.current;
    if (!activeRef.current) {
      if (e.ctrlKey || e.metaKey || e.altKey || isTypingTarget(e.target)) return;
      const isM = normalizeKey(e).toLowerCase() === 'm';
      if (isM || h.extraPickUpKeys?.includes(e.key)) {
        e.preventDefault();
        set(true);
        h.onPickUp();
      }
      return;
    }
    const dir = ARROWS[e.key];
    if (dir) {
      e.preventDefault();
      h.onMove(dir, e.shiftKey);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      set(false);
      h.onDrop();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      set(false);
      h.onCancel();
    } else if (e.key === 'Tab') {
      set(false);
      h.onCancel();
    }
  }, []);

  const onBlur = useCallback(() => {
    if (!activeRef.current) return;
    set(false);
    handlers.current.onCancel();
  }, []);

  return { active, onKeyDown, onBlur };
}

import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
  type PointerEvent,
  type ReactNode,
} from 'react';
import { usePageMap } from '../lib/pageMap';
import { pushLayer } from '../keyboard/registry';
import { usePickup } from '../keyboard/usePickup';
import type { DeckMemberKind } from '../lib/personalNotes';

/**
 * The shared furniture every margin card wears.
 *
 * Before this, an AI note and a personal note were told apart by a slightly
 * greener border, which is invisible in peripheral vision, exactly where a
 * margin card lives. Every card now opens with the same strip: a grip to drag
 * it by, a colored dot and one word saying who made it, the paragraph it is
 * anchored to, and a slot for its actions. Same geometry, different color, so
 * the eye can sort a gutter full of cards without reading any of them.
 */

export type CardTone = 'ai' | 'personal' | 'composer' | 'pending' | 'deck';

const TONE_WORD: Record<CardTone, string> = {
  ai: 'Asked',
  personal: 'Note',
  composer: 'Asking',
  pending: 'Asking',
  deck: 'Deck',
};

/** A deck can be dragged and dropped on just like the cards inside it. */
export type DragKind = DeckMemberKind | 'deck';

// ── Drag to stack ───────────────────────────────────────────────────────────

/**
 * Everything a card needs to be dragged onto another card, or be dropped on.
 *
 * Dragging is wired with pointer events rather than the HTML5 drag-and-drop
 * API. HTML5 DnD would hand us a drag image and autoscroll for free, but it
 * does not exist on touch, and this app is meant to be opened from a tablet
 * on the same network, where "drag one note onto another" is exactly the
 * gesture a finger expects to work. Pointer events cover mouse, pen and touch
 * with one path, and let the card itself be the thing that moves.
 */
export interface CardDrag {
  /** This card's identity as a deck member, or the deck's own id. */
  id: string;
  kind: DragKind;
  /** Which card is being dragged right now, anywhere in the reader. */
  activeId: string | null;
  /** Which card the pointer is currently over, while a drag is in flight. */
  hoverId: string | null;
  onStart: (id: string, kind: DragKind) => void;
  onHover: (id: string | null) => void;
  onEnd: () => void;
  /** Stack the dragged card onto this target. */
  onDrop: (targetId: string, targetKind: DragKind) => void;
}

/** How far the pointer must travel before a press becomes a drag. */
const DRAG_THRESHOLD = 5;

export function useCardDrag(drag: CardDrag | null) {
  const rootRef = useRef<HTMLElement | null>(null);
  const gesture = useRef<{
    x: number;
    y: number;
    active: boolean;
    target: { id: string; kind: DragKind } | null;
    /** The card root as it was when the press began — see release(). */
    el: HTMLElement | null;
  } | null>(null);

  const dragging = !!drag && drag.activeId === drag.id;
  const isDropTarget =
    !!drag && drag.activeId !== null && drag.activeId !== drag.id && drag.hoverId === drag.id;

  /**
   * ⚠ Ending a drag must not depend on the grip that started it still being
   * in the DOM. It captured the pointer, so pointerup normally reaches it —
   * but a card re-renders while it is being dragged (an answer that has just
   * finished streaming swaps its pending chrome for the real one, a deck
   * re-keys), the grip is replaced, the capture dies with it, and the
   * pointerup lands nowhere. The card was then left exactly as the reader
   * had dragged it, with `pointer-events: none` still set: visibly moved
   * and impossible to click ("when I move it, I can't press on it anymore",
   * 2026-09-13). So the element being dragged is remembered at the press,
   * the styles are cleared on THAT element, and while a drag is in flight
   * the window itself listens for the release.
   */
  const release = useCallback(
    (commit: boolean) => {
      const g = gesture.current;
      for (const el of new Set([g?.el ?? null, rootRef.current])) {
        if (el) {
          el.style.transform = '';
          el.style.pointerEvents = '';
        }
      }
      const target = g?.target ?? null;
      gesture.current = null;
      if (commit && target && drag && target.id !== drag.id) {
        drag.onDrop(target.id, target.kind);
      }
      drag?.onEnd();
    },
    [drag],
  );
  const releaseRef = useRef(release);
  releaseRef.current = release;

  // The window-level safety net: armed when a drag becomes active, removed
  // when it ends. Calls the latest release through the ref, since the one
  // captured at arming time closes over a stale `drag`.
  const armed = useRef(false);
  const releaseLayer = useRef<(() => void) | null>(null);
  const disarm = useCallback(() => {
    if (!armed.current) return;
    armed.current = false;
    window.removeEventListener('pointerup', onWindowUp, true);
    window.removeEventListener('pointercancel', onWindowCancel, true);
    releaseLayer.current?.();
    releaseLayer.current = null;
  }, []);
  function onWindowUp() { if (gesture.current?.active) { disarm(); releaseRef.current(true); } }
  function onWindowCancel() { if (gesture.current?.active) { disarm(); releaseRef.current(false); } }
  const arm = useCallback(() => {
    if (armed.current) return;
    armed.current = true;
    window.addEventListener('pointerup', onWindowUp, true);
    window.addEventListener('pointercancel', onWindowCancel, true);
    // Escape goes through the registry's layer stack, so it cancels only
    // the drag and nothing underneath it.
    releaseLayer.current = pushLayer({
      onEscape: () => { if (gesture.current?.active) { disarm(); releaseRef.current(false); } else disarm(); },
    });
  }, [disarm]);
  // Unmounted mid-drag (the whole card went away): nothing to un-style, but
  // the reader's global "something is being dragged" state must not stick.
  useLayoutEffect(() => () => {
    if (gesture.current?.active) { disarm(); releaseRef.current(false); }
  }, [disarm]);

  // Keyboard pick-up: the same drag callbacks, driven by arrows over the
  // other cards instead of a pointer.
  const dragRef = useRef(drag);
  dragRef.current = drag;
  const kb = useRef<{ targets: HTMLElement[]; index: number } | null>(null);
  const pickup = usePickup({
    extraPickUpKeys: ['Enter', ' '],
    onPickUp: () => {
      const d = dragRef.current;
      if (!d) return;
      const root = rootRef.current;
      const targets = Array.from(
        document.querySelectorAll<HTMLElement>('[data-drag-id][data-drag-kind]'),
      ).filter((el) => !root || !root.contains(el));
      kb.current = { targets, index: -1 };
      d.onStart(d.id, d.kind);
    },
    onMove: (dir) => {
      const d = dragRef.current;
      const k = kb.current;
      if (!d || !k || !k.targets.length) return;
      const n = k.targets.length;
      const step = dir === 'down' || dir === 'right' ? 1 : -1;
      k.index = (k.index + step + n) % n;
      const el = k.targets[k.index];
      d.onHover(el.dataset.dragId ?? null);
      el.scrollIntoView({ block: 'nearest' });
    },
    onDrop: () => {
      const d = dragRef.current;
      const k = kb.current;
      kb.current = null;
      if (!d) return;
      const el = k && k.index >= 0 ? k.targets[k.index] : null;
      if (el) d.onDrop(el.dataset.dragId!, el.dataset.dragKind as DragKind);
      d.onEnd();
    },
    onCancel: () => {
      const d = dragRef.current;
      kb.current = null;
      d?.onHover(null);
      d?.onEnd();
    },
  });
  // The card went away with a card in hand: don't leave the reader dragging.
  useLayoutEffect(() => () => {
    if (kb.current) { kb.current = null; dragRef.current?.onEnd(); }
  }, []);

  const onPointerDown = useCallback((e: PointerEvent<HTMLElement>) => {
    if (!drag || (e.pointerType === 'mouse' && e.button !== 0)) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    // A second pointer while a drag is live would orphan its window listeners and layer.
    if (gesture.current?.active) { disarm(); releaseRef.current(false); }
    gesture.current = { x: e.clientX, y: e.clientY, active: false, target: null, el: rootRef.current };
  }, [drag, disarm]);

  const onPointerMove = useCallback(
    (e: PointerEvent<HTMLElement>) => {
      const g = gesture.current;
      if (!g || !drag) return;
      const dx = e.clientX - g.x;
      const dy = e.clientY - g.y;

      if (!g.active) {
        if (Math.hypot(dx, dy) < DRAG_THRESHOLD) return;
        g.active = true;
        g.el = rootRef.current ?? g.el;
        drag.onStart(drag.id, drag.kind);
        arm();
        // Take the card out of hit-testing so elementFromPoint reports what
        // is *underneath* it rather than the card in your hand.
        if (g.el) g.el.style.pointerEvents = 'none';
      }

      const moving = g.el ?? rootRef.current;
      if (moving) {
        const tilt = Math.max(-2.5, Math.min(2.5, dx / 30));
        moving.style.transform =
          `translate(${dx}px, ${dy}px) rotate(${tilt}deg) scale(1.015)`;
      }

      const hit = document
        .elementFromPoint(e.clientX, e.clientY)
        ?.closest('[data-drag-id]') as HTMLElement | null;
      const id = hit?.dataset.dragId ?? null;
      g.target = id && id !== drag.id ? { id, kind: hit!.dataset.dragKind as DragKind } : null;
      drag.onHover(g.target?.id ?? null);
    },
    [drag, arm],
  );

  const onPointerUp = useCallback(() => {
    if (gesture.current?.active) { disarm(); release(true); }
    else gesture.current = null;
  }, [release, disarm]);

  const onPointerCancel = useCallback(() => {
    if (gesture.current?.active) { disarm(); release(false); }
    else gesture.current = null;
  }, [release, disarm]);

  // A callback ref rather than the object: the same hook is spread onto a
  // <div> for decks and an <article> for cards, and only a callback is
  // assignable to both.
  const setRoot = useCallback((el: HTMLElement | null) => {
    rootRef.current = el;
  }, []);

  return {
    dragging,
    isDropTarget,
    /** Spread onto the card root. */
    zoneProps: drag
      ? {
          ref: setRoot,
          'data-drag-id': drag.id,
          'data-drag-kind': drag.kind,
        }
      : {},
    gripProps: drag
      ? {
          onPointerDown,
          onPointerMove,
          onPointerUp,
          onPointerCancel,
          tabIndex: 0,
          onKeyDown: pickup.onKeyDown,
          onBlur: pickup.onBlur,
          'aria-label': 'Move this card (M)',
        }
      : {},
  };
}

export function CardGrip(props: Record<string, unknown>) {
  return (
    <span
      className="card-grip"
      role="button"
      tabIndex={-1}
      title="Drag onto another card to stack them into a deck"
      {...props}
    >
      <svg viewBox="0 0 10 16" width="10" height="16" aria-hidden="true">
        {[3, 7].map((x) =>
          [3, 8, 13].map((y) => <circle key={`${x}-${y}`} cx={x} cy={y} r="1.15" />),
        )}
      </svg>
    </span>
  );
}

export function CardEyebrow({
  tone,
  seq,
  onJump,
  grip,
  right,
  word,
}: {
  tone: CardTone;
  /** The paragraph this card is anchored to. */
  seq: number | null;
  onJump?: (seq: number) => void;
  grip?: ReactNode;
  right?: ReactNode;
  /** Override the default word for this tone (decks say "Deck", etc.). */
  word?: string;
}) {
  const { pageFor } = usePageMap();
  return (
    <header className={`card-eyebrow tone-${tone}`}>
      {grip ?? <span className="card-grip is-inert" aria-hidden="true" />}
      <span className="card-dot" aria-hidden="true" />
      <span className="card-tone-word">{word ?? TONE_WORD[tone]}</span>
      {seq != null && (() => {
        // The page when the document has one, the paragraph otherwise. The
        // tooltip always names both: the page is what a reader quotes, the
        // paragraph is what this button actually scrolls to.
        const page = pageFor(seq);
        const where = page == null ? `paragraph ${seq}` : `page ${page}, paragraph ${seq}`;
        return (
          <button
            type="button"
            className="card-anchor-ref"
            onClick={() => onJump?.(seq)}
            disabled={!onJump}
            title={onJump ? `Scroll to ${where}` : where[0].toUpperCase() + where.slice(1)}
          >
            {page == null ? `¶${seq}` : `p. ${page}`}
          </button>
        );
      })()}
      {right && <span className="card-eyebrow-right">{right}</span>}
    </header>
  );
}

/**
 * Clamp tall content behind a fade until asked to open.
 *
 * A four-turn thread with a long answer makes a card most of a screen tall,
 * and because cards stack downward from their anchor, that one card shoves
 * every later note hundreds of pixels past the passage it annotates. Clamping
 * keeps the margin readable; the toggle is only rendered when there is
 * genuinely something hidden.
 */
export function Collapsible({
  max = 300,
  children,
  moreLabel = 'Show more',
  lessLabel = 'Show less',
}: {
  max?: number;
  children: ReactNode;
  moreLabel?: string;
  lessLabel?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const [overflows, setOverflows] = useState(false);
  const inner = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const el = inner.current;
    if (!el) return;
    // Measure the inner element: the clamp lives on its parent, so this stays
    // the true content height whether open or closed.
    const measure = () => setOverflows(el.scrollHeight > max + 32);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [max]);

  const clamped = overflows && !expanded;

  return (
    <div className="card-collapsible">
      <div
        className={`card-clamp${clamped ? ' is-clamped' : ''}`}
        style={clamped ? { maxHeight: max } : undefined}
      >
        <div ref={inner}>{children}</div>
      </div>
      {overflows && (
        <button
          type="button"
          className="card-more"
          onClick={() => setExpanded((v) => !v)}
        >
          {expanded ? lessLabel : moreLabel}
        </button>
      )}
    </div>
  );
}

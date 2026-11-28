import { isTypingTarget } from './dom';

/**
 * Tracks how the user last interacted, as `html[data-modality]`.
 * CSS uses it to hide the focus ring on text fields after a click (browsers
 * match :focus-visible on them even then) while keeping it for keyboard use.
 * Typing into a field is not a keyboard-navigation signal, unless it is Tab.
 */
export function installModalityTracker(doc: Document = document): () => void {
  const root = doc.documentElement;
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === 'Tab' || !isTypingTarget(e.target)) root.dataset.modality = 'keyboard';
  };
  const onPointerDown = (e: Event) => {
    // motion's Pressable fires an untrusted pointerdown (empty pointerType) when Enter or
    // Space presses a button. It is keyboard input, not a pointer.
    if (!e.isTrusted && (e as PointerEvent).pointerType === '') return;
    root.dataset.modality = 'pointer';
  };
  doc.addEventListener('keydown', onKeyDown, true);
  doc.addEventListener('pointerdown', onPointerDown, true);
  return () => {
    doc.removeEventListener('keydown', onKeyDown, true);
    doc.removeEventListener('pointerdown', onPointerDown, true);
  };
}

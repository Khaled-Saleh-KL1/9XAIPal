import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { fireEvent } from '@testing-library/react';
import { isTypingTarget } from './dom';
import { installModalityTracker } from './modality';

const modality = () => document.documentElement.dataset.modality;

describe('installModalityTracker', () => {
  let input: HTMLInputElement;
  let button: HTMLButtonElement;
  let uninstall: () => void;

  beforeEach(() => {
    delete document.documentElement.dataset.modality;
    input = document.createElement('input');
    input.type = 'text';
    button = document.createElement('button');
    document.body.append(input, button);
    uninstall = installModalityTracker();
  });
  afterEach(() => {
    uninstall();
    input.remove();
    button.remove();
  });

  it('typing into a field after a click keeps pointer modality', () => {
    fireEvent.pointerDown(input, { pointerType: 'mouse' });
    fireEvent.keyDown(input, { key: 'a' });
    expect(modality()).toBe('pointer');
  });

  it('Tab switches to keyboard, also from inside a field', () => {
    fireEvent.pointerDown(input, { pointerType: 'mouse' });
    fireEvent.keyDown(input, { key: 'Tab' });
    expect(modality()).toBe('keyboard');
  });

  it('Enter on a button switches to keyboard; pointerdown switches back', () => {
    fireEvent.keyDown(button, { key: 'Enter' });
    expect(modality()).toBe('keyboard');
    fireEvent.pointerDown(button, { pointerType: 'mouse' });
    expect(modality()).toBe('pointer');
  });

  it("ignores the synthetic pointerdown that motion's Pressable fires on Enter/Space", () => {
    fireEvent.keyDown(button, { key: 'Enter' });
    // Untrusted, with an empty pointerType: no real pointer produces that.
    const synthetic = new Event('pointerdown', { bubbles: true });
    Object.defineProperty(synthetic, 'pointerType', { value: '' });
    button.dispatchEvent(synthetic);
    expect(modality()).toBe('keyboard');
  });

  it('uninstall removes the listeners', () => {
    uninstall();
    fireEvent.pointerDown(button, { pointerType: 'mouse' });
    expect(modality()).toBeUndefined();
    fireEvent.keyDown(button, { key: 'Enter' });
    expect(modality()).toBeUndefined();
    uninstall = installModalityTracker();
  });
});

describe('isTypingTarget', () => {
  const input = (type: string) => {
    const el = document.createElement('input');
    el.type = type;
    return el;
  };

  it('is true for text-like inputs, textarea, select and contenteditable', () => {
    for (const t of ['text', 'search', 'email']) expect(isTypingTarget(input(t))).toBe(true);
    expect(isTypingTarget(document.createElement('textarea'))).toBe(true);
    expect(isTypingTarget(document.createElement('select'))).toBe(true);
    const ce = document.createElement('div');
    Object.defineProperty(ce, 'isContentEditable', { value: true });
    expect(isTypingTarget(ce)).toBe(true);
  });

  it('is false for non-text inputs, buttons, plain elements and null', () => {
    for (const t of ['checkbox', 'radio', 'button', 'submit', 'reset', 'range', 'file', 'color', 'image']) {
      expect(isTypingTarget(input(t)), t).toBe(false);
    }
    expect(isTypingTarget(document.createElement('button'))).toBe(false);
    expect(isTypingTarget(document.createElement('div'))).toBe(false);
    expect(isTypingTarget(null)).toBe(false);
  });
});

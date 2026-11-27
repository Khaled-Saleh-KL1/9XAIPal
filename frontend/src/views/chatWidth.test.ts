import { describe, it, expect } from 'vitest';
import { nextChatWidth, CHAT_WIDTH_MIN, CHAT_WIDTH_MAX } from './chatWidth';

describe('nextChatWidth', () => {
  it('ArrowLeft widens the chat by 2, Shift+ArrowLeft by 10', () => {
    expect(nextChatWidth('ArrowLeft', false, 40)).toBe(42);
    expect(nextChatWidth('ArrowLeft', true, 40)).toBe(50);
  });
  it('ArrowRight narrows; Home/End go to 20/75', () => {
    expect(nextChatWidth('ArrowRight', false, 40)).toBe(38);
    expect(nextChatWidth('ArrowRight', true, 40)).toBe(30);
    expect(nextChatWidth('Home', false, 40)).toBe(CHAT_WIDTH_MIN);
    expect(nextChatWidth('End', false, 40)).toBe(CHAT_WIDTH_MAX);
  });
  it('clamps at the bounds', () => {
    expect(nextChatWidth('ArrowLeft', true, 70)).toBe(75);
    expect(nextChatWidth('ArrowRight', true, 25)).toBe(20);
  });
  it('other keys return null', () => {
    expect(nextChatWidth('a', false, 40)).toBeNull();
    expect(nextChatWidth('ArrowUp', false, 40)).toBeNull();
  });
});

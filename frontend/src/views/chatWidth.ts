export const CHAT_WIDTH_MIN = 20, CHAT_WIDTH_MAX = 75;

/** Next chat width (%) for a key on the divider, or null if the key is not a resize key.
 *  The chat is right of the divider, so ArrowLeft (divider moves left) grows it. */
export function nextChatWidth(key: string, shift: boolean, current: number): number | null {
  const step = shift ? 10 : 2;
  let next: number;
  if (key === 'ArrowLeft') next = current + step;
  else if (key === 'ArrowRight') next = current - step;
  else if (key === 'Home') next = CHAT_WIDTH_MIN;
  else if (key === 'End') next = CHAT_WIDTH_MAX;
  else return null;
  return Math.min(CHAT_WIDTH_MAX, Math.max(CHAT_WIDTH_MIN, next));
}

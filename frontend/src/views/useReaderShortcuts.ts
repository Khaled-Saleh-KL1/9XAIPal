import { useShortcut } from '../keyboard/hooks';

export interface ReaderShortcutActions {
  ask(): void;
  note(): void;
  bookmark(): void;
  toggleContents(): void;
  openDesk(): void;
  cancel(): void;
  /** null when not stepping; the reveal shortcut is registered only while set. */
  revealNext: (() => void) | null;
}

export function useReaderShortcuts(actions: ReaderShortcutActions): void {
  useShortcut('reader.ask', () => actions.ask());
  useShortcut('reader.note', () => actions.note());
  useShortcut('reader.bookmark', () => actions.bookmark());
  useShortcut('reader.contents', () => actions.toggleContents());
  useShortcut('reader.desk', () => actions.openDesk());
  useShortcut('reader.cancel', () => actions.cancel());
  const reveal = actions.revealNext;
  useShortcut('reader.reveal', () => actions.revealNext?.(), reveal !== null);
}

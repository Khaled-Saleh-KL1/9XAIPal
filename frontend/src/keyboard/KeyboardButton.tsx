import { IconKeyboard } from '../components/Icons';
import { openGuide } from './guide';

export function KeyboardButton({ className }: { className?: string }) {
  return (
    <button type="button" aria-label="Keyboard" className={className ?? 'kbd-guide-btn'} onClick={openGuide}>
      <IconKeyboard width={14} height={14} />
      <span className="kbd-guide-label">Keyboard</span>
    </button>
  );
}

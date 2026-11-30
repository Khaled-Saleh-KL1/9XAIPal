import { focusMain } from './focus';

export function SkipLink() {
  return (
    <button type="button" className="skip-link" onClick={() => focusMain()}>
      Skip to content
    </button>
  );
}

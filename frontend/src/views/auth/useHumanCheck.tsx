import { useState } from 'react';
import type { ReactNode } from 'react';
import { TurnstileWidget } from '../../components/TurnstileWidget';

/**
 * The Cloudflare Turnstile check for one form. With no site key there is no
 * widget and nothing is required. `begin()` returns the token to send (or an
 * error sentence when the check is not passed yet); `spent()` resets the
 * widget, because a token works exactly once, pass or fail.
 */
export function useHumanCheck(siteKey: string | null, action: 'login' | 'signup' | 'forgot') {
  const [token, setToken] = useState<string | null>(null);
  const [resetKey, setResetKey] = useState(0);
  const [unavailable, setUnavailable] = useState(false);

  const widget: ReactNode = siteKey ? (
    <TurnstileWidget
      key={`${action}-${siteKey}`}
      siteKey={siteKey}
      action={action}
      resetKey={resetKey}
      onToken={(t) => { setToken(t); if (t) setUnavailable(false); }}
      onUnavailable={() => setUnavailable(true)}
    />
  ) : null;

  const begin = (): { token?: string; error?: string } => {
    if (siteKey && !token) {
      return {
        error: unavailable
          ? 'The human check could not load. Turn off any content blocker for this site, check your connection, then reload the page.'
          : 'Please complete the human check first, then try again.',
      };
    }
    return { token: token || undefined };
  };

  const spent = () => { if (siteKey) setResetKey((n) => n + 1); };

  return { widget, begin, spent };
}

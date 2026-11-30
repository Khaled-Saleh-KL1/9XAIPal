import { useEffect, useRef } from 'react';
import { loadTurnstile, turnstileTheme } from '../lib/turnstile';

/**
 * The Cloudflare Turnstile checkbox (managed mode, explicit render).
 *
 * `onToken(token)` fires when the visitor passes; `onToken(null)` when the
 * token expires or the widget errors, so the form never submits a stale one.
 * `onUnavailable` fires if the widget cannot load at all (blocked script,
 * offline). Bump `resetKey` after every submit attempt: a token works once.
 */
export function TurnstileWidget({
  siteKey,
  action,
  resetKey,
  onToken,
  onUnavailable,
}: {
  siteKey: string;
  action: 'login' | 'signup' | 'forgot';
  resetKey: number;
  onToken: (token: string | null) => void;
  onUnavailable: () => void;
}) {
  const container = useRef<HTMLDivElement>(null);
  const widgetId = useRef<string | null>(null);
  const apiRef = useRef<Awaited<ReturnType<typeof loadTurnstile>> | null>(null);
  // Callbacks change identity every render; the widget must not be re-created for that.
  const handlers = useRef({ onToken, onUnavailable });
  handlers.current = { onToken, onUnavailable };

  useEffect(() => {
    let cancelled = false;
    handlers.current.onToken(null); // a token belongs to one widget and one action
    loadTurnstile()
      .then((api) => {
        if (cancelled || !container.current) return;
        apiRef.current = api;
        widgetId.current = api.render(container.current, {
          sitekey: siteKey,
          action,
          theme: turnstileTheme(),
          size: 'flexible',
          callback: (token) => handlers.current.onToken(token),
          'expired-callback': () => handlers.current.onToken(null),
          'error-callback': () => {
            handlers.current.onToken(null);
          },
        });
      })
      .catch(() => {
        if (!cancelled) handlers.current.onUnavailable();
      });
    return () => {
      cancelled = true;
      if (widgetId.current && apiRef.current) apiRef.current.remove(widgetId.current);
      widgetId.current = null;
    };
  }, [siteKey, action]);

  const first = useRef(true);
  useEffect(() => {
    if (first.current) {
      first.current = false;
      return;
    }
    handlers.current.onToken(null);
    if (widgetId.current && apiRef.current) apiRef.current.reset(widgetId.current);
  }, [resetKey]);

  return <div ref={container} data-testid="turnstile-widget" className="min-h-[65px] w-full" />;
}

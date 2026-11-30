import { useEffect, useState } from 'react';
import { getAuthConfig, type AuthConfig } from '../../api';

/** The server's sign-in options, or null until they arrive. Tolerates a
 * partial answer: anything missing means the plain email + password mode. */
export function useAuthConfig(): AuthConfig | null {
  const [config, setConfig] = useState<AuthConfig | null>(null);
  useEffect(() => {
    let cancelled = false;
    getAuthConfig().then((c) => {
      if (cancelled) return;
      setConfig({
        turnstileSiteKey: c?.turnstileSiteKey ?? null,
        mode: c?.mode === 'firebase' ? 'firebase' : 'local',
        forgotPassword: c?.forgotPassword === true,
        google: c?.google === true,
      });
    });
    return () => { cancelled = true; };
  }, []);
  return config;
}

import { useEffect, useRef, useState } from 'react';
import type { FormEvent, RefObject } from 'react';
import { AnimatePresence, m, useReducedMotion } from 'motion/react';
import { getAuthConfig } from '../api';
import { TurnstileWidget } from '../components/TurnstileWidget';
import { useAuth } from '../contexts/AuthContext';
import { Pressable, usePauseWhenHidden } from '../motion';
import { gentle, reducedMotionFade } from '../motion/springs';
import { KeyboardButton } from '../keyboard/KeyboardButton';

const inputStyle = {
  background: 'var(--bg-2)',
  border: '1px solid var(--border)',
  color: 'var(--fg)',
} as const;

export function AuthForm({
  initialMode,
  titleId,
  firstFieldRef,
}: {
  initialMode: 'login' | 'signup';
  titleId: string;
  firstFieldRef: RefObject<HTMLInputElement | null>;
}) {
  const { login, signup } = useAuth();
  const [mode, setMode] = useState<'login' | 'signup'>(initialMode);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const submittingRef = useRef(false);
  const spinnerRef = useRef<HTMLSpanElement>(null);
  const spinnerVisible = usePauseWhenHidden(spinnerRef);
  const reducedMotion = useReducedMotion();
  const authTransition = reducedMotion ? reducedMotionFade : gentle;

  // Human check (Cloudflare Turnstile). The server says whether it is
  // enforcing; with no site key there is no widget and nothing is required.
  const [siteKey, setSiteKey] = useState<string | null>(null);
  const [humanToken, setHumanToken] = useState<string | null>(null);
  const [humanResetKey, setHumanResetKey] = useState(0);
  const [humanUnavailable, setHumanUnavailable] = useState(false);
  useEffect(() => {
    let cancelled = false;
    getAuthConfig().then((config) => {
      if (!cancelled) setSiteKey(config.turnstileSiteKey);
    });
    return () => { cancelled = true; };
  }, []);

  const onSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submittingRef.current) return;
    if (siteKey && !humanToken) {
      setError(
        humanUnavailable
          ? 'The human check could not load. Turn off any content blocker for this site, check your connection, then reload the page.'
          : 'Please complete the human check first, then try again.',
      );
      return;
    }
    submittingRef.current = true;
    setError(null);
    setSubmitting(true);
    const token = humanToken || undefined;
    try {
      if (mode === 'login') await login(email, password, token);
      else await signup(email, password, displayName || undefined, token);
    } catch (err) {
      setError((err as Error).message || 'Something went wrong');
    } finally {
      // A Turnstile token works exactly once, pass or fail.
      if (siteKey) setHumanResetKey((n) => n + 1);
      submittingRef.current = false;
      setSubmitting(false);
    }
  };

  return (
    <section
      className="w-full max-w-[420px] rounded-2xl overflow-hidden"
      style={{ background: 'var(--bg)', border: '1px solid var(--border)', boxShadow: '0 20px 60px -20px rgba(0,0,0,0.18)' }}
    >
      <div className="px-7 pt-7 pb-2">
        <div className="flex items-start justify-between gap-3">
        <AnimatePresence mode="wait" initial={false}>
          <m.h2
            key={mode}
            id={titleId}
            className="font-serif text-[20px] tracking-tight"
            initial={{ opacity: 0, ...(reducedMotion ? {} : { y: 5 }) }}
            animate={{ opacity: 1, ...(reducedMotion ? {} : { y: 0 }) }}
            exit={{ opacity: 0, ...(reducedMotion ? {} : { y: -4 }) }}
            transition={authTransition}
            style={{ color: 'var(--fg)' }}
          >
            {mode === 'login' ? 'Welcome back' : 'Create an account'}
          </m.h2>
        </AnimatePresence>
        <KeyboardButton />
        </div>
        <AnimatePresence mode="wait" initial={false}>
          <m.p
            key={mode}
            className="text-[12.5px] mt-1"
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={authTransition}
            style={{ color: 'var(--muted)' }}
          >
            {mode === 'login' ? '9XAIPal: sign in to your library.' : 'Create your free account.'}
          </m.p>
        </AnimatePresence>
      </div>

      <m.form
        onSubmit={onSubmit}
        className="px-7 py-5 flex flex-col gap-3"
        animate={reducedMotion ? undefined : error ? { x: [0, -10, 9, -6, 4, 0] } : { x: 0 }}
        transition={reducedMotion ? undefined : { duration: 0.4 }}
      >
        <input
          ref={firstFieldRef}
          type="email"
          required
          placeholder="Email"
          value={email}
          onChange={(event) => setEmail(event.target.value)}
          className="w-full rounded-md px-3 py-2 text-[13px]"
          style={inputStyle}
        />
        <input
          type="password"
          required
          minLength={mode === 'signup' ? 8 : undefined}
          placeholder="Password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          className="w-full rounded-md px-3 py-2 text-[13px]"
          style={inputStyle}
        />
        <AnimatePresence initial={false}>
          {mode === 'signup' && (
            <m.div
              key="display-name"
              initial={{ opacity: 0, ...(reducedMotion ? {} : { y: -6 }) }}
              animate={{ opacity: 1, ...(reducedMotion ? {} : { y: 0 }) }}
              exit={{ opacity: 0, ...(reducedMotion ? {} : { y: -6 }) }}
              transition={authTransition}
            >
              <input
                dir="auto"
                type="text"
                placeholder="Display name (optional)"
                value={displayName}
                onChange={(event) => setDisplayName(event.target.value)}
                className="w-full rounded-md px-3 py-2 text-[13px]"
                style={inputStyle}
              />
            </m.div>
          )}
        </AnimatePresence>

        {siteKey && (
          <TurnstileWidget
            key={`${mode}-${siteKey}`}
            siteKey={siteKey}
            action={mode}
            resetKey={humanResetKey}
            onToken={(token) => { setHumanToken(token); if (token) setHumanUnavailable(false); }}
            onUnavailable={() => setHumanUnavailable(true)}
          />
        )}

        {error && <div role="alert" className="text-[12px]" style={{ color: 'var(--accent)' }}>{error}</div>}

        <Pressable
          type="submit"
          disabled={submitting}
          className="w-full min-w-[112px] rounded-md px-3 py-2.5 text-[13px] font-medium mt-1 disabled:opacity-60"
          style={{ background: 'var(--accent)', color: 'var(--accent-fg)' }}
        >
          <AnimatePresence mode="wait" initial={false}>
            {submitting ? (
              <m.span key="waiting" className="inline-flex items-center justify-center gap-2" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={authTransition}>
                <m.span
                  ref={spinnerRef}
                  aria-hidden="true"
                  animate={reducedMotion ? undefined : spinnerVisible ? { rotate: 360 } : { rotate: 0 }}
                  transition={reducedMotion || !spinnerVisible ? { duration: 0 } : { duration: 0.8, ease: 'linear', repeat: Infinity }}
                  style={{ width: 14, height: 14, border: '2px solid color-mix(in oklch, var(--accent-fg) 45%, transparent)', borderTopColor: 'var(--accent-fg)', borderRadius: '50%' }}
                />
                <span>Please wait…</span>
              </m.span>
            ) : (
              <m.span key="ready" className="inline-block" initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={authTransition}>
                {mode === 'login' ? 'Log in' : 'Sign up'}
              </m.span>
            )}
          </AnimatePresence>
        </Pressable>
      </m.form>

      <div
        className="px-7 py-3.5 flex items-center justify-center text-[12px]"
        style={{ background: 'var(--bg-2)', borderTop: '1px solid var(--border)', color: 'var(--muted)' }}
      >
        {mode === 'login' ? (
          <>
            No account?{' '}
            <Pressable type="button" onClick={() => { setMode('signup'); setError(null); }} className="ml-1 underline" style={{ color: 'var(--fg)' }}>
              Sign up
            </Pressable>
          </>
        ) : (
          <>
            Already have an account?{' '}
            <Pressable type="button" onClick={() => { setMode('login'); setError(null); }} className="ml-1 underline" style={{ color: 'var(--fg)' }}>
              Log in
            </Pressable>
          </>
        )}
      </div>
    </section>
  );
}

import { useEffect, useRef, useState } from 'react';
import { LogoMark } from '../../components/LogoMark';
import { BetaBadge } from '../../components/BetaBadge';
import { useLayer, useScreenRegion } from '../../keyboard/hooks';
import { requestRouteFocus } from '../../keyboard/focus';
import { KeyboardButton } from '../../keyboard/KeyboardButton';
import { Pressable } from '../../motion';
import { clearAuthError, goAuth, leaveAuth, type AuthRoute } from '../../lib/authRoute';
import { CheckEmail, CreateAccountForm, ForgotForm, SignInForm } from './forms';
import { useAuthConfig } from './useAuthConfig';
import './auth.css';

const GOOGLE_ERRORS = {
  google: 'Google sign-in did not complete. Please try again, or use your email instead.',
  google_cancelled: 'Google sign-in was cancelled. You can try again whenever you like.',
  google_use_password: 'An account with this address already exists. Please sign in the way you did before (with your password), or use Forgot password.',
} as const;

const TITLES = {
  signin: { title: 'Welcome back', lead: 'Sign in to your library.' },
  signup: { title: 'Create your account', lead: 'Free during the beta.' },
  forgot: { title: 'Reset your password', lead: 'Enter your email and we will send you a link to choose a new one.' },
} as const;

export function AuthPage({ route }: { route: AuthRoute }) {
  const config = useAuthConfig();
  const mainRef = useRef<HTMLElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  useScreenRegion('auth', mainRef);
  const goHome = () => { requestRouteFocus(); leaveAuth(); };
  // Escape leaves the page only while nothing has been typed: it must not throw away a half-filled form.
  useLayer(true, () => {
    const typed = Array.from(mainRef.current?.querySelectorAll('input') ?? []).some((i) => i.value.trim() !== '');
    if (!typed) goHome();
  });

  // The Google error is shown once, then dropped from the address so a reload starts clean.
  const [googleError] = useState(() => (route.error ? GOOGLE_ERRORS[route.error] : null));
  useEffect(() => { clearAuthError(); }, []);

  // Which "check your email" state is showing, if any. Leaving the view clears it.
  const [sent, setSent] = useState<{ email: string; kind: 'signup' | 'forgot' } | null>(null);
  useEffect(() => { setSent(null); }, [route.view]);
  useEffect(() => { if (sent) headingRef.current?.focus(); }, [sent]);

  const { title, lead } = TITLES[route.view];
  const firebase = config?.mode === 'firebase';
  const leadText = route.view === 'signup' && firebase ? 'Tell us who you are and where to send a link to choose your password.' : lead;

  return (
    <div className="auth-page">
      <header className="auth-topbar">
        <div className="auth-topbar-inner">
          <div className="auth-brand-group">
            <Pressable className="auth-brand" onClick={goHome} aria-label="9XAIPal, back to the home page">
              <LogoMark />
              <span>9XAIPal</span>
            </Pressable>
            <BetaBadge />
          </div>
          <KeyboardButton />
        </div>
      </header>

      <main ref={mainRef} tabIndex={-1} className="auth-main" aria-labelledby="auth-title">
        <aside className="auth-aside" aria-hidden="true">
          <p className="auth-aside-kicker">9XAIPal</p>
          <p className="auth-aside-quote">Your papers, your notes and your questions, kept in one calm place.</p>
          <p className="auth-aside-sub">Read in English or Arabic. Every answer points to the page it came from.</p>
        </aside>

        <section className="auth-card" aria-busy={config === null}>
          {sent ? (
            <CheckEmail
              email={sent.email}
              kind={sent.kind}
              headingRef={headingRef}
              onBack={() => { setSent(null); goAuth('signin'); }}
              onRetry={() => setSent(null)}
            />
          ) : (
            <>
              <h1 id="auth-title" className="auth-title">{title}</h1>
              <p className="auth-lead">{leadText}</p>
              {config === null ? (
                <div className="auth-loading" role="status">Loading…</div>
              ) : route.view === 'signin' ? (
                <SignInForm config={config} initialError={googleError} onForgot={() => goAuth('forgot')} />
              ) : route.view === 'signup' ? (
                <CreateAccountForm config={config} onSent={(email) => setSent({ email, kind: 'signup' })} />
              ) : (
                <ForgotForm config={config} onSent={(email) => setSent({ email, kind: 'forgot' })} />
              )}
              <p className="auth-switch">
                {route.view === 'signin' && (
                  <>No account yet? <button type="button" className="auth-link" onClick={() => goAuth('signup')}>Create one</button></>
                )}
                {route.view === 'signup' && (
                  <>Already have an account? <button type="button" className="auth-link" onClick={() => goAuth('signin')}>Sign in</button></>
                )}
                {route.view === 'forgot' && (
                  <button type="button" className="auth-link" onClick={() => goAuth('signin')}>Back to sign in</button>
                )}
              </p>
            </>
          )}
        </section>
      </main>
    </div>
  );
}

import { useEffect, useRef, useState } from 'react';
import type { FormEvent, ReactNode } from 'react';
import { registerAccount, requestPasswordReset, type AuthConfig } from '../../api';
import { useAuth } from '../../contexts/AuthContext';
import { Pressable } from '../../motion';
import { Divider, Field, GoogleButton, PasswordField } from './fields';
import { useHumanCheck } from './useHumanCheck';

/** One submit at a time, an error sentence, and a pending flag. */
function useSubmit(initialError: string | null = null) {
  const [error, setError] = useState<string | null>(initialError);
  const [pending, setPending] = useState(false);
  const busy = useRef(false);
  const run = async (task: () => Promise<void>, fallback = 'Something went wrong') => {
    if (busy.current) return;
    busy.current = true;
    setError(null);
    setPending(true);
    try {
      await task();
    } catch (err) {
      setError((err as Error).message || fallback);
    } finally {
      busy.current = false;
      setPending(false);
    }
  };
  return { error, setError, pending, run };
}

function SubmitButton({ pending, children }: { pending: boolean; children: ReactNode }) {
  return (
    <Pressable type="submit" intensity="calm" disabled={pending} className="auth-submit">
      {pending ? (
        <span className="auth-submit-wait">
          <span className="auth-spinner" aria-hidden="true" />
          Please wait…
        </span>
      ) : (
        children
      )}
    </Pressable>
  );
}

function ErrorLine({ message }: { message: string | null }) {
  if (!message) return null;
  return <div className="auth-error" role="alert">{message}</div>;
}

/** Focus the first field when the form opens (and again if `again` changes). */
function useFocusOnOpen<T extends HTMLElement>(again?: unknown) {
  const ref = useRef<T>(null);
  useEffect(() => { ref.current?.focus(); }, [again]);
  return ref;
}

export function SignInForm({
  config,
  initialError,
  onForgot,
}: {
  config: AuthConfig;
  initialError: string | null;
  onForgot: () => void;
}) {
  const { login } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const { error, setError, pending, run } = useSubmit(initialError);
  const human = useHumanCheck(config.turnstileSiteKey, 'login');
  const first = useFocusOnOpen<HTMLInputElement>();

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const check = human.begin();
    if (check.error) { setError(check.error); return; }
    void run(async () => {
      try {
        await login(email, password, check.token);
      } finally {
        human.spent();
      }
    });
  };

  return (
    <>
      {config.google && (
        <>
          <GoogleButton />
          <Divider>or use your email</Divider>
        </>
      )}
      <form onSubmit={onSubmit} className="auth-form">
        <Field ref={first} label="Email" type="email" name="email" autoComplete="username" required value={email} onChange={(e) => setEmail(e.target.value)} />
        <PasswordField
          label="Password"
          name="password"
          autoComplete="current-password"
          required
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          labelAside={
            config.forgotPassword ? (
              <button type="button" className="auth-link" onClick={onForgot}>Forgot password?</button>
            ) : undefined
          }
        />
        {human.widget}
        <ErrorLine message={error} />
        <SubmitButton pending={pending}>Sign in</SubmitButton>
      </form>
    </>
  );
}

export function CheckEmail({
  email,
  kind,
  onRetry,
  onBack,
  headingRef,
}: {
  email: string;
  kind: 'signup' | 'forgot';
  onRetry: () => void;
  onBack: () => void;
  headingRef: React.RefObject<HTMLHeadingElement | null>;
}) {
  return (
    <div className="auth-check" role="status">
      <h1 ref={headingRef} tabIndex={-1} className="auth-title" id="auth-title">Check your email</h1>
      <p className="auth-lead">
        If <strong dir="ltr">{email}</strong> can be used here, an email with a link to{' '}
        {kind === 'signup' ? 'choose your password' : 'set a new password'} is on its way. It can take a minute. Look in
        your spam folder if you do not see it.
      </p>
      <div className="auth-check-actions">
        <Pressable intensity="calm" className="auth-submit" onClick={onBack}>Back to sign in</Pressable>
        <button type="button" className="auth-link" onClick={onRetry}>Use a different email</button>
      </div>
    </div>
  );
}

export function CreateAccountForm({
  config,
  onSent,
}: {
  config: AuthConfig;
  onSent: (email: string) => void;
}) {
  const { signup } = useAuth();
  const firebase = config.mode === 'firebase';
  const [displayName, setDisplayName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const { error, setError, pending, run } = useSubmit();
  const human = useHumanCheck(config.turnstileSiteKey, 'signup');
  const first = useFocusOnOpen<HTMLInputElement>();

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const check = human.begin();
    if (check.error) { setError(check.error); return; }
    void run(async () => {
      try {
        if (firebase) {
          await registerAccount(email, displayName.trim() || undefined, check.token);
          onSent(email);
        } else {
          await signup(email, password, displayName.trim() || undefined, check.token);
        }
      } finally {
        human.spent();
      }
    });
  };

  return (
    <>
      {config.google && (
        <>
          <GoogleButton />
          <Divider>or use your email</Divider>
        </>
      )}
      <form onSubmit={onSubmit} className="auth-form">
        <Field ref={first} dir="auto" label={firebase ? 'Your name' : 'Display name (optional)'} type="text" name="name" autoComplete="name" required={firebase} value={displayName} onChange={(e) => setDisplayName(e.target.value)} />
        <Field label="Email" type="email" name="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
        {!firebase && (
          <PasswordField label="Password" name="password" autoComplete="new-password" required minLength={8} value={password} onChange={(e) => setPassword(e.target.value)} />
        )}
        {firebase && (
          <p className="auth-hint">We will email you a link to choose your password. We never ask for it here.</p>
        )}
        {human.widget}
        <ErrorLine message={error} />
        <SubmitButton pending={pending}>{firebase ? 'Email me a link' : 'Create account'}</SubmitButton>
      </form>
    </>
  );
}

export function ForgotForm({
  config,
  onSent,
}: {
  config: AuthConfig;
  onSent: (email: string) => void;
}) {
  const [email, setEmail] = useState('');
  const { error, setError, pending, run } = useSubmit();
  const human = useHumanCheck(config.turnstileSiteKey, 'forgot');
  const first = useFocusOnOpen<HTMLInputElement>();

  const onSubmit = (event: FormEvent) => {
    event.preventDefault();
    const check = human.begin();
    if (check.error) { setError(check.error); return; }
    void run(async () => {
      try {
        await requestPasswordReset(email, check.token);
        onSent(email);
      } finally {
        human.spent();
      }
    });
  };

  return (
    <form onSubmit={onSubmit} className="auth-form">
      <Field ref={first} label="Email" type="email" name="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} />
      {human.widget}
      <ErrorLine message={error} />
      <SubmitButton pending={pending}>Email me a link</SubmitButton>
    </form>
  );
}

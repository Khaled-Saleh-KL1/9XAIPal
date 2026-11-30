import { forwardRef, useId, useState } from 'react';
import type { InputHTMLAttributes } from 'react';
import { Pressable } from '../../motion';
import { googleStartUrl } from '../../api';

type FieldProps = { label: string } & Omit<InputHTMLAttributes<HTMLInputElement>, 'id'>;

export const Field = forwardRef<HTMLInputElement, FieldProps>(function Field({ label, ...input }, ref) {
  const id = useId();
  return (
    <div className="auth-field">
      <label htmlFor={id}>{label}</label>
      <input id={id} ref={ref} {...input} />
    </div>
  );
});

type PasswordFieldProps = Omit<FieldProps, 'type'> & { labelAside?: React.ReactNode };

export const PasswordField = forwardRef<HTMLInputElement, PasswordFieldProps>(function PasswordField(
  { label, labelAside, ...input },
  ref,
) {
  const id = useId();
  const [shown, setShown] = useState(false);
  return (
    <div className="auth-field">
      <div className="auth-field-head">
        <label htmlFor={id}>{label}</label>
        {labelAside}
      </div>
      <div className="auth-password">
        <input id={id} ref={ref} type={shown ? 'text' : 'password'} {...input} />
        <button
          type="button"
          className="auth-reveal"
          aria-pressed={shown}
          aria-label={shown ? 'Hide password' : 'Show password'}
          onClick={() => setShown((v) => !v)}
        >
          {shown ? 'Hide' : 'Show'}
        </button>
      </div>
    </div>
  );
});

/** The Google button: neutral surface, the four-colour G, a plain link because
 * the sign-in is a full-page trip to Google and back. */
export function GoogleButton() {
  return (
    <Pressable as="a" intensity="calm" className="auth-provider" href={googleStartUrl}>
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 48 48" focusable="false">
        <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
        <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
        <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
        <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
      </svg>
      <span>Continue with Google</span>
    </Pressable>
  );
}

export function Divider({ children }: { children: React.ReactNode }) {
  return (
    <div className="auth-divider" role="separator">
      <span>{children}</span>
    </div>
  );
}

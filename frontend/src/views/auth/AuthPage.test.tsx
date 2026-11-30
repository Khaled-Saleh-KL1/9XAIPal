import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MotionRoot } from '../../motion';
import { getScreen } from '../../keyboard/registry';

const { login, signup, getAuthConfig, registerAccount, requestPasswordReset } = vi.hoisted(() => ({
  login: vi.fn(),
  signup: vi.fn(),
  getAuthConfig: vi.fn(),
  registerAccount: vi.fn(),
  requestPasswordReset: vi.fn(),
}));
vi.mock('../../api', () => ({
  getAuthConfig,
  registerAccount,
  requestPasswordReset,
  googleStartUrl: '/api/v1/auth/google/start',
}));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ login, signup }) }));

import { AuthPage } from './AuthPage';
import type { AuthRoute } from '../../lib/authRoute';

const PLAIN = { turnstileSiteKey: null, mode: 'local', forgotPassword: false, google: false };
const FIREBASE = { ...PLAIN, mode: 'firebase', forgotPassword: true };

const renderPage = (view: AuthRoute['view'] = 'signin', error: AuthRoute['error'] = null) =>
  render(<MotionRoot><AuthPage route={{ view, error }} /></MotionRoot>);

beforeEach(() => {
  for (const fn of [login, signup, getAuthConfig, registerAccount, requestPasswordReset]) fn.mockReset();
  getAuthConfig.mockResolvedValue(PLAIN);
  window.history.replaceState(null, '', '#/signin');
});

describe('sign in page, email + password only (Firebase and Google off)', () => {
  it('offers exactly the old capabilities: email, password, sign in, create account', async () => {
    renderPage('signin');
    expect(await screen.findByLabelText('Email')).toHaveFocus();
    expect(screen.getByLabelText('Password')).toHaveAttribute('type', 'password');
    expect(screen.queryByText('Continue with Google')).toBeNull();
    expect(screen.queryByText('Forgot password?')).toBeNull();
    expect(screen.getByRole('heading', { level: 1, name: 'Welcome back' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Create one' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Keyboard' })).toBeInTheDocument();
  });

  it('signs in with the typed credentials', async () => {
    login.mockResolvedValue(undefined);
    renderPage('signin');
    await userEvent.type(await screen.findByLabelText('Email'), 'a@b.co');
    await userEvent.type(screen.getByLabelText('Password'), 'secret123');
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(login).toHaveBeenCalledWith('a@b.co', 'secret123', undefined);
  });

  it('shows and hides the password', async () => {
    renderPage('signin');
    const password = await screen.findByLabelText('Password');
    await userEvent.click(screen.getByRole('button', { name: 'Show password' }));
    expect(password).toHaveAttribute('type', 'text');
    await userEvent.click(screen.getByRole('button', { name: 'Hide password' }));
    expect(password).toHaveAttribute('type', 'password');
  });

  it('ignores a second submit while the first is running', async () => {
    let resolve!: () => void;
    login.mockReturnValue(new Promise<void>((r) => { resolve = r; }));
    renderPage('signin');
    await userEvent.type(await screen.findByLabelText('Email'), 'a@b.co');
    await userEvent.type(screen.getByLabelText('Password'), 'secret123');
    const form = screen.getByRole('button', { name: 'Sign in' }).closest('form')!;
    form.requestSubmit();
    form.requestSubmit();
    expect(login).toHaveBeenCalledTimes(1);
    resolve();
  });

  it('announces the server error', async () => {
    login.mockRejectedValue(new Error('Invalid email or password'));
    renderPage('signin');
    await userEvent.type(await screen.findByLabelText('Email'), 'a@b.co');
    await userEvent.type(screen.getByLabelText('Password'), 'wrongpass');
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Invalid email or password');
  });

  it('create account with email, password and an optional name, as before', async () => {
    signup.mockResolvedValue(undefined);
    renderPage('signup');
    await userEvent.type(await screen.findByLabelText('Display name (optional)'), 'Sara');
    await userEvent.type(screen.getByLabelText('Email'), 'a@b.co');
    await userEvent.type(screen.getByLabelText('Password'), 'secret123');
    await userEvent.click(screen.getByRole('button', { name: 'Create account' }));
    expect(signup).toHaveBeenCalledWith('a@b.co', 'secret123', 'Sara', undefined);
    expect(registerAccount).not.toHaveBeenCalled();
  });

  it('moves between sign in and create account through the address', async () => {
    renderPage('signin');
    await userEvent.click(await screen.findByRole('button', { name: 'Create one' }));
    expect(window.location.hash).toBe('#/signup');
  });
});

describe('keyboard framework', () => {
  it('registers the page as the "auth" screen and Escape leaves it', async () => {
    window.history.replaceState(null, '', '#/paper/abc');
    const { goAuth } = await import('../../lib/authRoute');
    goAuth('signin');
    renderPage('signin');
    await screen.findByLabelText('Email');
    expect(getScreen()).toBe('auth');
    await userEvent.keyboard('{Escape}');
    expect(window.location.hash).toBe('#/paper/abc');
  });

  it('Escape does not throw away a form that has been typed into', async () => {
    window.history.replaceState(null, '', '#/signin');
    renderPage('signin');
    await screen.findByRole('button', { name: 'Create one' });
    await userEvent.type(screen.getByLabelText('Email'), 'a@b.co');
    await userEvent.keyboard('{Escape}');
    expect(window.location.hash).toBe('#/signin');
    expect(screen.getByLabelText('Email')).toHaveValue('a@b.co');
  });
});

describe('Google', () => {
  it('shows the Google button first, then the divider, when the server advertises it', async () => {
    getAuthConfig.mockResolvedValue({ ...PLAIN, google: true });
    renderPage('signin');
    const link = await screen.findByRole('link', { name: 'Continue with Google' });
    expect(link).toHaveAttribute('href', '/api/v1/auth/google/start');
    expect(screen.getByRole('separator')).toHaveTextContent('or use your email');
    expect(link.compareDocumentPosition(screen.getByLabelText('Email')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it.each([
    ['google', /did not complete/],
    ['google_cancelled', /was cancelled/],
    ['google_use_password', /the way you did before/],
  ] as const)('explains a %s callback in friendly words and drops it from the address', async (code, text) => {
    window.history.replaceState(null, '', `#/signin?error=${code}`);
    renderPage('signin', code);
    expect(await screen.findByRole('alert')).toHaveTextContent(text);
    expect(window.location.hash).toBe('#/signin');
  });
});

describe('Firebase mode', () => {
  beforeEach(() => getAuthConfig.mockResolvedValue(FIREBASE));

  it('shows Forgot password? and opens the forgot page', async () => {
    renderPage('signin');
    await userEvent.click(await screen.findByRole('button', { name: 'Forgot password?' }));
    expect(window.location.hash).toBe('#/forgot');
  });

  it('create account asks for a name and an email only, then shows the check-your-email state', async () => {
    registerAccount.mockResolvedValue(undefined);
    renderPage('signup');
    await userEvent.type(await screen.findByLabelText('Your name'), 'Sara');
    expect(screen.queryByLabelText('Password')).toBeNull();
    await userEvent.type(screen.getByLabelText('Email'), 'a@b.co');
    await userEvent.click(screen.getByRole('button', { name: 'Email me a link' }));
    expect(registerAccount).toHaveBeenCalledWith('a@b.co', 'Sara', undefined);
    expect(signup).not.toHaveBeenCalled();
    const heading = await screen.findByRole('heading', { name: 'Check your email' });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(screen.getByText('a@b.co')).toBeInTheDocument();
    // The same words whether or not the address has an account: it never says which.
    expect(screen.getByRole('status')).toHaveTextContent('If a@b.co can be used here');
  });

  it('forgot password sends the request and shows the same state', async () => {
    requestPasswordReset.mockResolvedValue(undefined);
    renderPage('forgot');
    await userEvent.type(await screen.findByLabelText('Email'), 'a@b.co');
    await userEvent.click(screen.getByRole('button', { name: 'Email me a link' }));
    expect(requestPasswordReset).toHaveBeenCalledWith('a@b.co', undefined);
    expect(await screen.findByRole('heading', { name: 'Check your email' })).toBeInTheDocument();
  });

  it('"Use a different email" returns to the form', async () => {
    requestPasswordReset.mockResolvedValue(undefined);
    renderPage('forgot');
    await userEvent.type(await screen.findByLabelText('Email'), 'a@b.co');
    await userEvent.click(screen.getByRole('button', { name: 'Email me a link' }));
    await userEvent.click(await screen.findByRole('button', { name: 'Use a different email' }));
    expect(await screen.findByLabelText('Email')).toHaveValue('');
  });

  it('shows a failed registration (for example a refused address) as an alert', async () => {
    registerAccount.mockRejectedValue(new Error('Please use an email address made of plain English letters.'));
    renderPage('signup');
    await userEvent.type(await screen.findByLabelText('Your name'), 'Sara');
    await userEvent.type(screen.getByLabelText('Email'), 'a@b.co');
    await userEvent.click(screen.getByRole('button', { name: 'Email me a link' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('plain English letters');
  });
});

describe('a partial /auth/config answer', () => {
  it('falls back to the plain email + password mode', async () => {
    getAuthConfig.mockResolvedValue({ turnstileSiteKey: null });
    renderPage('signup');
    expect(await screen.findByLabelText('Password')).toBeInTheDocument();
  });
});

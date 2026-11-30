import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MotionRoot } from '../../motion';

const { login, signup, getAuthConfig, loadTurnstile, registerAccount, requestPasswordReset } = vi.hoisted(() => ({
  login: vi.fn(),
  signup: vi.fn(),
  getAuthConfig: vi.fn(),
  loadTurnstile: vi.fn(),
  registerAccount: vi.fn(),
  requestPasswordReset: vi.fn(),
}));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ login, signup }) }));
vi.mock('../../api', () => ({ getAuthConfig, registerAccount, requestPasswordReset, googleStartUrl: '/g' }));
vi.mock('../../lib/turnstile', () => ({ loadTurnstile, turnstileTheme: () => 'auto' }));

import { AuthPage } from './AuthPage';
import type { AuthView } from '../../lib/authRoute';

type Options = {
  sitekey: string;
  action: string;
  size: string;
  callback: (token: string) => void;
  'expired-callback': () => void;
};

let api: { render: ReturnType<typeof vi.fn>; reset: ReturnType<typeof vi.fn>; remove: ReturnType<typeof vi.fn> };
let rendered: Options[];

const renderPage = (view: AuthView) =>
  render(<MotionRoot><AuthPage route={{ view, error: null }} /></MotionRoot>);

const fillAndSubmit = async (button: string) => {
  await userEvent.type(await screen.findByLabelText('Email'), 'a@b.co');
  const password = screen.queryByLabelText('Password');
  if (password) await userEvent.type(password, 'secret123');
  await userEvent.click(screen.getByRole('button', { name: button }));
};

beforeEach(() => {
  for (const fn of [login, signup, registerAccount, requestPasswordReset]) fn.mockReset();
  window.history.replaceState(null, '', '#/signin');
  rendered = [];
  api = {
    render: vi.fn((_el: HTMLElement, options: Options) => {
      rendered.push(options);
      return `w${rendered.length}`;
    }),
    reset: vi.fn(),
    remove: vi.fn(),
  };
  loadTurnstile.mockReset();
  loadTurnstile.mockResolvedValue(api);
  getAuthConfig.mockReset();
  getAuthConfig.mockResolvedValue({ turnstileSiteKey: '0xPUBLIC', mode: 'local', forgotPassword: false, google: false });
});

describe('sign-in pages human check', () => {
  it('shows no widget and loads no script when the server is not enforcing', async () => {
    getAuthConfig.mockResolvedValue({ turnstileSiteKey: null });
    login.mockResolvedValue(undefined);
    renderPage('signin');
    await fillAndSubmit('Sign in');
    expect(loadTurnstile).not.toHaveBeenCalled();
    expect(screen.queryByTestId('turnstile-widget')).toBeNull();
    expect(login).toHaveBeenCalledWith('a@b.co', 'secret123', undefined);
  });

  it('renders the widget for sign in with the login action and a flexible size', async () => {
    renderPage('signin');
    await waitFor(() => expect(rendered).toHaveLength(1));
    expect(rendered[0]).toMatchObject({ sitekey: '0xPUBLIC', action: 'login', size: 'flexible' });
  });

  it('renders the widget for create account with the signup action', async () => {
    renderPage('signup');
    await waitFor(() => expect(rendered).toHaveLength(1));
    expect(rendered[0].action).toBe('signup');
  });

  it('renders the widget for forgot password with the forgot action', async () => {
    renderPage('forgot');
    await waitFor(() => expect(rendered).toHaveLength(1));
    expect(rendered[0].action).toBe('forgot');
  });

  it('does not submit until the check is passed, and says so in plain words', async () => {
    renderPage('signin');
    await waitFor(() => expect(rendered).toHaveLength(1));
    await fillAndSubmit('Sign in');
    expect(login).not.toHaveBeenCalled();
    expect(await screen.findByRole('alert')).toHaveTextContent('Please complete the human check first');
  });

  it('sends the token with the sign-in request', async () => {
    login.mockResolvedValue(undefined);
    renderPage('signin');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-1');
    await fillAndSubmit('Sign in');
    expect(login).toHaveBeenCalledWith('a@b.co', 'secret123', 'tok-1');
  });

  it('sends the token with the create-account request (Firebase mode)', async () => {
    getAuthConfig.mockResolvedValue({ turnstileSiteKey: '0xPUBLIC', mode: 'firebase', forgotPassword: true, google: false });
    registerAccount.mockResolvedValue(undefined);
    renderPage('signup');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-2');
    await userEvent.type(screen.getByLabelText('Your name'), 'Sara');
    await fillAndSubmit('Email me a link');
    expect(registerAccount).toHaveBeenCalledWith('a@b.co', 'Sara', 'tok-2');
  });

  it('sends the token with the forgot-password request', async () => {
    requestPasswordReset.mockResolvedValue(undefined);
    renderPage('forgot');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-3');
    await fillAndSubmit('Email me a link');
    expect(requestPasswordReset).toHaveBeenCalledWith('a@b.co', 'tok-3');
  });

  it('resets the widget after a failed attempt and needs a fresh token to retry', async () => {
    login.mockRejectedValue(new Error('Human check failed. Please complete the check and try again.'));
    renderPage('signin');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-1');
    await fillAndSubmit('Sign in');
    expect(await screen.findByText(/Human check failed/)).toBeInTheDocument();
    await waitFor(() => expect(api.reset).toHaveBeenCalledWith('w1'));

    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(login).toHaveBeenCalledTimes(1); // the spent token was not reused
    rendered[0].callback('tok-2');
    await userEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(login).toHaveBeenLastCalledWith('a@b.co', 'secret123', 'tok-2');
  });

  it('forgets an expired token', async () => {
    renderPage('signin');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-1');
    rendered[0]['expired-callback']();
    await fillAndSubmit('Sign in');
    expect(login).not.toHaveBeenCalled();
  });

  it('tells the visitor when the check itself cannot load', async () => {
    loadTurnstile.mockRejectedValue(new Error('blocked'));
    renderPage('signin');
    await fillAndSubmit('Sign in');
    expect(await screen.findByRole('alert')).toHaveTextContent('could not load');
    expect(login).not.toHaveBeenCalled();
  });
});

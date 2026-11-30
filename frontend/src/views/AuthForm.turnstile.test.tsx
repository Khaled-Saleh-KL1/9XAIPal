import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createRef } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { MotionRoot } from '../motion';

const { login, signup, getAuthConfig, loadTurnstile } = vi.hoisted(() => ({
  login: vi.fn(),
  signup: vi.fn(),
  getAuthConfig: vi.fn(),
  loadTurnstile: vi.fn(),
}));
vi.mock('../contexts/AuthContext', () => ({ useAuth: () => ({ login, signup }) }));
vi.mock('../api', () => ({ getAuthConfig }));
vi.mock('../lib/turnstile', () => ({ loadTurnstile, turnstileTheme: () => 'auto' }));

import { AuthForm } from './AuthForm';

type Options = {
  sitekey: string;
  action: string;
  size: string;
  callback: (token: string) => void;
  'expired-callback': () => void;
};

let api: { render: ReturnType<typeof vi.fn>; reset: ReturnType<typeof vi.fn>; remove: ReturnType<typeof vi.fn> };
let rendered: Options[];

const renderForm = (mode: 'login' | 'signup') =>
  render(
    <MotionRoot>
      <AuthForm initialMode={mode} titleId="t" firstFieldRef={createRef<HTMLInputElement>()} />
    </MotionRoot>,
  );

const fillAndSubmit = async (button: string) => {
  await userEvent.type(screen.getByPlaceholderText('Email'), 'a@b.co');
  await userEvent.type(screen.getByPlaceholderText('Password'), 'secret123');
  await userEvent.click(screen.getByRole('button', { name: button }));
};

beforeEach(() => {
  login.mockReset();
  signup.mockReset();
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
  getAuthConfig.mockResolvedValue({ turnstileSiteKey: '0xPUBLIC' });
});

describe('AuthForm human check', () => {
  it('shows no widget and loads no script when the server is not enforcing', async () => {
    getAuthConfig.mockResolvedValue({ turnstileSiteKey: null });
    login.mockResolvedValue(undefined);
    renderForm('login');
    await fillAndSubmit('Log in');
    expect(loadTurnstile).not.toHaveBeenCalled();
    expect(screen.queryByTestId('turnstile-widget')).toBeNull();
    expect(login).toHaveBeenCalledWith('a@b.co', 'secret123', undefined);
  });

  it('renders the widget for login with the public key, the login action and a flexible size', async () => {
    renderForm('login');
    await waitFor(() => expect(rendered).toHaveLength(1));
    expect(rendered[0]).toMatchObject({ sitekey: '0xPUBLIC', action: 'login', size: 'flexible' });
  });

  it('renders the widget for sign-up with the signup action', async () => {
    renderForm('signup');
    await waitFor(() => expect(rendered).toHaveLength(1));
    expect(rendered[0].action).toBe('signup');
  });

  it('does not submit until the check is passed, and says so in plain words', async () => {
    renderForm('login');
    await waitFor(() => expect(rendered).toHaveLength(1));
    await fillAndSubmit('Log in');
    expect(login).not.toHaveBeenCalled();
    expect(await screen.findByRole('alert')).toHaveTextContent('Please complete the human check first');
  });

  it('sends the token with the login request', async () => {
    login.mockResolvedValue(undefined);
    renderForm('login');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-1');
    await fillAndSubmit('Log in');
    expect(login).toHaveBeenCalledWith('a@b.co', 'secret123', 'tok-1');
  });

  it('sends the token with the sign-up request', async () => {
    signup.mockResolvedValue(undefined);
    renderForm('signup');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-2');
    await fillAndSubmit('Sign up');
    expect(signup).toHaveBeenCalledWith('a@b.co', 'secret123', undefined, 'tok-2');
  });

  it('resets the widget after a failed attempt and needs a fresh token to retry', async () => {
    login.mockRejectedValue(new Error('Human check failed. Please complete the check and try again.'));
    renderForm('login');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-1');
    await fillAndSubmit('Log in');
    expect(await screen.findByRole('alert')).toHaveTextContent('Human check failed');
    await waitFor(() => expect(api.reset).toHaveBeenCalledWith('w1'));

    await userEvent.click(screen.getByRole('button', { name: 'Log in' }));
    expect(login).toHaveBeenCalledTimes(1); // the spent token was not reused
    rendered[0].callback('tok-2');
    await userEvent.click(screen.getByRole('button', { name: 'Log in' }));
    expect(login).toHaveBeenLastCalledWith('a@b.co', 'secret123', 'tok-2');
  });

  it('forgets an expired token', async () => {
    renderForm('login');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-1');
    rendered[0]['expired-callback']();
    await fillAndSubmit('Log in');
    expect(login).not.toHaveBeenCalled();
  });

  it('tells the visitor when the check itself cannot load', async () => {
    loadTurnstile.mockRejectedValue(new Error('blocked'));
    renderForm('login');
    await fillAndSubmit('Log in');
    expect(await screen.findByRole('alert')).toHaveTextContent('could not load');
    expect(login).not.toHaveBeenCalled();
  });

  it('draws a fresh widget, with the right action, when switching from log in to sign up', async () => {
    renderForm('login');
    await waitFor(() => expect(rendered).toHaveLength(1));
    rendered[0].callback('tok-login');
    await userEvent.click(screen.getByRole('button', { name: 'Sign up' }));
    await waitFor(() => expect(rendered).toHaveLength(2));
    expect(rendered[1].action).toBe('signup');
    expect(api.remove).toHaveBeenCalledWith('w1');
    await fillAndSubmit('Sign up');
    expect(signup).not.toHaveBeenCalled(); // the login token is not valid for sign-up
  });
});

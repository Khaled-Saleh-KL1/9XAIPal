import { beforeEach, describe, expect, it } from 'vitest';
import { clearAuthError, finishAuth, goAuth, leaveAuth, parseAuthHash } from './authRoute';

beforeEach(() => window.history.replaceState(null, '', '/'));

describe('parseAuthHash', () => {
  it.each(['signin', 'signup', 'forgot'] as const)('knows #/%s', (view) => {
    expect(parseAuthHash(`#/${view}`)).toEqual({ view, error: null });
  });
  it('reads the Google error codes and ignores anything else', () => {
    expect(parseAuthHash('#/signin?error=google')?.error).toBe('google');
    expect(parseAuthHash('#/signin?error=google_cancelled')?.error).toBe('google_cancelled');
    expect(parseAuthHash('#/signin?error=google_use_password')?.error).toBe('google_use_password');
    expect(parseAuthHash('#/signin?error=<script>')?.error).toBeNull();
  });
  it('does not claim other routes', () => {
    for (const h of ['', '#/library', '#/welcome', '#/paper/abc', '#/signin/extra', '#/signinx']) expect(parseAuthHash(h)).toBeNull();
  });
});

describe('returning to where the visitor was headed', () => {
  it('remembers a deep link across the auth pages and restores it after sign-in', () => {
    window.history.replaceState(null, '', '/#/paper/abc');
    goAuth('signin');
    goAuth('signup');
    expect(window.location.hash).toBe('#/signup');
    finishAuth();
    expect(window.location.hash).toBe('#/paper/abc');
  });
  it('leaving goes back to the remembered page', () => {
    window.history.replaceState(null, '', '/#/paper/abc');
    goAuth('signin');
    leaveAuth();
    expect(window.location.hash).toBe('#/paper/abc');
  });
  it('finishAuth leaves a non-auth address alone', () => {
    window.history.replaceState(null, '', '/#/library');
    finishAuth();
    expect(window.location.hash).toBe('#/library');
  });
  it('clearAuthError drops the query', () => {
    window.history.replaceState(null, '', '/#/signin?error=google');
    clearAuthError();
    expect(window.location.hash).toBe('#/signin');
  });
});

import { useSyncExternalStore } from 'react';

/**
 * The signed-out pages: sign in, create an account, forgot password. They are
 * hash routes like the rest of the app (`#/signin`, `#/signup`, `#/forgot`).
 * `#/signin?error=google` is where the server sends the browser after a Google
 * sign-in that did not complete.
 */
export type AuthView = 'signin' | 'signup' | 'forgot';
export type AuthRouteError = 'google' | 'google_cancelled' | 'google_use_password' | null;
export interface AuthRoute { view: AuthView; error: AuthRouteError }

const AUTH_HASH = /^#\/(signin|signup|forgot)(?:\?(.*))?$/;
const CHANGE_EVENT = 'authroutechange';

export function parseAuthHash(hash: string): AuthRoute | null {
  const match = AUTH_HASH.exec(hash);
  if (!match) return null;
  const error = new URLSearchParams(match[2] ?? '').get('error');
  return {
    view: match[1] as AuthView,
    error: error === 'google' || error === 'google_cancelled' || error === 'google_use_password' ? error : null,
  };
}

/** Where the visitor was before the sign-in pages opened (a deep link to a
 * paper, for example), so signing in can take them back there. */
let returnHash = '';

function notify() {
  window.dispatchEvent(new Event(CHANGE_EVENT));
}

function setHash(hash: string, mode: 'push' | 'replace') {
  const url = `${window.location.pathname}${window.location.search}${hash}`;
  if (mode === 'push') window.history.pushState(null, '', url);
  else window.history.replaceState(null, '', url);
  notify();
}

export function goAuth(view: AuthView, mode: 'push' | 'replace' = 'push') {
  const current = window.location.hash;
  if (!parseAuthHash(current)) returnHash = current;
  setHash(`#/${view}`, mode);
}

/** Back to the page the visitor came from (the landing page when they came straight to a sign-in link). */
export function leaveAuth() {
  setHash(returnHash, 'push');
}

/** After a successful sign-in: drop the auth hash and restore the earlier one. */
export function finishAuth() {
  if (!parseAuthHash(window.location.hash)) return;
  const target = returnHash;
  returnHash = '';
  setHash(target, 'replace');
}

/** Drop `?error=` from the address once it has been shown. */
export function clearAuthError() {
  const route = parseAuthHash(window.location.hash);
  if (route?.error) setHash(`#/${route.view}`, 'replace');
}

function subscribe(onChange: () => void) {
  window.addEventListener('hashchange', onChange);
  window.addEventListener('popstate', onChange);
  window.addEventListener(CHANGE_EVENT, onChange);
  return () => {
    window.removeEventListener('hashchange', onChange);
    window.removeEventListener('popstate', onChange);
    window.removeEventListener(CHANGE_EVENT, onChange);
  };
}

export function useAuthHash(): string {
  return useSyncExternalStore(subscribe, () => window.location.hash, () => '');
}

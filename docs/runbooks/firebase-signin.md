# Switching on Firebase and Google sign-in

Both are off until the settings below are set. Reference: [auth design](../02-architecture/auth.md) (section 6), [configuration](../03-reference/configuration.md).

## Before you start (owner side)

1. In the Firebase project, enable the **Email/Password** provider and check the password-reset email template. Keep the project on a plan that sends these mails.
2. For Google: in the Google Cloud project, create an **OAuth client (Web application)**. Add exactly this authorised redirect URI: `{PUBLIC_URL}/api/v1/auth/google/callback` (for production, the site origin followed by that path). Keep the client ID and secret out of the repository.
3. Have the Firebase web API key and project ID ready (public identifiers, but they still go only into the server `.env`).

## Switch on (server side)

1. In the server `backend/.env` set `FIREBASE_API_KEY`, `FIREBASE_PROJECT_ID` and `PUBLIC_URL`, and make sure `TURNSTILE_SECRET_KEY` is set too: Firebase mode stays off without it (the api log then says `Firebase sign-in is OFF`). For Google also set `GOOGLE_OAUTH_CLIENT_ID` and `GOOGLE_OAUTH_CLIENT_SECRET`. Leave `FIREBASE_AUTH_MODE` unset or `on`.
2. Recreate the api container (`docker compose -f docker-compose.prod.yml up -d api`). The additive schema changes apply at startup.
3. Check `GET /api/v1/auth/config`: it now has a `signin` block. Sign in with one existing account; the next sign-in then goes through Firebase.
4. Watch the api log for `firebase account made but NOT recorded` or repeated Firebase refusals.

## Roll back

Set `FIREBASE_AUTH_MODE=off` and recreate the api container. Password sign-in returns to the local hash at once. Users who never changed their password get in with their old one; users who changed or reset it through Firebase must use Google or wait for the switch to go back on (see auth.md 6.6). `users.password_hash` is never removed by this feature.

## Watching for abuse

- `mail volume passed the alert ceiling` (error) means more than 3000 reset/set-password mails were requested in an hour. Nothing is refused (the global count is alert-only); look at the source addresses and prefixes, and check the Firebase project's mail quota. `sign-up volume passed the alert ceiling` (error) is the same alert for new sign-ups (600 per hour).
- There is no account lock. An account under guessing needs a fresh Turnstile solve for every login once it has 5 failures in 15 minutes and each try is slowed; the owner is never refused for a correct password.
- `google_link_refused_not_authoritative` (audit line) means a Google account on a non-Google domain tried to claim an existing account's address; nothing changed. Users on such domains keep signing in with their password.
- A real user who Firebase throttles sees "Invalid email or password" for a few minutes (not a 429); Forgot password and Google are the way out.


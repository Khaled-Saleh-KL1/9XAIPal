"""Keep one-time sign-in values out of access logs.

The Google callback URL carries ``code`` and ``state`` in its query string.
Both are single use and useless without the PKCE verifier and the browser
cookie, but there is no reason to write them to uvicorn's access log, which an
operator might ship elsewhere. The nginx sample config switches its own access
log off for that route (backend/nginx/9xaipal.conf).
"""

import logging

SCRUBBED_PREFIXES = ("/api/v1/auth/google/callback",)


def scrub_target(target: str) -> str:
    """The request target with the query string removed for the routes above."""
    if isinstance(target, str) and target.startswith(SCRUBBED_PREFIXES) and "?" in target:
        return target.split("?", 1)[0] + "?[removed]"
    return target


class _AccessScrub(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        # uvicorn.access args: (client, method, full path, http version, status)
        if isinstance(args, tuple) and len(args) >= 3:
            record.args = (*args[:2], scrub_target(args[2]), *args[3:])
        return True


def install_access_log_scrub() -> None:
    log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _AccessScrub) for f in log.filters):
        log.addFilter(_AccessScrub())

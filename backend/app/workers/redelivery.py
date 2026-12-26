"""Give up a task whose worker keeps dying under it.

With ``reject_on_worker_lost`` the broker hands such a task back every time, for ever. The heavy tasks count this in
their claim (execution_claims.py); this is for the ones without a claim. Counted in Redis, per delivery."""
from functools import wraps

import redis
from celery.exceptions import Reject

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)
MAX_RUNS = 5                  # a deploy interrupts a task now and then; one that kills the worker does so every time


def give_up_after_deaths(on_give_up):
    def decorate(function):
        @wraps(function)
        def run(task, *args, **kwargs):
            delivery = task.request.id
            if not delivery:                       # called directly, no broker to hand it back
                return function(task, *args, **kwargs)
            key = f"runs:{task.name}:{delivery}:{kwargs.get('execution_generation', 0)}"
            store = redis.Redis.from_url(settings.redis_url)
            try:
                runs = store.incr(key)
                store.expire(key, 30 * 86400)
                if runs > MAX_RUNS:
                    logger.error("gave up %s after %s runs that did not finish", task.name, runs - 1)
                    on_give_up(args, kwargs)
                    store.delete(key)
                    return {"status": "failed"}
                try:
                    result = function(task, *args, **kwargs)
                except Reject:
                    raise                          # handed back to the broker: still the same delivery
                except Exception:
                    store.delete(key)              # it ended by itself
                    raise
                store.delete(key)
                return result
            finally:
                store.close()
        run.gives_up = True
        return run
    return decorate

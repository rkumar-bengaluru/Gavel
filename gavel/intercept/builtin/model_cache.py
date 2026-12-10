"""ModelCacheWrap: serve model responses from the content-addressed cache (Task 12 keys).

Replaces CachingAdapter on the `gavel run --cache` path; CachingAdapter stays for direct use (R3).
In shadow it still returns Substitute on a hit (the pipeline logs it as a shadow decision and serves the
model's response), and on a miss it never writes the cache: a shadow wrap changes no state (wraps.py).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from gavel.core.canon import sha256_hex
from gavel.intercept.contract import DEFAULT_TIMEOUT_S, Hook, InterceptContext, Kind, Mode, Substitute
from gavel.models.base import ModelResponse
from gavel.models.cache import ModelCache
from gavel.models.profiles import ModelProfile, profile_hash


class ModelCacheWrap:
    id = "model_cache"
    version = "1"
    kind = Kind.WRAP
    hooks = frozenset({Hook.WRAP_MODEL})
    priority = 10
    on_error = "deny"
    timeout_s = DEFAULT_TIMEOUT_S

    def __init__(self, cache: ModelCache, profile: ModelProfile, *, mode: Mode = "enforce") -> None:
        self.cache = cache
        self.profile = profile
        self.mode: Mode = mode

    async def around(
        self, ctx: InterceptContext, call_next: Callable[[InterceptContext], Awaitable[ModelResponse]]
    ) -> ModelResponse | Substitute:
        # request_hash(req) is sha256 of the request's JSON dump, which is exactly ctx.model_request.
        key = sha256_hex(ctx.model_request) + ":" + profile_hash(self.profile)
        hit = self.cache.get(key)
        if hit is not None:
            return Substitute(result=hit.model_dump(mode="json"), reason="cache_hit")
        resp = await call_next(ctx)
        if ctx.attrs.get("interceptor_mode") != "shadow":
            self.cache.put(key, resp)
        return resp

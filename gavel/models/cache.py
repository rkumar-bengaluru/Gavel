"""Content-addressed cache of model responses, keyed by request and profile hashes.

Files live at ``<dir>/<key[:2]>/<name>.json`` where ``name`` is the cache key with
``:`` replaced by ``_`` (``:`` is illegal in Windows file names). The file is UTF-8 JSON
of ``ModelResponse.model_dump(mode="json")``.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from pydantic import ValidationError

from gavel.models.base import ModelAdapter, ModelRequest, ModelResponse, request_hash
from gavel.models.profiles import ModelProfile, profile_hash


class ModelCache:
    def __init__(self, dir: Path) -> None:
        self.dir = Path(dir)

    def _path(self, key: str) -> Path:
        return self.dir / key[:2] / (key.replace(":", "_") + ".json")

    def get(self, key: str) -> ModelResponse | None:
        path = self._path(key)
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return None
        try:
            return ModelResponse.model_validate(json.loads(text))
        except (ValueError, ValidationError):
            # Corrupt entry (bad JSON, bad UTF-8, or schema mismatch): treat as a miss.
            return None

    def put(self, key: str, resp: ModelResponse) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps(resp.model_dump(mode="json"), ensure_ascii=False)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


class CachingAdapter:
    def __init__(self, inner: ModelAdapter, cache: ModelCache) -> None:
        self._inner = inner
        self._cache = cache

    @property
    def profile(self) -> ModelProfile:
        return self._inner.profile

    def build_payload(self, req: ModelRequest) -> dict:
        return self._inner.build_payload(req)

    async def complete(self, req: ModelRequest) -> ModelResponse:
        key = request_hash(req) + ":" + profile_hash(self._inner.profile)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        resp = await self._inner.complete(req)
        self._cache.put(key, resp)
        return resp

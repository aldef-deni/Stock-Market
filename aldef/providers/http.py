"""Klien HTTP bersama: timeout, throttle, User-Agent eksplisit."""

from __future__ import annotations

import time

import httpx

from aldef import __version__
from aldef.providers.base import ProviderError

DEFAULT_UA = f"aldef-market/{__version__}"


class HttpClient:
    def __init__(self, user_agent: str = DEFAULT_UA, pause_seconds: float = 0.5, timeout: float = 20.0,
                 transport: httpx.BaseTransport | None = None):
        self.pause = pause_seconds
        self._last = 0.0
        self.client = httpx.Client(headers={"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"},
                                   timeout=timeout, follow_redirects=True, transport=transport)

    def get(self, url: str, **kw) -> httpx.Response:
        delta = time.monotonic() - self._last
        if delta < self.pause:
            time.sleep(self.pause - delta)
        self._last = time.monotonic()
        try:
            r = self.client.get(url, **kw)
        except httpx.HTTPError as exc:
            raise ProviderError(f"HTTP gagal {url}: {exc}") from exc
        if r.status_code != 200:
            raise ProviderError(f"HTTP {r.status_code} untuk {url}")
        return r

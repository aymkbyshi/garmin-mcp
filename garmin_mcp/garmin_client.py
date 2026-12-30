"""Thread-safe Garmin Connect session holder backed by a persisted token file."""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)

logger = logging.getLogger(__name__)

DEFAULT_TOKEN_PATH = "~/.garmin-mcp/garmin_tokens.json"


def token_path() -> Path:
    return Path(os.getenv("GARMIN_TOKEN_PATH", DEFAULT_TOKEN_PATH)).expanduser()


def _seed_token_file(path: Path) -> None:
    """Write GARMIN_TOKENS (inline JSON) to the token file if the file does not exist yet.

    Garmin rotates refresh tokens, so after the first start the file on disk is the
    source of truth; the env var is only a bootstrap value.
    """
    if path.exists():
        return
    inline = os.getenv("GARMIN_TOKENS")
    if not inline:
        return
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(inline.strip())
    logger.info("Seeded Garmin token file from GARMIN_TOKENS")


class GarminSession:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._api: Garmin | None = None

    def _login(self) -> Garmin:
        path = token_path()
        _seed_token_file(path)
        if not path.exists():
            raise RuntimeError(
                f"Garmin token file not found at {path}. Run `uv run garmin-login` locally "
                "and set GARMIN_TOKENS (or copy the file) on the server."
            )
        api = Garmin()
        # Passing a path makes the library persist refreshed tokens back to it.
        api.login(tokenstore=str(path))
        logger.info("Logged in to Garmin Connect as %s", api.get_full_name())
        return api

    def api(self) -> Garmin:
        with self._lock:
            if self._api is None:
                self._api = self._login()
            return self._api

    def call(self, fn: Callable[[Garmin], Any]) -> Any:
        """Run fn against the API, re-logging in once from the token file on auth failure."""
        try:
            return fn(self.api())
        except GarminConnectTooManyRequestsError as e:
            raise RuntimeError("Garmin rate limit hit (429). Wait a few minutes and retry.") from e
        except (GarminConnectAuthenticationError, GarminConnectConnectionError) as e:
            logger.warning("Garmin call failed (%s); re-logging in once", type(e).__name__)
            with self._lock:
                self._api = None
            return fn(self.api())


session = GarminSession()

"""Campaign state can share a private SQLite file in a sandbox."""

import os
import sqlite3
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path

_managed_file: ContextVar[Path | None] = ContextVar("campaign_state_file", default=None)


@contextmanager
def use_campaign_file(path: Path | None):
    token = _managed_file.set(path)
    try:
        yield
    finally:
        _managed_file.reset(token)


def managed_file() -> Path | None:
    return _managed_file.get()


def sandbox_file() -> Path | None:
    if path := managed_file():
        return path
    if value := os.environ.get("CAMPAIGN_MCP_SANDBOX_FILE"):
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise ValueError("CAMPAIGN_MCP_SANDBOX_FILE must be an absolute path.")
        return path
    return None


@contextmanager
def database(path: Path, *, timeout=5):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path, timeout=timeout)) as connection, connection:
        yield connection

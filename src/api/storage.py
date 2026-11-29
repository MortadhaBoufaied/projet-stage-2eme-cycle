"""Filesystem helpers: atomic writes, integrity hashes, safe paths."""
from __future__ import annotations

import hashlib
import io
import os
import re
import tempfile
from pathlib import Path
from typing import Any

import joblib
import pandas as pd

_SAFE = re.compile(r"[^A-Za-z0-9_-]+")


def safe_segment(value: str) -> str:
    cleaned = _SAFE.sub("_", str(value or "")).strip("_")
    if not cleaned:
        raise ValueError("Empty path segment.")
    return cleaned[:80]


def ensure_within(base: Path, path: Path) -> Path:
    """Reject paths stored in the DB that point outside the data root."""
    resolved = path.resolve()
    if not resolved.is_relative_to(base.resolve()):
        raise PermissionError("Stored path is outside the data directory.")
    return resolved


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dump_joblib(obj: Any, path: Path) -> str:
    """Write a joblib file atomically and return its SHA-256."""
    buffer = io.BytesIO()
    joblib.dump(obj, buffer, compress=3)
    data = buffer.getvalue()
    atomic_write_bytes(path, data)
    return sha256_bytes(data)


def load_joblib(path: Path, expected_sha256: str | None = None) -> Any:
    """Load a joblib file after checking its hash.

    joblib files are pickles: a tampered file can run code when loaded, so the
    hash recorded at save time is verified before deserialising.
    """
    if expected_sha256:
        actual = sha256_file(path)
        if actual != expected_sha256:
            raise RuntimeError(f"Integrity check failed for {path.name}: file changed since it was saved.")
    return joblib.load(path)


def write_frame(path: Path, frame: pd.DataFrame) -> None:
    buffer = io.BytesIO()
    frame.to_pickle(buffer, compression="gzip")
    atomic_write_bytes(path, buffer.getvalue())


def read_frame(path: Path) -> pd.DataFrame:
    return pd.read_pickle(path, compression="gzip")

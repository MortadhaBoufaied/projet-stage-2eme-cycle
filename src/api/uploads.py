"""Bounded reading of uploaded tables."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
from fastapi import HTTPException, UploadFile, status

from src.services.tabular_io import SUPPORTED_TABULAR_EXTENSIONS, read_tabular_bytes

from .settings import get_settings

CHUNK = 1024 * 1024


async def read_upload_bytes(file: UploadFile) -> bytes:
    """Read an upload in chunks and stop as soon as it exceeds MAX_UPLOAD_MB."""
    limit = get_settings().max_upload_bytes
    ext = Path(file.filename or "").suffix.lower().lstrip(".")
    if ext not in SUPPORTED_TABULAR_EXTENSIONS:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Upload a CSV, XLS or XLSX file.")
    chunks, size = [], 0
    while True:
        chunk = await file.read(CHUNK)
        if not chunk:
            break
        size += len(chunk)
        if size > limit:
            raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                f"File exceeds the {get_settings().max_upload_mb} MB limit.")
        chunks.append(chunk)
    if size == 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "The uploaded file is empty.")
    return b"".join(chunks)


def parse_table(data: bytes, filename: str) -> pd.DataFrame:
    try:
        return read_tabular_bytes(data, filename)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    except Exception as exc:  # parser errors from pandas/openpyxl
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Could not read the file: {exc}") from exc

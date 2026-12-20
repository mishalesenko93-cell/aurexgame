from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from aiohttp import ClientSession, ClientTimeout
from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.engine import make_url

logger = logging.getLogger(__name__)
BACKUP_FILENAME = "matreshka-backup.json"
BACKUP_FORMAT = "matreshka-sqlite-backup"
MAX_GIST_BYTES = 900_000


def sqlite_path(database_url: str) -> Path:
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or url.database in (None, "", ":memory:"):
        raise ValueError("Encrypted Gist backup requires a file-based SQLite database")
    return Path(url.database).expanduser().resolve()


def create_sqlite_snapshot(database_path: Path) -> bytes:
    if not database_path.is_file():
        raise FileNotFoundError(f"SQLite database does not exist: {database_path}")
    handle, temporary_name = tempfile.mkstemp(suffix=".sqlite")
    os.close(handle)
    temporary_path = Path(temporary_name)
    source = sqlite3.connect(database_path)
    target = sqlite3.connect(temporary_path)
    try:
        source.backup(target)
        return temporary_path.read_bytes()
    finally:
        source.close()
        target.close()
        temporary_path.unlink(missing_ok=True)


class GistJsonBackup:
    def __init__(self, gist_id: str, github_token: str, encryption_key: str) -> None:
        self.gist_id = gist_id.strip()
        self.github_token = github_token.strip()
        try:
            self.fernet = Fernet(encryption_key.strip().encode("ascii"))
        except (ValueError, UnicodeEncodeError) as exc:
            raise ValueError("BACKUP_ENCRYPTION_KEY must be a valid Fernet key") from exc
        self._lock = asyncio.Lock()
        self._headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.github_token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        self._url = f"https://api.github.com/gists/{quote(self.gist_id, safe='')}"

    def _encode_snapshot(self, database_bytes: bytes) -> str:
        document = {
            "format": BACKUP_FORMAT,
            "version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "encrypted_sqlite": self.fernet.encrypt(database_bytes).decode("ascii"),
        }
        encoded = json.dumps(document, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_GIST_BYTES:
            raise ValueError("Encrypted database snapshot exceeds the supported Gist JSON size")
        return encoded

    def _decode_snapshot(self, encoded: str) -> bytes:
        try:
            document = json.loads(encoded)
        except json.JSONDecodeError as exc:
            raise ValueError("Gist backup is not valid JSON") from exc
        if (
            document.get("format") != BACKUP_FORMAT
            or document.get("version") != 1
            or not isinstance(document.get("encrypted_sqlite"), str)
        ):
            raise ValueError("Gist backup has an unsupported format")
        try:
            return self.fernet.decrypt(document["encrypted_sqlite"].encode("ascii"))
        except (InvalidToken, UnicodeEncodeError) as exc:
            raise ValueError("Cannot decrypt Gist backup; check BACKUP_ENCRYPTION_KEY") from exc

    async def restore(self, database_url: str) -> bool:
        async with self._lock:
            content = await self._download()
            if content is None:
                return False
            database_bytes = self._decode_snapshot(content)
            target_path = sqlite_path(database_url)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            handle, temporary_name = tempfile.mkstemp(
                suffix=".restore",
                dir=target_path.parent,
            )
            os.close(handle)
            temporary_path = Path(temporary_name)
            try:
                temporary_path.write_bytes(database_bytes)
                connection = sqlite3.connect(temporary_path)
                try:
                    check = connection.execute("PRAGMA quick_check").fetchone()
                finally:
                    connection.close()
                if not check or check[0] != "ok":
                    raise ValueError("Gist backup contains an invalid SQLite database")
                os.replace(temporary_path, target_path)
            finally:
                temporary_path.unlink(missing_ok=True)
            logger.info("Restored encrypted SQLite backup from GitHub Gist")
            return True

    async def save(self, database_url: str) -> None:
        async with self._lock:
            database_bytes = await asyncio.to_thread(
                create_sqlite_snapshot,
                sqlite_path(database_url),
            )
            content = self._encode_snapshot(database_bytes)
            payload = {
                "files": {
                    BACKUP_FILENAME: {
                        "content": content,
                    }
                }
            }
            timeout = ClientTimeout(total=30)
            async with ClientSession(timeout=timeout) as client:
                async with client.patch(
                    self._url,
                    headers=self._headers,
                    json=payload,
                ) as response:
                    if response.status != 200:
                        raise RuntimeError(
                            f"GitHub Gist backup failed with HTTP {response.status}"
                        )
            logger.info("Encrypted SQLite JSON backup saved to GitHub Gist")

    async def _download(self) -> str | None:
        timeout = ClientTimeout(total=30)
        async with ClientSession(timeout=timeout) as client:
            async with client.get(self._url, headers=self._headers) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f"GitHub Gist restore failed with HTTP {response.status}"
                    )
                gist = await response.json()
        file_data = gist.get("files", {}).get(BACKUP_FILENAME)
        if file_data is None:
            return None
        if file_data.get("truncated"):
            raise ValueError("GitHub returned a truncated Gist backup")
        content = file_data.get("content")
        if not isinstance(content, str):
            raise ValueError("GitHub Gist backup file has no readable content")
        return content

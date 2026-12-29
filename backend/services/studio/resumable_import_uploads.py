"""Filesystem-backed resumable source uploads for the durable Studio queue.

Each queue item has at most one active upload session. Chunk files and session
metadata live beneath the item directory; the existing queue ledger remains the
source of truth for item/batch ownership and final source custody.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from backend.core.file_lock import ProcessLock
from backend.services.studio import import_queue

CHUNK_SIZE = 8 * 1024 * 1024
MAX_UPLOAD_SIZE = 50 * 1024**3
DISK_RESERVE = 2 * 1024**3
SESSION_TTL_SECONDS = 24 * 60 * 60
_UPLOAD_ID = re.compile(r"^[a-f0-9]{32}$")


def _paths(item_id: str, upload_id: str) -> tuple[Path, Path, Path]:
    if not _UPLOAD_ID.fullmatch(upload_id):
        raise import_queue.QueueInvalid("upload session id is invalid")
    directory = import_queue.item_directory(item_id)
    root = directory / ".resumable"
    if root.is_symlink():
        raise import_queue.QueueCorrupt("upload session root is invalid")
    root.mkdir(parents=True, exist_ok=True)
    session_dir = root / upload_id
    if session_dir.is_symlink():
        raise import_queue.QueueCorrupt("upload session path is invalid")
    try:
        session_dir.resolve().relative_to(root.resolve())
    except ValueError:
        raise import_queue.QueueCorrupt("upload session path escaped its root") from None
    return root, session_dir, session_dir / "session.json"


@contextmanager
def _locked(item_id: str, upload_id: str):
    root, session_dir, metadata = _paths(item_id, upload_id)
    lock = ProcessLock(lambda: root / f".{upload_id}.lock", timeout=20)
    with lock:
        yield session_dir, metadata


def _write_json(path: Path, value: dict) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _load(metadata: Path) -> dict:
    try:
        value = json.loads(metadata.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise import_queue.QueueCorrupt("upload session metadata is invalid") from None
    if not isinstance(value, dict) or value.get("expires_at", 0) < time.time():
        raise import_queue.QueueConflict("upload session expired; start a new upload")
    return value


def create(item_id: str, *, batch_id: str, size: int, extension: str, upload_id: str | None = None) -> dict:
    item = import_queue.get_item(item_id)
    if item["batch_id"] != batch_id:
        raise import_queue.QueueConflict("queue item belongs to a different batch")
    if extension != item["extension"] or extension not in import_queue._VIDEO_EXTENSIONS:
        raise import_queue.QueueInvalid("upload extension does not match queue item")
    if not isinstance(size, int) or size <= 0 or size > MAX_UPLOAD_SIZE:
        raise import_queue.QueueInvalid("upload size is outside the supported limit")
    if item.get("expected_size") not in (None, size):
        raise import_queue.QueueConflict("upload size differs from the queued file size")
    upload_id = upload_id or uuid.uuid4().hex
    with _locked(item_id, upload_id) as (session_dir, metadata):
        if metadata.exists():
            current = _load(metadata)
            if (current.get("batch_id"), current.get("size"), current.get("extension")) != (batch_id, size, extension):
                raise import_queue.QueueConflict("upload session id was reused with different metadata")
            received = sorted(int(index) for index in current["chunks"])
            return {
                "upload_id": upload_id, "chunk_size": CHUNK_SIZE,
                "size": current["size"], "received_chunks": received,
                "chunk_count": (current["size"] + CHUNK_SIZE - 1) // CHUNK_SIZE,
                "expires_at": current["expires_at"],
            }
        if item["status"] not in import_queue._UPLOADABLE:
            raise import_queue.QueueConflict("queue item is no longer uploadable")
        directory = import_queue.item_directory(item_id)
        if import_queue.shutil.disk_usage(directory).free < size + DISK_RESERVE:
            raise import_queue.QueueUnavailable("insufficient disk space for resumable upload")
        session_dir.mkdir(parents=True, exist_ok=True)
        state = {
            "upload_id": upload_id, "item_id": item_id, "batch_id": batch_id,
            "size": size, "extension": extension, "chunk_size": CHUNK_SIZE,
            "chunks": {}, "created_at": time.time(),
            "expires_at": time.time() + SESSION_TTL_SECONDS,
        }
        _write_json(metadata, state)
    return status(item_id, upload_id)


def status(item_id: str, upload_id: str) -> dict:
    with _locked(item_id, upload_id) as (_session_dir, metadata):
        state = _load(metadata)
        received = sorted(int(index) for index in state["chunks"])
        return {
            "upload_id": upload_id, "chunk_size": CHUNK_SIZE,
            "size": state["size"], "received_chunks": received,
            "chunk_count": (state["size"] + CHUNK_SIZE - 1) // CHUNK_SIZE,
            "expires_at": state["expires_at"], "completed": bool(state.get("completed", False)),
        }


def put_chunk(item_id: str, upload_id: str, *, start: int, end: int, total: int, payload: bytes, sha256: str) -> dict:
    if not isinstance(payload, bytes) or not payload:
        raise import_queue.QueueInvalid("upload chunk is empty")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", sha256 or ""):
        raise import_queue.QueueInvalid("chunk SHA-256 is invalid")
    with _locked(item_id, upload_id) as (session_dir, metadata):
        state = _load(metadata)
        if total != state["size"] or start < 0 or end < start or end >= total or len(payload) != end - start + 1:
            raise import_queue.QueueInvalid("Content-Range does not match the upload chunk")
        if start % CHUNK_SIZE != 0 or len(payload) > CHUNK_SIZE or (end + 1 < total and len(payload) != CHUNK_SIZE):
            raise import_queue.QueueInvalid("upload chunk boundaries are invalid")
        digest = hashlib.sha256(payload).hexdigest()
        if digest.lower() != sha256.lower():
            raise import_queue.QueueInvalid("upload chunk checksum mismatch")
        index = str(start // CHUNK_SIZE)
        chunks = state["chunks"]
        existing = chunks.get(index)
        if existing:
            if existing != {"sha256": digest, "size": len(payload)}:
                raise import_queue.QueueConflict("a different chunk already occupies this range")
            return {"accepted": True, "duplicate": True, "chunk_index": int(index)}
        if import_queue.shutil.disk_usage(import_queue.item_directory(item_id)).free < len(payload) + DISK_RESERVE:
            raise import_queue.QueueUnavailable("insufficient disk space for upload chunk")
        session_dir.mkdir(parents=True, exist_ok=True)
        target = session_dir / f"{index}.part"
        temporary = session_dir / f".{index}.{uuid.uuid4().hex}.tmp"
        try:
            with temporary.open("xb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        chunks[index] = {"sha256": digest, "size": len(payload)}
        _write_json(metadata, state)
        return {"accepted": True, "duplicate": False, "chunk_index": int(index)}


def finalize(item_id: str, upload_id: str) -> dict:
    with _locked(item_id, upload_id) as (session_dir, metadata):
        state = _load(metadata)
        if state.get("completed"):
            current = import_queue.get_item(item_id)
            if current["batch_id"] != state["batch_id"]:
                raise import_queue.QueueConflict("queue item belongs to a different batch")
            return {"item": import_queue.public_item(current)}
        size = state["size"]
        count = (size + CHUNK_SIZE - 1) // CHUNK_SIZE
        if sorted(int(index) for index in state["chunks"]) != list(range(count)):
            raise import_queue.QueueConflict("upload is incomplete")
        temporary = import_queue.item_directory(item_id) / f".upload-{uuid.uuid4().hex}{state['extension']}"
        digest = hashlib.sha256()
        written = 0
        try:
            with temporary.open("xb") as target:
                for index in range(count):
                    part = session_dir / f"{index}.part"
                    expected = state["chunks"][str(index)]
                    if part.is_symlink() or not part.is_file():
                        raise import_queue.QueueCorrupt("stored upload chunk path is invalid")
                    payload = part.read_bytes()
                    if len(payload) != expected["size"] or hashlib.sha256(payload).hexdigest() != expected["sha256"]:
                        raise import_queue.QueueCorrupt("stored upload chunk failed integrity validation")
                    target.write(payload)
                    digest.update(payload)
                    written += len(payload)
                target.flush()
                os.fsync(target.fileno())
            if written != size:
                raise import_queue.QueueCorrupt("assembled upload size is invalid")
            final_digest = digest.hexdigest()
            current = import_queue.get_item(item_id)
            if (
                current["batch_id"] == state["batch_id"]
                and current.get("source_size") == written
                and current.get("source_sha256") == final_digest
                and current.get("source_rel")
            ):
                item = current
            else:
                item = import_queue.commit_source(
                    item_id, temporary, state["extension"], written, final_digest,
                    expected_batch_id=state["batch_id"],
                )
        finally:
            temporary.unlink(missing_ok=True)
        state["completed"] = True
        state["finalized_at"] = time.time()
        state["final_sha256"] = digest.hexdigest()
        _write_json(metadata, state)
        for part in session_dir.glob("*.part"):
            part.unlink(missing_ok=True)
        return {"item": import_queue.public_item(item)}

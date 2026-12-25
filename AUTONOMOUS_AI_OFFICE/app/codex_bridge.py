"""Local, approval-gated task queue and Codex CLI adapter.

The module has no import-time filesystem or subprocess side effects. ChatGPT can
only enqueue/read records through MCP; execution is exposed only by the local
interactive command at the bottom of this file.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import queue
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


TASK_SCHEMA_VERSION = 1
MAX_TITLE_CHARS = 200
MAX_DESCRIPTION_CHARS = 20_000
MAX_TASK_FILE_BYTES = 64 * 1024
MAX_RESULT_FILE_BYTES = 64 * 1024
MAX_CODEX_JSONL_LINE_BYTES = 64 * 1024
MAX_CODEX_STDOUT_BYTES = 4 * 1024 * 1024
MAX_CODEX_STDERR_BYTES = 64 * 1024
MAX_CODEX_JSONL_EVENTS = 20_000
MAX_WORKSPACE_BYTES = 256 * 1024 * 1024
MAX_SINGLE_WORKSPACE_FILE_BYTES = 32 * 1024 * 1024
MAX_PATCH_BYTES = 2 * 1024 * 1024
DEFAULT_CODEX_TIMEOUT_SECONDS = 600
TASK_STATE_LOCK_WAIT_SECONDS = 2.0
# Codex's workspace-write flag is not an OS-level read boundary. Keep actual
# execution disabled until a supported filesystem sandbox is implemented and
# verified on the target platform.
_CODEX_OS_SANDBOX_VERIFIED = False
_PIPE_READ_ERROR = object()
_LOCAL_FILE_LOCKS_GUARD = threading.Lock()
_LOCAL_FILE_LOCKS: dict[str, tuple[threading.Lock, int]] = {}
_EXCLUDED_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    "node_modules",
    ".streamlit",
    ".aws",
    ".ssh",
    ".kube",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict:
    """Build JSON objects while rejecting ambiguous duplicate member names."""

    result = {}
    for key, value in pairs:
        if key in result:
            raise CodexProtocolError
        result[key] = value
    return result


def _terminal_safe_text(value: str) -> str:
    """Escape terminal controls and formatting characters for approval display."""

    escaped = []
    for character in value:
        if character.isprintable() and unicodedata.category(character) != "Cf":
            escaped.append(character)
            continue
        codepoint = ord(character)
        if codepoint <= 0xFF:
            escaped.append(f"\\x{codepoint:02x}")
        elif codepoint <= 0xFFFF:
            escaped.append(f"\\u{codepoint:04x}")
        else:
            escaped.append(f"\\U{codepoint:08x}")
    return "".join(escaped)


class BridgeTask(BaseModel):
    """Validated, versioned task document accepted from the local queue."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = TASK_SCHEMA_VERSION
    task_id: UUID
    title: str = Field(min_length=1, max_length=MAX_TITLE_CHARS)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_CHARS)
    created_at: datetime = Field(default_factory=_utc_now)

    @field_validator("title", "description")
    @classmethod
    def _strip_and_require_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
        return value


class BridgeTaskResult(BaseModel):
    """Secret-minimal result envelope. Raw Codex output is never stored here."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = TASK_SCHEMA_VERSION
    task_id: UUID
    request_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["completed", "failed", "timed_out", "cancelled"]
    finished_at: datetime = Field(default_factory=_utc_now)
    summary: str = Field(max_length=500)
    changed_files: list[str] = Field(default_factory=list, max_length=100)
    patch_available: bool = False
    error_code: str | None = Field(default=None, pattern=r"^[a-z0-9_]{1,48}$")

    @field_validator("changed_files")
    @classmethod
    def _validate_reported_paths(cls, values: list[str]) -> list[str]:
        for value in values:
            if (
                not value
                or len(value) > 512
                or value.startswith(("/", "\\"))
                or ".." in Path(value).parts
                or any(not character.isprintable() for character in value)
            ):
                raise ValueError("changed file path is unsafe")
        return values


class BridgeError(Exception):
    """Base class for expected bridge failures with safe external codes."""

    code = "bridge_error"


class DuplicateTaskConflict(BridgeError):
    code = "duplicate_task_conflict"


class InvalidQueueRecord(BridgeError):
    code = "invalid_queue_record"


class WorkspaceSnapshotError(BridgeError):
    code = "workspace_snapshot_failed"


class CodexProcessError(BridgeError):
    code = "codex_failed"


class CodexTimedOut(CodexProcessError):
    code = "codex_timeout"


class CodexOutputLimit(CodexProcessError):
    code = "codex_output_limit"


class CodexProtocolError(CodexProcessError):
    code = "codex_protocol_error"


class CodexSandboxUnavailable(CodexProcessError):
    code = "codex_sandbox_unavailable"


class CodexPipeReadError(CodexProcessError):
    code = "codex_pipe_read_failed"


class BridgeDatabaseClaimRequired(BridgeError):
    code = "database_claim_required"


class BridgeTaskStateBusy(BridgeError):
    code = "task_state_busy"


@dataclass(frozen=True)
class BridgePaths:
    project_root: Path

    @property
    def runtime_root(self) -> Path:
        return self.project_root / "data" / "codex_bridge"

    @property
    def incoming(self) -> Path:
        return self.runtime_root / "incoming"

    @property
    def processing(self) -> Path:
        return self.runtime_root / "processing"

    @property
    def outgoing(self) -> Path:
        return self.runtime_root / "outgoing"

    @property
    def failed(self) -> Path:
        return self.runtime_root / "failed"

    @property
    def workspaces(self) -> Path:
        return self.runtime_root / "workspaces"

    @classmethod
    def default(cls) -> "BridgePaths":
        return cls(Path(__file__).resolve().parents[1])

    def ensure_runtime(self) -> None:
        if _is_reparse_point(self.project_root):
            raise BridgeError("Project root is a reparse point")
        root = self.project_root.resolve()
        root.mkdir(parents=True, exist_ok=True)
        current = root
        for part in ("data", "codex_bridge", "incoming"):
            current = current / part
            if _is_reparse_point(current):
                raise BridgeError("Bridge runtime contains a linked directory")
            current.mkdir(exist_ok=True)
            resolved = current.resolve()
            try:
                resolved.relative_to(root)
            except ValueError as exc:
                raise BridgeError("Bridge runtime path leaves project root") from exc
        for leaf in ("processing", "outgoing", "failed", "workspaces"):
            directory = root / "data" / "codex_bridge" / leaf
            if _is_reparse_point(directory):
                raise BridgeError("Bridge runtime contains a linked directory")
            directory.mkdir(exist_ok=True)
            try:
                directory.resolve().relative_to(root)
            except ValueError as exc:
                raise BridgeError("Bridge runtime path leaves project root") from exc


def _task_digest(task: BridgeTask) -> str:
    stable = json.dumps(
        {
            "schema_version": task.schema_version,
            "task_id": str(task.task_id),
            "title": task.title,
            "description": task.description,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(stable).hexdigest()


def _atomic_create(path: Path, payload: bytes) -> bool:
    """Create a small queue record exactly once; return false if it exists."""
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            # A hard link publishes the complete file atomically and never
            # replaces a record another submitter already created.
            os.link(temporary_path, path)
        except FileExistsError:
            return False
        return True
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def _atomic_replace(path: Path, payload: bytes) -> None:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


@contextmanager
def _local_file_lock(lock_key: str, wait_seconds: float):
    """Add thread-level exclusion where Windows byte locks are process-scoped."""

    with _LOCAL_FILE_LOCKS_GUARD:
        lock, users = _LOCAL_FILE_LOCKS.get(lock_key, (threading.Lock(), 0))
        _LOCAL_FILE_LOCKS[lock_key] = (lock, users + 1)
    acquired = (
        lock.acquire(timeout=max(0.0, wait_seconds))
        if wait_seconds
        else lock.acquire(False)
    )
    try:
        if not acquired:
            raise BridgeTaskStateBusy
        yield
    finally:
        if acquired:
            lock.release()
        with _LOCAL_FILE_LOCKS_GUARD:
            current_lock, users = _LOCAL_FILE_LOCKS[lock_key]
            if users == 1:
                del _LOCAL_FILE_LOCKS[lock_key]
            else:
                _LOCAL_FILE_LOCKS[lock_key] = (current_lock, users - 1)


class FileTaskQueue:
    """Atomic, local file queue with UUID idempotency across all task states."""

    def __init__(self, paths: BridgePaths | None = None):
        self.paths = paths or BridgePaths.default()

    def _record_path(self, directory: Path, task_id: UUID) -> Path:
        return directory / f"{task_id}.json"

    @contextmanager
    def _file_lock(self, lock_path: Path, wait_seconds: float):
        """Acquire an OS-owned byte/file lock that is released on process exit."""

        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with _local_file_lock(str(lock_path.resolve()), wait_seconds):
            descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            locked = False
            deadline = time.monotonic() + wait_seconds
            try:
                if os.fstat(descriptor).st_size == 0:
                    os.write(descriptor, b"\0")
                while not locked:
                    try:
                        if os.name == "nt":
                            import msvcrt

                            os.lseek(descriptor, 0, os.SEEK_SET)
                            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise BridgeTaskStateBusy from exc
                        time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
                yield
            finally:
                if locked:
                    try:
                        if os.name == "nt":
                            import msvcrt

                            os.lseek(descriptor, 0, os.SEEK_SET)
                            msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
                        else:
                            import fcntl

                            fcntl.flock(descriptor, fcntl.LOCK_UN)
                    finally:
                        os.close(descriptor)
                else:
                    os.close(descriptor)

    @contextmanager
    def _state_lock(self, task_id: UUID):
        """Serialize every state transition; lock ownership dies with its process."""

        lock_path = self.paths.processing / f"{task_id}.claim"
        with self._file_lock(lock_path, TASK_STATE_LOCK_WAIT_SECONDS):
            yield

    @contextmanager
    def execution_lease(self, task_id: UUID, *, wait: bool = False):
        """Hold a distinct OS lease throughout execution or crash recovery."""

        self.paths.ensure_runtime()
        lock_path = self.paths.processing / f"{task_id}.lease"
        timeout = TASK_STATE_LOCK_WAIT_SECONDS if wait else 0.0
        with self._file_lock(lock_path, timeout):
            yield

    def _find_existing(self, task_id: UUID):
        for directory in (self.paths.outgoing, self.paths.failed):
            path = self._record_path(directory, task_id)
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise InvalidQueueRecord
            if path.exists():
                try:
                    payload = path.read_bytes()
                    if len(payload) > MAX_RESULT_FILE_BYTES:
                        raise InvalidQueueRecord
                    return BridgeTaskResult.model_validate_json(payload)
                except Exception as exc:
                    raise InvalidQueueRecord from exc
        for directory in (self.paths.processing, self.paths.incoming):
            path = self._record_path(directory, task_id)
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise InvalidQueueRecord
            if path.exists():
                try:
                    payload = path.read_bytes()
                    if len(payload) > MAX_TASK_FILE_BYTES:
                        raise InvalidQueueRecord
                    return BridgeTask.model_validate_json(payload)
                except Exception as exc:
                    raise InvalidQueueRecord from exc
        return None

    def submit(self, task: BridgeTask) -> tuple[str, BridgeTask | BridgeTaskResult]:
        self.paths.ensure_runtime()
        try:
            with self._state_lock(task.task_id):
                digest = _task_digest(task)
                existing = self._find_existing(task.task_id)
                if existing is not None:
                    existing_digest = (
                        _task_digest(existing)
                        if isinstance(existing, BridgeTask)
                        else existing.request_digest
                    )
                    if existing_digest != digest:
                        raise DuplicateTaskConflict
                    return self._status_for(existing), existing

                target = self._record_path(self.paths.incoming, task.task_id)
                payload = task.model_dump_json().encode("utf-8")
                if len(payload) > MAX_TASK_FILE_BYTES:
                    raise BridgeError("Task record exceeds its size limit")
                if _atomic_create(target, payload):
                    return "queued", task

                existing = self._find_existing(task.task_id)
                if existing is None:
                    raise InvalidQueueRecord
                existing_digest = (
                    _task_digest(existing)
                    if isinstance(existing, BridgeTask)
                    else existing.request_digest
                )
                if existing_digest != digest:
                    raise DuplicateTaskConflict
                return self._status_for(existing), existing
        except BridgeTaskStateBusy as exc:
            raise BridgeError("Task state is temporarily locked") from exc

    def _status_for(self, record: BridgeTask | BridgeTaskResult) -> str:
        if isinstance(record, BridgeTask):
            return (
                "processing"
                if self._record_path(self.paths.processing, record.task_id).exists()
                else "queued"
            )
        return record.status

    def get(self, task_id: UUID) -> BridgeTask | BridgeTaskResult | None:
        self.paths.ensure_runtime()
        try:
            with self._state_lock(task_id):
                return self._find_existing(task_id)
        except BridgeTaskStateBusy as exc:
            raise BridgeError("Task state is temporarily locked") from exc

    def status(self, task_id: UUID) -> dict | None:
        record = self.get(task_id)
        if record is None:
            return None
        if isinstance(record, BridgeTask):
            return {
                "task_id": str(task_id),
                "status": self._status_for(record),
                "result_ready": False,
            }
        data = record.model_dump(mode="json")
        data["result_ready"] = True
        return data

    def claim(self, task_id: UUID) -> BridgeTask | None:
        """Atomically move queued work to processing; concurrent claims fail closed."""

        try:
            self.paths.ensure_runtime()
            with self._state_lock(task_id):
                source = self._record_path(self.paths.incoming, task_id)
                target = self._record_path(self.paths.processing, task_id)
                if source.is_symlink() or target.is_symlink():
                    raise InvalidQueueRecord
                if target.exists() or not source.exists():
                    return None
                try:
                    os.rename(source, target)
                except FileNotFoundError:
                    return None
                try:
                    return BridgeTask.model_validate_json(target.read_bytes())
                except Exception as exc:
                    raise InvalidQueueRecord from exc
        except BridgeTaskStateBusy:
            return None

    def release(self, task: BridgeTask) -> bool:
        """Return a claimed task to incoming if its database claim was refused."""

        try:
            with self._state_lock(task.task_id):
                source = self._record_path(self.paths.processing, task.task_id)
                target = self._record_path(self.paths.incoming, task.task_id)
                if target.exists() or not source.exists():
                    return False
                try:
                    os.rename(source, target)
                except FileNotFoundError:
                    return False
                return True
        except BridgeTaskStateBusy:
            return False

    def finish(self, task: BridgeTask, result: BridgeTaskResult) -> None:
        self.paths.ensure_runtime()
        if result.task_id != task.task_id or result.request_digest != _task_digest(task):
            raise BridgeError("Result does not match the claimed task")
        with self._state_lock(task.task_id):
            self._store_result_locked(result)
            processing_path = self._record_path(self.paths.processing, task.task_id)
            try:
                processing_path.unlink()
            except FileNotFoundError:
                pass

    def _store_result_locked(self, result: BridgeTaskResult) -> Path:
        directory = (
            self.paths.failed
            if result.status in {"failed", "timed_out"}
            else self.paths.outgoing
        )
        destination = self._record_path(directory, result.task_id)
        if destination.is_symlink() or getattr(destination, "is_junction", lambda: False)():
            raise InvalidQueueRecord
        payload = result.model_dump_json().encode("utf-8")
        if len(payload) > MAX_RESULT_FILE_BYTES:
            raise BridgeError("Result record exceeds its size limit")
        if destination.exists():
            existing = BridgeTaskResult.model_validate_json(destination.read_bytes())
            if existing != result:
                raise DuplicateTaskConflict
        elif not _atomic_create(destination, payload):
            existing = BridgeTaskResult.model_validate_json(destination.read_bytes())
            if existing != result:
                raise DuplicateTaskConflict
        return destination

    def _remove_matching_incoming_locked(self, task_id: UUID, digest: str) -> None:
        incoming_path = self._record_path(self.paths.incoming, task_id)
        if incoming_path.is_symlink() or getattr(incoming_path, "is_junction", lambda: False)():
            raise InvalidQueueRecord
        if not incoming_path.exists():
            return
        incoming_task = BridgeTask.model_validate_json(incoming_path.read_bytes())
        if _task_digest(incoming_task) == digest:
            incoming_path.unlink()

    def recover_stale_tasks(
        self,
        load_database_state: Callable[[UUID], dict | None],
        record_database_result: Callable[[BridgeTaskResult], bool],
    ) -> list[str]:
        """Reconcile abandoned processing files without ever rerunning uncertain work."""

        self.paths.ensure_runtime()
        task_ids: set[UUID] = set()
        for directory in (self.paths.processing, self.paths.outgoing, self.paths.failed):
            for path in directory.glob("*.json"):
                try:
                    task_ids.add(UUID(path.stem))
                except ValueError:
                    continue

        recovered: list[str] = []
        for task_id in sorted(task_ids, key=str):
            try:
                with self.execution_lease(task_id):
                    with self._state_lock(task_id):
                        processing_path = self._record_path(self.paths.processing, task_id)
                        processing_task = None
                        if processing_path.exists():
                            payload = processing_path.read_bytes()
                            if len(payload) > MAX_TASK_FILE_BYTES:
                                raise InvalidQueueRecord
                            processing_task = BridgeTask.model_validate_json(payload)
                            if processing_task.task_id != task_id:
                                raise InvalidQueueRecord

                        result_record = None
                        for result_dir in (self.paths.outgoing, self.paths.failed):
                            result_path = self._record_path(result_dir, task_id)
                            if result_path.is_symlink() or getattr(result_path, "is_junction", lambda: False)():
                                raise InvalidQueueRecord
                            if result_path.exists():
                                payload = result_path.read_bytes()
                                if len(payload) > MAX_RESULT_FILE_BYTES:
                                    raise InvalidQueueRecord
                                result_record = BridgeTaskResult.model_validate_json(payload)
                                break

                        database_state = load_database_state(task_id)
                        if result_record is not None:
                            if record_database_result(result_record):
                                if processing_task is not None:
                                    if _task_digest(processing_task) == result_record.request_digest:
                                        processing_path.unlink(missing_ok=True)
                                        self._remove_matching_incoming_locked(
                                            task_id, result_record.request_digest
                                        )
                                recovered.append(str(task_id))
                            continue

                        if processing_task is None:
                            continue
                        if database_state is None:
                            result = BridgeTaskResult(
                                task_id=task_id,
                                request_digest=_task_digest(processing_task),
                                status="failed",
                                summary=(
                                    "Bridge task has no matching AI Office database record."
                                ),
                                error_code="database_task_missing",
                            )
                            self._store_result_locked(result)
                            record_database_result(result)
                            processing_path.unlink(missing_ok=True)
                            self._remove_matching_incoming_locked(
                                task_id, result.request_digest
                            )
                            recovered.append(str(task_id))
                            continue
                        database_status = database_state.get("status")
                        database_result = database_state.get("result")
                        if database_status == "queued":
                            incoming_path = self._record_path(self.paths.incoming, task_id)
                            if incoming_path.exists():
                                incoming_task = BridgeTask.model_validate_json(
                                    incoming_path.read_bytes()
                                )
                                if _task_digest(incoming_task) != _task_digest(processing_task):
                                    continue
                                processing_path.unlink()
                            else:
                                os.replace(
                                    processing_path,
                                    incoming_path,
                                )
                            recovered.append(str(task_id))
                            continue

                        if database_status == "in_progress":
                            result = BridgeTaskResult(
                                task_id=task_id,
                                request_digest=_task_digest(processing_task),
                                status="failed",
                                summary="Bridge worker stopped before recording its result.",
                                error_code="worker_interrupted",
                            )
                        elif database_status == "review" and isinstance(database_result, str):
                            result = BridgeTaskResult(
                                task_id=task_id,
                                request_digest=_task_digest(processing_task),
                                status="completed",
                                summary=database_result,
                            )
                        elif database_status == "failed" and isinstance(database_result, str):
                            result = BridgeTaskResult(
                                task_id=task_id,
                                request_digest=_task_digest(processing_task),
                                status="failed",
                                summary=database_result,
                                error_code="worker_interrupted",
                            )
                        else:
                            continue

                        self._store_result_locked(result)
                        if not record_database_result(result):
                            continue
                        processing_path.unlink(missing_ok=True)
                        self._remove_matching_incoming_locked(
                            task_id, result.request_digest
                        )
                        recovered.append(str(task_id))
            except BridgeTaskStateBusy:
                # An active worker owns the OS lease; recovery must leave it alone.
                continue
        return recovered

    def write_patch(self, task_id: UUID, patch: bytes) -> Path:
        self.paths.ensure_runtime()
        if len(patch) > MAX_PATCH_BYTES:
            raise BridgeError("Review patch exceeds its size limit")
        path = self.paths.outgoing / f"{task_id}.patch"
        if path.exists():
            raise DuplicateTaskConflict
        _atomic_create(path, patch)
        return path


def _excluded_file(relative: Path) -> bool:
    name = relative.name.lower()
    if name == ".env" or name.startswith(".env."):
        return True
    if name in {
        "office.db",
        "office.sqlite",
        "office.sqlite3",
        "secrets.toml",
        "id_rsa",
        "id_ed25519",
    }:
        return True
    if relative.suffix.lower() in {".pem", ".key", ".p12", ".pfx"}:
        return True
    if relative.parts and relative.parts[0] == "data" and relative.parts[1:2] == ("codex_bridge",):
        return True
    return relative.suffix.lower() in {".db", ".sqlite", ".sqlite3"}


def _is_reparse_point(path: Path) -> bool:
    """Detect symlinks and every Windows reparse-tagged filesystem entry."""

    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    if getattr(info, "st_file_attributes", 0) & reparse_flag:
        return True
    is_junction = getattr(path, "is_junction", None)
    return bool(is_junction and is_junction())


def _tree_contains_reparse_point(root: Path) -> bool:
    """Reject cleanup when any descendant is a link or Windows reparse point."""

    if _is_reparse_point(root):
        return True

    def fail_closed(error: OSError) -> None:
        raise WorkspaceSnapshotError("Workspace could not be inspected safely") from error

    for current, directory_names, file_names in os.walk(
        root, followlinks=False, onerror=fail_closed
    ):
        current_path = Path(current)
        for name in directory_names + file_names:
            if _is_reparse_point(current_path / name):
                return True
    return False


class WorkspaceSnapshot:
    """Copy the current worktree (including dirty/untracked files) safely."""

    def __init__(self, paths: BridgePaths | None = None):
        self.paths = paths or BridgePaths.default()

    def create(self, task_id: UUID) -> tuple[Path, Path]:
        self.paths.ensure_runtime()
        task_root = self.paths.workspaces / str(task_id)
        baseline = task_root / "baseline"
        workspace = task_root / "workspace"
        if task_root.exists():
            raise WorkspaceSnapshotError("Task workspace already exists")
        task_root.mkdir()
        try:
            self._copy_project(self.paths.project_root, baseline)
            shutil.copytree(baseline, workspace, symlinks=False)
            return baseline, workspace
        except Exception as exc:
            try:
                if not _tree_contains_reparse_point(task_root):
                    shutil.rmtree(task_root, ignore_errors=True)
            except Exception:
                # Leave a suspicious partial workspace for local inspection.
                pass
            if isinstance(exc, WorkspaceSnapshotError):
                raise
            raise WorkspaceSnapshotError from exc

    @staticmethod
    def _copy_project(source: Path, destination: Path) -> None:
        if _is_reparse_point(source):
            raise WorkspaceSnapshotError("Project root is a reparse point")
        source = source.resolve()
        total_bytes = 0
        destination.mkdir(parents=True)

        def onerror(error):
            raise error

        for current, directory_names, file_names in os.walk(source, followlinks=False, onerror=onerror):
            current_path = Path(current)
            relative_dir = current_path.relative_to(source)
            safe_directories = []
            for name in directory_names:
                relative_child = relative_dir / name
                if (
                    name in _EXCLUDED_DIRS
                    or relative_child.parts[:2] == ("data", "codex_bridge")
                ):
                    continue
                if _is_reparse_point(current_path / name):
                    raise WorkspaceSnapshotError(
                        "Project contains a reparse point directory"
                    )
                safe_directories.append(name)
            directory_names[:] = safe_directories
            target_dir = destination / relative_dir
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in file_names:
                source_file = current_path / name
                relative_file = source_file.relative_to(source)
                if _excluded_file(relative_file):
                    continue
                if _is_reparse_point(source_file):
                    raise WorkspaceSnapshotError("Project contains a reparse point file")
                before = source_file.lstat()
                if not stat.S_ISREG(before.st_mode):
                    raise WorkspaceSnapshotError("Project contains a non-regular file")
                if before.st_size > MAX_SINGLE_WORKSPACE_FILE_BYTES:
                    raise WorkspaceSnapshotError("Workspace contains an oversized file")
                total_bytes += before.st_size
                if total_bytes > MAX_WORKSPACE_BYTES:
                    raise WorkspaceSnapshotError("Workspace exceeds its size budget")
                target_file = destination / relative_file
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source_file, target_file, follow_symlinks=False)
                after = source_file.lstat()
                if (
                    _is_reparse_point(source_file)
                    or before.st_dev != after.st_dev
                    or before.st_ino != after.st_ino
                    or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                ):
                    raise WorkspaceSnapshotError("Project changed during workspace copy")

    def create_patch(self, task_id: UUID) -> tuple[list[str], bytes | None]:
        task_root = self.paths.workspaces / str(task_id)
        baseline = task_root / "baseline"
        workspace = task_root / "workspace"
        if not baseline.is_dir() or not workspace.is_dir():
            raise WorkspaceSnapshotError("Workspace snapshot is missing")
        before_files = self._files(baseline)
        after_files = self._files(workspace)
        changed = sorted(
            path
            for path in before_files.keys() | after_files.keys()
            if before_files.get(path) != after_files.get(path)
        )
        if not changed:
            return [], None

        chunks: list[str] = []
        total = 0
        for relative in changed:
            before_path = baseline / relative
            after_path = workspace / relative
            before_size = before_files.get(relative, (0, ""))[0]
            after_size = after_files.get(relative, (0, ""))[0]
            if max(before_size, after_size) > 1024 * 1024:
                continue
            try:
                before_text = before_path.read_text(encoding="utf-8").splitlines(keepends=True) if relative in before_files else []
                after_text = after_path.read_text(encoding="utf-8").splitlines(keepends=True) if relative in after_files else []
            except (UnicodeDecodeError, OSError):
                continue
            diff = list(
                difflib.unified_diff(
                    before_text,
                    after_text,
                    fromfile=f"a/{relative.as_posix()}",
                    tofile=f"b/{relative.as_posix()}",
                )
            )
            encoded_size = sum(len(line.encode("utf-8")) for line in diff)
            if total + encoded_size > MAX_PATCH_BYTES:
                return self._reported_paths(changed), None
            chunks.extend(diff)
            total += encoded_size
        patch = "".join(chunks).encode("utf-8")
        return self._reported_paths(changed), patch or None

    @staticmethod
    def _reported_paths(paths: list[Path]) -> list[str]:
        safe = []
        for path in paths:
            label = path.as_posix()
            if (
                len(label) <= 512
                and ".." not in path.parts
                and not label.startswith("/")
                and all(character.isprintable() for character in label)
            ):
                safe.append(label)
            if len(safe) >= 100:
                break
        return safe

    @staticmethod
    def _files(root: Path) -> dict[Path, tuple[int, str]]:
        if _is_reparse_point(root):
            raise WorkspaceSnapshotError("Result workspace root is a reparse point")
        files: dict[Path, tuple[int, str]] = {}
        total_bytes = 0
        for current, directory_names, file_names in os.walk(root, followlinks=False):
            current_path = Path(current)
            safe_directories = []
            for name in directory_names:
                if _is_reparse_point(current_path / name):
                    raise WorkspaceSnapshotError(
                        "Result workspace contains a reparse point directory"
                    )
                safe_directories.append(name)
            directory_names[:] = safe_directories
            for name in file_names:
                path = current_path / name
                relative = path.relative_to(root)
                if _excluded_file(relative):
                    continue
                if _is_reparse_point(path):
                    raise WorkspaceSnapshotError(
                        "Result workspace contains a reparse point file"
                    )
                before = path.lstat()
                if not stat.S_ISREG(before.st_mode):
                    raise WorkspaceSnapshotError(
                        "Result workspace contains a non-regular file"
                    )
                size = before.st_size
                total_bytes += size
                if size > MAX_SINGLE_WORKSPACE_FILE_BYTES or total_bytes > MAX_WORKSPACE_BYTES:
                    raise WorkspaceSnapshotError("Result workspace exceeds its size budget")
                digest = hashlib.sha256()
                actual_size = 0
                with path.open("rb") as handle:
                    while chunk := handle.read(64 * 1024):
                        actual_size += len(chunk)
                        digest.update(chunk)
                after = path.lstat()
                if (
                    _is_reparse_point(path)
                    or actual_size != size
                    or before.st_dev != after.st_dev
                    or before.st_ino != after.st_ino
                    or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns
                ):
                    raise WorkspaceSnapshotError("Workspace changed during result scan")
                files[relative] = (size, digest.hexdigest())
        return files

    def cleanup(self, task_id: UUID) -> None:
        task_root = self.paths.workspaces / str(task_id)
        project_root = self.paths.project_root
        if _is_reparse_point(project_root):
            raise WorkspaceSnapshotError("Refusing to clean through a reparse project root")
        project = project_root.resolve()
        expected_runtime = project / "data" / "codex_bridge"
        expected_workspaces = expected_runtime / "workspaces"
        for component in (
            project / "data",
            expected_runtime,
            expected_workspaces,
            task_root,
        ):
            if _is_reparse_point(component):
                raise WorkspaceSnapshotError(
                    "Refusing to clean a workspace containing a reparse point"
                )
        runtime = self.paths.runtime_root.resolve()
        workspaces = self.paths.workspaces.resolve()
        if runtime != expected_runtime or workspaces != expected_workspaces:
            raise WorkspaceSnapshotError("Workspace path leaves its expected root")
        if not task_root.exists():
            return
        if _tree_contains_reparse_point(task_root):
            raise WorkspaceSnapshotError(
                "Refusing to clean a workspace containing a reparse point"
            )
        try:
            task_root.resolve().relative_to(workspaces)
        except ValueError as exc:
            raise WorkspaceSnapshotError from exc
        try:
            shutil.rmtree(task_root, ignore_errors=False)
        except OSError as exc:
            if _is_reparse_point(task_root):
                raise WorkspaceSnapshotError(
                    "Workspace root changed to a reparse point during cleanup"
                ) from exc
            raise


def _safe_child_environment() -> dict[str, str]:
    allowed = {
        "PATH",
        "SYSTEMROOT",
        "WINDIR",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "HOME",
        "APPDATA",
        "LOCALAPPDATA",
    }
    return {key: value for key, value in os.environ.items() if key.upper() in allowed}


class _WindowsJobObject:
    """Kill-on-close Windows process group, including descendants."""

    def __init__(self, handle):
        self._handle = handle

    @classmethod
    def attach_suspended_process(cls, process):
        if os.name != "nt":
            raise CodexProcessError

        import ctypes
        from ctypes import wintypes

        class IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimitInformation),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.INT,
            ctypes.c_void_p,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            raise OSError(ctypes.get_last_error(), "CreateJobObjectW failed")
        job = cls(handle)
        limits = ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        configured = kernel32.SetInformationJobObject(
            handle,
            9,  # JobObjectExtendedLimitInformation
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        )
        assigned = configured and kernel32.AssignProcessToJobObject(
            handle, wintypes.HANDLE(int(process._handle))
        )
        if not assigned:
            error = ctypes.get_last_error()
            job.close()
            raise OSError(error, "AssignProcessToJobObject failed")
        return job

    def close(self) -> None:
        if not self._handle:
            return
        import ctypes
        from ctypes import wintypes

        handle, self._handle = self._handle, None
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(handle)


def _resume_windows_process(process) -> None:
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    resume = ntdll.NtResumeProcess
    resume.argtypes = [wintypes.HANDLE]
    resume.restype = ctypes.c_long
    status = resume(wintypes.HANDLE(int(process._handle)))
    if status < 0:
        raise OSError(f"NtResumeProcess failed with NTSTATUS {status:#x}")


def _spawn_windows_job_process(command, **kwargs):
    """Start suspended, assign the Job Object, then allow child code to run."""

    if os.name != "nt":
        raise CodexProcessError
    flags = kwargs.pop("creationflags", 0)
    flags |= getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    flags |= getattr(subprocess, "CREATE_SUSPENDED", 0x00000004)
    process = subprocess.Popen(command, creationflags=flags, **kwargs)
    job = None
    try:
        job = _WindowsJobObject.attach_suspended_process(process)
        process._codex_bridge_job = job
        _resume_windows_process(process)
        return process
    except Exception as exc:
        if job is not None:
            job.close()
        try:
            process.kill()
            process.wait(timeout=2)
        except Exception:
            pass
        raise CodexProcessError from exc


def _terminate_process_tree(process) -> None:
    job = getattr(process, "_codex_bridge_job", None)
    if job is not None:
        # Closing the job also kills descendants when its root process already
        # exited. This avoids relying on the parent PID still being alive.
        job.close()
        try:
            process.wait(timeout=2.0)
        except Exception:
            pass
        return
    if os.name != "nt":
        process_group_id = getattr(process, "_codex_bridge_pgid", None)
        if (
            isinstance(process_group_id, int)
            and process_group_id > 0
            and process_group_id == process.pid
        ):
            try:
                # This PGID is recorded only for a Popen created with
                # start_new_session=True, so it is the group owned by that child.
                os.killpg(process_group_id, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError:
                return
            try:
                process.wait(timeout=2.0)
            except Exception:
                pass
            return
    if process.poll() is not None:
        return
    if os.name == "nt":
        try:
            process.send_signal(signal.CTRL_BREAK_EVENT)
            process.wait(timeout=1.0)
        except Exception:
            pass
        if process.poll() is None:
            system_root = os.environ.get("SystemRoot", r"C:\Windows")
            taskkill = str(Path(system_root) / "System32" / "taskkill.exe")
            try:
                subprocess.run(
                    [taskkill, "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    shell=False,
                    check=False,
                    timeout=5.0,
                )
            except Exception:
                pass
    if process.poll() is None:
        try:
            process.kill()
        finally:
            try:
                process.wait(timeout=2.0)
            except Exception:
                pass


class CodexCLIAdapter:
    """Run the installed CLI with bounded JSONL handling and a fixed command."""

    def __init__(
        self,
        executable: str = "codex",
        timeout_seconds: float = DEFAULT_CODEX_TIMEOUT_SECONDS,
        popen_factory: Callable = subprocess.Popen,
        process_terminator: Callable = _terminate_process_tree,
    ):
        if timeout_seconds <= 0 or timeout_seconds > 3600:
            raise ValueError("timeout_seconds must be between 0 and 3600")
        self.executable = executable
        self.timeout_seconds = timeout_seconds
        self.popen_factory = popen_factory
        self.process_terminator = process_terminator

    def build_command(self, workspace: Path) -> list[str]:
        return [
            self.executable,
            "exec",
            "--json",
            "--sandbox",
            "workspace-write",
            "--cd",
            str(workspace.resolve()),
            "--ephemeral",
            "-",
        ]

    @staticmethod
    def _read_pipe(
        name: str,
        pipe,
        messages: queue.Queue,
        stop_event: threading.Event,
    ) -> None:
        def publish(item) -> bool:
            while not stop_event.is_set():
                try:
                    messages.put(item, timeout=0.1)
                    return True
                except queue.Full:
                    continue
            return False

        try:
            while not stop_event.is_set():
                chunk = pipe.read(8192)
                if not chunk:
                    break
                if not publish((name, chunk)):
                    break
        except Exception:
            publish((name, _PIPE_READ_ERROR))
        finally:
            publish((name, None))

    @staticmethod
    def _validate_jsonl_line(line: bytes) -> dict:
        if len(line) > MAX_CODEX_JSONL_LINE_BYTES:
            raise CodexOutputLimit
        try:
            event = json.loads(line, object_pairs_hook=_unique_json_object)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CodexProtocolError from exc
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            raise CodexProtocolError
        event_type = event["type"]
        if event_type not in {
            "thread.started",
            "turn.started",
            "turn.completed",
            "turn.failed",
            "item.started",
            "item.updated",
            "item.completed",
            "error",
        }:
            raise CodexProtocolError
        if event_type == "thread.started":
            if not isinstance(event.get("thread_id"), str) or not event["thread_id"]:
                raise CodexProtocolError
        elif event_type in {"item.started", "item.updated", "item.completed"}:
            item = event.get("item")
            if not isinstance(item, dict) or not isinstance(item.get("type"), str):
                raise CodexProtocolError
        elif event_type == "turn.completed":
            usage = event.get("usage")
            usage_fields = {
                "input_tokens",
                "cached_input_tokens",
                "cache_write_input_tokens",
                "output_tokens",
                "reasoning_output_tokens",
            }
            if (
                not isinstance(usage, dict)
                or not usage_fields <= usage.keys()
                or any(type(usage[name]) is not int or usage[name] < 0 for name in usage_fields)
            ):
                raise CodexProtocolError
        elif event_type == "turn.failed":
            error = event.get("error")
            if not isinstance(error, dict) or not isinstance(error.get("message"), str):
                raise CodexProtocolError
        elif event_type == "error" and not isinstance(event.get("message"), str):
            raise CodexProtocolError
        return event

    @staticmethod
    def _accept_jsonl_event(event: dict, state: dict) -> None:
        event_type = event["type"]
        if state["terminal"] is not None:
            raise CodexProtocolError
        if event_type == "error":
            state["terminal"] = "failed"
            return
        if event_type == "thread.started":
            if state["thread_started"] or state["turn_started"]:
                raise CodexProtocolError
            state["thread_started"] = True
            return
        if event_type == "turn.started":
            if not state["thread_started"] or state["turn_started"]:
                raise CodexProtocolError
            state["turn_started"] = True
            return
        if event_type.startswith("item."):
            if not state["turn_started"]:
                raise CodexProtocolError
            return
        if event_type in {"turn.completed", "turn.failed"}:
            if not state["thread_started"] or not state["turn_started"]:
                raise CodexProtocolError
            state["terminal"] = "completed" if event_type == "turn.completed" else "failed"
            return
        raise CodexProtocolError

    def execute(self, task: BridgeTask, workspace: Path) -> int:
        if not _CODEX_OS_SANDBOX_VERIFIED:
            raise CodexSandboxUnavailable
        command = self.build_command(workspace)
        creation_flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            if os.name == "nt"
            else 0
        )
        kwargs = {
            "cwd": str(workspace),
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "shell": False,
            "env": _safe_child_environment(),
        }
        temporary_directory = workspace / ".codex-bridge-tmp"
        temporary_directory.mkdir(parents=True, exist_ok=True)
        kwargs["env"]["TEMP"] = str(temporary_directory)
        kwargs["env"]["TMP"] = str(temporary_directory)
        if os.name == "nt":
            kwargs["creationflags"] = creation_flags
        else:
            kwargs["start_new_session"] = True

        try:
            if os.name == "nt" and self.popen_factory is subprocess.Popen:
                process = _spawn_windows_job_process(command, **kwargs)
            else:
                process = self.popen_factory(command, **kwargs)
        except Exception as exc:
            raise CodexProcessError from exc
        if (
            os.name != "nt"
            and kwargs.get("start_new_session") is True
            and self.popen_factory is subprocess.Popen
            and isinstance(process, subprocess.Popen)
        ):
            process._codex_bridge_pgid = process.pid

        messages: queue.Queue = queue.Queue(maxsize=64)
        stop_readers = threading.Event()
        writer_errors: list[Exception] = []
        readers = [
            threading.Thread(
                target=self._read_pipe,
                args=(name, pipe, messages, stop_readers),
                daemon=True,
            )
            for name, pipe in (("stdout", process.stdout), ("stderr", process.stderr))
        ]
        for reader in readers:
            reader.start()

        stdout_total = 0
        stderr_total = 0
        jsonl_events = 0
        line_buffer = bytearray()
        jsonl_state = {
            "thread_started": False,
            "turn_started": False,
            "terminal": None,
        }
        stream_ends = 0
        deadline = time.monotonic() + self.timeout_seconds

        def write_prompt() -> None:
            prompt = (
                "Perform the following user-approved task in this isolated workspace. "
                "Do not access or modify files outside this workspace.\n\n"
                f"Title: {task.title}\n\nTask:\n{task.description}\n"
            ).encode("utf-8")
            try:
                process.stdin.write(prompt)
                process.stdin.flush()
            except Exception as exc:
                writer_errors.append(exc)
            finally:
                try:
                    process.stdin.close()
                except Exception:
                    pass

        writer = threading.Thread(target=write_prompt, daemon=True)
        writer.start()
        try:
            while stream_ends < 2 or process.poll() is None:
                if time.monotonic() >= deadline:
                    raise CodexTimedOut
                try:
                    name, chunk = messages.get(timeout=0.05)
                except queue.Empty:
                    continue
                if chunk is None:
                    stream_ends += 1
                    continue
                if chunk is _PIPE_READ_ERROR:
                    raise CodexPipeReadError
                if name == "stdout":
                    stdout_total += len(chunk)
                    if stdout_total > MAX_CODEX_STDOUT_BYTES:
                        raise CodexOutputLimit
                    line_buffer.extend(chunk)
                    while True:
                        newline = line_buffer.find(b"\n")
                        if newline < 0:
                            if len(line_buffer) > MAX_CODEX_JSONL_LINE_BYTES:
                                raise CodexOutputLimit
                            break
                        line = bytes(line_buffer[:newline]).rstrip(b"\r")
                        del line_buffer[: newline + 1]
                        if line:
                            event = self._validate_jsonl_line(line)
                            self._accept_jsonl_event(event, jsonl_state)
                            jsonl_events += 1
                            if jsonl_events > MAX_CODEX_JSONL_EVENTS:
                                raise CodexOutputLimit
                else:
                    stderr_total += len(chunk)
                    if stderr_total > MAX_CODEX_STDERR_BYTES:
                        raise CodexOutputLimit

            if line_buffer:
                event = self._validate_jsonl_line(bytes(line_buffer).rstrip(b"\r"))
                self._accept_jsonl_event(event, jsonl_state)
                jsonl_events += 1
                if jsonl_events > MAX_CODEX_JSONL_EVENTS:
                    raise CodexOutputLimit
            if jsonl_events == 0:
                raise CodexProtocolError
            writer.join(timeout=0.5)
            if writer_errors:
                raise CodexProcessError
            return_code = process.wait(timeout=max(0.1, deadline - time.monotonic()))
            if return_code != 0:
                raise CodexProcessError
            if jsonl_state["terminal"] == "failed":
                raise CodexProcessError
            if jsonl_state["terminal"] != "completed":
                raise CodexProtocolError
            return return_code
        except (CodexTimedOut, CodexOutputLimit, CodexProtocolError, CodexProcessError):
            self.process_terminator(process)
            stop_readers.set()
            raise
        except Exception as exc:
            self.process_terminator(process)
            stop_readers.set()
            raise CodexProcessError from exc
        finally:
            if process.poll() is None:
                self.process_terminator(process)
            stop_readers.set()
            if process.stdin and not process.stdin.closed:
                try:
                    process.stdin.close()
                except Exception:
                    pass
            writer.join(timeout=0.5)
            for reader in readers:
                reader.join(timeout=0.5)
            job = getattr(process, "_codex_bridge_job", None)
            if job is not None:
                job.close()


class LocalCodexBridge:
    """Locally approved execution; no MCP or remote caller can approve/run work."""

    def __init__(
        self,
        task_queue: FileTaskQueue | None = None,
        adapter: CodexCLIAdapter | None = None,
        snapshot: WorkspaceSnapshot | None = None,
        before_execute: Callable[[BridgeTask], bool] | None = None,
        after_result: Callable[[BridgeTask, BridgeTaskResult], None] | None = None,
    ):
        self.task_queue = task_queue or FileTaskQueue()
        self.adapter = adapter or CodexCLIAdapter()
        self.snapshot = snapshot or WorkspaceSnapshot(self.task_queue.paths)
        self.before_execute = before_execute
        self.after_result = after_result

    @staticmethod
    def request_local_approval(task: BridgeTask) -> bool:
        title = _terminal_safe_text(task.title)
        description = _terminal_safe_text(task.description)
        print(f"\nTask {task.task_id}: {title}\n{description}\n")
        return input("Run this task in a temporary Codex workspace? [y/N] ").strip().lower() in {
            "y",
            "yes",
        }

    def run_task(
        self,
        task_id: UUID,
        approve: Callable[[BridgeTask], bool] | None = None,
    ) -> BridgeTaskResult | None:
        if isinstance(self.adapter, CodexCLIAdapter) and not _CODEX_OS_SANDBOX_VERIFIED:
            raise CodexSandboxUnavailable
        candidate = self.task_queue.get(task_id)
        if not isinstance(candidate, BridgeTask):
            return candidate if isinstance(candidate, BridgeTaskResult) else None
        approval = approve or self.request_local_approval
        if not approval(candidate):
            return None
        if self.before_execute is None:
            raise BridgeDatabaseClaimRequired

        try:
            with self.task_queue.execution_lease(task_id):
                current = self.task_queue.get(task_id)
                if not isinstance(current, BridgeTask):
                    return current if isinstance(current, BridgeTaskResult) else None
                if _task_digest(current) != _task_digest(candidate):
                    return None
                task = self.task_queue.claim(task_id)
                if task is None or _task_digest(task) != _task_digest(candidate):
                    return None
                try:
                    can_run = self.before_execute(task)
                except Exception:
                    can_run = False
                if not can_run:
                    self.task_queue.release(task)
                    return None
                return self._execute_claimed_task(task_id, task)
        except BridgeTaskStateBusy:
            return None

    def recover_stale_tasks(
        self,
        load_database_state: Callable[[UUID], dict | None],
        record_database_result: Callable[[BridgeTaskResult], bool],
    ) -> list[str]:
        return self.task_queue.recover_stale_tasks(
            load_database_state, record_database_result
        )

    def _execute_claimed_task(
        self, task_id: UUID, task: BridgeTask
    ) -> BridgeTaskResult:
        baseline = workspace = None
        cleanup_failed = False
        try:
            baseline, workspace = self.snapshot.create(task_id)
            self.adapter.execute(task, workspace)
            changed_files, patch = self.snapshot.create_patch(task_id)
            patch_available = bool(patch)
            if patch:
                self.task_queue.write_patch(task_id, patch)
            result = BridgeTaskResult(
                task_id=task_id,
                request_digest=_task_digest(task),
                status="completed",
                summary="Codex finished. Review the local patch before applying it.",
                changed_files=changed_files,
                patch_available=patch_available,
            )
        except CodexTimedOut as exc:
            result = BridgeTaskResult(
                task_id=task_id,
                request_digest=_task_digest(task),
                status="timed_out",
                summary="Codex exceeded the local execution timeout.",
                error_code=exc.code,
            )
        except BridgeError as exc:
            result = BridgeTaskResult(
                task_id=task_id,
                request_digest=_task_digest(task),
                status="failed",
                summary="Codex task failed. Inspect local logs and workspace state.",
                error_code=exc.code,
            )
        except Exception:
            result = BridgeTaskResult(
                task_id=task_id,
                request_digest=_task_digest(task),
                status="failed",
                summary="Bridge task failed. Inspect local logs and workspace state.",
                error_code="bridge_internal_error",
            )
        finally:
            if baseline is not None and workspace is not None:
                try:
                    self.snapshot.cleanup(task_id)
                except Exception:
                    cleanup_failed = True
        if cleanup_failed:
            result = BridgeTaskResult(
                task_id=task_id,
                request_digest=_task_digest(task),
                status="failed",
                summary="Temporary workspace cleanup needs local attention.",
                error_code="workspace_cleanup_failed",
            )
        self.task_queue.finish(task, result)
        if self.after_result is not None:
            try:
                self.after_result(task, result)
            except Exception:
                # The durable file result remains available for reconciliation
                # by the MCP status/result tools on their next request.
                pass
        return result


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Locally approve and run a queued Codex task")
    parser.add_argument("task_id", help="UUID of a task in the local incoming queue")
    args = parser.parse_args()
    try:
        task_id = UUID(args.task_id)
    except ValueError:
        parser.error("task_id must be a UUID")

    paths = BridgePaths.default()
    paths.ensure_runtime()

    # Settings normally reads .env relative to the current directory. Import
    # orchestrator only from a fresh runtime directory and provide the database
    # path explicitly so the project's real .env is never opened by this CLI.
    context = paths.runtime_root / f"cli-context-{UUID(int=int.from_bytes(os.urandom(16), 'big'))}"
    context.mkdir(parents=True, exist_ok=False)
    old_directory = Path.cwd()
    old_database_path = os.environ.get("DATABASE_PATH")
    database_path = str(paths.project_root / "data" / "office.db")
    try:
        if (context / ".env").exists() or (context / ".env").is_symlink():
            print("Refusing to load settings from the local bridge context.")
            return 1
        os.environ["DATABASE_PATH"] = database_path
        os.chdir(context)
        from app.database import init_db
        from app.orchestrator import orchestrator

        def claim_task(task: BridgeTask) -> bool:
            init_db()
            orchestrator.create_task(
                task.title,
                task.description,
                task_id=str(task.task_id),
            )
            return orchestrator.claim_bridge_task(str(task.task_id))

        def save_result(task: BridgeTask, result: BridgeTaskResult) -> bool:
            return orchestrator.record_bridge_result(
                str(task.task_id),
                result.status,
                result.summary,
                result.error_code,
            )

        bridge = LocalCodexBridge(before_execute=claim_task, after_result=save_result)
        def load_state(recovery_task_id: UUID) -> dict | None:
            saved = orchestrator.get_task(str(recovery_task_id))
            return saved["task"] if saved is not None else None

        def save_recovered_result(result: BridgeTaskResult) -> bool:
            return orchestrator.record_bridge_result(
                str(result.task_id),
                result.status,
                result.summary,
                result.error_code,
            )

        bridge.recover_stale_tasks(load_state, save_recovered_result)
        candidate = FileTaskQueue(paths).get(task_id)
        if not isinstance(candidate, BridgeTask):
            print("Task is missing, already finished, or already claimed.")
            return 1
        result = bridge.run_task(task_id)
    finally:
        os.chdir(old_directory)
        if old_database_path is None:
            os.environ.pop("DATABASE_PATH", None)
        else:
            os.environ["DATABASE_PATH"] = old_database_path
        try:
            context.rmdir()
        except OSError:
            pass
    if result is None:
        print("Task was not run (missing, already claimed, or locally declined).")
        return 1
    print(f"Task {result.task_id}: {result.status}; code={result.error_code or 'ok'}")
    if result.patch_available:
        print(f"Review patch: data/codex_bridge/outgoing/{result.task_id}.patch")
    return 0 if result.status == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())

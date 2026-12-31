from __future__ import annotations

import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from uuid import UUID

import pytest


from app import codex_bridge as bridge_module
from app.codex_bridge import (
    BridgePaths,
    BridgeError,
    BridgeTask,
    BridgeTaskResult,
    CodexCLIAdapter,
    CodexOutputLimit,
    CodexPipeReadError,
    CodexProcessError,
    CodexSandboxUnavailable,
    CodexProtocolError,
    CodexTimedOut,
    DuplicateTaskConflict,
    FileTaskQueue,
    LocalCodexBridge,
    WorkspaceSnapshot,
    WorkspaceSnapshotError,
    _task_digest,
)

def _subprocess_env():
    child_env = os.environ.copy()
    project_root = str(Path(__file__).resolve().parents[1])
    existing_pythonpath = child_env.get("PYTHONPATH")

    child_env["PYTHONPATH"] = (
        project_root + os.pathsep + existing_pythonpath
        if existing_pythonpath
        else project_root
    )
    return child_env


def _task(task_id: int = 1, title: str = "Review a local module", description: str = "Inspect it safely.") -> BridgeTask:
    return BridgeTask(
        task_id=UUID(int=task_id),
        title=title,
        description=description,
    )


def _queue(tmp_path: Path) -> FileTaskQueue:
    return FileTaskQueue(BridgePaths(tmp_path))


def _enable_mock_sandbox(monkeypatch):
    """Only fake subprocess tests may bypass the production fail-closed guard."""

    monkeypatch.setattr(bridge_module, "_CODEX_OS_SANDBOX_VERIFIED", True)


def test_task_schema_accepts_valid_json_and_rejects_unknown_or_blank_fields():
    task = _task()
    assert BridgeTask.model_validate_json(task.model_dump_json()) == task

    with pytest.raises(ValueError):
        BridgeTask.model_validate({**task.model_dump(), "unexpected": "value"})
    with pytest.raises(ValueError):
        BridgeTask(task_id=UUID(int=2), title="  ", description="not blank")


def test_local_approval_escapes_terminal_controls_without_changing_task_text(
    tmp_path, monkeypatch, capsys
):
    title = "Review\x1b[2J\r\x07"
    description = "Text\twith\u202eformatting\nkept in storage"
    task = _task(task_id=904, title=title, description=description)
    store = _queue(tmp_path)
    store.submit(task)
    monkeypatch.setattr("builtins.input", lambda _prompt: "n")

    assert LocalCodexBridge.request_local_approval(task) is False
    output = capsys.readouterr().out

    assert "\x1b" not in output
    assert "\r" not in output
    assert "\x07" not in output
    assert "\t" not in output
    assert "\nkept" not in output
    assert "\u202e" not in output
    assert r"\x1b[2J\x0d\x07" in output
    assert r"\x09" in output
    assert r"\u202e" in output
    assert store.get(task.task_id) == task
    assert task.title == title
    assert task.description == description


def test_queue_submission_is_idempotent_for_same_id_and_payload(tmp_path):
    store = _queue(tmp_path)
    task = _task()

    first_status, first = store.submit(task)
    second_status, second = store.submit(_task(description=task.description))

    assert first_status == "queued"
    assert second_status == "queued"
    assert first.task_id == second.task_id == task.task_id
    assert list(store.paths.incoming.glob("*.json")) == [
        store.paths.incoming / f"{task.task_id}.json"
    ]


def test_queue_rejects_same_id_with_different_payload(tmp_path):
    store = _queue(tmp_path)
    store.submit(_task())

    with pytest.raises(DuplicateTaskConflict):
        store.submit(_task(title="Changed payload"))


def test_concurrent_idempotent_submissions_publish_one_complete_queue_file(tmp_path):
    store = _queue(tmp_path)
    task = _task()
    gate = threading.Barrier(3)
    outcomes = []
    errors = []

    def submitter():
        gate.wait()
        try:
            outcomes.append(store.submit(task)[0])
        except Exception as exc:  # surfaced below without hiding thread failures
            errors.append(exc)

    first = threading.Thread(target=submitter)
    second = threading.Thread(target=submitter)
    first.start()
    second.start()
    gate.wait()
    first.join()
    second.join()

    assert errors == []
    assert outcomes == ["queued", "queued"]
    queued_file = store.paths.incoming / f"{task.task_id}.json"
    assert BridgeTask.model_validate_json(queued_file.read_bytes()) == task


def test_atomic_claim_allows_only_one_concurrent_worker(tmp_path):
    store = _queue(tmp_path)
    task = _task()
    store.submit(task)
    gate = threading.Barrier(3)
    claimed = []

    def worker():
        gate.wait()
        claimed.append(store.claim(task.task_id))

    first = threading.Thread(target=worker)
    second = threading.Thread(target=worker)
    first.start()
    second.start()
    gate.wait()
    first.join()
    second.join()

    assert sum(item is not None for item in claimed) == 1
    assert store.get(task.task_id) == task
    assert not (store.paths.incoming / f"{task.task_id}.json").exists()


def test_submit_racing_with_claim_cannot_requeue_the_same_uuid(tmp_path, monkeypatch):
    store = _queue(tmp_path)
    task = _task()
    store.submit(task)
    claim_finished = threading.Event()
    original_exists = Path.exists

    def exists_with_claim_race(path):
        is_submitter = threading.current_thread().name == "racing-submitter"
        if is_submitter and path == store.paths.processing / f"{task.task_id}.json":
            claimant = threading.Thread(
                target=lambda: (store.claim(task.task_id), claim_finished.set()),
                name="racing-claimer",
            )
            claimant.start()
            # With the old code the claimant can move incoming after processing
            # was checked and before incoming is checked. The state lock makes
            # the claimant wait until submit has completed its state decision.
            claim_finished.wait(timeout=0.2)
            return False
        return original_exists(path)

    monkeypatch.setattr(Path, "exists", exists_with_claim_race)
    submitter = threading.Thread(
        target=lambda: store.submit(task), name="racing-submitter"
    )
    submitter.start()
    submitter.join(timeout=5)
    assert not submitter.is_alive()
    assert claim_finished.wait(timeout=5)

    assert not (store.paths.incoming / f"{task.task_id}.json").exists()
    assert (store.paths.processing / f"{task.task_id}.json").exists()


def test_state_lock_is_released_by_windows_after_holder_process_crashes(tmp_path):
    store = _queue(tmp_path)
    store.paths.ensure_runtime()
    task = _task()
    script = (
        "import os,sys; from pathlib import Path; from uuid import UUID; "
        "from app.codex_bridge import BridgePaths,FileTaskQueue; "
        "q=FileTaskQueue(BridgePaths(Path(sys.argv[1]))); q.paths.ensure_runtime(); "
        "lock=q._state_lock(UUID(sys.argv[2])); lock.__enter__(); os._exit(0)"
    )
    child = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(task.task_id)],
        cwd=tmp_path,
        capture_output=True,
        env=_subprocess_env(),
        timeout=10,
        check=False,
    )

    assert child.returncode == 0
    status, saved = store.submit(task)
    assert status == "queued"
    assert saved == task


def test_active_state_lock_is_not_removed_and_becomes_available_after_exit(tmp_path):
    store = _queue(tmp_path)
    store.paths.ensure_runtime()
    task = _task()
    script = (
        "import sys; from pathlib import Path; from uuid import UUID; "
        "from app.codex_bridge import BridgePaths,FileTaskQueue; "
        "q=FileTaskQueue(BridgePaths(Path(sys.argv[1]))); q.paths.ensure_runtime(); "
        "lock=q._state_lock(UUID(sys.argv[2])); lock.__enter__(); "
        "print('locked',flush=True); sys.stdin.buffer.read(1); lock.__exit__(None,None,None)"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", script, str(tmp_path), str(task.task_id)],
        cwd=tmp_path,
        env=_subprocess_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    try:
        assert child.stdout.readline().strip() == b"locked"
        with pytest.raises(BridgeError):
            store.submit(task)
        assert child.poll() is None
        lock_path = store.paths.processing / f"{task.task_id}.claim"
        assert lock_path.exists()
    finally:
        if child.stdin and not child.stdin.closed:
            child.stdin.write(b"x")
            child.stdin.flush()
            child.stdin.close()
        child.wait(timeout=10)

    assert store.submit(task)[0] == "queued"


def test_bridge_startup_runs_reconciliation_before_task_lookup(monkeypatch, tmp_path):
    store = _queue(tmp_path / "project")
    task = _task(task_id=901)
    recovered = []
    executed = []

    class FakeBridge:
        def __init__(self, **kwargs):
            pass

        def recover_stale_tasks(self, load_state, save_result):
            recovered.append(True)
            # Model recovery publishing a previously claimed task back to incoming.
            store.submit(task)
            return [str(task.task_id)]

        def run_task(self, task_id):
            executed.append(task_id)
            return None

    import app.database as database_module
    import app.orchestrator as orchestrator_module

    monkeypatch.setattr(bridge_module.BridgePaths, "default", lambda: store.paths)
    monkeypatch.setattr(bridge_module, "LocalCodexBridge", FakeBridge)
    monkeypatch.setattr(database_module, "init_db", lambda: None)
    monkeypatch.setattr(orchestrator_module, "orchestrator", object())
    monkeypatch.setattr(sys, "argv", ["codex_bridge", str(task.task_id)])

    assert bridge_module.main() == 1
    assert recovered == [True]
    assert executed == [task.task_id]


def test_default_codex_adapter_fails_closed_without_verified_os_sandbox(tmp_path):
    calls = []
    adapter = CodexCLIAdapter(popen_factory=lambda *args, **kwargs: calls.append(args))
    workspace = tmp_path / "work"
    workspace.mkdir()

    with pytest.raises(CodexProcessError):
        adapter.execute(_task(), workspace)

    assert calls == []


def test_real_codex_adapter_fails_before_snapshot_or_database_claim(tmp_path):
    store = _queue(tmp_path / "project")
    task = _task(task_id=905)
    store.submit(task)
    side_effects = []

    class SnapshotMustNotRun:
        def create(self, _task_id):
            side_effects.append("snapshot")
            raise AssertionError("workspace copy must remain disabled")

    adapter = CodexCLIAdapter(
        popen_factory=lambda *_args, **_kwargs: side_effects.append("popen")
    )
    bridge = LocalCodexBridge(
        task_queue=store,
        adapter=adapter,
        snapshot=SnapshotMustNotRun(),
        before_execute=lambda _task: side_effects.append("db_claim") or True,
    )

    with pytest.raises(CodexSandboxUnavailable):
        bridge.run_task(task.task_id, approve=lambda _task: True)

    assert side_effects == []
    assert store.get(task.task_id) == task
    assert not (store.paths.processing / f"{task.task_id}.json").exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object process-tree test")
def test_windows_job_object_kills_descendant_after_parent_exits(tmp_path):
    from app.codex_bridge import _spawn_windows_job_process

    child_pid_file = tmp_path / "child.pid"
    child_script = (
        "import os,sys,time; "
        "open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid())); "
        "time.sleep(30)"
    )
    parent_script = (
        "import subprocess,sys,time; "
        "subprocess.Popen([sys.executable, '-c', sys.argv[1], sys.argv[2]]); "
        "time.sleep(.2)"
    )
    process = _spawn_windows_job_process(
        [sys.executable, "-c", parent_script, child_script, str(child_pid_file)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        shell=False,
    )
    child_pid = None
    try:
        assert process.wait(timeout=8) == 0
        child_pid = int(child_pid_file.read_text(encoding="ascii"))
        assert _windows_process_is_running(child_pid)

        from app.codex_bridge import _terminate_process_tree

        _terminate_process_tree(process)
        deadline = time.monotonic() + 5
        while _windows_process_is_running(child_pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not _windows_process_is_running(child_pid)
    finally:
        from app.codex_bridge import _terminate_process_tree

        _terminate_process_tree(process)
        if child_pid is not None and _windows_process_is_running(child_pid):
            os.kill(child_pid, signal.SIGTERM)


def _windows_process_is_running(pid: int) -> bool:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel32.WaitForSingleObject(handle, 0) == 0x00000102  # WAIT_TIMEOUT
    finally:
        kernel32.CloseHandle(handle)


def test_result_record_is_linked_to_task_and_deduplicated(tmp_path):
    store = _queue(tmp_path)
    task = _task()
    store.submit(task)
    claimed = store.claim(task.task_id)
    result = BridgeTaskResult(
        task_id=task.task_id,
        request_digest=_task_digest(task),
        status="completed",
        summary="Review patch locally.",
    )

    store.finish(claimed, result)
    status, duplicate = store.submit(task)

    assert status == "completed"
    assert duplicate == result
    assert store.get(task.task_id) == result
    assert not (store.paths.processing / f"{task.task_id}.json").exists()


class FakeProcess:
    def __init__(self, stdout: bytes, stderr: bytes = b"", returncode: int | None = 0):
        self.stdin = CapturedStdin()
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self.returncode = returncode
        self.pid = 27183
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is None:
            raise TimeoutError("fake process is still running")
        return self.returncode

    def kill(self):
        self.terminated = True
        self.returncode = -9


class CapturedStdin(io.BytesIO):
    def __init__(self):
        super().__init__()
        self.captured = b""

    def close(self):
        self.captured = self.getvalue()
        super().close()


class FakePopenFactory:
    def __init__(self, process: FakeProcess):
        self.process = process
        self.command = None
        self.kwargs = None

    def __call__(self, command, **kwargs):
        self.command = command
        self.kwargs = kwargs
        return self.process


def _jsonl_event(value: dict | None = None) -> bytes:
    event = value or {
        "type": "item.completed",
        "item": {"id": "fake-item", "type": "agent_message", "text": "done"},
    }
    events = [
        {"type": "thread.started", "thread_id": "fake-thread"},
        {"type": "turn.started"},
        event,
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 1,
                "cached_input_tokens": 0,
                "cache_write_input_tokens": 0,
                "output_tokens": 1,
                "reasoning_output_tokens": 0,
            },
        },
    ]
    return b"".join((json.dumps(item) + "\n").encode("utf-8") for item in events)


def _execute_fake_jsonl(tmp_path, monkeypatch, payload: bytes, returncode: int = 0):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(payload, returncode=returncode)
    adapter = CodexCLIAdapter(popen_factory=FakePopenFactory(process))
    workspace = tmp_path / "work"
    workspace.mkdir()
    return adapter.execute(_task(), workspace)


def test_jsonl_item_completed_without_terminal_turn_is_not_success(tmp_path, monkeypatch):
    payload = (json.dumps({"type": "item.completed", "item": {"type": "agent_message"}}) + "\n").encode()

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_jsonl_turn_failed_is_failure_even_with_zero_exit_code(tmp_path, monkeypatch):
    payload = b"".join(
        (json.dumps(event) + "\n").encode()
        for event in [
            {"type": "thread.started", "thread_id": "fake-thread"},
            {"type": "turn.started"},
            {"type": "turn.failed", "error": {"message": "model failure"}},
        ]
    )

    with pytest.raises(CodexProcessError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload, returncode=0)


def test_jsonl_missing_terminal_event_is_not_success(tmp_path, monkeypatch):
    payload = b'{"type":"thread.started","thread_id":"fake"}\n{"type":"turn.started"}\n'

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_jsonl_conflicting_terminal_events_are_rejected(tmp_path, monkeypatch):
    completed = json.loads(_jsonl_event().splitlines()[-1])
    failed = {"type": "turn.failed", "error": {"message": "contradiction"}}
    payload = b"".join(
        (json.dumps(event) + "\n").encode()
        for event in [
            {"type": "thread.started", "thread_id": "fake-thread"},
            {"type": "turn.started"},
            completed,
            failed,
        ]
    )

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_jsonl_fatal_error_event_is_not_success(tmp_path, monkeypatch):
    payload = b'{"type":"error","message":"fatal stream error"}\n'

    with pytest.raises(CodexProcessError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_jsonl_unsupported_event_type_is_rejected(tmp_path, monkeypatch):
    payload = b'{"type":"unsupported.future.event"}\n'

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_jsonl_duplicate_top_level_type_key_is_rejected(tmp_path, monkeypatch):
    usage = {
        "input_tokens": 1,
        "cached_input_tokens": 0,
        "cache_write_input_tokens": 0,
        "output_tokens": 1,
        "reasoning_output_tokens": 0,
    }
    payload = (
        b'{"type":"thread.started","thread_id":"t"}\n'
        b'{"type":"turn.started"}\n'
        + (
            '{"type":"turn.failed","type":"turn.completed",'
            f'"usage":{json.dumps(usage)}}}\n'
        ).encode()
    )

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_jsonl_duplicate_nested_item_key_is_rejected(tmp_path, monkeypatch):
    payload = (
        b'{"type":"thread.started","thread_id":"t"}\n'
        b'{"type":"turn.started"}\n'
        b'{"type":"item.completed","item":{"type":"agent_message",'
        b'"type":"unknown"}}\n'
        + _jsonl_event().splitlines()[-1]
        + b"\n"
    )

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(tmp_path, monkeypatch, payload)


def test_valid_jsonl_and_malformed_jsonl_contract(tmp_path, monkeypatch):
    valid_dir = tmp_path / "valid"
    malformed_dir = tmp_path / "malformed"
    valid_dir.mkdir()
    malformed_dir.mkdir()
    assert _execute_fake_jsonl(valid_dir, monkeypatch, _jsonl_event()) == 0

    with pytest.raises(CodexProtocolError):
        _execute_fake_jsonl(
            malformed_dir, monkeypatch, b'{"type":"turn.completed"\n'
        )


class FailingPipe:
    def __init__(self, first_chunk: bytes = b""):
        self.first_chunk = first_chunk
        self.read_count = 0

    def read(self, _size):
        self.read_count += 1
        if self.read_count == 1 and self.first_chunk:
            return self.first_chunk
        raise OSError("simulated pipe read failure")


@pytest.mark.parametrize("stream_name", ["stdout", "stderr"])
def test_pipe_read_error_is_reported_and_cannot_be_success(
    tmp_path, monkeypatch, stream_name
):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(_jsonl_event())
    setattr(
        process,
        stream_name,
        FailingPipe(_jsonl_event()) if stream_name == "stdout" else FailingPipe(),
    )
    terminated = []
    adapter = CodexCLIAdapter(
        popen_factory=FakePopenFactory(process),
        process_terminator=lambda child: terminated.append(child),
    )
    workspace = tmp_path / "work"
    workspace.mkdir()

    with pytest.raises(CodexProcessError):
        adapter.execute(_task(), workspace)

    assert terminated == [process]


def test_command_is_fixed_to_workspace_write_and_does_not_include_bypass_flags(
    tmp_path, monkeypatch
):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(_jsonl_event())
    factory = FakePopenFactory(process)
    monkeypatch.setenv("OWNER_TOKEN", "test-secret-must-not-enter-child-env")
    adapter = CodexCLIAdapter(executable="fake-codex", popen_factory=factory)
    task = _task()
    workspace = tmp_path / "work"
    workspace.mkdir()

    assert adapter.execute(task, workspace) == 0

    assert factory.command[:5] == [
        "fake-codex",
        "exec",
        "--json",
        "--sandbox",
        "workspace-write",
    ]
    assert str(workspace.resolve()) in factory.command
    assert factory.command[-1] == "-"
    assert factory.kwargs["shell"] is False
    assert factory.kwargs["cwd"] == str(workspace)
    assert "OWNER_TOKEN" not in factory.kwargs["env"]
    assert not any("dangerously" in str(arg) or "approve-for-me" in str(arg) for arg in factory.command)
    assert b"Perform the following user-approved task" in process.stdin.captured


def test_invalid_jsonl_output_fails_without_returning_raw_output(tmp_path, monkeypatch):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(b"not-json\n")
    terminations = []
    adapter = CodexCLIAdapter(
        popen_factory=FakePopenFactory(process),
        process_terminator=lambda child: terminations.append(child),
    )
    workspace = tmp_path / "work"
    workspace.mkdir()

    with pytest.raises(CodexProtocolError):
        adapter.execute(_task(), workspace)
    assert terminations == [process]


def test_nonzero_fake_process_returns_controlled_failure(tmp_path, monkeypatch):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(_jsonl_event(), returncode=2)
    adapter = CodexCLIAdapter(
        popen_factory=FakePopenFactory(process),
        process_terminator=lambda child: None,
    )
    workspace = tmp_path / "work"
    workspace.mkdir()

    with pytest.raises(CodexProcessError) as failure:
        adapter.execute(_task(), workspace)
    assert str(failure.value) == ""


def test_timeout_terminates_fake_process_tree(tmp_path, monkeypatch):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(b"", returncode=None)
    terminated = threading.Event()
    calls = []

    def terminate(child):
        calls.append(child)
        child.kill()
        terminated.set()

    adapter = CodexCLIAdapter(
        timeout_seconds=0.05,
        popen_factory=FakePopenFactory(process),
        process_terminator=terminate,
    )
    workspace = tmp_path / "work"
    workspace.mkdir()

    with pytest.raises(CodexTimedOut):
        adapter.execute(_task(), workspace)
    assert calls == [process]
    assert process.terminated
    assert terminated.is_set()


def _posix_helper_command(child_pid_file: Path, parent_pid_file: Path) -> list[str]:
    child_script = (
        "import os,sys,time; "
        "open(sys.argv[1], 'w', encoding='ascii').write(str(os.getpid())); "
        "time.sleep(30)"
    )
    parent_script = (
        "import os,subprocess,sys,time; "
        "open(sys.argv[2], 'w', encoding='ascii').write(str(os.getpid())); "
        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[3]], "
        "stdin=subprocess.DEVNULL); time.sleep(.15)"
    )
    return [
        sys.executable,
        "-c",
        parent_script,
        child_script,
        str(parent_pid_file),
        str(child_pid_file),
    ]


def _read_child_pid(pid_file: Path) -> int:
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if pid_file.exists():
            return int(pid_file.read_text(encoding="ascii"))
        time.sleep(0.01)
    raise AssertionError("helper child did not publish its PID")


def _posix_pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    proc_stat = Path(f"/proc/{pid}/stat")
    if proc_stat.exists():
        state = proc_stat.read_text(encoding="ascii").rsplit(")", 1)[1].strip()[0]
        return state != "Z"
    return True


def _wait_for_posix_pid_exit(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if not _posix_pid_is_running(pid):
            return True
        time.sleep(0.02)
    return not _posix_pid_is_running(pid)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group test")
def test_posix_timeout_kills_descendant_after_group_leader_exits(tmp_path, monkeypatch):
    _enable_mock_sandbox(monkeypatch)
    pid_file = tmp_path / "descendant.pid"
    parent_pid_file = tmp_path / "leader.pid"
    command = _posix_helper_command(pid_file, parent_pid_file)
    monkeypatch.setattr(
        CodexCLIAdapter,
        "build_command",
        lambda _self, _workspace: command,
    )
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        adapter = CodexCLIAdapter(timeout_seconds=0.6)
        with pytest.raises(CodexTimedOut):
            adapter.execute(_task(), workspace)

        child_pid = _read_child_pid(pid_file)
        parent_pid = _read_child_pid(parent_pid_file)
        assert not _posix_pid_is_running(parent_pid)
        assert _wait_for_posix_pid_exit(child_pid)
        assert unrelated.poll() is None
    finally:
        if unrelated.poll() is None:
            unrelated.terminate()
        unrelated.wait(timeout=5)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group pipe-error test")
def test_posix_pipe_error_kills_descendant_after_group_leader_exits(
    tmp_path, monkeypatch
):
    _enable_mock_sandbox(monkeypatch)
    pid_file = tmp_path / "descendant.pid"
    parent_pid_file = tmp_path / "leader.pid"
    command = _posix_helper_command(pid_file, parent_pid_file)
    monkeypatch.setattr(
        CodexCLIAdapter,
        "build_command",
        lambda _self, _workspace: command,
    )
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        start_new_session=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    original_read_pipe = CodexCLIAdapter._read_pipe
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    leader_exited_before_error = []

    def fail_stdout_after_leader_exit(name, pipe, messages, stop_event):
        if name == "stdout":
            leader_pid = _read_child_pid(parent_pid_file)
            leader_exited_before_error.append(_wait_for_posix_pid_exit(leader_pid))
            messages.put((name, bridge_module._PIPE_READ_ERROR))
            messages.put((name, None))
            return
        original_read_pipe(name, pipe, messages, stop_event)

    monkeypatch.setattr(
        CodexCLIAdapter, "_read_pipe", staticmethod(fail_stdout_after_leader_exit)
    )
    try:
        adapter = CodexCLIAdapter(timeout_seconds=5)
        with pytest.raises(CodexPipeReadError):
            adapter.execute(_task(), workspace)

        child_pid = _read_child_pid(pid_file)
        assert leader_exited_before_error == [True]
        assert _wait_for_posix_pid_exit(child_pid)
        assert unrelated.poll() is None
    finally:
        if unrelated.poll() is None:
            unrelated.terminate()
        unrelated.wait(timeout=5)


def test_oversized_jsonl_line_terminates_fake_process(tmp_path, monkeypatch):
    _enable_mock_sandbox(monkeypatch)
    process = FakeProcess(b'{"type":"event","data":"' + b"x" * (64 * 1024) + b'"}\n')
    calls = []
    adapter = CodexCLIAdapter(
        popen_factory=FakePopenFactory(process),
        process_terminator=lambda child: calls.append(child),
    )
    workspace = tmp_path / "work"
    workspace.mkdir()

    with pytest.raises(CodexOutputLimit):
        adapter.execute(_task(), workspace)
    assert calls == [process]


def test_workspace_snapshot_preserves_dirty_and_untracked_files_but_excludes_secrets(tmp_path):
    project = tmp_path / "project"
    (project / "app").mkdir(parents=True)
    (project / "data" / "codex_bridge" / "incoming").mkdir(parents=True)
    (project / "app" / "modified.py").write_text("dirty local source\n", encoding="utf-8")
    (project / "new_untracked.py").write_text("untracked local file\n", encoding="utf-8")
    (project / ".env").write_text("SENTINEL=never-copy-this\n", encoding="utf-8")
    (project / "data" / "office.db").write_bytes(b"database-sentinel")
    (project / "data" / "codex_bridge" / "incoming" / "private.json").write_text("runtime", encoding="utf-8")
    snapshot = WorkspaceSnapshot(BridgePaths(project))
    task_id = _task().task_id

    baseline, workspace = snapshot.create(task_id)

    assert (workspace / "app" / "modified.py").read_text(encoding="utf-8") == "dirty local source\n"
    assert (workspace / "new_untracked.py").read_text(encoding="utf-8") == "untracked local file\n"
    assert not (workspace / ".env").exists()
    assert not (workspace / "data" / "office.db").exists()
    assert not (workspace / "data" / "codex_bridge").exists()
    (workspace / "app" / "modified.py").write_text("codex copy only\n", encoding="utf-8")
    changed_files, patch = snapshot.create_patch(task_id)

    assert changed_files == ["app/modified.py"]
    assert b"codex copy only" in patch
    assert (project / "app" / "modified.py").read_text(encoding="utf-8") == "dirty local source\n"
    assert (project / "new_untracked.py").exists()
    snapshot.cleanup(task_id)
    assert not baseline.exists()
    assert not workspace.exists()


def _make_test_junction(link: Path, target: Path) -> None:
    environment = os.environ.copy()
    environment["AAO_TEST_JUNCTION_LINK"] = str(link)
    environment["AAO_TEST_JUNCTION_TARGET"] = str(target)
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            "New-Item -ItemType Junction -Path $env:AAO_TEST_JUNCTION_LINK "
            "-Target $env:AAO_TEST_JUNCTION_TARGET | Out-Null",
        ],
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        env=environment,
    )
    if result.returncode != 0:
        pytest.skip(
            "Windows junction creation is unavailable: "
            f"{result.stdout.strip()} {result.stderr.strip()}"
        )


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_workspace_copy_rejects_junction_to_external_directory(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "external.txt").write_text("outside", encoding="utf-8")
    junction = project / "junction"
    _make_test_junction(junction, outside)

    snapshot = WorkspaceSnapshot(BridgePaths(project))
    try:
        with pytest.raises(WorkspaceSnapshotError):
            snapshot.create(UUID(int=902))
    finally:
        if junction.exists():
            os.rmdir(junction)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction test")
def test_result_scan_rejects_junction_to_external_directory(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (project / "source.txt").write_text("source", encoding="utf-8")
    (outside / "external.txt").write_text("outside", encoding="utf-8")
    snapshot = WorkspaceSnapshot(BridgePaths(project))
    baseline, workspace = snapshot.create(UUID(int=903))
    junction = workspace / "junction"
    _make_test_junction(junction, outside)
    try:
        with pytest.raises(WorkspaceSnapshotError):
            snapshot.create_patch(UUID(int=903))
    finally:
        if junction.exists():
            os.rmdir(junction)
        snapshot.cleanup(UUID(int=903))


def test_generic_windows_reparse_attribute_is_detected(monkeypatch, tmp_path):
    path = tmp_path / "opaque-reparse-entry"
    path.touch()
    original_lstat = Path.lstat

    class ReparseStat:
        st_mode = 0o100644
        st_file_attributes = 0x400

    def fake_lstat(candidate):
        if candidate == path:
            return ReparseStat()
        return original_lstat(candidate)

    monkeypatch.setattr(Path, "lstat", fake_lstat)

    assert bridge_module._is_reparse_point(path)


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse-point test")
def test_workspace_copy_rejects_nested_junction(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    nested = project / "first" / "second"
    nested.mkdir(parents=True)
    outside.mkdir()
    (outside / "sentinel.txt").write_text("unchanged", encoding="utf-8")
    junction = nested / "redirect"
    _make_test_junction(junction, outside)

    snapshot = WorkspaceSnapshot(BridgePaths(project))
    try:
        with pytest.raises(WorkspaceSnapshotError):
            snapshot.create(UUID(int=906))
        assert (outside / "sentinel.txt").read_text(encoding="utf-8") == "unchanged"
    finally:
        if junction.exists():
            os.rmdir(junction)


@pytest.mark.skipif(os.name != "nt", reason="Windows symlink test")
def test_workspace_copy_rejects_directory_symlink(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "sentinel.txt").write_text("unchanged", encoding="utf-8")
    link = project / "linked-directory"
    try:
        os.symlink(outside, link, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Windows symlink creation unavailable: {exc}")

    snapshot = WorkspaceSnapshot(BridgePaths(project))
    try:
        with pytest.raises(WorkspaceSnapshotError):
            snapshot.create(UUID(int=907))
        assert (outside / "sentinel.txt").read_text(encoding="utf-8") == "unchanged"
    finally:
        if link.is_symlink():
            link.unlink()


@pytest.mark.skipif(os.name != "nt", reason="Windows junction cleanup test")
def test_cleanup_refuses_nested_junction_without_touching_external_target(tmp_path):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    (outside / "sentinel.txt").write_text("must survive", encoding="utf-8")
    snapshot = WorkspaceSnapshot(BridgePaths(project))
    _baseline, workspace = snapshot.create(UUID(int=908))
    nested = workspace / "level-one" / "level-two"
    nested.mkdir(parents=True)
    junction = nested / "redirect"
    _make_test_junction(junction, outside)

    try:
        with pytest.raises(WorkspaceSnapshotError):
            snapshot.cleanup(UUID(int=908))
        assert (outside / "sentinel.txt").read_text(encoding="utf-8") == "must survive"
    finally:
        if junction.exists():
            os.rmdir(junction)
        snapshot.cleanup(UUID(int=908))


@pytest.mark.skipif(os.name != "nt", reason="Windows cleanup race test")
def test_cleanup_preserves_external_target_if_workspace_root_is_replaced(
    monkeypatch, tmp_path
):
    project = tmp_path / "project"
    outside = tmp_path / "outside"
    project.mkdir()
    outside.mkdir()
    sentinel = outside / "sentinel.txt"
    sentinel.write_text("must survive", encoding="utf-8")
    snapshot = WorkspaceSnapshot(BridgePaths(project))
    task_id = UUID(int=909)
    snapshot.create(task_id)
    task_root = snapshot.paths.workspaces / str(task_id)

    original_rmtree = bridge_module.shutil.rmtree
    replaced = False

    def replace_then_remove(path, *args, **kwargs):
        nonlocal replaced
        if Path(path) == task_root and not replaced:
            replaced = True
            original_rmtree(task_root, ignore_errors=False)
            _make_test_junction(task_root, outside)
        return original_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(bridge_module.shutil, "rmtree", replace_then_remove)

    try:
        with pytest.raises(WorkspaceSnapshotError):
            snapshot.cleanup(task_id)
        assert replaced
        assert sentinel.read_text(encoding="utf-8") == "must survive"
    finally:
        if task_root.is_junction():
            os.rmdir(task_root)


def test_local_decline_keeps_task_queued_and_never_starts_subprocess(tmp_path):
    store = _queue(tmp_path)
    task = _task()
    store.submit(task)
    calls = []

    class NeverRun:
        def execute(self, task, workspace):
            calls.append(task.task_id)
            return 0

    bridge = LocalCodexBridge(task_queue=store, adapter=NeverRun())
    result = bridge.run_task(task.task_id, approve=lambda _task: False)

    assert result is None
    assert calls == []
    assert store.get(task.task_id) == task


def test_successful_fake_run_writes_review_patch_and_does_not_apply_it(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "source.py").write_text("before\n", encoding="utf-8")
    store = FileTaskQueue(BridgePaths(project))
    task = _task(description="SENTINEL_TASK_TEXT_DO_NOT_RETURN")
    store.submit(task)

    class FakeAdapter:
        def execute(self, approved_task, workspace):
            assert approved_task.task_id == task.task_id
            (workspace / "source.py").write_text("after\n", encoding="utf-8")
            (workspace / "new.py").write_text("new file\n", encoding="utf-8")
            return 0

    bridge = LocalCodexBridge(
        task_queue=store,
        adapter=FakeAdapter(),
        before_execute=lambda _task: True,
    )
    result = bridge.run_task(task.task_id, approve=lambda _task: True)

    assert result.status == "completed"
    assert result.patch_available
    assert result.changed_files == ["new.py", "source.py"]
    assert (project / "source.py").read_text(encoding="utf-8") == "before\n"
    assert not (project / "new.py").exists()
    assert (store.paths.outgoing / f"{task.task_id}.patch").exists()
    result_text = (store.paths.outgoing / f"{task.task_id}.json").read_text(encoding="utf-8")
    assert "SENTINEL_TASK_TEXT_DO_NOT_RETURN" not in result_text
    assert not (store.paths.workspaces / str(task.task_id)).exists()

def test_jsonl_and_stderr_sentinels_do_not_enter_result_report(tmp_path, monkeypatch):
    _enable_mock_sandbox(monkeypatch)
    project = tmp_path / "project"
    project.mkdir()
    store = FileTaskQueue(BridgePaths(project))
    task = _task()
    store.submit(task)
    sentinel = "CODEX_RAW_SECRET_SENTINEL"
    process = FakeProcess(
        _jsonl_event(
            {
                "type": "item.completed",
                "item": {"id": "fake-item", "type": "agent_message", "text": sentinel},
            }
        ),
        stderr=sentinel.encode("ascii"),
    )
    adapter = CodexCLIAdapter(popen_factory=FakePopenFactory(process))

    result = LocalCodexBridge(
        task_queue=store,
        adapter=adapter,
        before_execute=lambda _task: True,
    ).run_task(
        task.task_id, approve=lambda _task: True
    )

    result_text = (store.paths.outgoing / f"{task.task_id}.json").read_text(encoding="utf-8")
    assert result.status == "completed"
    assert sentinel not in result_text


def test_timeout_result_is_safe_and_saved_to_failed_queue(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    store = FileTaskQueue(BridgePaths(project))
    task = _task()
    store.submit(task)

    class TimeoutAdapter:
        def execute(self, approved_task, workspace):
            raise CodexTimedOut

    result = LocalCodexBridge(
        task_queue=store,
        adapter=TimeoutAdapter(),
        before_execute=lambda _task: True,
    ).run_task(
        task.task_id, approve=lambda _task: True
    )

    assert result.status == "timed_out"
    assert result.error_code == "codex_timeout"
    assert (store.paths.failed / f"{task.task_id}.json").exists()
    assert not (store.paths.workspaces / str(task.task_id)).exists()

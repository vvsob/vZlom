"""Run a Python generator in the local sandbox, with a bounded interactive oracle channel."""
import base64
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import queue
import select
import subprocess
import tempfile
import threading
import time
import uuid

from . import sandbox
from .families import SANDBOX_HELPER

_MAX_BYTES = 8 * 1024 * 1024
_MAX_TRAFFIC = 64 * 1024 * 1024
_MAX_FRAME = 4 * ((_MAX_BYTES + 2) // 3) + 256
_MAX_DIAGNOSTICS = 8192
_CPU = 8
_WALL = 120
_REQUEST = b"@countertests-query@"
_ERROR = b"@countertests-error@"


class OracleError(Exception):
    """A bounded callback failure or an error in the generator/transport."""
    def __init__(self, kind, detail, *, queries=0, calls=None):
        if kind == "invalid_input":
            detail = ""
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail
        self.queries = queries
        self.calls = dict(calls or {})


@dataclass
class OracleRun:
    output: str
    queries: int
    calls: dict[str, int]


# This wrapper runs on the untrusted side of the boundary. Each frame and limit
# is independently checked by the parent; changing this code grants no authority.
_WRAPPER = '''
import base64, io, json, random, signal, sys
_reader = sys.stdin.buffer
_writer = sys.stderr.buffer
sys.stdin = io.StringIO("")
_query_count = 0
random.seed(0)

class OracleError(Exception):
    def __init__(self, kind, detail):
        if kind == "invalid_input":
            detail = ""
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind, self.detail = kind, detail

def _cpu_deadline(_signum, _frame):
    raise OracleError("timeout", "generator exceeded the CPU limit")

signal.signal(signal.SIGXCPU, _cpu_deadline)

def _ask(kind, data):
    global _query_count
    if not isinstance(data, str):
        raise OracleError("oracle_input", "expected a complete input string")
    raw = data.encode("utf-8")
    if len(raw) > _max_bytes:
        raise OracleError("invalid_input", "")
    if _query_count >= _max_queries:
        raise OracleError("query_limit", "oracle query budget exhausted")
    _query_count += 1
    payload = base64.b64encode(raw).decode("ascii")
    _writer.write(_request + json.dumps([kind, payload]).encode("ascii") + b"\\n")
    _writer.flush()
    reply = json.loads(_reader.readline())
    if reply[0] == "error":
        raise OracleError(reply[1], reply[2])
    if reply[0] == "bool":
        return reply[1]
    return base64.b64decode(reply[1], validate=True).decode("utf-8")

def run_reference(stdin):
    return _ask("reference", stdin)

def run_submission(stdin):
    return _ask("submission", stdin)

def agrees(stdin):
    return _ask("compare", stdin)

''' + SANDBOX_HELPER + '''
generator_globals = {"__name__": "__main__", "__file__": "<generator>",
                     "run_reference": run_reference, "run_submission": run_submission,
                     "agrees": agrees, "select_case": select_case, "select_seeded": select_seeded,
                     "OracleError": OracleError}
try:
    exec(compile(_source, "<generator>", "exec"), generator_globals)
except OracleError as exc:
    _writer.write(_error + json.dumps([str(exc.kind)[:80], str(exc.detail)[:600]]).encode("ascii") + b"\\n")
    _writer.flush()
    raise SystemExit(1)
'''


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise OracleError("timeout", "generator exceeded the wall-clock limit")
    return remaining


def _reply(stream, message, deadline):
    frame = memoryview(json.dumps(message, separators=(",", ":")).encode("ascii") + b"\n")
    while frame:
        if not select.select([], [stream], [], _remaining(deadline))[1]:
            raise OracleError("timeout", "generator did not read its oracle reply")
        try:
            written = os.write(stream.fileno(), frame[:65536])
        except BlockingIOError:
            continue
        except BrokenPipeError as exc:
            raise OracleError("oracle_protocol", "generator exited before reading its reply") from exc
        frame = frame[written:]


def _callback_reply(callback, kind, data, deadline):
    # A caller-supplied callback should also bound its own work. A blocked
    # callback cannot keep the generator or its supervising thread alive.
    box = queue.Queue(maxsize=1)
    def evaluate():
        try:
            value = callback(kind, data)
            if kind == "compare" and isinstance(value, bool):
                box.put((["bool", value], 0))
            elif isinstance(value, str) and kind != "compare":
                raw = value.encode("utf-8")
                if len(raw) > _MAX_BYTES:
                    raise OracleError("oracle_size", "callback output exceeds the byte limit")
                box.put((["text", base64.b64encode(raw).decode("ascii")], len(raw)))
            else:
                raise TypeError("expected bool for compare or str for program output")
        except OracleError as exc:
            box.put((["error", str(exc.kind)[:80], str(exc.detail)[:600]], 0))
        except BaseException as exc:
            # Unexpected trusted-side errors may contain private environment details.
            box.put(OracleError("callback_error", type(exc).__name__))
    threading.Thread(target=evaluate, daemon=True).start()
    try:
        result = box.get(timeout=_remaining(deadline))
    except queue.Empty as exc:
        raise OracleError("timeout", "oracle callback exceeded the wall-clock limit") from exc
    if isinstance(result, OracleError):
        raise result
    return result


def _exchange(proc, callback, max_queries, deadline, calls):
    ready = False
    remainder = bytearray()
    diagnostics = bytearray()
    traffic = 0
    failure = None
    while True:
        stream = proc.stderr
        if not select.select([stream], [], [], _remaining(deadline))[0]:
            raise OracleError("timeout", "generator exceeded the wall-clock limit")
        chunk = os.read(stream.fileno(), 65536)
        if not chunk:
            break
        remainder.extend(chunk)
        while b"\n" in remainder:
            end = remainder.index(b"\n")
            line = bytes(remainder[:end])
            del remainder[:end + 1]
            if not ready and line + b"\n" == sandbox._READY:
                ready = True
                continue
            if ready and line.startswith(_REQUEST):
                if len(line) > _MAX_FRAME:
                    raise OracleError("oracle_size", "oracle request frame is too large")
                if sum(calls.values()) >= max_queries:
                    raise OracleError("query_limit", "oracle query budget exhausted")
                try:
                    kind, text = json.loads(line[len(_REQUEST):])
                    if kind not in ("reference", "submission", "compare") or not isinstance(text, str):
                        raise ValueError
                    raw = base64.b64decode(text, validate=True)
                    data = raw.decode("utf-8")
                except (ValueError, TypeError, RecursionError) as exc:
                    raise OracleError("oracle_protocol", "invalid oracle request frame") from exc
                if len(raw) > _MAX_BYTES:
                    raise OracleError("invalid_input", "")
                traffic += len(raw)
                if traffic > _MAX_TRAFFIC:
                    raise OracleError("oracle_size", "aggregate oracle traffic limit reached")
                calls[kind] += 1
                reply, size = _callback_reply(callback, kind, data, deadline)
                traffic += size
                if traffic > _MAX_TRAFFIC:
                    raise OracleError("oracle_size", "aggregate oracle traffic limit reached")
                _reply(proc.stdin, reply, deadline)
            elif ready and line.startswith(_ERROR):
                try:
                    kind, detail = json.loads(line[len(_ERROR):])
                    if not isinstance(kind, str) or not isinstance(detail, str):
                        raise ValueError
                except (ValueError, TypeError, RecursionError) as exc:
                    raise OracleError("oracle_protocol", "invalid generator error frame") from exc
                failure = OracleError(kind[:80], detail[:600])
            else:
                diagnostics.extend(line + b"\n")
                if len(diagnostics) > _MAX_DIAGNOSTICS:
                    raise OracleError("diagnostics", "generator stderr exceeds the diagnostic limit")
        if len(remainder) > _MAX_FRAME:
            raise OracleError("oracle_size", "unterminated stderr frame exceeds the byte limit")
    diagnostics.extend(remainder[:_MAX_DIAGNOSTICS])
    if not ready:
        raise OracleError("isolation", "sandbox failed to initialize: " + diagnostics.decode(errors="replace")[:350])
    if failure is not None:
        raise failure
    return diagnostics.decode(errors="replace")[-1400:]


def run_with_oracles(source, workdir, callback, max_queries=64, *, wall_seconds=None):
    """Execute a generator with run_reference, run_submission and agrees.

    callback(kind, stdin) returns text for reference/submission, bool for compare,
    or raises OracleError(kind, detail) to report an error to the generator.
    Each request counts once; the caller budgets individual program executions.
    Limits are 8 CPU seconds, 120 wall seconds, 512 MiB memory, 8 MiB per
    input/output, and 64 MiB aggregate oracle payload.
    """
    if type(max_queries) is not int or not 0 <= max_queries <= 1024:
        raise ValueError("max_queries must be an integer in 0..1024")
    if wall_seconds is None:
        wall_seconds = _WALL
    if type(wall_seconds) is not int or not 1 <= wall_seconds <= 300:
        raise ValueError("wall_seconds must be an integer in 1..300")
    calls = Counter()
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    manager_env = {key: os.environ[key] for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME") if key in os.environ}
    manager_env.update(LC_ALL="C", PATH="/usr/bin")
    unit = "countertests-oracle-" + uuid.uuid4().hex + ".service"
    deadline = time.monotonic() + wall_seconds
    with tempfile.TemporaryDirectory(dir=workdir) as name:
        folder = Path(name).resolve()
        program = folder / "generator.py"
        program.write_text(f"_source = {source!r}\n_max_queries = {max_queries}\n"
                           f"_max_bytes = {_MAX_BYTES}\n_request = {_REQUEST!r}\n_error = {_ERROR!r}\n" + _WRAPPER)
        # stdout is the generator's literal test. Only the parent can open the
        # output file; the sandboxed process receives the already-open file descriptor.
        output = folder / "stdout"
        cmd = ["/usr/bin/systemd-run", "--user", "--pipe", "--wait", "--quiet", "--collect",
               "--unit=" + unit, "--service-type=exec", "--working-directory=" + str(folder),
               "-p", "NoNewPrivileges=yes", "-p", "UMask=0077", "-p", "TasksMax=2",
               "-p", "KillMode=control-group", "-p", "MemoryMax=512M", "-p", "MemorySwapMax=0",
               "-p", "OOMPolicy=kill", "-p", f"RuntimeMaxSec={wall_seconds}", "-p", "TimeoutStopSec=200ms",
               sandbox._PYTHON, "-I", "-S", str(sandbox._HELPER), "python", str(_CPU),
               "512", str(_MAX_BYTES), sandbox._PYTHON, "-I", "-B", "-S", str(program)]
        try:
            with output.open("wb") as dst, subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=dst, stderr=subprocess.PIPE, bufsize=0, env=manager_env
            ) as proc:
                try:
                    os.set_blocking(proc.stdin.fileno(), False)
                    diagnostics = _exchange(proc, callback, max_queries, deadline, calls)
                    proc.wait(timeout=_remaining(deadline))
                finally:
                    if proc.poll() is None:
                        # --pipe normally follows the service lifetime; explicitly
                        # stop the named unit when the broker rejects a frame.
                        try:
                            subprocess.run(["/usr/bin/systemctl", "--user", "stop", unit],
                                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                           env=manager_env, timeout=3, check=False)
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                    proc.stdin.close()
                    proc.stderr.close()
                if output.stat().st_size > _MAX_BYTES:
                    raise OracleError("output", "generator stdout exceeds the byte limit")
                if proc.returncode:
                    raise OracleError("generator_runtime", diagnostics or f"generator exited with status {proc.returncode}")
            try:
                result = output.read_bytes().decode("utf-8")
            except UnicodeDecodeError as exc:
                raise OracleError("output", "generator stdout is not UTF-8") from exc
            return OracleRun(result, sum(calls.values()), dict(calls))
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise OracleError("isolation", str(exc)[:350], queries=sum(calls.values()), calls=calls) from exc
        except OracleError as exc:
            exc.queries, exc.calls = sum(calls.values()), dict(calls)
            raise

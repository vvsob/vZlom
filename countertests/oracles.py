"""Read-only calls to the two programs for the current competitive programming problem."""
from collections import Counter
from hashlib import sha256

from . import checks, sandbox
from .oracle_sandbox import OracleError


class ProgramPair:
    def __init__(self, task, pid, max_runs=64, on_accept=None):
        self.task = task
        self.submission = task.submissions[pid]
        self.on_accept = on_accept
        self.max_runs = max_runs
        self.runs = Counter()
        self.calls = Counter()
        self.inputs = set()
        self.disagreements = set()
        self.cache = {}
        self.cache_bytes = 0

    def _run(self, role, data, digest):
        cache_key = (role, digest)
        if cache_key in self.cache:
            return self.cache[cache_key]
        if sum(self.runs.values()) >= self.max_runs:
            raise OracleError("budget", "program run limit reached")
        if role == "submission" and isinstance(self.submission, dict):
            raise OracleError("submission_unavailable", "submission did not compile")
        program = self.task.reference if role == "reference" else self.submission
        self.runs[role] += 1
        try:
            output = self.task.run(program, data)
            error = None
        except sandbox.SandboxError as exc:
            if exc.kind == "isolation":
                raise
            output = ""
            error = exc.kind
        result = (output, error)
        size = len(output.encode())
        if self.cache_bytes + size <= 16 * 1024**2:
            self.cache[cache_key] = result
            self.cache_bytes += size
        return result

    def __call__(self, kind, data):
        if kind not in ("reference", "submission", "compare") or not isinstance(data, str):
            raise OracleError("request", "unknown operation or input type")
        raw = data.encode()
        if len(raw) > 8 * 1024**2:
            raise OracleError("invalid_input", "input exceeds the byte limit")
        digest = sha256(raw).hexdigest()
        self.calls[kind] += 1
        self.inputs.add(digest)
        try:
            ctx = checks.validate(self.task.number, data)
        except (ValueError, IndexError, checks.UnsupportedCheck):
            raise OracleError("invalid_input", "input does not pass the task checker") from None
        if kind != "compare":
            stdout, error = self._run(kind, data, digest)
            if error:
                raise OracleError(kind + "_" + error, "program did not return an answer")
            return stdout
        reference, error = self._run("reference", data, digest)
        if error:
            raise OracleError("reference_error", "no usable reference answer")
        try:
            expected = checks.normalize(self.task.number, ctx, reference)
        except (ValueError, IndexError, checks.UnsupportedCheck):
            raise OracleError("reference_error", "invalid reference answer") from None
        submitted, error = self._run("submission", data, digest)
        if error and error not in ("timeout", "memory", "runtime"):
            raise OracleError("submission_" + error, "submission did not return a comparable answer")
        if error:
            matches = False
        else:
            try:
                matches = checks.normalize(self.task.number, ctx, submitted) == expected
            except (ValueError, IndexError):
                matches = False
        if not matches:
            self.disagreements.add(digest)
        elif self.on_accept is not None:
            self.on_accept(digest)
        return matches

    def summary(self):
        return dict(calls=dict(self.calls), runs=dict(self.runs), distinct_inputs=len(self.inputs),
                    disagreements=len(self.disagreements), max_runs=self.max_runs)

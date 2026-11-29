"""Linux dev-runner for single-process C++ and Python submissions."""

from dataclasses import dataclass
import hashlib
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile


_HELPER = Path(__file__).resolve().with_name("sandbox_exec.py")
_PYTHON = "/usr/bin/python3"
_OUTPUT = 8 * 1024**2
_READY = b"dev-sandbox-ready\n"


class SandboxError(RuntimeError):
    def __init__(self, kind, detail):
        self.kind = kind
        super().__init__(f"{kind}: {detail}")


@dataclass(frozen=True)
class Program:
    path: Path
    mode: str


def _service_usage(report):
    """Read systemd's rounded service accounting, separate from the program's stderr."""
    usage = {}
    cpu = re.search(r"^CPU time consumed: (.+)$", report, re.M)
    if cpu:
        units = {"min": 60, "s": 1, "ms": .001, "us": .000001, "μs": .000001}
        parts = re.findall(r"([\d.]+)(min|ms|us|μs|s)", cpu[1])
        if parts and "".join(n + u for n, u in parts) == cpu[1].replace(" ", ""):
            usage["cpu_seconds"] = round(sum(float(n) * units[u] for n, u in parts), 6)
    peak = re.search(r"^Memory peak: ([\d.]+)([BKMG])$", report, re.M)
    if peak:
        usage["memory_peak_bytes"] = round(float(peak[1]) * 1024 ** "BKMG".index(peak[2]))
    return usage


def _invoke(mode, command, data, cwd, seconds, memory_mb, file_limit, contest_limits=False, *, wall_seconds=None,
            usage=None):
    if not math.isfinite(seconds) or seconds <= 0 or memory_mb <= 0:
        raise ValueError("positive finite resource limits required")
    # The compiler starts subprocesses; the service accounts for and reaps its entire tree.
    # The execution filter forbids process creation for the compiled and Python programs.
    with tempfile.TemporaryDirectory(prefix="dev-stdio-") as stream_dir:
        streams = Path(stream_dir)
        input_file, output_file, error_file = (streams / name for name in ("stdin", "stdout", "stderr"))
        input_file.write_bytes(data)
        # Capture systemd's unit result separately from the program's untrusted output.
        if wall_seconds is None:
            wall_seconds = max(5, seconds * 3 + 1) if contest_limits else seconds
        helper_mode = "contest-" + mode if contest_limits else mode
        arguments = [
            "/usr/bin/systemd-run", "--user", "--wait", "--collect",
            *(["-p", "CPUAccounting=yes", "-p", "MemoryAccounting=yes"] if usage is not None else []),
            "--service-type=exec", "--working-directory=" + str(cwd),
            "-p", "StandardInput=file:" + str(input_file),
            "-p", "StandardOutput=file:" + str(output_file),
            "-p", "StandardError=file:" + str(error_file),
            "-p", f"TasksMax={16 if mode == 'compile' else 2}",
            "-p", f"MemoryMax={int(memory_mb)}M", "-p", "MemorySwapMax=0",
            "-p", f"RuntimeMaxSec={wall_seconds:.3f}s", "-p", "TimeoutStopSec=200ms",
            "-p", "KillMode=control-group", "-p", "NoNewPrivileges=yes",
            "-p", "OOMPolicy=kill", "-p", "UMask=0077",
            _PYTHON, "-I", "-S", str(_HELPER), helper_mode, str(seconds), str(memory_mb),
            str(file_limit), *map(str, command),
        ]
        manager_env = {key: os.environ[key] for key in
                       ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME") if key in os.environ}
        manager_env.update({"LC_ALL": "C", "PATH": "/usr/bin"})
        try:
            result = subprocess.run(arguments, capture_output=True, env=manager_env,
                                    timeout=wall_seconds + 5, close_fds=True)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SandboxError("isolation", str(exc)) from exc
        manager_report = result.stderr.decode(errors="replace")
        if usage is not None:
            usage.update(_service_usage(manager_report))
        if not error_file.is_file() or not output_file.is_file():
            raise SandboxError("isolation", manager_report[:1000])
        with error_file.open("rb") as errors:
            diagnostics = errors.read(4096)
        if not diagnostics.startswith(_READY) or (result.returncode == 125 and b"dev-sandbox-setup:" in diagnostics):
            raise SandboxError("isolation", diagnostics.decode(errors="replace").strip()[:1000] or manager_report[:1000])
        output_size = output_file.stat().st_size
        output_limit = _OUTPUT if mode == "compile" else file_limit
        if (output_size > output_limit or (mode != "compile" and error_file.stat().st_size > file_limit)
                or "code=killed/status=XFSZ" in manager_report):
            raise SandboxError("output", "output exceeded byte limit")
        if result.returncode:
            detail = diagnostics[len(_READY):].decode(errors="replace").strip()[:1000]
            if mode == "compile":
                raise SandboxError("compile", detail or manager_report[:1000])
            if "Finished with result: timeout" in manager_report:
                raise SandboxError("wall_time" if contest_limits else "timeout", "wall-clock limit reached")
            if re.search(r"code=(?:killed|dumped)/status=(?:XCPU|PROF)\b", manager_report):
                raise SandboxError("timeout", f"exceeded {seconds:g}s")
            if ("Finished with result: oom-kill" in manager_report or
                    (not contest_limits and ("std::bad_alloc" in detail or "MemoryError" in detail))):
                raise SandboxError("memory", "allocation failed")
            raise SandboxError("runtime", detail or manager_report[:1000])
        try:
            return output_file.read_bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise SandboxError("runtime", "output is not UTF-8") from exc


def _language(language):
    name = language.lower()
    if "python" in name or "pypy" in name:
        return "python", ""
    if "c++" in name or "g++" in name or "cpp" in name:
        match = re.search(r"(?:c\+\+|g\+\+|cpp)\s*(98|03|11|14|17|20|23)", name)
        standard = match.group(1) if match else "17"
        return "binary", "-std=gnu++" + standard
    raise SandboxError("compile", "unsupported language " + language)


def prepare(source: str, language: str, folder: Path) -> Program:
    mode, standard = _language(language)
    folder = Path(folder).resolve()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = hashlib.sha256(("sandbox-v2\0" + mode + standard + "\0" + source).encode()).hexdigest()
    destination = folder / (key + (".py" if mode == "python" else ".bin"))
    if destination.is_file():
        return Program(destination, mode)
    with tempfile.TemporaryDirectory(dir=folder) as name:
        cwd = Path(name)
        if mode == "python":
            artifact = cwd / "source.py"
            artifact.write_text(source, encoding="utf-8")
        else:
            (cwd / "source.cpp").write_text(source, encoding="utf-8")
            artifact = cwd / "program"
            _invoke("compile", ["/usr/bin/g++", standard, "-O2", "-DONLINE_JUDGE", "-pipe", "source.cpp", "-o", "program"],
                    b"", cwd, 35.0, 768, 32 * 1024**2)
            if not stat.S_ISREG(artifact.lstat().st_mode):
                raise SandboxError("compile", "compiler did not produce a regular file")
            with artifact.open("rb") as executable:
                if executable.read(4) != b"\x7fELF":
                    raise SandboxError("compile", "expected an ELF executable")
            artifact.chmod(0o500)
        os.replace(artifact, destination)
    return Program(destination, mode)


def run(program: Program, stdin: str, seconds: float, memory_mb: int, *, contest_limits=False,
        python_site=False, output_limit=_OUTPUT, wall_seconds=None, usage=None) -> str:
    with tempfile.TemporaryDirectory(prefix="dev-run-") as directory:
        if program.mode == "python":
            flags = ["-I", "-B"]
            if not python_site:
                flags.append("-S")
            command = [_PYTHON, *flags, program.path]
        else:
            command = [program.path]
        return _invoke(program.mode, command, stdin.encode("utf-8"), Path(directory), seconds, memory_mb, output_limit,
                       contest_limits, wall_seconds=wall_seconds, usage=usage)

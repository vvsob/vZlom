"""Isolate and limit model-generated Python input producers."""

import resource
import runpy
import sys


def main():
    output_limit = int(sys.argv[2])
    memory_limit = 512 * 1024 * 1024
    limits = (
        (resource.RLIMIT_CPU, 10),
        (resource.RLIMIT_AS, memory_limit),
        (resource.RLIMIT_FSIZE, output_limit + 1),
        (resource.RLIMIT_NOFILE, 32),
        (resource.RLIMIT_CORE, 0),
    )
    for kind, limit in limits:
        _, hard_limit = resource.getrlimit(kind)
        cap = limit if hard_limit == resource.RLIM_INFINITY else min(limit, hard_limit)
        try:
            resource.setrlimit(kind, (cap, cap))
        except ValueError:
            if kind != resource.RLIMIT_AS:
                raise
            # macOS rejects RLIMIT_AS; the parent monitors resident memory.
    runpy.run_path(sys.argv[1], run_name="__main__")


def execute_linux(source_path, output_limit, wall_seconds):
    import os
    from pathlib import Path
    import shutil
    import subprocess
    from tempfile import TemporaryDirectory
    from uuid import uuid4

    manager = shutil.which("systemd-run")
    bubblewrap = shutil.which("bwrap")
    if not manager or not bubblewrap:
        raise RuntimeError("Generator isolation on Linux requires user systemd and bubblewrap (bwrap)")
    environment = {key: os.environ[key] for key in
                   ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME") if key in os.environ}
    environment.update(LC_ALL="C", PATH="/usr/bin:/bin")
    unit = "countertests-generator-" + uuid4().hex
    command = [
        manager, "--user", "--pipe", "--wait", "--quiet", "--collect", "--unit=" + unit,
        "--service-type=exec", "-p", "NoNewPrivileges=yes", "-p", "TasksMax=8",
        "-p", "KillMode=control-group", "-p", "MemoryMax=512M", "-p", "MemorySwapMax=0",
        "-p", "OOMPolicy=kill", "-p", f"RuntimeMaxSec={wall_seconds}s", "-p", "TimeoutStopSec=200ms",
        bubblewrap, "--unshare-all", "--new-session", "--die-with-parent", "--clearenv",
        "--setenv", "LC_ALL", "C", "--ro-bind", "/usr/bin/python3", "/usr/bin/python3",
        "--ro-bind", "/usr/lib", "/usr/lib", "--ro-bind", "/lib", "/lib",
        "--ro-bind-try", "/lib64", "/lib64", "--dev", "/dev",
        "--ro-bind", str(Path(__file__).resolve()), "/runner.py",
        "--ro-bind", str(source_path), "/generator.py",
        "--dir", "/tmp", "--chdir", "/tmp", "--remount-ro", "/",
        "--", "/usr/bin/python3", "-I", "-S", "-B", "/runner.py", "/generator.py", str(output_limit),
    ]
    with TemporaryDirectory(prefix="vzlom-generator-") as scratch:
        stdout, stderr = Path(scratch) / "stdout", Path(scratch) / "stderr"
        with stdout.open("wb") as output, stderr.open("w+b") as errors:
            try:
                result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=output,
                                        stderr=errors, timeout=wall_seconds + 5, env=environment)
            except subprocess.TimeoutExpired:
                subprocess.run(["/usr/bin/systemctl", "--user", "stop", unit], env=environment,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
                return "", "generator exceeded wall-time limit"
            if stdout.stat().st_size > output_limit:
                return "", "generator output exceeded the byte limit"
            if result.returncode:
                errors.seek(max(0, stderr.stat().st_size - 500))
                detail = errors.read().decode(errors="replace").strip()
                return "", f"generator exited {result.returncode}: {detail}"
        try:
            return stdout.read_bytes().decode("utf-8"), ""
        except UnicodeDecodeError:
            return "", "generator output is not UTF-8"


if __name__ == "__main__":
    main()

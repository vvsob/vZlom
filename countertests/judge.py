"""Judge generated inputs against the reference and every submission for a task."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import checks, sandbox
from .common import digest, read, write_json


SUCCESS = {"WA", "TL", "ML"}
SUBMISSION_ID = re.compile(r"([1-9][0-9]*)-([1-9][0-9]*)")
LIMITS = re.compile(r"этапа:\s*([\d.,]+)\s+секунд\w*\s+CPU,\s*(\d+)\s+МиБ", re.I)
SAMPLE = re.compile(
    r"\*\*Ввод\*\*\s*```[^\n]*\n(.*?)\n```\s*\*\*Вывод\*\*\s*```[^\n]*\n(.*?)\n```", re.S
)
LANGUAGES = {".py": "Python 3", ".cpp": "C++17"}


def id_key(pid):
    return tuple(map(int, pid.split("-")))



@dataclass
class Task:
    number: int
    seconds: float
    memory: int
    reference: sandbox.Program
    submissions: dict

    def run(self, program, data):
        return sandbox.run(program, data, self.seconds, self.memory, contest_limits=True, python_site=True)


def error_detail(exc):
    if isinstance(exc, sandbox.SandboxError) and exc.kind == "isolation":
        raise exc
    return str(exc)[:650]


def load_task(archive, number, origins, cache):
    if number not in range(1, 11):
        raise checks.UnsupportedCheck(f"no checker for task {number}")
    entries = {}
    for name in archive.namelist():
        match = re.fullmatch(rf"{number}/({number}-(?:correct|[1-9][0-9]*))(\.[^/]+)", name)
        if match:
            pid, suffix = match.groups()
            if suffix not in LANGUAGES:
                raise checks.UnsupportedCheck(f"unsupported source language for {name}")
            if pid in entries:
                raise ValueError(f"duplicate source for {pid}")
            entries[pid] = name
    reference_id = f"{number}-correct"
    if reference_id not in entries or not set(origins).issubset(entries):
        raise ValueError(f"archive lacks a requested submission or the reference for task {number}")
    statement = archive.read(f"{number}/statement.md").decode().replace("\r\n", "\n")
    limits = LIMITS.search(statement)
    if not limits:
        raise checks.UnsupportedCheck("unsupported time or memory limit format")

    def prepare(pid):
        name = entries[pid]
        return sandbox.prepare(archive.read(name).decode(), LANGUAGES[Path(name).suffix], cache)

    task = Task(number, float(limits[1].replace(",", ".")), int(limits[2]), prepare(reference_id), {})
    samples = SAMPLE.findall(statement)
    if not samples:
        raise checks.UnsupportedCheck("no recognized statement samples")
    for sample, answer in samples:
        data = sample + "\n"
        ctx = checks.validate(number, data)
        actual = task.run(task.reference, data)
        if checks.normalize(number, ctx, actual) != checks.normalize(number, ctx, answer):
            raise ValueError(f"reference does not pass a published sample of task {number}")
    for pid in entries:
        if pid == reference_id:
            continue
        try:
            task.submissions[pid] = prepare(pid)
        except sandbox.SandboxError as exc:
            task.submissions[pid] = {"status": "submission_" + exc.kind, "detail": error_detail(exc)}
    return task


def run_target(task, program, data, context, expected):
    try:
        output = task.run(program, data)
    except sandbox.SandboxError as exc:
        status = {"timeout": "TL", "memory": "ML"}.get(exc.kind, "runtime_" + exc.kind)
        return {"status": status, "detail": error_detail(exc)}
    try:
        correct = checks.normalize(task.number, context, output) == expected
    except ValueError:
        correct = False
    return {"status": "AC" if correct else "WA", "output": output[:350]}


def compare(task, data):
    try:
        ctx = checks.validate(task.number, data)
    except ValueError as exc:
        return {"status": "invalid_input", "detail": str(exc)}
    except checks.UnsupportedCheck as exc:
        return {"status": "outside_checker", "detail": str(exc)}
    try:
        output = task.run(task.reference, data)
        expected = checks.normalize(task.number, ctx, output)
    except (ValueError, sandbox.SandboxError) as exc:
        return {"status": "reference_error", "detail": error_detail(exc)}
    results = {}
    for pid, program in task.submissions.items():
        if isinstance(program, dict):
            results[pid] = program
            continue
        result = run_target(task, program, data, ctx, expected)
        if result["status"] in SUCCESS:
            repeated = run_target(task, program, data, ctx, expected)
            result["confirmed_runs"] = 2 if repeated["status"] == result["status"] else 1
            if repeated["status"] != result["status"]:
                result["first_status"] = result["status"]
                result.update(status="inconsistent", repeat_status=repeated["status"])
        results[pid] = result
    return {"status": "judged", "reference": output[:350], "against": results}


def score_origin(folder, task, cache, use_oracles=False):
    reply = folder / "code" / "response.json"
    code = read(reply)["code"] if reply.is_file() else ""
    if not isinstance(code, str):
        raise ValueError(f"expected a Python source string in {reply}")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "verdict.json").unlink(missing_ok=True)
    (folder / "generator.py").write_text(code, encoding="utf-8")
    input_path = folder / "input.txt"
    input_path.unlink(missing_ok=True)
    result = {"status": "no_code" if reply.is_file() else "no_response", "against": {}}
    if code and use_oracles and isinstance(task, dict):
        result.update(task)
    elif code:
        from .oracle_sandbox import OracleError, run_with_oracles
        from .oracles import ProgramPair
        pair = ProgramPair(task, folder.name) if use_oracles else None
        try:
            if pair is None:
                generator = sandbox.prepare(code, "Python 3", cache)
                data = sandbox.run(generator, "", 8, 512)
            else:
                result_run = run_with_oracles(code, cache, pair, max_queries=64)
                data = result_run.output
        except (sandbox.SandboxError, OracleError) as exc:
            status = exc.kind if exc.kind.startswith("generator_") else "generator_" + exc.kind
            result.update(status=status, detail=error_detail(exc))
        else:
            raw = data.encode()
            input_path.write_bytes(raw)
            result.update(input_sha256=sha256(raw).hexdigest(), bytes=len(raw), preview=data[:220])
            result.update(task if isinstance(task, dict) else compare(task, data))
        if pair is not None:
            result["oracles"] = pair.summary()
            result["oracles"]["printed_known_disagreement"] = result.get("input_sha256") in pair.disagreements
    write_json(folder / "verdict.json", result)
    return result


def score(archive: Path, run_dir: Path, jobs: int = 2):
    """Verify one generated input per selected origin. Return and persist coverage."""
    archive, run_dir = Path(archive), Path(run_dir)
    protocol = read(run_dir / "protocol.json")
    if digest(archive) != protocol["archive_sha256"]:
        raise ValueError("archive digest differs from the run protocol")
    ids = protocol["ids"]
    if jobs < 1 or not isinstance(ids, list) or not ids:
        raise ValueError("positive jobs and a nonempty origin selection are required")
    if not all(isinstance(pid, str) and SUBMISSION_ID.fullmatch(pid) for pid in ids) or len(set(ids)) != len(ids):
        raise ValueError("malformed or duplicated submission identifier")
    groups = defaultdict(list)
    for pid in ids:
        groups[id_key(pid)[0]].append(pid)
    (run_dir / "metrics.json").unlink(missing_ok=True)
    with TemporaryDirectory(prefix="countertests-judge-") as work:
        cache = Path(work)

        def score_group(group):
            number, origins = group
            with ZipFile(archive) as source:
                try:
                    task = load_task(source, number, origins, cache / "programs")
                except checks.UnsupportedCheck as exc:
                    task = {"status": "outside_checker", "detail": str(exc)}
                except sandbox.SandboxError as exc:
                    task = {"status": "reference_error", "detail": error_detail(exc)}
            return {pid: score_origin(run_dir / pid, task, cache / "generators", protocol.get("strategy") in ("oracle", "oracle-slots", "oracle-loop")) for pid in origins}

        rows = {}
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for group_rows in pool.map(score_group, groups.items()):
                rows.update(group_rows)

    own_status = {pid: row["against"].get(pid, {}).get("status", row["status"]) for pid, row in rows.items()}
    # Stable length-first ordering selects a single, reproducible witness per submission.
    witnesses = {}
    for origin in sorted(rows, key=lambda pid: (rows[pid].get("bytes", 0), id_key(pid))):
        for target, result in rows[origin]["against"].items():
            if result["status"] in SUCCESS:
                witnesses.setdefault(target, origin)
    confirmed = run_dir / "confirmed"
    confirmed.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=confirmed) as staging:
        for target, origin in witnesses.items():
            data = (run_dir / origin / "input.txt").read_bytes()
            if sha256(data).hexdigest() != rows[origin]["input_sha256"]:
                raise ValueError(f"input changed during judging for {origin}")
            name = target + ".in"
            staged = Path(staging) / name
            staged.write_bytes(data)
            staged.replace(confirmed / name)
        for stale in confirmed.glob("*.in"):
            if SUBMISSION_ID.fullmatch(stale.stem) and stale.stem not in witnesses:
                stale.unlink()
    metrics = {
        "own": sorted((pid for pid, status in own_status.items() if status in SUCCESS), key=id_key),
        "pooled": sorted(witnesses, key=id_key),
        "witnesses": witnesses,
        "own_status": dict(Counter(own_status.values())),
    }
    write_json(run_dir / "metrics.json", metrics)
    return metrics

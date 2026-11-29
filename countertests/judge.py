"""Judge generated inputs against the reference and every submission for a task."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import checks, families, problems1_checks, sandbox
from .common import digest, read, read_protocol, write_json


SUCCESS = {"WA", "RE", "TL", "ML"}
SUBMISSION_ID = re.compile(r"([1-9][0-9]*)-([1-9][0-9]*)")
LIMITS = re.compile(r"(?:этапа|соревнования):\s*([\d.,]+)\s+секунд\w*\s+CPU,\s*(\d+)\s+МиБ", re.I)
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
    checker: object = checks
    normal_outputs_only: bool = False

    def run(self, program, data):
        return sandbox.run(program, data, self.seconds, self.memory, contest_limits=True, python_site=True)


def error_detail(exc):
    if isinstance(exc, sandbox.SandboxError) and exc.kind == "isolation":
        raise exc
    if getattr(exc, "kind", None) == "generator_runtime":
        return str(exc)[-1400:]
    return str(exc)[:650]


def prepare_task(archive, number, origins, cache, *, own_only=False, checker=None):
    """Compile the programs and select the checker used by generator oracles."""
    if checker is None and number not in range(1, 11):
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

    if checker is None:
        checker = problems1_checks if problems1_checks.TITLES.get(number) in statement.splitlines() else checks
    task = Task(number, float(limits[1].replace(",", ".")), int(limits[2]), prepare(reference_id), {}, checker)
    for pid in entries:
        if pid == reference_id or (own_only and pid not in origins):
            continue
        try:
            task.submissions[pid] = prepare(pid)
        except sandbox.SandboxError as exc:
            task.submissions[pid] = {"status": "submission_" + exc.kind, "detail": error_detail(exc)}
    return task



def load_task(archive, number, origins, cache, *, own_only=False):
    task = prepare_task(archive, number, origins, cache, own_only=own_only)
    statement = archive.read(f"{number}/statement.md").decode().replace("\r\n", "\n")
    samples = SAMPLE.findall(statement)
    if not samples:
        raise checks.UnsupportedCheck("no recognized statement samples")
    for sample, answer in samples:
        data = sample + "\n"
        ctx = task.checker.validate(number, data)
        actual = task.run(task.reference, data)
        if task.checker.normalize(number, ctx, actual) != task.checker.normalize(number, ctx, answer):
            raise ValueError(f"reference does not pass a published sample of task {number}")
    return task


def run_target(task, program, data, context, expected):
    try:
        output = task.run(program, data)
    except sandbox.SandboxError as exc:
        status = {"timeout": "TL", "memory": "ML", "runtime": "RE"}.get(exc.kind, "runtime_" + exc.kind)
        if status in {"TL", "ML", "RE"} and getattr(task, "normal_outputs_only", False) is True:
            return {"status": "no_answer"}
        return {"status": status, "detail": error_detail(exc)}
    try:
        correct = getattr(task, "checker", checks).matches(task.number, context, output, expected)
    except ValueError:
        correct = False
    return {"status": "AC" if correct else "WA", "output": output[:350]}


def compare(task, data, targets=None):
    try:
        ctx = getattr(task, "checker", checks).validate(task.number, data)
    except ValueError:
        return {"status": "invalid_input"}
    except checks.UnsupportedCheck:
        return {"status": "outside_checker"}
    try:
        output = task.run(task.reference, data)
        expected = getattr(task, "checker", checks).normalize(task.number, ctx, output)
    except (ValueError, sandbox.SandboxError) as exc:
        return {"status": "reference_error", "detail": error_detail(exc)}
    results = {}
    for pid, program in task.submissions.items():
        if targets is not None and pid not in targets:
            continue
        if isinstance(program, dict):
            results[pid] = program
            continue
        result = run_target(task, program, data, ctx, expected)
        if result["status"] in SUCCESS:
            required = 5 if result["status"] in {"TL", "ML"} else 2
            result["confirmed_runs"] = 1
            for _ in range(required - 1):
                repeated = run_target(task, program, data, ctx, expected)
                if repeated["status"] != result["status"]:
                    result["first_status"] = result["status"]
                    result.update(status="inconsistent", repeat_status=repeated["status"])
                    break
                result["confirmed_runs"] += 1
        results[pid] = result
    return {"status": "judged", "reference": output[:350], "against": results}


def score_origin(folder, task, cache, *, own_only=False, budget=None, strict=None, trace_hashes=False):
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
    if code and isinstance(task, dict):
        result.update(task)
    elif code:
        from .oracle_sandbox import OracleError, run_with_oracles
        from .oracles import ProgramPair
        budget = families.oracle_budget(budget)
        accepted = set()
        on_accept = None
        if strict or trace_hashes:
            def on_accept(h):
                if strict:
                    strict.record(folder.name, h, "AC", folder / "code/response.json")
                if trace_hashes:
                    accepted.add(h)
        pair = ProgramPair(task, folder.name, max_runs=budget["max_runs"], on_accept=on_accept,
                           checker=getattr(task, "checker", checks))
        try:
            result_run = run_with_oracles(code, cache, pair, max_queries=budget["max_queries"],
                                          wall_seconds=budget["wall_seconds"])
            data = result_run.output
        except (sandbox.SandboxError, OracleError) as exc:
            status = exc.kind if exc.kind.startswith("generator_") else "generator_" + exc.kind
            result.update(status=status, detail=error_detail(exc))
        else:
            raw = data.encode()
            input_path.write_bytes(raw)
            result.update(input_sha256=sha256(raw).hexdigest(), bytes=len(raw), preview=data[:220])
            result.update(compare(task, data, {folder.name} if own_only else None))
        result["oracles"] = pair.summary()
        if trace_hashes:
            result["oracles"].update(accepted_sha256=sorted(accepted),
                                     disagreement_sha256=sorted(pair.disagreements))
        if budget != families.DEFAULT_BUDGET:
            result["oracles"]["budget"] = budget
        result["oracles"]["printed_known_disagreement"] = result.get("input_sha256") in pair.disagreements
    write_json(folder / "verdict.json", result)
    return result


def score(archive: Path, run_dir: Path, jobs: int = 2, *, own_only=False, strict=None):
    """Verify one generated input per selected origin. Return and persist coverage."""
    archive, run_dir = Path(archive), Path(run_dir)
    protocol = read_protocol(run_dir)
    if digest(archive) != protocol["archive_sha256"]:
        raise ValueError("archive digest differs from the run protocol")
    ids = protocol["ids"]
    budget = families.oracle_budget(protocol.get("oracle_budget"))
    modes = protocol.get("adaptive_choices", {}) if protocol.get("policy") == "adaptive" else {}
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
                    task = load_task(source, number, origins, cache / "programs", own_only=own_only)
                    if protocol.get("normal_outputs_only"):
                        task.normal_outputs_only = True
                except checks.UnsupportedCheck as exc:
                    task = {"status": "outside_checker", "detail": str(exc)}
                except sandbox.SandboxError as exc:
                    task = {"status": "reference_error", "detail": error_detail(exc)}
            rows = {}
            for pid in origins:
                wide = modes.get(pid, {}).get("mode") == "wide"
                rows[pid] = score_origin(run_dir / pid, task, cache / "generators", own_only=own_only,
                                         budget=families.WIDE_BUDGET if wide else budget, strict=strict,
                                         trace_hashes=protocol.get("trace_probe_hashes", False))
            return rows

        rows = {}
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            for group_rows in pool.map(score_group, groups.items()):
                rows.update(group_rows)

    return save_metrics(run_dir, rows, pooled_complete=not own_only)


def save_metrics(run_dir, rows, *, pooled_complete=True):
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
        "pooled_complete": pooled_complete,
        "witnesses": witnesses,
        "own_status": dict(Counter(own_status.values())),
    }
    write_json(run_dir / "metrics.json", metrics)
    return metrics


def finish_transfers(archive, root, selected, target_ids, jobs, strict=None):
    """Score the selected, already checked input against remaining targets of its task."""
    targets = defaultdict(set)
    for pid in target_ids:
        targets[id_key(pid)[0]].add(pid)
    missing = defaultdict(dict)
    for pid, (folder, row) in selected.items():
        number = id_key(pid)[0]
        todo = targets[number] - row["against"].keys()
        if todo and row["status"] == "judged":
            missing[number][pid] = todo
    if missing:
        protocol_path = Path(root) / "protocol.json"
        output_only = protocol_path.exists() and read(protocol_path).get("normal_outputs_only", False)
        with TemporaryDirectory(prefix="countertests-transfer-") as tmp:
            def score_group(group):
                number, pending = group
                with ZipFile(archive) as source:
                    task = load_task(source, number, pending, Path(tmp))
                    if output_only:
                        task.normal_outputs_only = True
                for pid, siblings in pending.items():
                    folder, row = selected[pid]
                    raw = (folder / "input.txt").read_bytes()
                    if sha256(raw).hexdigest() != row["input_sha256"]:
                        raise ValueError(f"input changed after own check for {pid}")
                    result = compare(task, raw.decode(), siblings)
                    if result["status"] == "judged":
                        if strict:
                            for target, record in result["against"].items():
                                strict.observe(target, row["input_sha256"], record, folder / "verdict.json")
                        row["against"].update(result["against"])
                        write_json(folder / "verdict.json", row)
                    else:
                        raise ValueError(f"transfer replay failed for {pid}: {result['status']}")

            with ThreadPoolExecutor(max_workers=jobs) as pool:
                list(pool.map(score_group, missing.items()))
        touched = {selected[pid][0].parent for pending in missing.values() for pid in pending}
        for round_path in touched:
            round_ids = read(round_path / "protocol.json")["ids"]
            rows = {pid: read(round_path / pid / "verdict.json") for pid in round_ids}
            complete = all(row["status"] != "judged" or set(row["against"]) == targets[id_key(pid)[0]]
                           for pid, row in rows.items())
            save_metrics(round_path, rows, pooled_complete=complete)
    return save_metrics(root, {pid: row for pid, (_, row) in selected.items()})

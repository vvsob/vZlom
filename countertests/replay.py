"""Measure fixed, previously submitted inputs without running generators or contacting the judge."""
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import checks, common, judge, sandbox


def validation_history(branch, pid):
    rounds = {}
    for path in sorted(branch.glob(f"rounds/*/{pid}/candidate.json")):
        row = common.read(path)
        stats = row.get("oracles", {})
        number = int(path.parent.parent.name)
        valid = stats.get("distinct_valid", 0)
        rejected = not valid and (stats.get("invalid_inputs", 0) > 0 or row["status"] == "invalid_input")
        rounds[number] = dict(valid=valid, all_rejected=rejected)
    retries = [n + 1 for n in rounds if rounds[n]["all_rejected"] and n + 1 in rounds]
    return dict(attempts=len(rounds), first_valid_round=next((n for n in sorted(rounds) if rounds[n]["valid"]), None),
                all_rejected_rounds=sum(r["all_rejected"] for r in rounds.values()),
                retries_after_rejection=len(retries), recovered_next_round=sum(rounds[n]["valid"] > 0 for n in retries))


def measure(program, data, task):
    usage = {}
    status = "completed"
    if isinstance(program, dict):
        return {"status": program["status"]}
    try:
        sandbox.run(program, data, task.seconds, task.memory, contest_limits=True, python_site=True, usage=usage)
    except sandbox.SandboxError as error:
        if error.kind == "isolation":
            raise
        status = error.kind
    return dict(status=status, **usage)


def run(archive, source, root, ids, repeats):
    source = source.resolve(strict=True)
    protocol = common.read(source / "protocol.json")
    if common.digest(archive) != protocol["archive_sha256"]:
        raise ValueError("Archive differs from the recorded run")
    ids = protocol["ids"] if ids is None else ids
    if not ids or len(ids) != len(set(ids)) or set(ids) - set(protocol["ids"]):
        raise ValueError("Select unique IDs from the recorded run")
    if root.resolve() == source or repeats < 1:
        raise ValueError("Use a separate replay directory and a positive repeat count")
    inputs = {}
    for pid in ids:
        for policy in protocol["policies"]:
            branch = source / policy / pid
            for path in sorted(branch.glob(f"rounds/*/{pid}/platform.json")):
                digest = common.read(path)["sha256"]
                data_path = path.with_name("input.txt")
                if common.digest(data_path) != digest:
                    raise ValueError(f"Recorded input changed: {data_path}")
                inputs.setdefault(pid, {}).setdefault(digest, []).append(str(data_path.relative_to(source)))
    if not inputs:
        raise ValueError("The selected submissions have no recorded platform inputs")
    common.freeze(root / "protocol.json", dict(mode="fixed_input_replay", source=str(source),
                  archive_sha256=protocol["archive_sha256"], ids=ids, repeats=repeats, inputs=inputs))
    validation = {pid: {policy: validation_history(source / policy / pid, pid) for policy in protocol["policies"]}
                  for pid in ids}
    common.write_json(root / "validation.json", validation)
    summary = {}
    checker = checks.OutputTokens if protocol.get("version") == 2 else None
    with ZipFile(archive) as z, TemporaryDirectory(prefix="countertests-replay-") as cache:
        for pid, cases in inputs.items():
            task = judge.prepare_task(z, int(pid.split("-")[0]), [pid], Path(cache), own_only=True,
                                      checker=checker)
            summary[pid] = {"distinct_inputs": len(cases), "measurements": 0, "invalid_inputs": 0}
            for digest, paths in cases.items():
                output = root / pid / (digest + ".json")
                if output.exists():
                    row = common.read(output)
                else:
                    raw = (source / paths[0]).read_bytes()
                    if sha256(raw).hexdigest() != digest:
                        raise ValueError(f"Recorded input changed: {paths[0]}")
                    data = raw.decode("utf-8")
                    row = dict(sha256=digest, measurements=[])
                    try:
                        task.checker.validate(task.number, data)
                    except (ValueError, IndexError):
                        row["status"] = "invalid_input"
                    else:
                        for _ in range(repeats):
                            row["measurements"].append(dict(reference=measure(task.reference, data, task),
                                                            submission=measure(task.submissions[pid], data, task)))
                        row["status"] = "measured"
                    common.write_json(output, row)
                summary[pid]["measurements"] += 2 * len(row["measurements"])
                summary[pid]["invalid_inputs"] += row["status"] == "invalid_input"
    common.write_json(root / "metrics.json", summary)
    return summary

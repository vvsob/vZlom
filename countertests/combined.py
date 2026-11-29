"""Run two independent contest strategies with platform-only judging."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event, Lock

from . import common, online


ROUND_LIMIT = 10
STRATEGIES = {
    "resource12": (
        "Derive and produce a legal maximum-cardinality case under all aggregate bounds.",
        "Audit the previous input's grammar. On a valid case, vary the values to increase peak live memory.",
        "Target repeated work by varying two independent dimensions at their joint feasible extremes.",
        "Choose a different input shape and add inexpensive checks of its constraints to the generator.",
        "Choose a structurally different full-size family that exercises another expensive code path.",
        "Use the previous verdict to select an untested time or memory hypothesis.",
    ),
    "coverage16": (
        "Identify a concrete logical discrepancy and construct the smallest case that distinguishes it.",
        "Trace the entire stdin and inspect boundary conditions in the submitted algorithm.",
        "Vary equivalent representations, multiplicities, ordering, or ties to expose a hidden assumption.",
        "Choose a statement-derived invariant and construct a legal case on which the submission violates it.",
        "Target a feasible combination of independent boundary values that has not been tested.",
        "Construct a batch of distinct small instances when the grammar permits it.",
        "Propose the smallest mathematical correction to the submission and find a case where the two rules differ.",
        "Work backwards from a relation that separates the two rules and solve the constraints for a legal input.",
        "If the previous generator built a legal input, reuse its serialization and target a different mathematical condition.",
        "Choose a transformation whose effect on the expected answer is known, and construct the distinguishing case.",
    ),
}
MODES = {"resource12": "resource", "coverage16": "correctness"}


def run(archive, root, *, ids=None, rounds=ROUND_LIMIT, max_tokens=4096, workers=1, target=None):
    if not 1 <= rounds <= ROUND_LIMIT or max_tokens < 1 or workers < 1:
        raise ValueError(f"Expected 1–{ROUND_LIMIT} rounds and positive token and worker limits")
    items = common.load_inputs(archive)
    ids = list(items) if ids is None else ids
    if not ids or len(ids) != len(set(ids)) or set(ids) - items.keys():
        raise ValueError("Unknown or duplicate submission IDs")
    target = len(ids) if target is None else target
    if not 1 <= target <= len(ids):
        raise ValueError("Invalid target coverage")
    common.freeze(root / "protocol.json", {
        "version": 1, "policy": "combined", "judge": "platform", "policies": list(STRATEGIES),
        "archive_sha256": common.digest(archive), "ids": ids, "rounds": rounds,
        "model": online.MODEL, "server": online.SERVER, "max_tokens": max_tokens, "target": target,
    })
    token = online.credential()
    receipts = root / "first-confirmed"
    platform = root / "platform"
    winners = {pid: common.read(receipts / f"{pid}.json") for pid in ids
               if (receipts / f"{pid}.json").is_file()}
    for receipt in winners.values():
        if common.digest(root / receipt["input"]) != receipt["sha256"]:
            raise ValueError(f"Confirmed input changed: {receipt['input']}")
    last_submit = max(
        (common.read(path).get("submitted_at", 0) for path in platform.glob("*/*/submission.json")),
        default=0,
    )
    finished = {pid: Event() for pid in ids}
    for pid in winners:
        finished[pid].set()
    stop = Event()
    lock = Lock()

    def save_metrics():
        metrics = {"own": [pid for pid in ids if pid in winners], "total": len(ids),
                   "first_confirmed": winners}
        common.write_json(root / "metrics.json", metrics)
        return metrics

    def submit(pid, policy, index, folder, candidate):
        nonlocal last_submit
        input_path = folder / "input.txt"
        sha = common.digest(input_path)
        if sha != candidate["sha256"]:
            raise ValueError(f"Candidate input changed: {input_path}")
        with lock:
            if stop.is_set() or finished[pid].is_set():
                return None
            batch = platform / pid / sha
            receipt = online._upload_batch(batch, [pid], folder.parent, token, last_submit)
            last_submit = max(last_submit, receipt["submitted_at"])
            response = online._wait_verdict(batch, receipt, token)
            status = online._status(response.get("results", {}).get(pid))
            result = {"status": status, "submission_id": receipt["submission_id"], "sha256": sha,
                      "input_preview": input_path.read_text(encoding="utf-8")[:200]}
            print(f"{pid} {policy}, раунд {index}: {status}", flush=True)
            if "AC" in status.split(","):
                winner = {"policy": policy, "round": index, "input": str(input_path.relative_to(root)),
                          "sha256": sha, "submission_id": receipt["submission_id"], "status": status}
                common.write_json(receipts / f"{pid}.json", winner)
                winners[pid] = winner
                finished[pid].set()
                if len(winners) >= target:
                    stop.set()
                save_metrics()
            return result

    def search(pid, policy):
        previous = None
        strategy = STRATEGIES[policy]
        mode = MODES[policy]
        try:
            for index in range(1, rounds + 1):
                if stop.is_set() or finished[pid].is_set():
                    return
                folder = root / policy / pid / "rounds" / f"{index:02d}" / pid
                verdict = folder / "verdict.json"
                if verdict.is_file():
                    previous = common.read(verdict)
                    continue
                candidate_path = folder / "candidate.json"
                if not candidate_path.is_file():
                    instruction = strategy[(index - 1) % len(strategy)]
                    if policy == "coverage16" and index > 1:
                        instruction += " State the stdin fields in order and use a batch if the grammar permits it."
                    online._candidate(pid, items[pid], folder, max_tokens, token, previous, mode,
                                      strategy=instruction, code_attempts=1)
                candidate = common.read(candidate_path)
                if candidate["status"] == "ready":
                    previous = submit(pid, policy, index, folder, candidate)
                    if previous is None:
                        return
                else:
                    previous = {"status": candidate["status"], "detail": candidate["detail"]}
                previous["plan"] = common.read(folder / f"plan_{mode}" / "response.json")["content"][:1500]
                generator = folder / "generator.py"
                if generator.is_file():
                    previous["generator"] = generator.read_text(encoding="utf-8")[:2200]
                common.write_json(verdict, previous)
        except BaseException:
            stop.set()
            raise

    def search_pair(pid):
        if stop.is_set() or finished[pid].is_set():
            return
        with ThreadPoolExecutor(max_workers=len(STRATEGIES)) as executor:
            jobs = [executor.submit(search, pid, policy) for policy in STRATEGIES]
            for job in jobs:
                job.result()

    if len(winners) < target:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            list(executor.map(search_pair, ids))
    return save_metrics()

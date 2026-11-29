"""Race two independent local searches and retain the first confirmed input per ID."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
from zipfile import ZipFile

from . import adaptive, common, families, generation, judge, online, platform_batches, rounds
from .oracle_sandbox import OracleError, run_with_oracles
from .oracles import ProgramPair

POLICIES = ("resource12", "coverage16")
ROUND_LIMIT = 8


class SearchStopped(Exception):
    """The other policy confirmed this ID or the run reached its target."""


def build_candidate(folder, task, config, scratch):
    """Run only the model's generator and its bounded oracle calls."""
    source = common.read(folder / "code/response.json")["code"]
    (folder / "generator.py").write_text(source)
    candidate = dict(status="no_code", against={})
    if source:
        budget = families.oracle_budget(config.get("oracle_budget"))
        pair = ProgramPair(task, folder.name, checker=task.checker, max_runs=budget["max_runs"])
        try:
            data = run_with_oracles(source, scratch, pair, max_queries=budget["max_queries"],
                                    wall_seconds=budget["wall_seconds"]).output
        except OracleError as error:
            if error.kind == "isolation":
                raise
            candidate.update(status="generator_" + error.kind, detail=str(error)[:1000])
        else:
            if online._valid_input(data):
                raw = data.encode()
                (folder / "input.txt").write_bytes(raw)
                candidate.update(status="ready", bytes=len(raw), input_sha256=sha256(raw).hexdigest(),
                                 preview=data[:220])
            else:
                candidate["status"] = "invalid_input"
        candidate["oracles"] = pair.summary()
    common.write_json(folder / "candidate.json", candidate)
    return candidate


@dataclass
class Attempt:
    pid: str
    policy: str
    folder: Path
    index: int
    row: dict

    @property
    def key(self):
        return self.pid, self.row["input_sha256"]


def run_branch(archive, branch, protocol, items, limit, check_stop):
    pid, = protocol["ids"]
    policy = protocol["policy"]
    previous_by_lane = {}
    with TemporaryDirectory(prefix="countertests-oracles-") as scratch:
        scratch = Path(scratch)
        task = None
        for index in range(1, limit + 1):
            check_stop()
            folder = rounds.round_dir(branch, index)
            origin = folder / pid
            lane, _ = rounds.policy_at(policy, index)
            if (origin / "verdict.json").exists():
                previous_by_lane[lane] = folder
                if common.read(origin / "verdict.json").get("platform_status") == "AC":
                    return
                continue
            previous = previous_by_lane.get(lane)
            if policy == "resource12" and index > 1:
                previous = {pid: [rounds.round_dir(branch, index - 1) / pid]}
            config, contexts = rounds.round_setup(protocol, [pid], previous, index)
            if index > 1:
                last = rounds.round_dir(branch, index - 1) / pid
                prior = common.read(last / "verdict.json")
                if "platform_status" in prior:
                    contexts[pid]["platform_status"] = prior["platform_status"]
                if policy == "coverage16":
                    contexts[pid]["latest_execution"] = adaptive.latest_attempt_feedback(last, prior)
                    if index >= 7:
                        rounds.apply_math_portfolio(contexts[pid], index, last)
            common.freeze(folder / "protocol.json", config)
            context_file = folder / "generation-context.json"
            if context_file.is_file():
                contexts = common.read(context_file)
            else:
                common.freeze(context_file, contexts)
            generation.generate(archive, folder, [pid], protocol["max_tokens"], workers=1, retries=contexts,
                                items=items, verbatim_tail=policy == "coverage16" and index >= 7,
                                check_stop=check_stop)
            check_stop()
            if (origin / "candidate.json").exists():
                row = common.read(origin / "candidate.json")
            else:
                if task is None:
                    with ZipFile(archive) as z:
                        task = judge.prepare_task(z, int(pid.split("-")[0]), [pid], scratch / "bin", own_only=True)
                    task.normal_outputs_only = policy == "coverage16"
                row = build_candidate(origin, task, config, scratch / "generator")
            previous_by_lane[lane] = folder
            yield Attempt(pid, policy, origin, index, row)


def run(archive, root, *, ids, rounds_per_policy, max_tokens, workers, target, policies=POLICIES):
    protocol_path = root / "protocol.json"
    maximum = ROUND_LIMIT if policies == POLICIES else 12
    saved_limit = common.read(protocol_path).get("rounds_per_policy") if protocol_path.is_file() else None
    if policies == POLICIES and saved_limit == rounds_per_policy and rounds_per_policy in (9, 10):
        # Keep the saved protocol intact while limiting any further execution.
        maximum = 10
    active_rounds = min(rounds_per_policy, ROUND_LIMIT) if policies == POLICIES else rounds_per_policy
    if not 1 <= rounds_per_policy <= maximum or workers < 1 or max_tokens < 1:
        raise ValueError(f"Ожидается 1–{maximum} раундов на политику и положительные workers и max-tokens")
    items = common.load_inputs(archive)
    ids = list(items) if ids is None else ids
    if not ids or len(set(ids)) != len(ids) or set(ids) - items.keys():
        raise ValueError("Неизвестные или повторяющиеся идентификаторы посылок")
    selected = set(ids)
    ids = [pid for pid in items if pid in selected]
    target = len(ids) if target is None else target
    if not 1 <= target <= len(ids):
        raise ValueError("Цель выходит за пределы выбранных посылок")
    base = dict(archive_sha256=common.digest(archive), model=generation.MODEL,
                endpoint=generation.ENDPOINT, max_tokens=max_tokens)
    baseline_path = root / "platform" / "progress-at-start.json"
    if not (root / "protocol.json").exists() and not baseline_path.exists():
        common.freeze(baseline_path, platform_batches.team_progress())
    baseline = common.read(baseline_path)["results"] if baseline_path.is_file() else None
    common.freeze(root / "protocol.json", dict(base, version=1, policy="combined" if policies == POLICIES else "resource12", ids=ids, target=target,
                judge="platform", rounds_per_policy=rounds_per_policy, policies=list(policies), math_portfolio="coverage16" in policies))
    confirmed = root / "confirmed"
    confirmed.mkdir(exist_ok=True)
    receipts = root / "first-confirmed"
    winners = {}
    for pid in ids:
        path = receipts / (pid + ".json")
        if path.exists():
            receipt = common.read(path)
            if receipt["id"] != pid or common.digest(confirmed / (pid + ".in")) != receipt["sha256"]:
                raise ValueError(f"Повреждён подтверждённый вход {pid}")
            winners[pid] = receipt

    def save_metrics():
        own = [pid for pid in ids if pid in winners]
        metrics = dict(own=own, total=len(ids), first_confirmed={pid: winners[pid] for pid in own},
                       team_confirmed_at_start=(sorted(pid for pid, value in baseline.items()
                                                       if platform_batches.confirmed(value)) if baseline is not None else None))
        common.write_json(root / "metrics.json", metrics)
        return metrics

    batches = platform_batches.PlatformBatches(root)
    stopped = {pid: Event() for pid in ids}
    finished = Event()
    histories = {}

    def persist(item):
        common.write_json(item.folder / "verdict.json", item.row)
        branch = root / item.policy / item.pid
        if branch not in histories:
            histories[branch] = [
                dict(round=i, status=common.read(rounds.round_dir(branch, i) / item.pid / "verdict.json")["status"])
                for i in range(1, item.index)
            ]
        history = histories[branch]
        history.append(dict(round=item.index, status=item.row["status"]))
        common.write_json(branch / "rounds.json", history)

    def flush(ready):
        for group, existing in batches.groups(ready):
            group = {pid: item for pid, item in group.items() if pid not in winners}
            if not group or len(winners) >= target:
                continue
            for item in group.values():
                if common.digest(item.folder / "input.txt") != item.key[1]:
                    raise ValueError(f"Изменился вход для отправки {item.pid}")
            submission_id, results = batches.send(group, existing)
            for pid, item in group.items():
                status = results[pid]
                common.write_json(item.folder / "platform.json", dict(
                    status=status, sha256=item.key[1], submission_id=submission_id))
                item.row.update(status=status if status == "invalid_input" else "platform_" + status,
                                platform_status=status, submission_id=submission_id)
                if status == "AC":
                    staging = confirmed / (pid + ".tmp")
                    data = (item.folder / "input.txt").read_bytes()
                    if sha256(data).hexdigest() != item.key[1]:
                        raise ValueError(f"Изменился подтверждённый вход {pid}")
                    staging.write_bytes(data)
                    staging.replace(confirmed / (pid + ".in"))
                    receipt = dict(id=pid, policy=item.policy, round=item.index, status=status,
                                   sha256=item.key[1], submission_id=submission_id,
                                   confirmed_at=datetime.now(timezone.utc).isoformat())
                    common.write_json(receipts / (pid + ".json"), receipt)
                    winners[pid] = receipt
                    stopped[pid].set()
                    if len(winners) >= target:
                        finished.set()
                    save_metrics()
                persist(item)
                print(f"Платформа: {pid}, {item.policy}, раунд {item.index}: {status}", flush=True)
        ready.clear()

    def branch_for(pid, policy):
        def check_stop():
            if stopped[pid].is_set() or finished.is_set():
                raise SearchStopped
        branch = root / policy / pid
        protocol = dict(base, version=2, strategy=common.PROTOCOL, ids=[pid], target_ids=[pid],
                        policy=policy, retry_diagnostics=True, judge="platform")
        if policy == "coverage16":
            protocol.update(math_portfolio=True, batch_inputs_from_round=2, stdin_plan=True,
                            latest_attempt_feedback=True, normal_outputs_only=True)
        common.freeze(branch / "protocol.json", protocol)
        return run_branch(archive, branch, protocol, items, active_rounds, check_stop)

    save_metrics()
    branches = {(pid, policy): branch_for(pid, policy) for pid in ids if pid not in winners
                for policy in policies}
    try:
        with ThreadPoolExecutor(max_workers=max(1, len(branches))) as pool:
            try:
                for _ in range(active_rounds):
                    if len(winners) >= target:
                        break
                    pending = {pool.submit(next, branch, None): pid for (pid, _), branch in branches.items()
                               if pid not in winners}
                    ready = []
                    deadline = monotonic() + online.BATCH_INTERVAL
                    while pending:
                        timeout = max(0, deadline - monotonic()) if ready else None
                        done, _ = wait(pending, timeout=timeout, return_when=FIRST_COMPLETED)
                        for future in done:
                            pid = pending.pop(future)
                            if pid in winners or finished.is_set():
                                continue
                            try:
                                item = future.result()
                            except SearchStopped:
                                continue
                            if item is not None:
                                if item.row["status"] == "ready":
                                    ready.append(item)
                                else:
                                    persist(item)
                        # Flush early once unfinished work can only produce duplicate ZIP names.
                        possible = set(pending.values()) - winners.keys()
                        if ready and (monotonic() >= deadline or possible <= {item.pid for item in ready}):
                            flush(ready)
                            deadline = monotonic() + online.BATCH_INTERVAL
            finally:
                finished.set()
    finally:
        for branch in branches.values():
            branch.close()
    return save_metrics()

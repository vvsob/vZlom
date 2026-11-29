"""Race two independent local searches and retain the first confirmed input per ID."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from zipfile import ZipFile

from . import adaptive, common, families, generation, judge, online, rounds
from .oracle_sandbox import OracleError, run_with_oracles
from .oracles import ProgramPair

POLICIES = ("resource12", "coverage16")
ROUND_LIMIT = 10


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


def run_branch(archive, branch, protocol, items, limit, check_stop, submit):
    pid, = protocol["ids"]
    policy = protocol["policy"]
    previous_by_lane = {}
    history = []
    with TemporaryDirectory(prefix="countertests-oracles-") as scratch:
        scratch = Path(scratch)
        task = None
        for index in range(1, limit + 1):
            check_stop()
            folder = rounds.round_dir(branch, index)
            origin = folder / pid
            lane, _ = rounds.policy_at(policy, index)
            if (origin / "verdict.json").exists():
                row = common.read(origin / "verdict.json")
            else:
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
                common.freeze(folder / "generation-context.json", contexts)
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
                if row["status"] == "ready":
                    row.update(submit(origin, index, row))
                common.write_json(origin / "verdict.json", row)
            previous_by_lane[lane] = folder
            history.append(dict(round=index, status=row["status"]))
            common.write_json(branch / "rounds.json", history)
            if row.get("platform_status") == "AC":
                break


def run(archive, root, *, ids, rounds_per_policy, max_tokens, workers, target, policies=POLICIES):
    maximum = ROUND_LIMIT if policies == POLICIES else 12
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
        metrics = dict(own=own, total=len(ids), first_confirmed={pid: winners[pid] for pid in own})
        common.write_json(root / "metrics.json", metrics)
        return metrics

    lock = Lock()
    aborted = Event()
    uploads = root / "platform"
    upload_lock = Lock()
    last_submit = max((common.read(p).get("submitted_at", 0)
                       for p in uploads.glob("*/*/submission.json")), default=0)

    def search(pid, policy):
        def check_stop():
            with lock:
                if pid in winners or len(winners) >= target or aborted.is_set():
                    raise SearchStopped

        def record(folder, index, verdict, status, submission_id):
            with lock:
                if pid in winners or len(winners) >= target:
                    return
                data = (folder / "input.txt").read_bytes()
                digest = sha256(data).hexdigest()
                if digest != verdict["input_sha256"]:
                    raise ValueError(f"Изменился подтверждённый вход {pid}")
                receipt = dict(id=pid, policy=policy, round=index, status=status,
                               sha256=digest, submission_id=submission_id, confirmed_at=datetime.now(timezone.utc).isoformat())
                staging = confirmed / (pid + ".tmp")
                staging.write_bytes(data)
                staging.replace(confirmed / (pid + ".in"))
                common.write_json(receipts / (pid + ".json"), receipt)
                winners[pid] = receipt
                save_metrics()
                print(f"{pid}: {policy}, раунд {index}, {receipt['status']}", flush=True)

        def submit(folder, index, verdict):
            nonlocal last_submit
            digest = verdict["input_sha256"]
            if common.digest(folder / "input.txt") != digest:
                raise ValueError(f"Изменился вход для отправки {pid}")
            # One receipt per ID and exact input, shared by both policies and by retries.
            batch = uploads / pid / digest
            with upload_lock:
                check_stop()
                token = online.credential()
                receipt = online._upload_batch(batch, [pid], folder.parent, token, last_submit)
                last_submit = max(last_submit, receipt["submitted_at"])
                result = online._wait_verdict(batch, receipt, token)
                if pid not in result.get("results", {}):
                    raise RuntimeError(f"Платформа не вернула вердикт для {pid}")
                status = online._status(result["results"][pid])
                if status.lower() in {"invalid_test", "invalid_input"}:
                    status = "invalid_input"
                common.write_json(folder / "platform.json", dict(status=status, sha256=digest,
                                  submission_id=receipt["submission_id"]))
                print(f"Платформа: {pid}, {policy}, раунд {index}: {status}", flush=True)
                if status == "AC":
                    record(folder, index, verdict, status, receipt["submission_id"])
                return dict(status=status if status == "invalid_input" else "platform_" + status,
                            platform_status=status, submission_id=receipt["submission_id"])

        try:
            check_stop()
            branch = root / policy / pid
            protocol = dict(base, version=2, strategy=common.PROTOCOL, ids=[pid], target_ids=[pid],
                            policy=policy, retry_diagnostics=True, judge="platform")
            if policy == "coverage16":
                protocol.update(math_portfolio=True, batch_inputs_from_round=2, stdin_plan=True,
                                latest_attempt_feedback=True, normal_outputs_only=True)
            common.freeze(branch / "protocol.json", protocol)
            run_branch(archive, branch, protocol, items, rounds_per_policy, check_stop, submit)
        except SearchStopped:
            return
        except Exception:
            # An in-flight model request can fail after its peer has already won.
            with lock:
                if (pid in winners and winners[pid]["policy"] != policy) or (pid not in winners and len(winners) >= target):
                    return
                aborted.set()
            raise

    def search_pair(pid):
        with lock:
            if pid in winners or len(winners) >= target or aborted.is_set():
                return
        with ThreadPoolExecutor(max_workers=len(policies)) as pair:
            futures = [pair.submit(search, pid, policy) for policy in policies]
            for future in as_completed(futures):
                future.result()

    save_metrics()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(search_pair, pid) for pid in ids]
        try:
            for future in as_completed(futures):
                future.result()
        finally:
            aborted.set()
    return save_metrics()

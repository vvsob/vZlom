"""Generate countertests and use the contest platform as the only judge."""

import ast
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from .common import digest, freeze, load_inputs, read, write_json


SERVER = "https://hack-contest.hse-hack-club.ru"
MODEL = "Qwen/Qwen3-Coder-Next"
MAX_UPLOAD = 15 * 1024 * 1024
COOLDOWN = 30
BATCH_INTERVAL = 300
GENERATOR_SECONDS = 20
GENERATOR_MEMORY_KIB = 512 * 1024
STATUS_NAMES = {"HACKED": "AC", "NOT_HACKED": "WA"}
CODE_FORMAT = {"type": "json_schema", "json_schema": {
    "name": "python_generator", "strict": True,
    "schema": {"type": "object", "properties": {
        "python_lines": {"type": "array", "items": {"type": "string"}},
    }, "required": ["python_lines"], "additionalProperties": False},
}}
GENERATOR_PLAN_SUFFIX = (
    " Plan a Python 3 program that prints one complete input when run once with no stdin. "
    "The program constructs values algorithmically. It has no reference or submission oracle; "
    "only the contest platform evaluates its output. Keep the plan under 180 words."
)
PLAN_SYSTEM = (
    "Find a legal input that makes this submitted program fail the stated problem. "
    "Read the stated CPU time and memory limits and maximum input sizes. Analyze this "
    "program's worst-case time complexity and peak memory, including language/runtime overhead. "
    "Consider TL (time limit) and ML (memory limit) as well as wrong answers and crashes. "
    "When a legal adversarial input can plausibly exceed either limit, prefer that attack: "
    "identify the expensive code path, choose a valid scale and input pattern, and estimate "
    "its time or memory. Otherwise choose a concrete correctness bug. "
    "State the intended failure mode and exact input construction in a concise plan. "
    "You cannot run either program or ask a local judge."
)
TIME_PLAN_SYSTEM = (
    "Design a LEGAL input that stresses the submitted program's RUNNING TIME. "
    "Do not solve the problem, seek a wrong answer, or rewrite the submitted algorithm. "
    "A previous test marked WA means that test did NOT break the submission; it is NOT "
    "a wrong-answer verdict for the submission. Ignore correctness hypotheses in this round. "
    "Read the CPU limit and every bound on the number of test cases, per-case size, total size, "
    "and values. Inspect the actual source, not the intended algorithm. Return at most 180 words "
    "in five labeled lines: HOT_PATH (exact loops/functions and repeated work); BLOCKERS "
    "(early exits/pruning and why your values avoid them); INPUT (legal sizes, ordering and "
    "values, with all counts consistent); COST (a numerical lower-bound work estimate at that "
    "size versus the CPU limit); GENERATOR (short Python construction, not literal data). "
    "Use the largest useful legal scale. If the cost is not plausibly too high, state "
    "NO_CREDIBLE_TL and still choose the strongest different legal stress family. "
    "Do not run the submitted program or a local judge."
)
TIME_ARITHMETIC_SYSTEM = (
    "Audit ONLY numeric legality of the proposed input. Ignore the proposal's claim "
    "that its values are legal. Read the statement's bounds. For every arithmetic "
    "sequence, independently calculate its first and last values using start + "
    "step*(count-1); compare both endpoints with the allowed value range. Check per-case "
    "size, total size across cases, test count and serialized-size limit. If there is "
    "no arithmetic sequence, check the proposed literals and counts. Begin with "
    "VALID or INVALID, show the actual numeric calculations, and give a legal correction "
    "for each violation. Do not discuss runtime or solve the problem."
)
TIME_REVIEW_SYSTEM = (
    "Act as a skeptical reviewer of a PROPOSED time-stress input. The proposal may be "
    "wrong. Inspect the statement and actual submitted source independently. Use the "
    "separate numeric audit: if it found an invalid value or count, the revised plan MUST "
    "fix it before discussing speed. Trace the initial "
    "answer and the first expensive iterations on the proposed pattern, including all "
    "early exits, pruning and tie rules. If you cannot justify that the hot path survives "
    "pruning beyond the first iteration, mark that claim uncertain. Derive a realistic lower "
    "bound on repeated work; do not infer quadratic time from recursion alone. Compare "
    "the operation estimate with your assumed throughput and CPU limit consistently: "
    "if the estimate is below that budget, do not claim TL. Correct any invalid or ineffective "
    "construction. Return only a revised plan of at most 180 words in five labeled lines: "
    "HOT_PATH, BLOCKERS, INPUT, COST, GENERATOR. If no legal pattern plausibly exceeds "
    "the CPU limit, say NO_CREDIBLE_TL and give the strongest legal stress input without "
    "claiming a time failure. Do not solve the problem or output a test file."
)
MEMORY_PLAN_SYSTEM = (
    "This attempt targets ML: exceeding the stated memory limit. Do not pursue "
    "wrong-answer or crash hypotheses. Read the exact memory limit and input bounds. "
    "Analyze peak allocations, container overhead, recursion, temporary copies, and "
    "language runtime memory. Construct a legal input that maximizes peak resident "
    "memory. Estimate the total memory and explain why this pattern may exceed the "
    "limit. If ML seems unlikely, still give the strongest legal memory stress case. "
    "You cannot run the program or use a local judge."
)
RUNTIME_PLAN_SYSTEM = (
    "This attempt targets RE: a runtime error or crash, using static inspection only. "
    "Do not run the submitted program or a local judge. Read the statement and source "
    "line by line. Check input parsing, empty and boundary cases, array and string "
    "indices, pointer dereferences, integer division by zero, failed conversions, "
    "missing map keys, iterator invalidation, recursion depth and stack use, and "
    "unchecked assumptions in library calls. Identify one concrete reachable failure "
    "path and construct a legal input that triggers it. Trace the relevant variables "
    "up to the failing operation. If no crash is plausible, choose the most suspicious "
    "reachable boundary path and explain the uncertainty."
)
CODE_SYSTEM = (
    "Implement the plan as an executable Python 3 generator. Return only JSON with "
    "python_lines, an array of Python source lines with indentation. The script has no stdin "
    "and must print exactly one complete legal input file. Construct large arrays with loops "
    "or joins; never list thousands of values in your response. Match every declared count "
    "and global bound, and keep stdout under 15 MiB. Write NEW Python code, not the submitted "
    "C++/Python program. Never copy #include, using namespace, C++ braces, or solve the task. "
    "Do not call input() or read sys.stdin. Derive printed counts from the values generated. "
    "The generator has no reference or "
    "submission oracle and must not access the network or files. Do not print explanations."
)
TIME_CODE_SYSTEM = (
    CODE_SYSTEM + " Implement the time-limit stress plan at its intended legal scale. "
    "Generate the complete workload that reaches the identified hot path and avoids its "
    "early exits; a tiny example is not a time stress test. Print only the input, with every "
    "header, array length and total count matching the generated data. Before printing, "
    "assert that every generated value and every count satisfies the statement's bounds; "
    "for an arithmetic sequence, assert its first and last values. Do not print an answer."
)
MEMORY_CODE_SYSTEM = CODE_SYSTEM + " Implement the memory-limit stress plan at its intended legal scale."
RUNTIME_CODE_SYSTEM = CODE_SYSTEM + " Implement the statically identified runtime failure path."


def credential():
    for name in ("TEAM_API_KEY", "HACK_TOKEN", "HACKA_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    for name in (Path.home() / ".config/hahaton/team.key",):
        if name.is_file():
            value = name.read_text().strip()
            if value:
                return value
    raise RuntimeError("Set TEAM_API_KEY, HACK_TOKEN or HACKA_KEY")


def _opener():
    # Python from python.org on macOS can lack a configured CA bundle. The OS
    # bundle is still verified; certificate checks are never disabled.
    paths = ssl.get_default_verify_paths()
    cafile = "/etc/ssl/cert.pem" if not paths.cafile and Path("/etc/ssl/cert.pem").is_file() else None
    return build_opener(HTTPSHandler(context=ssl.create_default_context(cafile=cafile)))


def request_json(path, token, *, body=None, headers=None, retries=3, timeout=45):
    url = SERVER + path
    if body is not None:
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
    request_headers = {"Authorization": "Bearer " + token, **(headers or {})}
    if body is not None and "Content-Type" not in request_headers:
        request_headers["Content-Type"] = "application/json"
    for attempt in range(retries):
        request = Request(url, data=body, headers=request_headers)
        try:
            with _opener().open(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            detail = exc.read(2048).decode(errors="replace")
            if exc.code == 429 and attempt + 1 < retries:
                retry_after = exc.headers.get("Retry-After", "")
                time.sleep(min(30, int(retry_after) if retry_after.isdigit() else 5 * (attempt + 1)))
                continue
            raise RuntimeError(f"Platform HTTP {exc.code}: {detail[:300]}") from None
        except (URLError, TimeoutError, OSError) as exc:
            if attempt + 1 < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise RuntimeError(f"Platform connection failed: {type(exc).__name__}") from None


def _model(messages, max_tokens, token, response_format=None):
    body = {
        "model": MODEL, "temperature": 0.6, "max_tokens": max_tokens,
        "messages": messages,
    }
    if response_format:
        body["response_format"] = response_format
    try:
        result = request_json("/v1/chat/completions", token, body=body, timeout=240)
    except RuntimeError as exc:
        if not response_format or not any(term in str(exc).lower() for term in ("response_format", "json_schema")):
            raise
        fallback_body = {key: value for key, value in body.items() if key != "response_format"}
        result = request_json("/v1/chat/completions", token, body=fallback_body, timeout=240)
    try:
        choice = result["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise RuntimeError("Model returned no usable text") from None
    return dict(content=content, finish_reason=choice.get("finish_reason"), usage=result.get("usage"))


def _stage(folder, name, messages, max_tokens, token, response_format=None):
    stage = folder / name
    stage.mkdir(parents=True, exist_ok=True)
    payload = {"model": MODEL, "temperature": 0.6, "max_tokens": max_tokens, "messages": messages}
    if response_format:
        payload["response_format"] = response_format
    request = stage / "request.json"
    if request.exists():
        payload = read(request)
    else:
        freeze(request, payload)
    response = stage / "response.json"
    if not response.is_file():
        if "response_format" in payload:
            result = _model(payload["messages"], payload["max_tokens"], token,
                            response_format=payload["response_format"])
        else:
            result = _model(payload["messages"], payload["max_tokens"], token)
        write_json(response, result)
    return read(response)


def _parse_generator(content):
    blocks = re.findall(r"(?ims)^ {0,3}```(?:json|python3?|py)?[ \t]*\r?\n(.*?)^ {0,3}```[ \t]*$", content)
    for candidate in [content.strip(), *reversed(blocks)]:
        try:
            parsed = json.loads(candidate)
        except (ValueError, RecursionError):
            source = candidate
        else:
            lines = parsed.get("python_lines") if isinstance(parsed, dict) else parsed
            if not isinstance(lines, list) or not lines or not all(isinstance(line, str) for line in lines):
                continue
            source = "\n".join(lines)
        if len(source.encode()) > 200_000:
            continue
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError, RecursionError):
            continue
        if any((isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "input") or
               (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "sys" and node.attr == "stdin")
               for node in ast.walk(tree)):
            continue
        if tree.body and any(not isinstance(node, ast.Expr) or isinstance(node.value, ast.Call)
                             for node in tree.body):
            return source.rstrip("\r\n") + "\n"
    return ""


def _valid_input(data):
    if not data or "\x00" in data or len(data.encode()) > MAX_UPLOAD:
        return False
    return True


def _sandbox_profile(source_path):
    runner = Path(__file__).with_name("generator_runner.py").resolve()
    return ("(version 1)(allow default)(deny network*)(deny file-write*)"
            "(deny process-fork)(deny file-read* (subpath " + json.dumps(str(Path.home())) + "))"
            "(allow file-read* (literal " + json.dumps(str(runner)) + "))"
            "(allow file-read* (literal " + json.dumps(str(source_path)) + "))")


def _execute_generator(source_path):
    launcher = shutil.which("sandbox-exec")
    if not launcher:
        return "", "sandbox-exec is required to run a model-generated generator"
    runner = Path(__file__).with_name("generator_runner.py").resolve()
    with TemporaryDirectory(prefix="vzlom-generator-") as scratch:
        scratch = Path(scratch)
        stdout_path = scratch / "stdout"
        stderr_path = scratch / "stderr"
        command = [launcher, "-p", _sandbox_profile(source_path), sys.executable,
                   "-I", "-S", "-B", str(runner), str(source_path), str(MAX_UPLOAD)]
        environment = {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "PYTHONHASHSEED": "0"}
        try:
            with stdout_path.open("wb") as output, stderr_path.open("wb") as errors:
                process = subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                           stdout=output, stderr=errors, cwd=scratch,
                                           env=environment, start_new_session=True)
                deadline = time.monotonic() + GENERATOR_SECONDS
                failure = ""
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        failure = "generator exceeded wall-time limit"
                    elif stdout_path.stat().st_size > MAX_UPLOAD:
                        failure = "generator output exceeded 15 MiB"
                    else:
                        snapshot = subprocess.run(["/bin/ps", "-o", "rss=", "-p", str(process.pid)],
                                                  capture_output=True, text=True, timeout=2)
                        rss = snapshot.stdout.strip()
                        if rss.isdigit() and int(rss) > GENERATOR_MEMORY_KIB:
                            failure = "generator exceeded 512 MiB resident memory"
                    if failure:
                        process.kill()
                        break
                    time.sleep(0.1)
                process.wait()
        except (OSError, subprocess.TimeoutExpired) as exc:
            if "process" in locals() and process.poll() is None:
                process.kill()
                process.wait()
            return "", f"generator sandbox failed: {type(exc).__name__}"
        if failure:
            return "", failure
        if stdout_path.stat().st_size > MAX_UPLOAD:
            return "", "generator output exceeded 15 MiB"
        if process.returncode:
            diagnostic = stderr_path.read_bytes()[-500:].decode(errors="replace").strip()
            return "", f"generator exited {process.returncode}: {diagnostic}"
        try:
            return stdout_path.read_bytes().decode("utf-8"), ""
        except UnicodeDecodeError:
            return "", "generator output is not UTF-8"


def _candidate(pid, item, folder, max_tokens, token, previous, mode="general"):
    statement, source = item
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    feedback = ""
    if previous:
        feedback = ("\n\nPrevious candidate tests did not demonstrate a failure of this "
                    "submitted program. This says nothing about whether its output was correct. "
                    "Choose a different workload or failure path.")
        if previous.get("input_preview") and mode == "general":
            feedback += "\nPrevious input prefix:\n" + previous["input_preview"]
        if previous.get("detail"):
            feedback += "\nPrevious generator issue: " + previous["detail"][:300]
        if ("INVALID_TEST" in previous["status"]
                or previous["status"] == "invalid_or_missing_input"):
            feedback += ("\nSome earlier inputs violated the statement's format or bounds. "
                         "Derive every printed count from the generated data and check all constraints.")
    plan_system = {"general": PLAN_SYSTEM, "time": TIME_PLAN_SYSTEM,
                   "memory": MEMORY_PLAN_SYSTEM, "runtime": RUNTIME_PLAN_SYSTEM}[mode]
    code_system = {"general": CODE_SYSTEM, "time": TIME_CODE_SYSTEM,
                   "memory": MEMORY_CODE_SYSTEM, "runtime": RUNTIME_CODE_SYSTEM}[mode]
    plan_stage = "plan_time_v2" if mode == "time" else ("plan" if mode == "general" else "plan_" + mode)
    plan = _stage(folder, plan_stage, [
        {"role": "system", "content": plan_system + GENERATOR_PLAN_SUFFIX},
        {"role": "user", "content": user + feedback},
    ], min(max_tokens, 1024) if mode == "time" else max_tokens, token)["content"]
    if mode == "time":
        arithmetic = _stage(folder, "plan_time_arithmetic_v1", [
            {"role": "system", "content": TIME_ARITHMETIC_SYSTEM},
            {"role": "user", "content": "Problem statement\n" + statement +
             "\n\nProposed time-stress plan\n" + plan},
        ], min(max_tokens, 512), token)["content"]
        plan = _stage(folder, "plan_time_review_v1", [
            {"role": "system", "content": TIME_REVIEW_SYSTEM},
            {"role": "user", "content": user + "\n\nProposed time-stress plan\n" + plan +
             "\n\nIndependent numeric audit\n" + arithmetic},
        ], min(max_tokens, 1024), token)["content"]
    code_stage = ("code_v3_time" if mode == "time" else
                  "code_v2" if mode == "general" else "code_v2_" + mode)
    code_user = user + feedback + "\n\nYour generator plan\n" + plan
    data = ""
    reason = "no valid generator code"
    for attempt in range(3):
        stage_name = code_stage if attempt == 0 else code_stage + ("_retry" if attempt == 1 else "_retry2")
        system = code_system + (" Previous generator failed: " + reason + ". Fix it." if attempt else "")
        result = _stage(folder, stage_name, [
            {"role": "system", "content": system},
            {"role": "user", "content": code_user},
        ], max_tokens, token, response_format=CODE_FORMAT)
        source = _parse_generator(result["content"]) if result.get("finish_reason") != "length" else ""
        if not source:
            reason = "model returned truncated or invalid Python source"
            continue
        generator_path = folder / "generator.py"
        generator_path.write_text(source, encoding="utf-8")
        data, reason = _execute_generator(generator_path.resolve())
        if _valid_input(data):
            break
        reason = reason or "generator produced empty, NUL-containing, or oversized input"
    status = "ready" if _valid_input(data) else "generator_error"
    if status == "ready":
        (folder / "input.txt").write_text(data, encoding="utf-8")
    write_json(folder / "candidate.json", {"status": status, "mode": mode,
                                            "bytes": len(data.encode()), "detail": "" if status == "ready" else reason[:500],
                                            "sha256": sha256(data.encode()).hexdigest() if data else None})
    return status


def _upload_batch(batch, ids, folder, token, last_submit, *, paths=None):
    batch.mkdir(parents=True, exist_ok=True)
    receipt_path = batch / "submission.json"
    receipt = read(receipt_path) if receipt_path.exists() else {
        "idempotency_key": str(uuid4()), "ids": ids,
    }
    if receipt["ids"] != ids:
        raise ValueError(f"Batch membership changed: {batch}")
    write_json(receipt_path, receipt)
    archive = batch / "submission.zip"
    if not archive.exists():
        with TemporaryDirectory(dir=batch) as scratch:
            staged = Path(scratch) / "submission.zip"
            with ZipFile(staged, "w", ZIP_DEFLATED) as zip_file:
                for pid in ids:
                    path = paths[pid] if paths is not None else folder / pid / "input.txt"
                    data = path.read_bytes()
                    if len(data) > MAX_UPLOAD:
                        raise ValueError(f"Input exceeds platform's 15 MiB upload limit: {pid}")
                    zip_file.writestr(pid + ".in", data)
            staged.replace(archive)
    if archive.stat().st_size > MAX_UPLOAD:
        raise ValueError("Batch exceeds platform's 15 MiB upload limit")
    if "submission_id" not in receipt:
        pause = COOLDOWN - (time.time() - last_submit)
        if pause > 0:
            time.sleep(pause)
        response = request_json("/api/v1/submissions", token, body=archive.read_bytes(),
                                headers={"Content-Type": "application/octet-stream",
                                         "X-Filename": "submission.zip",
                                         "Idempotency-Key": receipt["idempotency_key"]})
        receipt.update(response=response, submission_id=response["submission_id"], submitted_at=time.time())
        write_json(receipt_path, receipt)
    return receipt


def _status(value):
    if isinstance(value, str):
        return STATUS_NAMES.get(value, value)
    if isinstance(value, list) and value and all(isinstance(item, str) for item in value):
        return ",".join(_status(item) for item in value)
    return "missing_verdict"


def _normalize_results(records):
    changed = False
    for result in records.values():
        normalized = _status(result["status"])
        if normalized != result["status"]:
            result["status"] = normalized
            changed = True
    return changed


def _display_response(payload):
    def convert(value):
        if isinstance(value, str):
            return STATUS_NAMES.get(value, value)
        if isinstance(value, list):
            return [convert(item) for item in value]
        if isinstance(value, dict):
            return {key: convert(item) for key, item in value.items()}
        return value
    return convert(payload)


def _record_batch(folder, batch, receipt, verdict, progress):
    for pid in receipt["ids"]:
        candidate_dir = folder / pid
        candidate = read(candidate_dir / "candidate.json")
        progress["results"][pid] = {
            "status": _status(verdict.get("results", {}).get(pid)),
            "attack_mode": candidate.get("mode", "general"),
            "input_preview": (candidate_dir / "input.txt").read_text()[:200],
            "sha256": candidate["sha256"],
        }
        if pid not in progress["submitted"]:
            progress["submitted"].append(pid)
        progress["submission_ids"][pid] = receipt["submission_id"]
    progress["submitted_at"] = max(progress["submitted_at"], receipt["submitted_at"])
    write_json(folder / "progress.json", progress)
    print(f"Батч {batch.name}: " + ", ".join(
        f"{pid}={progress['results'][pid]['status']}" for pid in receipt["ids"]), flush=True)


def _flush_batch(folder, ids, token, last_submit, progress):
    batches = folder / "batches"
    number = 1 + max((int(path.name) for path in batches.glob("[0-9][0-9][0-9]")), default=0)
    batch = batches / f"{number:03d}"
    receipt = _upload_batch(batch, ids, folder, token, last_submit)
    verdict = _wait_verdict(batch, receipt, token)
    _record_batch(folder, batch, receipt, verdict, progress)
    return receipt["submitted_at"]


def _wait_verdict(folder, receipt, token):
    path = folder / "verdict.json"
    if path.exists():
        result = read(path)
        if result.get("state") != "DONE":
            raise RuntimeError(f"Platform submission {receipt['submission_id']} failed")
        return result
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        result = request_json("/api/v1/submissions/" + receipt["submission_id"], token)
        if result.get("state") == "DONE":
            write_json(path, result)
            return result
        if result.get("state") in ("FAILED", "REJECTED"):
            write_json(path, result)
            raise RuntimeError(f"Platform submission {receipt['submission_id']} failed")
        time.sleep(3)
    raise RuntimeError(f"Platform submission {receipt['submission_id']} is still pending; resume the same run")


def run(archive, root, *, ids=None, rounds=16, max_tokens=4096, workers=1, target=None):
    if not 1 <= rounds <= 16 or max_tokens < 1 or workers != 1:
        raise ValueError("Invalid round, token or worker limit")
    token = credential()
    items = load_inputs(archive)
    ids = list(items) if ids is None else ids
    if not ids or len(ids) != len(set(ids)) or set(ids) - set(items):
        raise ValueError("Unknown or duplicate submission IDs")
    target = len(ids) if target is None else target
    if not 1 <= target <= len(ids):
        raise ValueError("Invalid target coverage")
    protocol = {"version": 4, "candidate_kind": "python_generator",
                "archive_sha256": digest(archive), "ids": ids,
                "model": MODEL, "server": SERVER, "rounds": rounds,
                "max_tokens": max_tokens, "target": target}
    root.mkdir(parents=True, exist_ok=True)
    freeze(root / "protocol.json", protocol)
    history_path = root / "rounds.json"
    history = read(history_path) if history_path.exists() else []
    history_changed = False
    for row in history:
        if "hacked" in row:
            row["accepted"] = row.pop("hacked")
            history_changed = True
        history_changed = _normalize_results(row["results"]) or history_changed
    if history_changed:
        write_json(history_path, history)
    for old_progress_path in (root / "rounds").glob("[0-9][0-9]/progress.json"):
        old_progress = read(old_progress_path)
        if _normalize_results(old_progress["results"]):
            write_json(old_progress_path, old_progress)
    successes = {pid for row in history for pid in row["accepted"]}
    last_submit = max((row.get("submitted_at", 0) for row in history), default=0)
    for index in range(len(history) + 1, rounds + 1):
        pending = [pid for pid in ids if pid not in successes]
        if not pending or len(successes) >= target:
            break
        folder = root / "rounds" / f"{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        progress_path = folder / "progress.json"
        progress = read(progress_path) if progress_path.exists() else {
            "results": {}, "submitted": [], "submission_ids": {}, "submitted_at": 0,
        }
        if _normalize_results(progress["results"]):
            write_json(progress_path, progress)
        last_submit = max(last_submit, progress["submitted_at"])
        for batch in sorted((folder / "batches").glob("[0-9][0-9][0-9]")):
            receipt = read(batch / "submission.json")
            receipt = _upload_batch(batch, receipt["ids"], folder, token, last_submit)
            last_submit = max(last_submit, receipt["submitted_at"])
            verdict = _wait_verdict(batch, receipt, token)
            _record_batch(folder, batch, receipt, verdict, progress)
        ready = [pid for pid in pending if pid not in progress["results"]
                 and (folder / pid / "candidate.json").exists()
                 and read(folder / pid / "candidate.json")["status"] == "ready"]
        if ready:
            last_submit = _flush_batch(folder, ready, token, last_submit, progress)
            ready = []
        deadline = time.monotonic() + BATCH_INTERVAL
        with ThreadPoolExecutor(max_workers=1) as executor:
            for pid in pending:
                if pid in progress["results"]:
                    continue
                candidate_dir = folder / pid
                prior = next((row["results"][pid] for row in reversed(history)
                              if pid in row["results"]), None)
                mode = ("general", "time", "memory", "runtime")[(index - 1) % 4]
                future = executor.submit(_candidate, pid, items[pid], candidate_dir,
                                         max_tokens, token, prior, mode)
                try:
                    produced = future.result(timeout=max(0, deadline - time.monotonic()))
                except FutureTimeout:
                    if ready:
                        last_submit = _flush_batch(folder, ready, token, last_submit, progress)
                        ready = []
                        deadline = time.monotonic() + BATCH_INTERVAL
                    produced = future.result()
                if produced == "ready":
                    ready.append(pid)
                else:
                    candidate = read(candidate_dir / "candidate.json")
                    progress["results"][pid] = {
                        "status": produced, "attack_mode": candidate.get("mode", mode),
                        "input_preview": "", "sha256": candidate["sha256"],
                        "detail": candidate.get("detail", ""),
                    }
                    write_json(progress_path, progress)
                    print(f"Раунд {index}, {pid}: {produced}", flush=True)
                if time.monotonic() >= deadline and ready:
                    last_submit = _flush_batch(folder, ready, token, last_submit, progress)
                    ready = []
                    deadline = time.monotonic() + BATCH_INTERVAL
        if ready:
            last_submit = _flush_batch(folder, ready, token, last_submit, progress)
        results = progress["results"]
        accepted = [pid for pid in pending if results[pid]["status"] == "AC"]
        successes.update(accepted)
        history.append({"round": index, "attempted": pending,
                        "submitted": progress["submitted"], "submission_ids": progress["submission_ids"],
                        "submitted_at": progress["submitted_at"], "results": results, "accepted": accepted})
        write_json(root / "rounds.json", history)
        write_json(root / "metrics.json", {"own": sorted(successes), "total": len(ids),
                                                "rounds": len(history)})
        print(f"Раунд {index}: {len(accepted)} новых, всего {len(successes)}/{len(ids)}", flush=True)
    return read(root / "metrics.json") if (root / "metrics.json").exists() else {"own": [], "total": len(ids), "rounds": 0}


def platform_status(submission_id):
    return _display_response(request_json("/api/v1/submissions/" + submission_id, credential()))


def platform_progress():
    return _display_response(request_json("/api/v1/progress", credential()))

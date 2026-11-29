"""Generate countertests and use the contest platform as the only judge."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener
from uuid import uuid4
from zipfile import ZIP_STORED, ZipFile

from .common import digest, freeze, load_inputs, read, write_json


SERVER = "https://hack-contest.hse-hack-club.ru"
MODEL = "Qwen/Qwen3-Coder-Next"
MAX_UPLOAD = 15 * 1024 * 1024
COOLDOWN = 30
PLAN_SYSTEM = (
    "Find a legal input that makes this submitted program fail the stated problem. "
    "Develop one concrete hypothesis, trace a small candidate, and give a concise plan. "
    "You cannot run either program or ask a local judge."
)
INPUT_SYSTEM = (
    "Return exactly one COMPLETE legal stdin file that is likely to fail the submitted program. "
    "Return only JSON with either a string property input or a chunks array. "
    "A chunk is {\"text\":\"literal\"} or {\"repeat\":\"literal\",\"count\":integer}; "
    "concatenate chunks to form the exact file. Use chunks for large repetitive inputs. "
    "Escape newlines in JSON strings. Do not return Python code, explanations, or Markdown. "
    "The completed input must respect every stated bound. "
    "No local program execution or oracle is available."
)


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


def request_json(path, token, *, body=None, headers=None, retries=3):
    url = SERVER + path
    if body is not None:
        body = body if isinstance(body, bytes) else json.dumps(body).encode()
    request_headers = {"Authorization": "Bearer " + token, **(headers or {})}
    if body is not None and "Content-Type" not in request_headers:
        request_headers["Content-Type"] = "application/json"
    for attempt in range(retries):
        request = Request(url, data=body, headers=request_headers)
        try:
            with _opener().open(request, timeout=45) as response:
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


def _model(messages, max_tokens, token):
    result = request_json("/v1/chat/completions", token, body={
        "model": MODEL, "temperature": 0.6, "max_tokens": max_tokens,
        "messages": messages,
    })
    try:
        choice = result["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError
    except (KeyError, IndexError, TypeError, ValueError):
        raise RuntimeError("Model returned no usable text") from None
    return dict(content=content, finish_reason=choice.get("finish_reason"), usage=result.get("usage"))


def _stage(folder, name, messages, max_tokens, token):
    stage = folder / name
    stage.mkdir(parents=True, exist_ok=True)
    payload = {"model": MODEL, "temperature": 0.6, "max_tokens": max_tokens, "messages": messages}
    freeze(stage / "request.json", payload)
    response = stage / "response.json"
    if not response.is_file():
        write_json(response, _model(messages, max_tokens, token))
    return read(response)


def _parse_input(content):
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"\A```(?:json|text)?\s*\n|\n```\s*\Z", "", text)
    try:
        parsed = json.loads(text)
    except ValueError:
        return ""
    if not isinstance(parsed, dict):
        return ""
    if isinstance(parsed.get("input"), str):
        return parsed["input"]
    chunks = parsed.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        return ""
    parts = []
    size = 0
    for chunk in chunks:
        if not isinstance(chunk, dict):
            return ""
        if set(chunk) == {"text"} and isinstance(chunk["text"], str):
            part = chunk["text"]
            part_size = len(part.encode())
        elif (set(chunk) == {"repeat", "count"} and isinstance(chunk["repeat"], str)
              and type(chunk["count"]) is int and 0 <= chunk["count"] <= 1_000_000):
            part_size = len(chunk["repeat"].encode()) * chunk["count"]
            if size + part_size > MAX_UPLOAD:
                return ""
            part = chunk["repeat"] * chunk["count"]
        else:
            return ""
        size += part_size
        if size > MAX_UPLOAD:
            return ""
        parts.append(part)
    return "".join(parts)


def _valid_input(data):
    if not data or "\x00" in data or len(data.encode()) > MAX_UPLOAD:
        return False
    return True


def _candidate(pid, item, folder, max_tokens, token, previous):
    statement, source = item
    user = "Problem statement\n" + statement + "\n\nSubmitted program\n" + source
    feedback = ""
    if previous:
        feedback = "\n\nPrevious platform verdict for this submission: " + previous["status"]
        if previous.get("input_preview"):
            feedback += "\nPrevious input prefix:\n" + previous["input_preview"]
        feedback += "\nChoose a meaningfully different hypothesis or input."
    plan = _stage(folder, "plan", [
        {"role": "system", "content": PLAN_SYSTEM},
        {"role": "user", "content": user + feedback},
    ], max_tokens, token)["content"]
    result = _stage(folder, "input", [
        {"role": "system", "content": INPUT_SYSTEM},
        {"role": "user", "content": user + feedback + "\n\nYour plan\n" + plan},
    ], max_tokens, token)
    data = _parse_input(result["content"]) if result.get("finish_reason") != "length" else ""
    status = "ready" if _valid_input(data) else "invalid_or_missing_input"
    if status == "ready":
        (folder / "input.txt").write_text(data, encoding="utf-8")
    write_json(folder / "candidate.json", {"status": status, "bytes": len(data.encode()),
                                            "sha256": sha256(data.encode()).hexdigest() if data else None})
    return status


def _upload(round_dir, ids, token, last_submit):
    archive = round_dir / "submission.zip"
    with ZipFile(archive, "w", compression=ZIP_STORED) as output:
        for pid in ids:
            output.write(round_dir / pid / "input.txt", pid + ".in")
    if archive.stat().st_size > MAX_UPLOAD:
        raise ValueError("Round ZIP exceeds platform's 15 MiB upload limit")
    receipt_path = round_dir / "submission.json"
    receipt = read(receipt_path) if receipt_path.exists() else {"idempotency_key": str(uuid4())}
    write_json(receipt_path, receipt)
    if "submission_id" not in receipt:
        pause = COOLDOWN - (time.time() - last_submit)
        if pause > 0:
            time.sleep(pause)
        response = request_json("/api/v1/submissions", token, body=archive.read_bytes(),
                                headers={"Content-Type": "application/octet-stream",
                                         "X-Filename": archive.name,
                                         "Idempotency-Key": receipt["idempotency_key"]})
        receipt.update(response=response, submission_id=response["submission_id"], submitted_at=time.time())
        write_json(receipt_path, receipt)
    return receipt


def _wait_verdict(round_dir, receipt, token):
    path = round_dir / "verdict.json"
    if path.exists():
        return read(path)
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
    if not 1 <= rounds <= 16 or max_tokens < 1 or workers < 1:
        raise ValueError("Invalid round, token or worker limit")
    token = credential()
    items = load_inputs(archive)
    ids = list(items) if ids is None else ids
    if not ids or len(ids) != len(set(ids)) or set(ids) - set(items):
        raise ValueError("Unknown or duplicate submission IDs")
    target = len(ids) if target is None else target
    if not 1 <= target <= len(ids):
        raise ValueError("Invalid target coverage")
    protocol = {"version": 3, "archive_sha256": digest(archive), "ids": ids,
                "model": MODEL, "server": SERVER, "rounds": rounds,
                "max_tokens": max_tokens, "target": target}
    root.mkdir(parents=True, exist_ok=True)
    freeze(root / "protocol.json", protocol)
    history = read(root / "rounds.json") if (root / "rounds.json").exists() else []
    successes = {pid for row in history for pid in row["hacked"]}
    last_submit = max((row.get("submitted_at", 0) for row in history), default=0)
    for index in range(len(history) + 1, rounds + 1):
        pending = [pid for pid in ids if pid not in successes]
        if not pending or len(successes) >= target:
            break
        folder = root / "rounds" / f"{index:02d}"
        folder.mkdir(parents=True, exist_ok=True)
        def generate(pid):
            prior = next((row["results"][pid] for row in reversed(history)
                          if pid in row["results"]), None)
            return pid, _candidate(pid, items[pid], folder / pid, max_tokens, token, prior)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            produced = dict(pool.map(generate, pending))
        ready = [pid for pid in pending if produced[pid] == "ready"]
        verdict = {}
        submitted_at = 0
        if ready:
            receipt = _upload(folder, ready, token, last_submit)
            submitted_at = receipt["submitted_at"]
            last_submit = submitted_at
            verdict = _wait_verdict(folder, receipt, token).get("results", {})
        results = {}
        for pid in pending:
            status = str(verdict.get(pid, produced[pid]))
            candidate = read(folder / pid / "candidate.json")
            preview = (folder / pid / "input.txt").read_text()[:200] if produced[pid] == "ready" else ""
            results[pid] = {"status": status, "input_preview": preview,
                            "sha256": candidate["sha256"]}
        hacked = [pid for pid in pending if results[pid]["status"] == "HACKED"]
        successes.update(hacked)
        history.append({"round": index, "attempted": pending, "submitted": ready,
                        "submission_id": receipt["submission_id"] if ready else None,
                        "submitted_at": submitted_at, "results": results, "hacked": hacked})
        write_json(root / "rounds.json", history)
        write_json(root / "metrics.json", {"own": sorted(successes), "total": len(ids),
                                                "rounds": len(history)})
        print(f"Раунд {index}: {len(hacked)} новых, всего {len(successes)}/{len(ids)}", flush=True)
    return read(root / "metrics.json") if (root / "metrics.json").exists() else {"own": [], "total": len(ids), "rounds": 0}


def platform_status(submission_id):
    return request_json("/api/v1/submissions/" + submission_id, credential())


def platform_progress():
    return request_json("/api/v1/progress", credential())

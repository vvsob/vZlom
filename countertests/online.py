"""Upload countertest bundles and read contest platform verdicts."""

import json
import os
from pathlib import Path
import ssl
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPSHandler, Request, build_opener
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from .common import read, write_json


SERVER = "https://hack-contest.hse-hack-club.ru"
MAX_UPLOAD = 15 * 1024 * 1024
COOLDOWN = 30
BATCH_INTERVAL = 300
STATUS_NAMES = {"HACKED": "AC", "NOT_HACKED": "WA"}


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


def _valid_input(data):
    if not data or "\x00" in data or len(data.encode()) > MAX_UPLOAD:
        return False
    return True


def _upload_batch(batch, ids, token, last_submit, *, paths):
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
                    path = paths[pid]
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


def platform_status(submission_id):
    return _display_response(request_json("/api/v1/submissions/" + submission_id, credential()))


def platform_progress():
    return _display_response(request_json("/api/v1/progress", credential()))

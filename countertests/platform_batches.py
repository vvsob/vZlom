"""Durable contest uploads, indexed by both submission ID and exact input digest."""
from hashlib import sha256
import json

from . import common, online


def team_progress():
    snapshot = online.request_json("/api/v1/progress", online.credential())
    if not isinstance(snapshot.get("results"), dict):
        raise ValueError("Platform progress has no results map")
    return snapshot


def confirmed(value):
    values = value if isinstance(value, list) else [value]
    return any(item in ("HACKED", "AC") for item in values)


def submission_status(before, after):
    """Attribute only an unambiguous addition to the saved history for this ID."""
    if confirmed(before):
        return "already_confirmed"
    if isinstance(after, list):
        history = before if isinstance(before, list) else ([] if before is None else [before])
        if len(after) != len(history) + 1 or after[:-1] != history:
            return "ambiguous"
        after = after[-1]
    elif after == before:
        return "ambiguous"
    if not isinstance(after, str):
        return "ambiguous"
    status = online._status(after)
    return "invalid_input" if status.lower() in ("invalid_test", "invalid_input") else status


class PlatformBatches:
    def __init__(self, root):
        self.root = root
        self.batches = root / "platform" / "batches"
        self.known = {}
        self.last_submit = 0
        for path in (root / "platform").glob("*/*/submission.json"):
            self.last_submit = max(self.last_submit, common.read(path).get("submitted_at", 0))
            if path.parent.parent != self.batches:
                # Single-file receipts written by the earlier combined runner.
                self.known[path.parent.parent.name, path.parent.name] = path.parent
        for path in self.batches.glob("*/inputs.json"):
            for pid, item in common.read(path).items():
                self.known[pid, item["sha256"]] = path.parent

    def groups(self, ready):
        """Use distinct ZIP member names and leave room for compression and ZIP headers."""
        while ready:
            group = {}
            size = 0
            existing = self.known.get(ready[0].key)
            rest = []
            for item in ready:
                length = item.row["bytes"]
                bound = length + (length >> 12) + (length >> 14) + (length >> 25) + 256 + 2 * len(item.pid)
                if (item.pid in group or self.known.get(item.key) != existing
                        or (group and size + bound > online.MAX_UPLOAD)):
                    rest.append(item)
                else:
                    group[item.pid] = item
                    size += bound
            yield group, existing
            ready = rest

    def send(self, group, batch):
        if batch is None:
            manifest = {pid: {"sha256": item.key[1], "path": str(item.folder.relative_to(self.root) / "input.txt")}
                        for pid, item in group.items()}
            name = sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
            batch = self.batches / name
            common.freeze(batch / "inputs.json", manifest)
            for item in group.values():
                self.known[item.key] = batch
        manifest_path = batch / "inputs.json"
        if manifest_path.exists():
            manifest = common.read(manifest_path)
            paths = {pid: self.root / entry["path"] for pid, entry in manifest.items()}
            if not (batch / "submission.zip").exists():
                for pid, path in paths.items():
                    if common.digest(path) != manifest[pid]["sha256"]:
                        raise ValueError(f"Изменился вход для отправки {pid}")
        else:
            paths = {pid: item.folder / "input.txt" for pid, item in group.items()}
        token = online.credential()
        before_file = batch / "progress-before.json"
        if not before_file.exists() and not (batch / "submission.json").exists():
            common.freeze(before_file, team_progress())
        receipt = online._upload_batch(batch, list(paths), None, token, self.last_submit, paths=paths)
        self.last_submit = max(self.last_submit, receipt["submitted_at"])
        verdict = online._wait_verdict(batch, receipt, token)["results"]
        if any(pid not in verdict for pid in paths):
            raise RuntimeError(f"Платформа вернула неполный вердикт для батча {receipt['submission_id']}")
        before = common.read(before_file) if before_file.is_file() else None
        statuses = {}
        for pid in paths:
            if before is None or before.get("pending_submissions"):
                statuses[pid] = "ambiguous"
            else:
                statuses[pid] = submission_status(before["results"].get(pid), verdict[pid])
        return receipt["submission_id"], statuses

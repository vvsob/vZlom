"""Independent, sequential qualification of resource failures for the own metric."""
from hashlib import sha256
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from . import checks, judge
from .common import digest, read, write_json

HASH = re.compile(r"[0-9a-f]{64}")
REPEATS = 5


def import_veto(path, archive_sha256, archive_ids):
    doc = read(path)
    if not isinstance(doc, dict) or set(doc) != {"archive_sha256", "accepted"}:
        raise ValueError("Expected only archive_sha256 and accepted in the AC veto file")
    if doc["archive_sha256"] != archive_sha256 or not isinstance(doc["accepted"], list):
        raise ValueError("AC veto archive mismatch or malformed accepted list")
    pairs = set()
    for item in doc["accepted"]:
        if not isinstance(item, dict) or set(item) != {"id", "sha256"}:
            raise ValueError("An AC veto entry must contain only id and sha256")
        pid, h = item["id"], item["sha256"]
        if not isinstance(pid, str) or pid not in archive_ids or not isinstance(h, str) or not HASH.fullmatch(h):
            raise ValueError("Invalid origin ID or digest in the AC veto file")
        pairs.add((pid, h))
    return dict(archive_sha256=archive_sha256,
                accepted=[dict(id=p, sha256=h) for p, h in sorted(pairs)])


class StrictOwn:
    def __init__(self, archive, root, protocol):
        self.archive = archive
        self.root = root
        self.store = root / "strict-own"
        self.imported = set()
        if "ac_veto_sha256" in protocol:
            doc = root / "strict-ac-veto.json"
            if digest(doc) != protocol["ac_veto_sha256"]:
                raise ValueError("The frozen AC veto file changed")
            self.imported = {(r["id"], r["sha256"]) for r in read(doc)["accepted"]}

    def veto(self, pid, h):
        if (pid, h) in self.imported:
            return "AC"
        path = self.store / pid / (h + ".json")
        return read(path)["observed"] if path.is_file() else None

    def record(self, pid, h, observed, source):
        path = self.store / pid / (h + ".json")
        if not path.exists():
            write_json(path, dict(id=pid, sha256=h, observed=observed, source=str(source.relative_to(self.root))))

    def observe(self, pid, h, result, source):
        if "AC" in (result.get("status"), result.get("first_status"), result.get("repeat_status")):
            self.record(pid, h, "AC", source)
        elif result.get("status") == "inconsistent":
            self.record(pid, h, result.get("repeat_status", "inconsistent"), source)

    def cold_replay(self, folder, pid, data, expected, receipt):
        with TemporaryDirectory(prefix="countertests-strict-own-") as scratch, ZipFile(self.archive) as archive:
            task = judge.load_task(archive, judge.id_key(pid)[0], [pid], Path(scratch), own_only=True)
            checker = getattr(task, "checker", checks)
            context = checker.validate(task.number, data)
            answer = checker.normalize(task.number, context, task.run(task.reference, data))
            program = task.submissions[pid]
            if isinstance(program, dict):
                raise ValueError(f"Submission unavailable at cold replay for {pid}")
            for _ in range(REPEATS):
                observed = judge.run_target(task, program, data, context, answer)["status"]
                receipt["observations"].append(observed)
                if observed != expected:
                    self.record(pid, receipt["sha256"], observed, folder / "strict-own.json")
                write_json(folder / "strict-own.json", receipt)
                if observed != expected:
                    break

    def qualify(self, folder, pid, row, replay=False):
        """Preserve the initial and cold observations. Failures become ordinary misses."""
        h = row.get("input_sha256")
        if not h:
            return
        for target, result in row["against"].items():
            self.observe(target, h, result, folder / "verdict.json")
        own = row["against"].get(pid, {})
        expected = own.get("status")
        if expected not in judge.SUCCESS:
            return
        if not HASH.fullmatch(h) or digest(folder / "input.txt") != h:
            raise ValueError(f"Own witness bytes changed for {pid}")
        disqualifying = self.veto(pid, h)
        if not disqualifying and expected in {"TL", "ML"}:
            path = folder / "strict-own.json"
            receipt = read(path) if path.is_file() else {}
            reusable = (receipt.get("sha256") == h and receipt.get("id") == pid
                        and receipt.get("expected") == expected and receipt.get("observations") == [expected] * REPEATS)
            if replay or not reusable:
                receipt = dict(id=pid, sha256=h, expected=expected, observations=[])
                self.cold_replay(folder, pid, (folder / "input.txt").read_bytes().decode(), expected, receipt)
            disqualifying = self.veto(pid, h)
            own["cold_replays"] = len(receipt["observations"])
        if disqualifying:
            own.update(first_status=expected, status="inconsistent", repeat_status=disqualifying,
                       strict_status="hash_veto")
        elif expected in {"TL", "ML"}:
            own["strict_status"] = "confirmed"
        write_json(folder / "verdict.json", row)

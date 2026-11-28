"""Replay exact requests from saved completions. Model output is decoded anew."""
import json
from pathlib import Path

from .common import read, read_protocol


def canonical(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


class CompletionCache:
    def __init__(self, roots, protocol, destination):
        self.roots = []
        for root in roots:
            root = Path(root).resolve(strict=True)
            if root == destination.resolve():
                raise ValueError("The destination cannot be its own completion cache")
            source = read_protocol(root)
            for field in ("endpoint", "model", "archive_sha256"):
                if source.get(field) != protocol[field]:
                    raise ValueError(f"Completion cache has incompatible {field}: {root}")
            self.roots.append(root)

    def lookup(self, pid, stage, payload):
        expected = canonical(payload)
        for root in self.roots:
            for folder in sorted((root / "rounds").glob("[0-9]*")):
                directory = folder / pid / stage
                path = directory / "response.json"
                if not path.is_file():
                    continue
                record = read(path)
                request_file = record.get("request_file")
                if request_file not in ("request.json", "request-text.json"):
                    continue
                if canonical(read(directory / request_file)) != expected:
                    continue
                if record.get("model") != payload["model"] or not isinstance(record.get("content"), str):
                    continue
                if stage == "plan" and not record["content"].strip():
                    continue
                return path, record
        return None

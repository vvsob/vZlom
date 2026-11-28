"""Read the contest archive and persist experiment records."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile
from zipfile import ZipFile


PROTOCOL = "autonomous-plan-code"


def read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def read_protocol(root: Path):
    protocol = read(root / "protocol.json")
    if protocol.get("version") != 2 or protocol.get("strategy") != PROTOCOL:
        raise ValueError(f"Требуется автономный двухэтапный протокол версии 2: {root}")
    return protocol


def write_json(path: Path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2, allow_nan=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def freeze(path: Path, data):
    if path.exists():
        if read(path) != data:
            raise ValueError(f"Параметры изменились. Выберите новый каталог прогона: {path}")
    else:
        write_json(path, data)


def digest(path: Path):
    h = sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_inputs(archive: Path):
    pairs = {}
    with ZipFile(archive) as z:
        names = z.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Повторяющиеся имена файлов в архиве")
        for name in names:
            match = re.fullmatch(r"([1-9][0-9]*)/\1-([1-9][0-9]*)\.(py|cpp)", name)
            if not match:
                continue
            task, number, _ = match.groups()
            pid = task + "-" + number
            if pid in pairs:
                raise ValueError(f"Два исходника для посылки {pid}")
            pairs[pid] = (z.read(task + "/statement.md").decode("utf-8"), z.read(name).decode("utf-8"))
    if not pairs:
        raise ValueError("В архиве не найдены условия и посылки в формате X/X-Y.py или .cpp")
    return dict(sorted(pairs.items(), key=lambda pair: tuple(map(int, pair[0].split("-")))))

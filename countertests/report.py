"""Compare two judged countertest runs and write a local Markdown report."""

from collections import Counter
from dataclasses import dataclass
from html import escape
import os
from pathlib import Path
from urllib.parse import quote

from .common import read, read_protocol
from .judge import SUCCESS


LABELS = {
    "AC": "Ответ принят",
    "WA": "Неверный ответ",
    "RE": "Ошибка исполнения посылки",
    "TL": "Превышено время",
    "ML": "Превышена память",
    "invalid_input": "Вход нарушает ограничения",
    "no_code": "Нет исполняемого генератора",
    "reference_error": "Ошибка эталона",
    "outside_checker": "Вход вне области проверки",
    "inconsistent": "Повторная проверка дала другой результат",
}


def _ids(values, what):
    if not isinstance(values, list) or any(
        not isinstance(v, str) or not v or v in {".", ".."} or Path(v).name != v
        for v in values
    ):
        raise ValueError(f"Некорректный список {what}")
    if len(set(values)) != len(values):
        raise ValueError(f"Повторяющиеся идентификаторы в {what}")
    return values


def _tag(value, limit=200):
    text = " ".join(str(value).split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return "<code>" + escape(text).replace("|", "&#124;") + "</code>"


def _label(status):
    if status.startswith("generator_"):
        return f"Ошибка генератора ({status.removeprefix('generator_')})"
    if status.startswith("runtime_"):
        return f"Ошибка исполнения посылки ({status.removeprefix('runtime_')})"
    return LABELS.get(status, status)


def _show(ids, order):
    return ", ".join(_tag(i) for i in order if i in ids) or "—"


def _link(folder, path, name):
    relative = os.path.relpath(path.resolve(), folder.resolve())
    return f"[{name}]({quote(relative, safe='/.-_')})"


@dataclass
class _Run:
    path: Path
    protocol: dict
    verdicts: dict
    own: set
    pooled: set

    @classmethod
    def load(cls, path):
        protocol = read_protocol(path)
        metrics = read(path / "metrics.json")
        cohort = _ids(protocol["ids"], "ids")
        targets = _ids(protocol["target_ids"], "target_ids")
        if not set(cohort) <= set(targets):
            raise ValueError("Некоторые источники входов отсутствуют среди проверяемых посылок")
        own = set(_ids(metrics["own"], "own"))
        pooled = set(_ids(metrics["pooled"], "pooled"))
        if not own <= set(cohort) or not own <= pooled or not pooled <= set(targets):
            raise ValueError("Идентификаторы в метриках не согласованы с протоколом")
        verdicts = {pid: read(path / pid / "verdict.json") for pid in cohort}
        seen_own, seen_pooled = set(), set()
        for pid, verdict in verdicts.items():
            for target, result in verdict["against"].items():
                if target not in targets:
                    raise ValueError(f"Неожиданная проверяемая посылка {target}")
                if result["status"] in SUCCESS:
                    seen_pooled.add(target)
                    if target == pid:
                        seen_own.add(pid)
        if seen_own != own or seen_pooled != pooled:
            raise ValueError(f"Сводные метрики не совпадают с вердиктами в {path}")
        return cls(path, protocol, verdicts, own, pooled)

    def own_status(self, pid):
        row = self.verdicts[pid]
        return row["against"].get(pid, {}).get("status", row["status"])

    def witnesses(self, pid):
        return [
            origin for origin, row in self.verdicts.items()
            if row["against"].get(pid, {}).get("status") in SUCCESS
        ]


def _case(run, pid, destination, name, order):
    row = run.verdicts[pid]
    own = row["against"].get(pid, {})
    detail = [f"**{name}** — {_label(run.own_status(pid))}."]
    if "bytes" in row:
        detail.append(f"Размер входа {row['bytes']} байт.")
    if row.get("reference") is not None:
        detail.append(f"Ответ эталона {_tag(row['reference'])}.")
    if own.get("output") is not None and own.get("status") != "AC":
        detail.append(f"Ответ посылки {_tag(own['output'])}.")
    diagnostic = own.get("detail") or row.get("detail")
    if diagnostic:
        detail.append(f"Диагностика {_tag(diagnostic, 280)}.")
    transferred = {p for p, v in row["against"].items() if p != pid and v["status"] in SUCCESS}
    if transferred:
        detail.append(f"На этом входе также обнаружена ошибка у {_show(transferred, order)}.")
    d = run.path / pid
    files = [
        (d / "input.txt", "Вход"),
        (d / "plan" / "response.json", "План модели"),
        (d / "generator.py", "Python-генератор"),
        (d / "code" / "response.json", "Ответ с кодом"),
        (d / "verdict.json", "Вердикты"),
    ]
    detail.extend(_link(destination.parent, file, label) for file, label in files if file.is_file())
    return "- " + " ".join(detail)


def compare(left: Path, right: Path, destination: Path):
    """Write paired gains, losses and per-submission evidence to destination."""
    a, b = _Run.load(Path(left)), _Run.load(Path(right))
    for key in ("archive_sha256", "ids", "target_ids"):
        x, y = a.protocol[key], b.protocol[key]
        if (x != y if key == "archive_sha256" else set(x) != set(y)):
            raise ValueError(f"Прогоны несопоставимы, расходится {key}")
    destination = Path(destination)
    ids, targets = a.protocol["ids"], a.protocol["target_ids"]
    lines = [
        "# Сравнение генерации контрпримеров", "",
        f"В обоих прогонах модель получила {len(ids)} исходных посылок. Для переноса входов "
        f"протокол задаёт {len(targets)} проверяемых посылок тех же задач.",
        f"SHA-256 исходного набора {_tag(a.protocol['archive_sha256'])}.", "",
        "| Прогон | Стратегия | Модель | Лимит выходных токенов | Свои входы | Все входы своей задачи |",
        "|---|---|---|---:|---:|---:|",
    ]
    for name, run in (("Первый", a), ("Второй", b)):
        p = run.protocol
        lines.append(f"| {name} | {_tag(p['strategy'])} | {_tag(p['model'])} | "
                     f"{_tag(p['max_tokens'])} | {len(run.own)}/{len(ids)} | {len(run.pooled)}/{len(targets)} |")
    lines.extend(["", "## Изменения по посылкам", "",
                  "| Метод подсчёта | Прибавились | Выпали |",
                  "|---|---|---|"])
    for label, before, after, order in (
        ("Собственный вход", a.own, b.own, ids),
        ("Любой вход своей задачи", a.pooled, b.pooled, targets),
    ):
        lines.append(f"| {label} | {_show(after - before, order)} | {_show(before - after, order)} |")
    lines += ["", "## Исход собственных попыток", "",
              "| Исход | Первый прогон | Второй прогон |", "|---|---:|---:|"]
    counts = [Counter(run.own_status(pid) for pid in ids) for run in (a,b)]
    for s in sorted(counts[0].keys() | counts[1].keys()):
        lines.append(f"| {_label(s)} | {counts[0][s]} | {counts[1][s]} |")
    lines += ["", "## Разбор попыток", ""]
    for pid in ids:
        lines += [f"### {_tag(pid)}", "", _case(a,pid,destination,"Первый прогон",targets),
                  _case(b,pid,destination,"Второй прогон",targets), ""]
    lines += ["## Источники подтверждённых входов", "",
              "В ячейке указаны идентификаторы посылок, по которым модель построила сработавший вход.",
              "", "| Проверяемая посылка | Первый прогон | Второй прогон |", "|---|---|---|"]
    for pid in targets:
        lines.append(f"| {_tag(pid)} | {_show(a.witnesses(pid), ids)} | {_show(b.witnesses(pid), ids)} |")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return destination

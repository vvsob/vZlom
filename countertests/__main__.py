"""Command-line entry point. Run with python3 -m countertests."""
import argparse
import fcntl
from pathlib import Path
import sys
from zipfile import BadZipFile

from . import common, generation, judge, report


def parser():
    cli = argparse.ArgumentParser(prog="python3 -m countertests", description="Генерация и проверка контртестов для архива конкурса.")
    commands = cli.add_subparsers(dest="command", required=True)
    for name, help_text in (("run", "сгенерировать и проверить"), ("generate", "только сгенерировать"),
                            ("judge", "проверить сохранённые ответы локально")):
        p = commands.add_parser(name, help=help_text)
        p.add_argument("--archive", required=True, type=Path)
        p.add_argument("--run-dir", required=True, type=Path)
        if name != "judge":
            p.add_argument("--strategy", choices=generation.STRATEGIES, default="oracle-slots")
            p.add_argument("--ids", nargs="+", help="например 1-1 4-3; по умолчанию все")
            p.add_argument("--max-tokens", type=positive, default=2048)
            p.add_argument("--workers", type=positive, default=3, help="параллельные запросы к модели")
            p.add_argument("--reuse-plans", type=Path, help="каталог прогона с теми же планирующими запросами")
        if name != "generate":
            p.add_argument("--jobs", type=positive, default=2, help="число параллельных локальных проверок")
    p = commands.add_parser("compare", help="сопоставить два проверенных прогона")
    p.add_argument("left", type=Path)
    p.add_argument("right", type=Path)
    p.add_argument("--out", type=Path, required=True)
    return cli


def positive(s):
    n = int(s)
    if n < 1:
        raise argparse.ArgumentTypeError("требуется положительное целое число")
    return n


def execute(args):
    if args.command == "compare":
        report.compare(args.left, args.right, args.out)
        print(args.out)
        return
    archive = args.archive.resolve(strict=True)
    root = args.run_dir.resolve()
    if args.command == "judge" and not (root / "protocol.json").is_file():
        raise ValueError("В каталоге прогона отсутствует protocol.json")
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Другой процесс уже обрабатывает этот каталог") from None
        fingerprint = common.digest(archive)
        if args.command in ("generate", "run"):
            cases = common.load_inputs(archive)
            ids = args.ids or list(cases)
            if len(set(ids)) != len(ids) or set(ids) - set(cases):
                raise ValueError("Неизвестные или повторяющиеся идентификаторы посылок")
            selected = set(ids)
            ids = [pid for pid in cases if pid in selected]
            tasks = {p.split("-")[0] for p in ids}
            protocol = dict(version=1, archive_sha256=fingerprint, ids=ids,
                            target_ids=[p for p in cases if p.split("-")[0] in tasks],
                            strategy=args.strategy, model=generation.MODEL,
                            endpoint=generation.ENDPOINT, max_tokens=args.max_tokens)
            common.freeze(root / "protocol.json", protocol)
            if args.reuse_plans:
                parent = common.read(args.reuse_plans / "protocol.json")
                if parent["archive_sha256"] != fingerprint or not set(ids).issubset(parent["ids"]):
                    raise ValueError("Сохранённые планы относятся к другому архиву или набору посылок")
                if args.reuse_plans.resolve() == root:
                    raise ValueError("Для повторного использования планов нужен отдельный исходный прогон")
            generation.generate(archive, root, ids, args.strategy, args.max_tokens, args.workers, args.reuse_plans)
        if args.command in ("judge", "run"):
            if common.read(root / "protocol.json")["archive_sha256"] != fingerprint:
                raise ValueError("Контрольная сумма входного архива изменилась")
            judge.score(archive, root, args.jobs)
            m = common.read(root / "metrics.json")
            p = common.read(root / "protocol.json")
            print(f"Собственные тесты: {len(m['own'])}/{len(p['ids'])}. С переносом: {len(m['pooled'])}/{len(p['target_ids'])}.")
            print(root / "metrics.json")


def main():
    args = parser().parse_args()
    try:
        execute(args)
    except (ValueError, OSError, RuntimeError, BadZipFile, KeyError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

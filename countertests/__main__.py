"""Run local search policies or submit countertests through the contest platform."""

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time
from zipfile import BadZipFile

from . import combined, common, online


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("required a positive integer")
    return number


def parser():
    cli = argparse.ArgumentParser(prog="python3 -m countertests")
    commands = cli.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="найти и проверить контртесты")
    run.add_argument("--archive", required=True, type=Path)
    run.add_argument("--run-dir", required=True, type=Path)
    run.add_argument("--ids", nargs="+", help="submission IDs; by default all archive submissions")
    run.add_argument("--policy", choices=["combined", "resource12", "online"],
                     help="по умолчанию combined: resource12 и coverage16 с math-portfolio параллельно")
    run.add_argument("--rounds", type=positive, help="в combined предел каждой политики, по умолчанию 10")
    run.add_argument("--max-tokens", type=positive, help="по умолчанию 4096")
    run.add_argument("--workers", type=positive, default=1, help="параметр режима online; в combined все ID параллельны")
    run.add_argument("--target-own", type=positive)
    status = commands.add_parser("status", help="read a platform submission verdict")
    status.add_argument("submission_id")
    commands.add_parser("progress", help="read team progress from the platform")
    replay = commands.add_parser("replay", help="измерить CPU и память на ранее отправленных входах")
    replay.add_argument("--archive", required=True, type=Path)
    replay.add_argument("--source-run", required=True, type=Path)
    replay.add_argument("--run-dir", required=True, type=Path)
    replay.add_argument("--ids", nargs="+")
    replay.add_argument("--repeats", type=positive, default=2)
    return cli


def execute(args):
    if args.command == "status":
        print(json.dumps(online.platform_status(args.submission_id), ensure_ascii=False))
        return
    if args.command == "progress":
        print(json.dumps(online.platform_progress(), ensure_ascii=False))
        return
    archive = args.archive.resolve(strict=True)
    root = args.run_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    with (root / ".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another process is already using this run directory") from None
        if args.command == "replay":
            from . import replay
            replay.run(archive, args.source_run, root, args.ids, args.repeats)
            print(root / "metrics.json")
            return
        saved = common.read(root / "protocol.json") if (root / "protocol.json").is_file() else {}
        policy = args.policy or saved.get("policy") or ("online" if saved.get("version") in (3, 4) else "combined")
        max_tokens = args.max_tokens or saved.get("max_tokens", 4096)
        if policy in ("combined", "resource12"):
            policies = combined.POLICIES if policy == "combined" else ("resource12",)
            limit = combined.ROUND_LIMIT if policy == "combined" else 12
            metrics = combined.run(
                archive, root, ids=args.ids or saved.get("ids"),
                rounds_per_policy=args.rounds or saved.get("rounds_per_policy", limit),
                workers=args.workers, max_tokens=max_tokens, target=args.target_own or saved.get("target"),
                policies=policies,
            )
            print(f"Подтверждено платформой: {len(metrics['own'])}/{metrics['total']}.")
            print(root / "metrics.json")
            return
        if policy != "online":
            raise ValueError(f"Неизвестная политика сохранённого прогона: {policy}")
        while True:
            try:
                metrics = online.run(archive, root, ids=args.ids, rounds=args.rounds or 16,
                                     max_tokens=max_tokens, workers=args.workers,
                                     target=args.target_own)
                break
            except RuntimeError as exc:
                if not str(exc).startswith("Platform connection failed:"):
                    raise
                print(f"Сеть платформы недоступна ({exc}); повтор через 15 секунд.",
                      file=sys.stderr, flush=True)
                time.sleep(15)
    print(f"Подтверждено платформой: {len(metrics['own'])}/{metrics['total']}.")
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

"""Online countertest runner. The contest platform performs all judging."""

import argparse
import fcntl
import json
from pathlib import Path
import sys
import time
from zipfile import BadZipFile

from . import online


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("required a positive integer")
    return number


def parser():
    cli = argparse.ArgumentParser(prog="python3 -m countertests")
    commands = cli.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="generate, submit and check countertests online")
    run.add_argument("--archive", required=True, type=Path)
    run.add_argument("--run-dir", required=True, type=Path)
    run.add_argument("--ids", nargs="+", help="submission IDs; by default all archive submissions")
    run.add_argument("--policy", choices=["resource12"], help="локальная проверка генераторов resource12")
    run.add_argument("--rounds", type=positive)
    run.add_argument("--max-tokens", type=positive, default=4096)
    run.add_argument("--workers", type=positive, default=1)
    run.add_argument("--target-own", type=positive)
    status = commands.add_parser("status", help="read a platform submission verdict")
    status.add_argument("submission_id")
    commands.add_parser("progress", help="read team progress from the platform")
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
        if args.policy == "resource12":
            from . import resource12
            metrics = resource12.run(archive, root, ids=args.ids, rounds=args.rounds or 12,
                                     workers=args.workers, max_tokens=args.max_tokens, target=args.target_own)
            print(f"Подтверждено локально: {len(metrics['own'])}/{metrics['total']}.")
            print(root / "metrics.json")
            return
        while True:
            try:
                metrics = online.run(archive, root, ids=args.ids, rounds=args.rounds or 16,
                                     max_tokens=args.max_tokens, workers=args.workers,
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

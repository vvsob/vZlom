"""Command-line entry point. Run with python3 -m countertests."""
import argparse
import fcntl
from pathlib import Path
import sys
from zipfile import BadZipFile

from . import common, generation, report, rounds, strict
from .completion_cache import CompletionCache


def parser():
    cli = argparse.ArgumentParser(prog="python3 -m countertests", description="Генерация и проверка контртестов для архива конкурса.")
    commands = cli.add_subparsers(dest="command", required=True)
    for name, help_text in (("run", "сгенерировать и проверить"), ("generate", "только сгенерировать"),
                            ("judge", "проверить сохранённые ответы локально")):
        p = commands.add_parser(name, help=help_text)
        p.add_argument("--archive", required=True, type=Path)
        p.add_argument("--run-dir", required=True, type=Path)
        if name != "judge":
            p.add_argument("--policy", choices=("default", "search", "adaptive", "portfolio", "balanced16", "mix16", "fast16", "explore", "diverse16", "quickcheck", "cascade16", "sprint16", "fast16draw", "coverage16", "grammar", "grammar16"),
                           help="фиксированная политика генерации для всех посылок")
            p.add_argument("--strict-own", action=argparse.BooleanOptionalAction, default=None,
                           help="последовательно перепроверять ресурсные сбои и сохранять хеши нестабильных входов")
            p.add_argument("--ac-veto-file", type=Path, help="JSON с архивным SHA-256 и парами id,sha256 ранее принятых входов")
            p.add_argument("--ids", nargs="+", help="например 1-1 4-3; по умолчанию все")
            p.add_argument("--max-tokens", type=positive)
            p.add_argument("--workers", type=positive, default=3, help="параллельные запросы к модели")
        if name == "run":
            p.add_argument("--math-portfolio", action="store_true",
                           help="пакетная coverage16 с фиксированной очередью математических стратегий с раунда 7")
            p.add_argument("--batch-instances", action="store_true",
                           help="со второго раунда coverage16 объединять допустимые примеры по грамматике задачи")
            p.add_argument("--stdin-plan", action="store_true",
                           help="в coverage16 со второго раунда планировать полный stdin для вызова оракула")
            p.add_argument("--latest-attempt-feedback", action="store_true",
                           help="для coverage16 передавать счётчики последней попытки и проверять сериализацию при отказе")
            p.add_argument("--completion-cache", nargs="+", type=Path, metavar="RUN",
                           help="использовать сохранённые ответы на точные запросы для портфельного прогона")
            p.add_argument("--rounds", type=positive, choices=range(1, rounds.MAX_ROUNDS + 1), metavar="1..16",
                           help="предел автоматических попыток на посылку")
            p.add_argument("--target-own", type=positive, help="остановиться после раунда с этим покрытием")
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
            saved = common.read_protocol(root) if (root / "protocol.json").exists() else {}
            policy = args.policy or (saved.get("policy", "default") if saved else "portfolio")
            strict_enabled = args.strict_own
            if strict_enabled is None:
                strict_enabled = (saved.get("strict_own", False) if saved else policy in rounds.COMPOSITE_POLICIES) or bool(args.ac_veto_file)
            max_tokens = args.max_tokens or saved.get("max_tokens", generation.DEFAULT_MAX_TOKENS)
            ids = args.ids or saved.get("ids", list(cases))
            if len(set(ids)) != len(ids) or set(ids) - set(cases):
                raise ValueError("Неизвестные или повторяющиеся идентификаторы посылок")
            selected = set(ids)
            ids = [pid for pid in cases if pid in selected]
            tasks = {p.split("-")[0] for p in ids}
            protocol = dict(version=2, archive_sha256=fingerprint, ids=ids,
                            target_ids=[p for p in cases if p.split("-")[0] in tasks],
                            strategy=generation.PROTOCOL, model=generation.MODEL,
                            endpoint=generation.ENDPOINT, max_tokens=max_tokens)
            if saved.get("math_portfolio") or getattr(args, "math_portfolio", False):
                if policy != "coverage16":
                    raise ValueError("Математическая очередь используется в coverage16")
                protocol.update(math_portfolio=True, batch_inputs_from_round=2, stdin_plan=True,
                                latest_attempt_feedback=True, normal_outputs_only=True)
            if saved.get("batch_inputs_from_round") or getattr(args, "batch_instances", False):
                if policy != "coverage16":
                    raise ValueError("Пакетная генерация используется в coverage16")
                protocol["batch_inputs_from_round"] = 2
            if saved.get("stdin_plan") or getattr(args, "stdin_plan", False):
                if policy != "coverage16":
                    raise ValueError("План полного stdin используется в coverage16")
                protocol["stdin_plan"] = True
            if saved.get("latest_attempt_feedback") or getattr(args, "latest_attempt_feedback", False):
                if policy != "coverage16":
                    raise ValueError("Последняя попытка используется экспериментом coverage16")
                protocol["latest_attempt_feedback"] = True
            if saved.get("retry_diagnostics"):
                protocol["retry_diagnostics"] = True
            if policy != "default":
                protocol["policy"] = policy
            if strict_enabled:
                protocol["strict_own"] = True
            if args.ac_veto_file:
                if not strict_enabled:
                    raise ValueError("Файл AC-входов требует строгого режима")
                normalized = strict.import_veto(args.ac_veto_file, fingerprint, cases)
                if saved and "ac_veto_sha256" not in saved:
                    raise ValueError("Добавлять AC-файл можно только при создании прогона")
                common.freeze(root / "strict-ac-veto.json", normalized)
                protocol["ac_veto_sha256"] = common.digest(root / "strict-ac-veto.json")
            elif "ac_veto_sha256" in saved:
                protocol["ac_veto_sha256"] = saved["ac_veto_sha256"]
            common.freeze(root / "protocol.json", protocol)
            if args.command == "generate":
                rounds.first_round(archive, root, protocol, args.workers)
        if args.command in ("judge", "run"):
            protocol = common.read_protocol(root)
            if protocol["archive_sha256"] != fingerprint:
                raise ValueError("Контрольная сумма входного архива изменилась")
            if args.command == "run":
                settings = common.read(root / "policy.json") if (root / "policy.json").exists() else {}
                caches = args.completion_cache or settings.get("completion_caches", [])
                limit = args.rounds or settings.get("rounds", rounds.MAX_ROUNDS)
                if not 1 <= limit <= rounds.MAX_ROUNDS:
                    raise ValueError("Этот сохранённый прогон превышает предел в 16 раундов. Для новой генерации выберите новый каталог.")
                target = args.target_own or settings.get("target_own")
                if caches and protocol.get("policy") not in rounds.COMPOSITE_POLICIES:
                    raise ValueError("Кэш прежних ответов доступен для портфельного прогона")
                cache = CompletionCache(caches, protocol, root) if caches else None
                rounds.evaluate(archive, root, protocol, workers=args.workers, jobs=args.jobs,
                                max_rounds=limit, target=target, completion_cache=cache)
            else:
                limit = common.read(root / "policy.json")["rounds"] if (root / "policy.json").exists() else 1
                rounds.evaluate(archive, root, protocol, jobs=args.jobs, max_rounds=limit)
            m = common.read(root / "metrics.json")
            p = protocol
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

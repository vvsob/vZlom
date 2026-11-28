"""Cold replays, sticky resource vetoes and autonomous policy resume."""
import copy
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import common, generation, judge, rounds, strict
from countertests.__main__ import main


def make_archive(path):
    with ZipFile(path, "w") as z:
        z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ.\n"
                   "Найдите НОД.\n**Ввод**\n```\n12\n14\n```\n**Вывод**\n```\n2\n```\n")
        z.writestr("2/2-correct.py", "import math\nprint(math.gcd(int(input()),int(input())))")
        z.writestr("2/2-1.py", "print(min(int(input()),int(input())))")


class StrictTests(unittest.TestCase):
    def test_cold_ac_stays_vetoed_even_if_identical_input_later_repeats_tl(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "run", Path(tmp) / "contest.zip"
            make_archive(archive)
            p = dict(ids=["2-1"], target_ids=["2-1"], version=2, strategy=generation.PROTOCOL,
                     strict_own=True, archive_sha256=common.digest(archive), max_tokens=4096)
            data = "8\n8\n"
            h = sha256(data.encode()).hexdigest()
            n = 0
            previous = judge.run_target

            def run(task, program, arg, ctx, expected):
                nonlocal n
                if arg == data:
                    n += 1
                    return {"status": "AC" if n == 6 else "TL"}
                return previous(task, program, arg, ctx, expected)

            calls = 0
            def reply(req, key):
                nonlocal calls
                if "response_format" in req:
                    calls += 1
                    values = (8, 8) if calls < 3 else (6, 9)
                    answer = json.dumps({"python_lines": [f"print({v})" for v in values]})
                else:
                    answer = "My independent plan"
                return {"choices": [{"message": {"content": answer}}]}

            with patch.object(generation, "_credential", return_value="local"), patch.object(
                    generation, "_post", side_effect=reply), patch.object(judge, "run_target", side_effect=run):
                for _ in range(2):
                    self.assertEqual(rounds.evaluate(archive, root, p, workers=1, max_rounds=4)["own"], ["2-1"])
                    self.assertEqual(n, 11)
                    self.assertEqual(calls, 3)
            self.assertEqual(common.read(root / "rounds/01/2-1/strict-own.json")["observations"], ["AC"])
            for i in ("01", "02"):
                self.assertEqual(common.read(root / "rounds" / i / "2-1/verdict.json")["against"]["2-1"]["status"], "inconsistent")
            self.assertEqual(common.read(root / "strict-own/2-1" / (h + ".json"))["observed"], "AC")
            self.assertEqual((root / "2-1/input.txt").read_bytes(), b"6\n9\n")

    def test_external_veto_only_accepts_id_hash_pairs(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            h = "a" * 64
            doc = {"archive_sha256": h, "accepted": [{"id": "2-1", "sha256": h}]}
            p = root / "source.json"
            common.write_json(p, doc)
            self.assertEqual(strict.import_veto(p, h, {"2-1"}), doc)
            with self.assertRaises(ValueError):
                strict.import_veto(p, "b" * 64, {"2-1"})
            bad = copy.deepcopy(doc)
            bad["accepted"][0]["input"] = "data"
            common.write_json(p, bad)
            with self.assertRaises(ValueError):
                strict.import_veto(p, h, {"2-1"})

    def test_clean_defaults_and_legacy_resume_with_omitted_options(self):
        with TemporaryDirectory() as tmp:
            root, archive = Path(tmp) / "run", Path(tmp) / "archive.zip"
            make_archive(archive)
            def cli(*args):
                with patch.object(sys, "argv", ["countertests", "run", "--archive", str(archive),
                                                "--run-dir", str(root), *args]):
                    self.assertEqual(main(), 0)
            def evaluate(archive, out, protocol, **kwargs):
                common.write_json(out / "metrics.json", {"own": [], "pooled": []})
            with patch.object(rounds, "evaluate", side_effect=evaluate) as run:
                cli()
                proto = common.read(root / "protocol.json")
                self.assertEqual(proto["policy"], "portfolio")
                self.assertTrue(proto["strict_own"])
                self.assertEqual(run.call_args.kwargs["max_rounds"], 16)
                # Simulate an actual pre-change controller run.
                del proto["strict_own"]
                del proto["policy"]
                proto.pop("portfolio_lanes", None)
                proto["max_tokens"] = 321
                common.write_json(root / "protocol.json", proto)
                common.write_json(root / "policy.json", {"rounds": 4, "target_own": 1})
                cli()
                self.assertEqual(common.read(root / "protocol.json"), proto)
                self.assertEqual(run.call_args.kwargs["max_rounds"], 4)
                self.assertEqual(run.call_args.kwargs["target"], 1)

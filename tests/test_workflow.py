"""Run the CLI and the real local judge against deterministic model responses."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import generation, stress
from countertests.__main__ import main
from countertests.common import read


class Workflow(unittest.TestCase):
    def test_run_resume_and_compare(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            reference = "from math import gcd\nprint(gcd(int(input()), int(input())))\n"
            with ZipFile(archive, "w") as z:
                z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ памяти.\n"
                           "Найдите НОД двух натуральных чисел, по одному в строке.\n"
                           "**Ввод**\n```\n12\n14\n```\n**Вывод**\n```\n2\n```\n")
                z.writestr("2/2-correct.py", reference)
                z.writestr("2/2-1.py", "print(min(int(input()), int(input())))\n")
                z.writestr("2/2-2.py", "print(0)\n")
            first, second = root / "first", root / "second"

            def cli(*args):
                with patch.object(sys, "argv", ["countertests", *map(str, args)]):
                    self.assertEqual(main(), 0)

            def reply(payload, key):
                self.assertEqual(key, "dummy-team-token")
                contents = [m["content"] for m in payload["messages"]]
                self.assertFalse(any(reference in c or "print(0)" in c for c in contents))
                answer = "Test 6 and 9; gcd is 3."
                if "response_format" in payload:
                    if payload["response_format"] == stress.FORMAT:
                        # The first input agrees; the generated Python must try another.
                        blocks = {k: ["print(6)", "print(6)"] for k in stress.SLOTS}
                        blocks["slot_1"] = ["print(6)", "print(9)"]
                        answer = json.dumps(blocks)
                    elif generation.ORACLE in contents[-1] or generation.LOOP in contents[-1]:
                        answer = json.dumps({"python_lines": [
                            "for candidate in ('6\\n6\\n', '6\\n9\\n'):",
                            "    correct = run_reference(candidate).split()",
                            "    actual = run_submission(candidate).split()",
                            "    if correct != actual and not agrees(candidate):",
                            "        print(candidate, end='')",
                            "        break",
                        ]})
                    else:
                        answer = json.dumps({"python_lines": ["print(6)", "print(9)"]})
                return {"model": generation.MODEL, "choices": [{"message": {"content": answer}}]}

            with patch.dict(os.environ, {"TEAM_API_KEY": "dummy-team-token"}), patch.object(
                    generation, "_post", side_effect=reply) as api:
                cli("run", "--archive", archive, "--run-dir", first, "--ids", "2-1", "--strategy", "last")
                self.assertEqual(api.call_count, 2)
                cli("generate", "--archive", archive, "--run-dir", first, "--ids", "2-1", "--strategy", "last")
                self.assertEqual(api.call_count, 2)
                cli("run", "--archive", archive, "--run-dir", second, "--ids", "2-1",
                    "--strategy", "search", "--reuse-plans", first)
                self.assertEqual(api.call_count, 3)
                cli("judge", "--archive", archive, "--run-dir", second)
                self.assertEqual(api.call_count, 3)
                cli("compare", first, second, "--out", root / "comparison.md")
                for arm in ("oracle", "oracle-slots", "oracle-loop"):
                    branch = root / arm
                    cli("run", "--archive", archive, "--run-dir", branch, "--ids", "2-1",
                        "--strategy", arm, "--reuse-plans", first)
                    verdict = read(branch / "2-1/verdict.json")
                    self.assertTrue(verdict["oracles"]["printed_known_disagreement"])
                    self.assertEqual(verdict["oracles"]["runs"], {"reference": 2, "submission": 2})
                    self.assertEqual((branch / "confirmed/2-1.in").read_bytes(), b"6\n9\n")
                    if arm in ("oracle", "oracle-loop"):
                        self.assertEqual(verdict["oracles"]["calls"], {"reference": 2, "submission": 2, "compare": 1})
            for folder in (first, second):
                metrics = read(folder / "metrics.json")
                self.assertEqual(metrics["own"], ["2-1"])
                self.assertEqual(metrics["pooled"], ["2-1", "2-2"])
                self.assertEqual((folder / "confirmed/2-2.in").read_bytes(), b"6\n9\n")
                for f in folder.rglob("*.json"):
                    self.assertNotIn("dummy-team-token", f.read_text())
            self.assertIn("2-2", (root / "comparison.md").read_text())


if __name__ == "__main__":
    unittest.main()

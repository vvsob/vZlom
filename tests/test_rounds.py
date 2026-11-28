"""End-to-end retry selection using a local API stub and the actual judge."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import generation, rounds
from countertests.common import digest, read


class RoundTests(unittest.TestCase):
    def test_retry_only_unresolved_and_resume(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "problems.zip"
            out = root / "run"
            with ZipFile(archive, "w") as z:
                z.writestr("2/statement.md", "Лимиты первого этапа: 2 секунды CPU, 256 МиБ.\n"
                           "Найдите НОД двух натуральных чисел.\n"
                           "**Ввод**\n```\n12\n14\n```\n**Вывод**\n```\n2\n```\n")
                z.writestr("2/2-correct.py", "import math\nprint(math.gcd(int(input()),int(input())))")
                z.writestr("2/2-1.py", "print(0)")
                z.writestr("2/2-2.py", "print(min(int(input()), int(input())))")
            ids = ["2-1", "2-2"]
            protocol = dict(ids=ids, target_ids=ids, version=2, strategy=generation.PROTOCOL, archive_sha256=digest(archive),
                            max_tokens=4096)
            def reply(payload, key):
                user = payload["messages"][1]["content"]
                is_retry = "Your earlier plan" in user
                if "response_format" not in payload:
                    if is_retry:
                        self.assertIn('Local execution status\n{"status": "AC"', user)
                        self.assertIn("Initial model plan", user)
                        self.assertIn("print(min(", user)
                    content = "Changed model plan" if is_retry else "Initial model plan"
                else:
                    lines = ["print(6)", "print(9)" if "Changed model plan" in user else "print(6)"]
                    content = json.dumps({"python_lines": lines})
                return {"choices": [{"message": {"content": content}}]}
            with patch.object(generation, "_credential", return_value="test"), patch.object(
                    generation, "_post", side_effect=reply) as api:
                for run in range(2):
                    result = rounds.evaluate(archive, out, protocol, workers=1, jobs=1, max_rounds=3)
                    self.assertEqual(result["own"], ids)
                    self.assertEqual(api.call_count, 6)
                    summary = read(out / "rounds.json")
                    self.assertEqual([r["attempted"] for r in summary], [ids, ["2-2"]])
                    self.assertEqual([r["new_own"] for r in summary], [["2-1"], ["2-2"]])
                    self.assertEqual((out / "2-2/input.txt").read_bytes(), b"6\n9\n")
                    self.assertEqual((out / "confirmed/2-1.in").read_bytes(), b"6\n6\n")

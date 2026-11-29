"""Online pipeline uploads generated files and trusts only platform verdicts."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from countertests import online


class OnlineTests(unittest.TestCase):
    def test_round_upload_and_resume(self):
        with TemporaryDirectory() as scratch:
            root = Path(scratch)
            archive = root / "problems.zip"
            with ZipFile(archive, "w") as source:
                source.writestr("1/statement.md", "# Test\nPrint one number")
                source.writestr("1/1-correct.py", "print(1)")
                source.writestr("1/1-1.py", "print(0)")
            uploads = []

            def model(messages, max_tokens, token):
                self.assertEqual(token, "test-token")
                if messages[0]["content"] == online.PLAN_SYSTEM:
                    return {"content": "Use the smallest legal input", "finish_reason": "stop"}
                return {"content": json.dumps({"input": "1\n"}), "finish_reason": "stop"}

            def platform(path, token, *, body=None, headers=None, retries=3):
                self.assertEqual(token, "test-token")
                if path == "/api/v1/submissions":
                    self.assertEqual(headers["X-Filename"], "submission.zip")
                    uploaded = root / "uploaded.zip"
                    uploaded.write_bytes(body)
                    with ZipFile(uploaded) as z:
                        uploads.append((z.namelist(), z.read("1-1.in")))
                    return {"submission_id": "abc"}
                self.assertEqual(path, "/api/v1/submissions/abc")
                return {"state": "DONE", "submission_id": "abc", "results": {"1-1": "HACKED"}}

            with patch.object(online, "credential", return_value="test-token"), patch.object(
                online, "_model", side_effect=model
            ) as calls, patch.object(online, "request_json", side_effect=platform):
                first = online.run(archive, root / "run", rounds=2)
                second = online.run(archive, root / "run", rounds=2)
            self.assertEqual(first, second)
            self.assertEqual(first["own"], ["1-1"])
            self.assertEqual(first["rounds"], 1)
            self.assertEqual(uploads, [(["1-1.in"], b"1\n")])
            self.assertEqual(calls.call_count, 2)

    def test_invalid_model_input_is_not_uploaded(self):
        self.assertFalse(online._valid_input(""))
        self.assertFalse(online._valid_input("x\x00y"))
        self.assertEqual(online._parse_input('{"input":"2\\n1 2\\n"}'), "2\n1 2\n")
        self.assertEqual(online._parse_input('{"chunks":[{"text":"2\\n"},{"repeat":"1 ","count":2}]}'), "2\n1 1 ")
        self.assertEqual(online._parse_input("not JSON"), "")


if __name__ == "__main__":
    unittest.main()

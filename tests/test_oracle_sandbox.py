import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from countertests import sandbox
from countertests.oracle_sandbox import OracleError, run_with_oracles


class OracleSandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if sys.platform != "linux" or not Path("/usr/bin/systemd-run").exists():
            raise unittest.SkipTest("requires the Linux sandbox")
        probe = subprocess.run(["systemctl", "--user", "show-environment"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if probe.returncode:
            raise unittest.SkipTest("requires the user systemd manager")

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_live_reference_and_submission(self):
        ref = sandbox.prepare("n = int(input())\nprint(n * n)", "Python 3", self.root / "progs")
        sub = sandbox.prepare("n = int(input())\nprint(2 * n)", "Python 3", self.root / "progs")
        def backend(kind, data):
            if kind == "compare":
                return sandbox.run(ref, data, 2, 64) == sandbox.run(sub, data, 2, 64)
            return sandbox.run(ref if kind == "reference" else sub, data, 2, 64)
        code = (
            "for n in (2, 3, 4):\n"
            "    s = str(n) + '\\n'\n"
            "    if not agrees(s):\n"
            "        assert run_reference(s) == '9\\n' and run_submission(s) == '6\\n'\n"
            "        print(n)\n"
            "        break\n"
        )
        result = run_with_oracles(code, self.root / "work", backend)
        self.assertEqual(result.output, "3\n")
        self.assertEqual(result.queries, 4)
        self.assertEqual(result.calls, {"compare": 2, "reference": 1, "submission": 1})

    def test_lossless_utf8_frames_and_output(self):
        data = "Привет\r\n@countertests-query@\x00é\n" * 9000
        code = f"value = {data!r}\nassert run_reference(value) == value\nprint('тест\\r\\n', end='')"
        result = run_with_oracles(code, self.root, lambda k, value: value)
        self.assertEqual(result.output, "тест\r\n")
        self.assertEqual(result.queries, 1)

    def test_callback_error_caught_and_budget(self):
        seen = []
        def backend(kind, data):
            seen.append((kind, data))
            raise OracleError("invalid_input", "incorrect line count")
        code = (
            "try: run_reference('bad')\n"
            "except OracleError as e: assert e.kind == 'invalid_input' and e.detail == '' and str(e) == 'invalid_input'\n"
            "try: agrees('second')\n"
            "except OracleError as e: assert e.kind == 'query_limit'\n"
            "print(1)"
        )
        result = run_with_oracles(code, self.root, backend, max_queries=1)
        self.assertEqual(seen, [("reference", "bad")])
        self.assertEqual(result.queries, 1)
        self.assertEqual(result.output, "1\n")
        with self.assertRaises(OracleError) as err:
            run_with_oracles("agrees('x')", self.root, backend, max_queries=0)
        self.assertEqual((err.exception.kind, err.exception.queries), ("query_limit", 0))

    def test_parent_enforces_budget_on_raw_protocol(self):
        code = "import os\nos.write(2, b'@countertests-query@[\"compare\",\"eA==\"]\\n')"
        with self.assertRaises(OracleError) as err:
            run_with_oracles(code, self.root, self.fail, max_queries=0)
        self.assertEqual(err.exception.kind, "query_limit")

    def test_file_env_and_process_isolation(self):
        secret = self.root / "private-token"
        secret.write_text("sentinel")
        code = (
            "import os, socket, subprocess\n"
            "assert 'ORACLE_TEST_TOKEN' not in os.environ\n"
            f"for forbidden in (lambda: open({str(secret)!r}), lambda: socket.socket(), "
            "lambda: subprocess.run(['/bin/true'])):\n"
            "    try: forbidden()\n"
            "    except OSError: pass\n"
            "    else: raise AssertionError('permission escape')\n"
            "print(8)"
        )
        with patch.dict(os.environ, {"ORACLE_TEST_TOKEN": "sentinel"}):
            result = run_with_oracles(code, self.root, self.fail)
        self.assertEqual(result.output, "8\n")
        self.assertEqual(result.queries, 0)

    def test_exception_sanitized_and_nonzero_stdout_discarded(self):
        def backend(kind, data):
            raise RuntimeError("sensitive-host-detail")
        with self.assertRaises(OracleError) as err:
            run_with_oracles("print('partial')\nrun_reference('x')", self.root, backend)
        self.assertEqual(err.exception.kind, "callback_error")
        self.assertNotIn("sensitive-host-detail", str(err.exception))
        self.assertEqual(err.exception.calls, {"reference": 1})

    def test_cpu_limit_is_reported(self):
        with patch("countertests.oracle_sandbox._CPU", 1):
            with self.assertRaises(OracleError) as err:
                run_with_oracles("while True: pass", self.root, self.fail)
        self.assertEqual(err.exception.kind, "timeout")

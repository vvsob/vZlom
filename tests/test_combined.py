"""The default CLI races the two local policies on each selected submission."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event
import unittest
from zipfile import ZipFile
from unittest.mock import patch

from countertests import __main__ as cli, common, generation, online
from test_strict import make_archive


class CombinedTests(unittest.TestCase):
    def setUp(self):
        progress = patch("countertests.platform_batches.team_progress", return_value={"results": {}})
        progress.start()
        self.addCleanup(progress.stop)
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "run"
        self.archive = Path(temp.name) / "problems.zip"
        make_archive(self.archive)
        self.args = cli.parser().parse_args(["run", "--archive", str(self.archive),
                                             "--run-dir", str(self.root)])

    def test_old_online_policy_is_rejected(self):
        with self.assertRaises(SystemExit):
            cli.parser().parse_args(["run", "--archive", str(self.archive), "--run-dir",
                                     str(self.root), "--policy", "online"])

    def test_new_task_uses_sandbox_oracles_and_platform_without_builtin_checker(self):
        with ZipFile(self.archive, "w") as archive:
            archive.writestr("11/statement.md", "Лимиты соревнования: 2 секунды CPU, 256 МиБ\n\n"
                             "# New task\nRead a word and print its length.")
            archive.writestr("11/11-correct.py", "print(len(input()))")
            archive.writestr("11/11-1.py", "print('  4  ')")
        self.args.rounds = 1
        uploads = []

        def model(req, key):
            prompt = req["messages"][-1]["content"]
            content = "Test a three-letter word."
            if "Your own plan" in prompt:
                content = ("def candidate():\n"
                           "    assert run_reference('abc\\n').strip() == '3'\n"
                           "    assert run_submission('abc\\n').strip() == '4'\n"
                           "    assert agrees('abcd\\n')\n"
                           "    assert not agrees('abc\\n')\n"
                           "    return 'abc\\n'\n"
                           "def make_cases(): yield candidate()\n"
                           "def size_bounds(): return (1, 1)\n"
                           "def make_case(n): return candidate()")
            return {"choices": [{"message": {"content": content}}]}

        def platform(path, token, *, body=None, **kwargs):
            if body is not None:
                from io import BytesIO
                with ZipFile(BytesIO(body)) as bundle:
                    uploads.append(bundle.read("11-1.in"))
                return {"submission_id": "new-task"}
            return {"state": "DONE", "results": {"11-1": "HACKED"}}

        with patch.object(online, "credential", return_value="test"), \
             patch.object(online, "request_json", side_effect=platform), \
             patch.object(generation, "_credential", return_value="test"), \
             patch.object(generation, "_post", side_effect=model):
            cli.execute(self.args)
        self.assertEqual(uploads, [b"abc\n"])
        self.assertEqual(common.read(self.root / "metrics.json")["own"], ["11-1"])

    def test_resource_stops_coverage_and_survives_resume(self):
        self.exercise_race("resource12")

    def test_coverage_stops_resource_and_survives_resume(self):
        self.exercise_race("coverage16")

    def exercise_race(self, expected_policy):
        both_planning = Barrier(2, timeout=15)
        release_plan = Event()
        calls = []

        def model(request, key):
            system, user = [message["content"] for message in request["messages"]]
            resource = "size_bounds()" in user
            calls.append((resource, system))
            if "Your own plan" in user:
                self.assertEqual(resource, expected_policy == "resource12")
                if resource:
                    content = "def size_bounds(): return (1, 1)\ndef make_case(n): return '6\\n9\\n'"
                else:
                    content = ("def make_cases():\n"
                               "    data = '6\\n9\\n'\n"
                               "    assert run_submission(data).strip() == '6'\n"
                               "    assert run_reference(data).strip() == '3'\n"
                               "    assert not agrees(data)\n"
                               "    yield data")
            else:
                both_planning.wait()
                if resource != (expected_policy == "resource12"):
                    self.assertTrue(release_plan.wait(30))
                content = "An independent synthetic plan"
            return {"choices": [{"message": {"content": content}}]}

        winner = self.root / "first-confirmed/2-1.json"
        # Signal the test after the winner receipt has actually reached disk.
        write = common.write_json
        def observe(path, data):
            write(path, data)
            if path == winner:
                release_plan.set()

        uploads = []
        def platform(path, token, *, body=None, headers=None, **kwargs):
            if path == "/api/v1/submissions":
                from io import BytesIO
                with ZipFile(BytesIO(body)) as archive:
                    uploads.append((archive.namelist(), archive.read("2-1.in")))
                return {"submission_id": "sid"}
            self.assertEqual(path, "/api/v1/submissions/sid")
            return {"state": "DONE", "results": {"2-1": "HACKED"}}

        with patch("countertests.judge.compare", side_effect=AssertionError("unexpected local judging")), \
             patch("countertests.judge.score", side_effect=AssertionError("unexpected local judging")), \
             patch.object(online, "credential", return_value="test"), patch.object(online, "request_json", side_effect=platform), \
             patch.object(common, "write_json", side_effect=observe), \
             patch.object(generation, "_credential", return_value="test"), \
             patch.object(generation, "_post", side_effect=model):
            cli.execute(self.args)
            receipt = common.read(winner)
            cli.execute(self.args)
        self.assertEqual(uploads, [(["2-1.in"], b"6\n9\n")])
        self.assertEqual(receipt["submission_id"], "sid")
        self.assertEqual(len(calls), 3)
        self.assertEqual(common.read(winner), receipt)
        self.assertEqual((receipt["policy"], receipt["round"]), (expected_policy, 1))
        self.assertEqual(common.read(self.root / "metrics.json")["own"], ["2-1"])
        self.assertEqual((self.root / "confirmed/2-1.in").read_bytes(), b"6\n9\n")

    def test_server_rejection_overrides_local_wa_and_duplicate_input_uploads_once(self):
        self.args.rounds = 2
        uploads = []
        replies = []
        def platform(path, token, **kwargs):
            if path == "/api/v1/submissions":
                uploads.append(path)
                return {"submission_id": "sid"}
            return {"state": "DONE", "results": {"2-1": "NOT_HACKED"}}

        def model(req, key):
            user = req["messages"][-1]["content"]
            replies.append(user)
            if "Your own plan" in user:
                answer = ("def make_cases(): yield '6\\n9\\n'\n"
                          "def size_bounds(): return (1, 1)\n"
                          "def make_case(*args): return '6\\n9\\n'")
            else:
                answer = "Independent plan."
            return {"choices": [{"message": {"content": answer}}]}
        with patch.object(online, "credential", return_value="test"), \
             patch.object(online, "request_json", side_effect=platform), \
             patch.object(generation, "_credential", return_value="test"), \
             patch.object(generation, "_post", side_effect=model):
            cli.execute(self.args)
            self.args.rounds = None
            cli.execute(self.args)
        self.assertEqual(common.read(self.root / "metrics.json")["own"], [])
        self.assertEqual(len(uploads), 1)
        self.assertEqual(len(replies), 8)
        self.assertEqual(sum("Contest platform verdict" in text for text in replies), 4)

    def test_four_ids_and_both_policies_enter_first_plan_concurrently(self):
        ids = ["2-1", "2-2", "2-3", "2-4"]
        with ZipFile(self.archive, "a") as archive:
            for pid in ids[1:]:
                archive.writestr("2/" + pid + ".py", "print(1)")
        self.args.rounds = 1
        self.args.workers = 1
        gate = Barrier(8, timeout=10)
        def model(req, key):
            if "Your own plan" not in req["messages"][-1]["content"]:
                gate.wait()
            return {"choices": [{"message": {"content": "plain text"}}]}
        with patch.object(generation, "_credential", return_value="test"), \
             patch.object(generation, "_post", side_effect=model) as api:
            cli.execute(self.args)
        self.assertEqual(api.call_count, 16)
        for pid in ids:
            for policy in ("resource12", "coverage16"):
                self.assertTrue((self.root / policy / pid / "rounds.json").is_file())

    def test_default_workers_batch_both_ids_and_resume_the_same_upload(self):
        with ZipFile(self.archive, "a") as archive:
            archive.writestr("2/2-2.py", "print(min(int(input()), int(input())))")
        self.args.rounds = 1
        uploads = []
        polls = []
        def platform(path, token, *, body=None, **kwargs):
            if body is not None:
                from io import BytesIO
                with ZipFile(BytesIO(body)) as bundle:
                    uploads.append({name: bundle.read(name) for name in bundle.namelist()})
                return {"submission_id": "shared"}
            polls.append(path)
            if len(polls) == 1:
                raise RuntimeError("interrupted during poll")
            return {"state": "DONE", "results": {"2-1": "HACKED", "2-2": "NOT_HACKED"}}
        def model(req, key):
            answer = ("def make_cases(): yield '6\\n9\\n'\n"
                      "def size_bounds(): return (1, 1)\n"
                      "def make_case(n): return '6\\n9\\n'")
            return {"choices": [{"message": {"content": answer}}]}
        with patch.object(online, "credential", return_value="test"), \
             patch.object(online, "request_json", side_effect=platform), \
             patch.object(generation, "_credential", return_value="test"), \
             patch.object(generation, "_post", side_effect=model), patch.object(online, "COOLDOWN", 0):
            with self.assertRaisesRegex(RuntimeError, "interrupted during poll"):
                cli.execute(self.args)
            cli.execute(self.args)
        self.assertEqual(uploads, [{"2-1.in": b"6\n9\n", "2-2.in": b"6\n9\n"}])
        self.assertEqual(polls, ["/api/v1/submissions/shared"] * 2)
        self.assertEqual(common.read(self.root / "metrics.json")["own"], ["2-1"])
        self.assertEqual(common.read(self.root / "first-confirmed/2-1.json")["submission_id"], "shared")

    def test_unresolved_gets_twelve_rounds_in_each_policy(self):
        # An undecodable generator records a miss without executing model code.
        def model(request, key):
            return {"choices": [{"message": {"content": "plain text"}}]}
        with patch.object(generation, "_credential", return_value="test"), \
             patch.object(generation, "_post", side_effect=model) as api:
            cli.execute(self.args)
            self.assertEqual(api.call_count, 48)
            cli.execute(self.args)
            self.assertEqual(api.call_count, 48)
        for policy in ("resource12", "coverage16"):
            branch = self.root / policy / "2-1"
            self.assertEqual(len(common.read(branch / "rounds.json")), 12)
        coverage = self.root / "coverage16/2-1"
        self.assertTrue(common.read(coverage / "protocol.json")["normal_outputs_only"])
        ctx = common.read(coverage / "rounds/07/generation-context.json")["2-1"]
        self.assertTrue(ctx["semantic_correction"])
        self.assertEqual(common.read(self.root / "metrics.json")["own"], [])

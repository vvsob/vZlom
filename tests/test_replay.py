from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from countertests import common, platform_batches, replay, sandbox
from test_strict import make_archive


class ReplayTests(unittest.TestCase):
    def test_history_attribution(self):
        old = ["INVALID_TEST", "NOT_HACKED"]
        for before, after, expected in [
            (old, old + ["NOT_HACKED"], "WA"),
            (old, old + ["INVALID_TEST"], "invalid_input"),
            (old, old + ["HACKED"], "AC"),
            (old, old + ["HACKED", "NOT_HACKED"], "ambiguous"),
            (old, list(reversed(old)) + ["HACKED"], "ambiguous"),
            (old, old, "ambiguous"),
            ("HACKED", "HACKED", "already_confirmed"),
            (old, "HACKED", "AC"),
        ]:
            with self.subTest(after=after, before=before):
                self.assertEqual(platform_batches.submission_status(before, after), expected)

    def test_accounting_without_wall_time_substitution(self):
        self.assertEqual(sandbox._service_usage("Service runtime: 23s\nMemory peak: 1.5M\n"),
                         {"memory_peak_bytes": 1572864})
        self.assertEqual(sandbox._service_usage("CPU time consumed: 1min 2.5s\n"),
                         {"cpu_seconds": 62.5})

    def test_replay_measures_both_programs_deduplicates_and_checks_original_bytes(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            archive, source, root = base / "archive.zip", base / "source", base / "replay"
            make_archive(archive)
            common.write_json(source / "protocol.json", dict(archive_sha256=common.digest(archive),
                              policies=["resource12","coverage16"], ids=["2-1"]))
            for policy in ("resource12", "coverage16"):
                folder = source / policy / "2-1/rounds/01/2-1"
                folder.mkdir(parents=True)
                path = folder / "input.txt"
                path.write_bytes(b"6\n9\n")
                digest = common.digest(path)
                common.write_json(folder / "platform.json", {"sha256": digest})
            with patch("countertests.online.request_json", side_effect=AssertionError("unexpected network")):
                result = replay.run(archive, source, root, None, 2)
                self.assertEqual(result["2-1"], dict(distinct_inputs=1, measurements=4, invalid_inputs=0))
                rows = common.read(root / "2-1" / (digest + ".json"))["measurements"]
                for row in rows:
                    for role in ("reference", "submission"):
                        self.assertEqual(row[role]["status"], "completed")
                        self.assertGreater(row[role]["cpu_seconds"], 0)
                        self.assertGreater(row[role]["memory_peak_bytes"], 0)
                with patch.object(replay, "measure", side_effect=AssertionError("unexpected repeat")):
                    self.assertEqual(replay.run(archive, source, root, None, 2), result)
                path.write_bytes(b"1\n1\n")
                with self.assertRaisesRegex(ValueError, "Recorded input changed"):
                    replay.run(archive, source, root, None, 2)

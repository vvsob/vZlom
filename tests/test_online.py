import unittest

from countertests import online


class PlatformTests(unittest.TestCase):
    def test_platform_status_names_are_translated(self):
        self.assertEqual(online._status("HACKED"), "AC")
        self.assertEqual(online._status(["NOT_HACKED"]), "WA")
        self.assertEqual(online._display_response({"results": {"1-1": "HACKED",
                                                      "1-2": ["NOT_HACKED", "INVALID_TEST"]}}),
                         {"results": {"1-1": "AC", "1-2": ["WA", "INVALID_TEST"]}})

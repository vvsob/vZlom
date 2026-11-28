import unittest
from unittest.mock import Mock

from countertests.families import DEFAULT_BUDGET, SANDBOX_HELPER, WIDE_BUDGET, oracle_budget
from countertests.oracle_sandbox import OracleError


def select(candidates, compare):
    namespace = {"agrees": compare, "OracleError": OracleError, "_max_bytes": 64}
    exec(SANDBOX_HELPER, namespace)
    return namespace["select_case"](iter(candidates))


class ModelCandidateFamilies(unittest.TestCase):
    def test_keeps_exact_bytes_of_first_disagreement(self):
        compare = Mock(side_effect=[OracleError("invalid_input", "bad"), True, False])
        candidates = [None, "invalid", "ok", "ok", " bad\r\n", "unused"]
        self.assertEqual(select(candidates, compare), " bad\r\n")
        self.assertEqual([call.args[0] for call in compare.call_args_list], ["invalid", "ok", " bad\r\n"])

    def test_fallback_is_a_previously_verified_input(self):
        compare = Mock(side_effect=[OracleError("reference_error", "bad"), True, OracleError("budget", "done")])
        self.assertEqual(select(["unverified", "ok", "new"], compare), "ok")

    def test_all_invalid_fails_and_iteration_is_bounded(self):
        def candidates():
            for _ in range(256):
                yield "bad"
            self.fail("read past the documented bound")
        compare = Mock(side_effect=OracleError("invalid_input", "bad"))
        with self.assertRaisesRegex(OracleError, "no_legal_input"):
            select(candidates(), compare)
        compare.assert_called_once_with("bad")

    def test_expanded_budget_reaches_late_disagreement(self):
        from countertests.oracles import ProgramPair
        task = Mock(number=2, reference="ref", submissions={"2-1": "sub"})

        def run(program, data):
            return "2" if program == "sub" and data == "1\n192\n" else "1"

        task.run.side_effect = run
        cases = [f"1\n{n}\n" for n in range(1, 257)]
        for budget in (DEFAULT_BUDGET, WIDE_BUDGET):
            pair = ProgramPair(task, "2-1", max_runs=budget["max_runs"])
            data = select(cases, lambda data: pair("compare", data))
            self.assertEqual(sum(pair.runs.values()), budget["max_runs"])
            self.assertEqual(data, cases[191] if budget == WIDE_BUDGET else cases[0])

    def test_custom_budget_bounds(self):
        self.assertEqual(oracle_budget(), DEFAULT_BUDGET)
        self.assertEqual(oracle_budget({"max_runs": 91})["max_runs"], 91)
        for invalid in ({"max_runs": 1025}, {"wall_seconds": True}, {"max_queries": -1}, {"network": True}):
            with self.assertRaises(ValueError):
                oracle_budget(invalid)

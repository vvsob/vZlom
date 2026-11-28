import contextlib
import io
import unittest

from countertests import explore
from countertests.families import SANDBOX_HELPER, oracle_budget
from countertests.oracle_sandbox import OracleError


def run_module(source, mode, agrees):
    env = {"agrees": agrees, "OracleError": OracleError, "_max_bytes": 8 * 1024 * 1024}
    exec(SANDBOX_HELPER, env)
    generated = explore.compile_constructor(source, mode)
    assert generated
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        exec(generated, env)
    return stdout.getvalue()


class ExploreTests(unittest.TestCase):
    def test_late_real_probe_and_coupled_failure(self):
        source = """def make_case(seed):
    if seed == 1:
        raise ValueError('malformed seed')
    return f'{seed}\\r\\n'
"""
        probes = []

        def agrees(data):
            probes.append(data)
            return data != "510\r\n"
        self.assertEqual(run_module(source, "explore-coupled", agrees), "510\r\n")
        self.assertEqual(len(probes), 510)
        self.assertEqual(oracle_budget(explore.BUDGET)["max_runs"], 1024)

    def test_no_eager_enumeration_after_winner(self):
        source = """def make_cases():
    yield "wrong"
    yield "winner\\n"
    raise RuntimeError("must not evaluate beyond confirmed discrepancy")
"""
        def agrees(data):
            if data == "wrong":
                raise OracleError("invalid_input", "unusable")
            return False
        self.assertEqual(run_module(source, "explore-enumerate", agrees), "winner\n")

    def test_scale_covers_all_levels_before_exhaustion(self):
        probes = []

        def agrees(data):
            probes.append(data)
            return len(probes) != 8
        self.assertEqual(run_module("def make_case(seed, scale): return str(scale)",
                                    "explore-scale", agrees), "7")
        self.assertEqual(probes, list("01234567"))

    def test_mutation_requires_both_functions(self):
        self.assertEqual(explore.compile_constructor("def make_case(seed): return str(seed)",
                                                     "explore-local"), "")
        source = """def make_case(seed): return str(seed)
def mutate(data, seed): return data + "x"
"""
        self.assertEqual(run_module(source, "explore-local", lambda data: data != "0xx"), "0xx")

    def test_plan_and_full_code_context_are_fixed(self):
        context = dict(explore.context(1), observation={"status": "AC"}, plan="old autonomous note")
        first = explore.payload("Statement", "Program", "MODEL", 4096, None, context)
        second = explore.payload("Statement", "Program", "MODEL", 4096, "new\nplan", context)
        self.assertIn("old autonomous note", first["messages"][-1]["content"])
        self.assertIn("new\nplan", second["messages"][-1]["content"])
        self.assertNotIn("old autonomous note", second["messages"][-1]["content"])

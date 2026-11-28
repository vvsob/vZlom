import contextlib
import io
import json
import unittest

from countertests import quickcheck
from countertests.families import SANDBOX_HELPER
from countertests.oracle_sandbox import OracleError


class QuickcheckTests(unittest.TestCase):
    def test_real_draws_reproducible_and_legal_fallback(self):
        text = """def draw(rng, size):
    if size == 3:
        raise ValueError("unsupported tier")
    return str(size) + " " + str(rng.getrandbits(64)) + "\\r\\n"
"""
        executable = quickcheck.compile_constructor(text, "quick-draw")
        def run():
            probes = []
            def agrees(data):
                probes.append(data)
                return len(probes) < 500
            env = dict(agrees=agrees, OracleError=OracleError, _max_bytes=1024)
            exec(SANDBOX_HELPER, env)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exec(executable, env)
            return output.getvalue(), probes
        chosen, inputs = run()
        self.assertEqual((chosen, inputs), run())
        self.assertEqual(chosen, inputs[499])
        self.assertTrue(chosen.endswith("\r\n"))
        self.assertEqual(len(set(inputs)), 500)
        self.assertEqual(set(int(i.split()[0]) for i in inputs), set(range(8)) - {3})

    def test_unclosed_markdown_fence_preserves_actual_module(self):
        src = 'def draw(rng, size): return str(size) + "\\n"'
        complete = quickcheck.compile_constructor(src, "quick-draw")
        self.assertEqual(quickcheck.compile_constructor("```python\n" + src, "quick-draw"), complete)
        self.assertEqual(quickcheck.compile_constructor("```python\n" + src + "(", "quick-draw"), "")

    def test_fixed_protocol_and_api_contract(self):
        design = quickcheck.design()
        self.assertEqual(json.loads(json.dumps(design)), design)
        self.assertEqual(quickcheck.compile_constructor("def make_case(seed): return 'x'", "quick-draw"), "")
        state = quickcheck.context(1)
        q = quickcheck.payload("statement", "program", "model", 4096, "unaltered own plan", state)
        self.assertIn("unaltered own plan", q["messages"][-1]["content"])
        self.assertIn("draw(rng, size)", q["messages"][-1]["content"])

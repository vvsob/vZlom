import contextlib
import io
import unittest

from countertests import grammar
from countertests.families import SANDBOX_HELPER
from countertests.oracle_sandbox import OracleError


class GrammarTests(unittest.TestCase):
    def test_inclusive_bounds_order_and_variety(self):
        points = []
        for row in range(96):
            draw = grammar.Draw(row)
            x = draw.integer(-7, 14)
            y = draw.integer(-7, 14)
            self.assertTrue(-7 <= x <= 14 and -7 <= y <= 14)
            self.assertEqual(draw.integer(13, 13), 13)
            self.assertIn(draw.choose(('x', 'y')), ('x', 'y'))
            points.append((x, y))
        self.assertFalse({-7, -6, 13, 14} - {x for x, _ in points})
        self.assertTrue(any(x == y for x, y in points))
        self.assertTrue(any(abs(x - y) == 1 for x, y in points))
        self.assertGreater(len(set(points)), 25)

    def test_correlated_and_independent_text_always_stays_in_grammar(self):
        distances = set()
        for row in range(48):
            draw = grammar.Draw(row)
            a = draw.text('abcd', 200, 200)
            b = draw.text('abcd', 200, 200)
            self.assertEqual(len(a), 200)
            self.assertEqual(len(b), 200)
            self.assertLessEqual(set(a + b), set('abcd'))
            distances.add(sum(x != y for x, y in zip(a, b)))
        self.assertTrue({0, 1} <= distances)
        self.assertGreater(max(distances), 50)
        self.assertEqual(grammar.Draw(2).text('7', 50000, 50000), '7' * 50000)

    def test_replay_uses_two_stage_plan_and_preserves_bytes(self):
        context = grammar.context(1)
        args = grammar.payload('statement', 'source', 'model', 4096, 'Own plan\nline two', context)
        self.assertIn('Own plan\nline two', args['messages'][-1]['content'])
        source = "def build(draw):\n    return str(draw.integer(1, 100)) + ' ' + draw.text('abc', 4, 30) + '\\r\\n'"
        executable = grammar.compile_constructor(source, grammar.mode_at(1))
        self.assertTrue(executable)
        def run():
            probes = []
            def agrees(data):
                probes.append(data)
                return len(probes) < 20
            host = dict(agrees=agrees, OracleError=OracleError, _max_bytes=8192)
            exec(SANDBOX_HELPER, host)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exec(executable, host)
            return output.getvalue(), probes
        output, probes = run()
        self.assertEqual((output, probes), run())
        self.assertEqual(len(probes), 20)
        self.assertEqual(output, probes[-1])
        self.assertTrue(output.endswith('\r\n'))

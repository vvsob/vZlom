import unittest
from unittest.mock import Mock

from countertests import judge, sandbox
from countertests.oracles import ProgramPair


class RuntimeVerdictTests(unittest.TestCase):
    def test_submission_runtime_is_a_confirmed_disagreement(self):
        task = Mock(number=2, reference='reference', submissions={'2-1': 'submission'})

        def run(program, data):
            if program == 'submission':
                raise sandbox.SandboxError('runtime', 'invalid integer conversion')
            return '3\n'

        task.run.side_effect = run
        data = '6\n9\n'
        result = judge.compare(task, data)['against']['2-1']
        self.assertEqual(result['status'], 'RE')
        self.assertEqual(result['confirmed_runs'], 2)
        self.assertFalse(ProgramPair(task, '2-1')('compare', data))

    def test_runtime_in_reference_does_not_count(self):
        task = Mock(number=2, reference='reference', submissions={'2-1': 'submission'})
        task.run.side_effect = sandbox.SandboxError('runtime', 'invalid integer conversion')
        result = judge.compare(task, '6\n9\n')
        self.assertEqual(result['status'], 'reference_error')
        self.assertNotIn('2-1', result.get('against', {}))

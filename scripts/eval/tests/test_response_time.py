"""response_time.py 계산 부분 시험(서비스 없이). 실행(레포 루트): python -m pytest scripts/eval/tests"""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import response_time as rt


class TimingsTest(unittest.TestCase):
    def test_ai_answer(self):
        ev = [(10.2, 'question.updated', {'status': 'QUEUED'}),
              (10.6, 'question.progress', {'stage': 'SEARCHING'}),
              (12.0, 'question.progress', {'stage': 'WRITING'}),
              (13.0, 'answer.delta', {}), (13.5, 'answer.delta', {}),
              (15.0, 'answer.completed', {}), (15.0, 'question.updated', {'status': 'AI_ANSWERED'})]
        t = rt.timings(10.0, ev)
        self.assertAlmostEqual(t['progress_s'], 0.6)
        self.assertAlmostEqual(t['first_char_s'], 3.0)
        self.assertAlmostEqual(t['final_s'], 5.0)
        self.assertEqual(t['outcome'], 'AI_ANSWERED')

    def test_escalated_after_discarded_draft_has_no_first_char(self):
        ev = [(1.5, 'question.progress', {'stage': 'SEARCHING'}), (3.0, 'answer.delta', {}),
              (3.2, 'answer.discarded', {}), (3.3, 'question.updated', {'status': 'ESCALATED'})]
        t = rt.timings(1.0, ev)
        self.assertIsNone(t['first_char_s'])
        self.assertAlmostEqual(t['final_s'], 2.3)
        self.assertEqual(t['outcome'], 'ESCALATED')

    def test_unfinished(self):
        t = rt.timings(0.0, [(0.5, 'question.progress', {'stage': 'SEARCHING'})])
        self.assertIsNone(t['final_s'])
        self.assertIsNone(t['outcome'])


class SummaryTest(unittest.TestCase):
    def test_percentile_nearest_rank(self):
        self.assertEqual(rt.percentile([5, 1, 3, 2, 4], 50), 3)
        self.assertEqual(rt.percentile(list(range(1, 101)), 95), 95)
        self.assertIsNone(rt.percentile([], 50))

    def test_summary_pass_and_by_outcome(self):
        rows = [{'progress_s': 0.5, 'first_char_s': 3.0, 'final_s': 6.0, 'outcome': 'AI_ANSWERED'},
                {'progress_s': 0.9, 'first_char_s': None, 'final_s': 2.0, 'outcome': 'ESCALATED'},
                {'progress_s': None, 'final_s': None, 'outcome': None, 'error': 'timeout'}]
        s = rt.summarize(rows)
        self.assertEqual((s['questions'], s['finalized'], s['errors']), (3, 2, 1))
        self.assertEqual(s['outcomes'], {'AI_ANSWERED': 1, 'ESCALATED': 1})
        self.assertTrue(all(s['pass'].values()))

    def test_progress_fails_when_slow_or_missing(self):
        rows = [{'progress_s': 1.4, 'first_char_s': 3.0, 'final_s': 6.0, 'outcome': 'AI_ANSWERED'}]
        self.assertFalse(rt.summarize(rows)['pass']['progress_max'])
        rows = [{'progress_s': None, 'first_char_s': 3.0, 'final_s': 6.0, 'outcome': 'AI_ANSWERED'}]
        s = rt.summarize(rows)
        self.assertFalse(s['pass']['progress_max'])
        self.assertEqual(s['no_progress_event'], 1)


class InputTest(unittest.TestCase):
    def test_parse_join(self):
        self.assertEqual(rt.parse_join(['L1=AB12', 'L2=CD34']), {'L1': 'AB12', 'L2': 'CD34'})
        with self.assertRaises(SystemExit):
            rt.parse_join(['L1'])

    def test_load_items_filters_lectures_and_limit(self):
        rows = [{'eval_question_id': f'q{i}', 'lecture_id': 'L1' if i < 3 else 'L2', 'question_text': '질문',
                 'label': 'ANSWERABLE', 'candidates': []} for i in range(5)]
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'test.jsonl'
            p.write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows), encoding='utf-8')
            items = rt.load_items(p, ['L1'], limit=2)
            self.assertEqual([it['eval_question_id'] for it in items['L1']], ['q0', 'q1'])
            self.assertNotIn('candidates', items['L1'][0])
            with self.assertRaises(SystemExit):
                rt.load_items(p, ['L9'])


class WaitFinalTest(unittest.TestCase):
    def test_events_before_submit_response_are_kept(self):
        async def go():
            s = rt.EventStream(guest=None)
            async with s.changed:
                s.events['q1'] = [(1.0, 'question.updated', {'status': 'ESCALATED'})]
            import time
            return await s.wait_final('q1', time.monotonic() + 1), await s.wait_final('q2', time.monotonic() + 0.05)
        self.assertEqual(asyncio.run(go()), (True, False))


if __name__ == '__main__':
    unittest.main()

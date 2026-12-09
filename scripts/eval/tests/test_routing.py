"""routing.py 집계 시험(서비스 없이). 실행(레포 루트): python -m pytest scripts/eval/tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import routing as rt


def q(i, label, source='SYNTHETIC', gold=()):
    return {'eval_question_id': f'q{i}', 'label': label, 'target': 1 if label == 'ANSWERABLE' else 0,
            'question_source': source, 'gold_evidence_ids': list(gold)}


def r(i, status, reason=None, error=None, qid=None):
    row = {'eval_question_id': f'q{i}', 'status': status, 'escalation_reason': reason, 'question_id': qid}
    if error:
        row['error'] = error
    return row


class WilsonTest(unittest.TestCase):
    def test_matches_known_values(self):
        w = rt.wilson(95, 100)
        self.assertAlmostEqual(w['value'], 0.95)
        self.assertAlmostEqual(w['ci_low'], 0.888, places=3)
        self.assertAlmostEqual(w['ci_high'], 0.978, places=3)
        self.assertIsNone(rt.wilson(0, 0)['value'])


class FinalTest(unittest.TestCase):
    def test_final_and_target(self):
        self.assertEqual(rt.final_of({'status': 'AI_ANSWERED'}), 'AI_ANSWERED')
        self.assertEqual(rt.final_of({'outcome': 'ESCALATED'}), 'ESCALATED')
        self.assertIsNone(rt.final_of({'status': 'PROCESSING', 'error': 'timeout'}))
        self.assertEqual(rt.final_of({'status': 'ESCALATED', 'error': 'timeout'}), 'ESCALATED')  # 상세로 확정 확인
        self.assertIsNone(rt.final_of(None))
        self.assertEqual(rt.target_of({'label': 'ANSWERABLE'}), 1)
        self.assertEqual(rt.target_of({'label': 'OPINION', 'target': 0}), 0)


class SummaryTest(unittest.TestCase):
    def setUp(self):
        self.qs = [q(1, 'ANSWERABLE'), q(2, 'ANSWERABLE'), q(3, 'ANSWERABLE'),
                   q(4, 'INSUFFICIENT_EVIDENCE'), q(5, 'OPINION', 'HUMAN'), q(6, 'OPINION', 'SYNTHETIC'),
                   q(7, 'OPINION', 'HUMAN')]
        self.res = rt.latest_by_question([
            r(1, 'AI_ANSWERED'), r(2, 'ESCALATED', 'SECOND_STAGE_INSUFFICIENT'), r(3, 'AI_ANSWERED'),
            r(4, 'ESCALATED', 'LOW_CONFIDENCE'), r(5, 'ESCALATED', 'LOW_CONFIDENCE'), r(6, 'AI_ANSWERED'),
            r(7, None, error='submit 429 RATE_LIMITED')])

    def test_rates_pass_and_unfinished(self):
        s, rows = rt.summarize_set(self.qs, self.res)
        self.assertEqual((s['questions'], s['finalized']), (7, 6))
        self.assertEqual(s['unfinished'], {'submit 429 RATE_LIMITED': 1})
        self.assertEqual((s['ai_rate']['k'], s['ai_rate']['n']), (2, 3))
        self.assertEqual((s['false_answer_rate']['k'], s['false_answer_rate']['n']), (1, 3))  # 의견 q6 즉답
        self.assertEqual((s['opinion_escalation_rate']['k'], s['opinion_escalation_rate']['n']), (1, 2))
        self.assertEqual(s['opinion_escalation_by_question_source']['HUMAN']['n'], 1)
        self.assertFalse(s['pass']['ai_rate'])           # 처리율은 넘었지만 오답 즉답률 33%
        self.assertTrue(s['pass']['ai_rate_alone'])
        self.assertFalse(s['pass']['opinion_escalation_rate'])
        self.assertEqual(s['by_label']['ANSWERABLE']['escalation_reasons'], {'SECOND_STAGE_INSUFFICIENT': 1})
        self.assertIsNone(s['aux'])
        self.assertEqual(len(rows), 7)

    def test_latest_row_wins_for_retry(self):
        res = rt.latest_by_question([r(1, None, error='timeout'), r(1, 'AI_ANSWERED')])
        self.assertEqual(rt.final_of(res['q1']), 'AI_ANSWERED')

    def test_aux_metrics_from_snapshots(self):
        qs = [q(1, 'ANSWERABLE', gold=['g1']), q(2, 'ANSWERABLE', gold=['g2']),
              q(3, 'ANSWERABLE', gold=['g3']), q(4, 'ANSWERABLE', gold=['g4'])]
        res = rt.latest_by_question([r(i, 'AI_ANSWERED', qid=f'u{i}') for i in range(1, 5)])
        snaps = rt.snapshot_index([
            {'eval_question_id': 'q1', 'route': 'CUSTOM', 'threshold': 0.8, 'top_score': 0.9,
             'top_evidence_id': 'g1', 'candidate_ids': ['g1', 'x']},
            {'question_id': 'u2', 'route': 'CUSTOM', 'threshold': 0.8, 'top_score': 0.95,
             'top_evidence_id': 'x', 'candidate_ids': ['x', 'g2']},
            {'eval_question_id': 'q3', 'route': 'CUSTOM', 'threshold': 0.8, 'top_score': 0.9,
             'top_evidence_id': 'x', 'candidate_ids': ['x', None]},
        ], res)
        aux = rt.summarize_set(qs, res, snaps)[0]['aux']
        self.assertEqual(aux['answerable_with_snapshot'], 3)  # q4는 기록 없음
        self.assertEqual((aux['search_success']['k'], aux['search_success']['n']), (2, 3))
        self.assertEqual((aux['immediate_answer_when_search_failed']['k'],
                          aux['immediate_answer_when_search_failed']['n']), (1, 1))
        self.assertEqual((aux['top1_evidence_hit']['k'], aux['top1_evidence_hit']['n']), (1, 2))


class MainTest(unittest.TestCase):
    def test_end_to_end_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / 't.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in [q(1, 'ANSWERABLE'), q(2, 'OPINION')]),
                                       encoding='utf-8')
            (d / 'r.jsonl').write_text(json.dumps(r(1, 'AI_ANSWERED')) + '\n' + json.dumps(r(9, 'ESCALATED')) + '\n',
                                       encoding='utf-8')
            rt.main(['--questions', f'test={d / "t.jsonl"}', '--results', str(d / 'r.jsonl'), '--out', str(d / 'o')])
            s = json.loads((d / 'o' / 'summary.json').read_text(encoding='utf-8'))
            self.assertEqual(s['sets']['test']['unfinished'], {'no_result': 1})
            self.assertEqual(s['results_not_in_questions'], 1)
            self.assertEqual(len((d / 'o' / 'routing.jsonl').read_text(encoding='utf-8').splitlines()), 2)
            with self.assertRaises(SystemExit):
                rt.parse_named(['test.jsonl'])

    def test_read_jsonl_ignores_bom(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'x.jsonl'
            p.write_text('{"a": 1}\n{"a": 2}\n', encoding='utf-8-sig')
            self.assertEqual(rt.read_jsonl(p), [{'a': 1}, {'a': 2}])


if __name__ == '__main__':
    unittest.main()

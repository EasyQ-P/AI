"""snapshots.py 변환 시험(가짜 내보내기, 서비스 없이). 실행(레포 루트): python -m pytest scripts/eval/tests"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import routing as rt
import snapshots as sn

LEC = '6.172_F18_L02'
SELF = sn.SELF_LECTURE
SLIDES = [
    {'lecture_id': LEC, 'source_key': f'{LEC}_ko_D3_1', 'page_no': 3, 'chunk_index': 40, 'text': '캐시 라인 크기'},
    {'lecture_id': LEC, 'source_key': f'{LEC}_ko_D4_1', 'page_no': 4, 'chunk_index': 41, 'text': '루프 펼치기 앞부분'},
    {'lecture_id': LEC, 'source_key': f'{LEC}_ko_D4_2', 'page_no': 4, 'chunk_index': 42, 'text': '벡터화와 정렬'},
    {'lecture_id': SELF, 'source_key': f'{SELF}_D2_1', 'page_no': 2, 'chunk_index': 2, 'text': '자체 교안'},
]
TALK = [{'lecture_id': LEC, 'evidence_id': f'{LEC}_T{i:04d}', 'start_ms': (i - 1) * 30000, 'end_ms': i * 30000,
         'text': f'발화 {i}'} for i in range(1, 4)]
SELF_TALK = [{'start_ms': 0, 'end_ms': 31000, 'text': 'a'}, {'start_ms': 31000, 'end_ms': 62000, 'text': 'b'}]


def chunk(cid, sid, kind, page=None, start=None, end=None, content=''):
    return {'chunk_id': cid, 'session_id': sid, 'source_type': kind, 'page_no': page, 'start_ms': start,
            'end_ms': end, 'content': content}


def question(qid, sid, snap, status='AI_ANSWERED'):
    return {'question_id': qid, 'session_id': sid, 'status': status, 'escalation_reason': None,
            'decision_snapshot': snap}


class IndexTest(unittest.TestCase):
    def setUp(self):
        self.ix = sn.EvidenceIndex(SLIDES, TALK, SELF_TALK, self_offset_ms=5000)

    def test_document(self):
        self.assertEqual(self.ix.document(LEC, 3, '캐시  라인\n크기'), (f'{LEC}_D3_1', 'text'))
        self.assertEqual(self.ix.document(LEC, 3, '번역이 조금 다름'), (f'{LEC}_D3_1', 'page'))
        self.assertEqual(self.ix.document(LEC, 4, '벡터화와  정렬 끝'), (f'{LEC}_D4_2', 'similar'))
        self.assertEqual(self.ix.document(LEC, 9, 'x'), (f'{LEC}_D9_1', 'page_guess'))
        self.assertEqual(self.ix.document(LEC, None, 'x'), (None, 'no_page'))
        self.assertEqual(self.ix.document(SELF, 2, '자체 교안'), (f'{SELF}_D2_1', 'text'))

    def test_document_without_page_matches_by_text(self):
        self.assertEqual(self.ix.document(LEC, None, '벡터화와 정렬'), (f'{LEC}_D4_2', 'text_no_page'))
        self.assertEqual(self.ix.document(LEC, None, '루프 펼치기 앞부분.'), (f'{LEC}_D4_1', 'similar_no_page'))
        self.assertEqual(self.ix.document(LEC, None, '전혀 다른 글'), (None, 'no_page'))
        self.assertEqual(self.ix.document('없는강의', None, '캐시 라인 크기'), (None, 'no_page'))

    def test_transcript(self):
        self.assertEqual(self.ix.transcript(LEC, 30000, 60000), (f'{LEC}_T0002', 'start'))
        self.assertEqual(self.ix.transcript(LEC, 50000, 89000), (f'{LEC}_T0003', 'overlap'))
        self.assertEqual(self.ix.transcript(LEC, 999000, 999999), (None, 'no_overlap'))
        # 녹음 재생 조각: 서비스 시각 = 녹음 시각 + 5초. 서비스 30~60초 = 녹음 25~55초 → T0002가 더 겹침
        self.assertEqual(self.ix.transcript(SELF, 30000, 60000), (f'{SELF}_T0002', 'overlap'))
        self.assertEqual(self.ix.transcript('없는강의', 0, 1), (None, 'no_transcript'))


class ConvertTest(unittest.TestCase):
    def test_convert_and_feed_routing(self):
        ix = sn.EvidenceIndex(SLIDES, TALK, SELF_TALK)
        chunks = [chunk('c1', 's1', 'DOCUMENT', page=3, content='캐시 라인 크기'),
                  chunk('c2', 's1', 'TRANSCRIPT', start=0, end=30000),
                  chunk('c3', 's2', 'TRANSCRIPT', start=40000, end=60000)]
        custom = {'route': 'CUSTOM', 'mode': 'CUSTOM', 'threshold': 0.8, 'max_score': 0.9, 'model_version': 'm1',
                  'candidate_scores': [{'evidence_id': 'c2', 'score': 0.7, 'rank': 2},
                                       {'evidence_id': 'c1', 'score': 0.9, 'rank': 1},
                                       {'evidence_id': 'gone', 'score': 0.1, 'rank': 3}],
                  'top_evidence_id': 'c1', 'selected_evidence_ids': ['c1']}
        llm = {'route': 'FALLBACK_LLM_ONLY', 'mode': 'LLM_ONLY', 'llm_score': 40, 'llm_only_threshold': 60,
               'candidate_scores': [{'evidence_id': 'c3', 'score': None, 'rank': 1}], 'top_evidence_id': 'c3'}
        qs = [question('u1', 's1', json.dumps(custom)), question('u2', 's2', llm, 'ESCALATED'),
              question('u3', 'unknown', {})]
        rows, rep = sn.convert(qs, chunks, ix, {LEC: 's1', SELF: 's2'},
                               [{'question_id': 'u1', 'eval_question_id': 'q1'}])
        self.assertEqual((rep['converted'], rep['no_lecture'], rep['chunks_not_exported']), (2, 1, 1))
        a, b = rows
        self.assertEqual(a['candidate_ids'], [f'{LEC}_D3_1', f'{LEC}_T0001', None])   # rank 순서
        self.assertEqual((a['top_evidence_id'], a['top_score'], a['threshold']), (f'{LEC}_D3_1', 0.9, 0.8))
        self.assertEqual(a['eval_question_id'], 'q1')
        self.assertEqual((b['top_score'], b['threshold'], b['candidate_ids']), (40, 60, [f'{SELF}_T0002']))
        self.assertEqual(rep['chunks_mapped_by'], {'start': 1, 'text': 1, 'chunk_not_exported': 1, 'overlap': 1})

        # routing.py가 그대로 읽는지: q1은 정답 근거가 후보 1위 · 판정 통과 → 적중
        res = rt.latest_by_question([{'eval_question_id': 'q1', 'question_id': 'u1', 'status': 'AI_ANSWERED'},
                                     {'eval_question_id': 'q2', 'question_id': 'u2', 'status': 'ESCALATED'}])
        snaps = rt.snapshot_index(rows, res)
        qs_test = [{'eval_question_id': 'q1', 'label': 'ANSWERABLE', 'target': 1,
                    'gold_evidence_ids': [f'{LEC}_D3_1']},
                   {'eval_question_id': 'q2', 'label': 'ANSWERABLE', 'target': 1,
                    'gold_evidence_ids': [f'{SELF}_T0001']}]
        aux = rt.summarize_set(qs_test, res, snaps)[0]['aux']
        self.assertEqual(aux['answerable_with_snapshot'], 2)
        self.assertEqual((aux['search_success']['k'], aux['top1_evidence_hit']['k']), (1, 1))


class MainTest(unittest.TestCase):
    def test_files(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)

            def put(name, rows):
                (d / name).parent.mkdir(parents=True, exist_ok=True)
                (d / name).write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows),
                                      encoding='utf-8')
                return str(d / name)

            snap = {'route': 'CUSTOM', 'threshold': 0.5, 'max_score': 0.6, 'top_evidence_id': 'c1',
                    'candidate_scores': [{'evidence_id': 'c1', 'score': 0.6, 'rank': 1}]}
            args = ['--questions', put('q.jsonl', [question('u1', 's1', snap)]),
                    '--chunks', put('c.jsonl', [chunk('c1', 's1', 'TRANSCRIPT', start=0, end=30000)]),
                    '--session', f'{LEC}=s1', '--transcript', str(Path(put('t/L02.jsonl', TALK)).parent),
                    '--slides', put('k.jsonl', SLIDES[:3]), '--self-slides', put('e.jsonl', SLIDES[3:]),
                    '--self-transcript', put('st.jsonl', SELF_TALK), '--out', str(d / 'o')]
            self.assertEqual(sn.main(args), 0)
            out = [json.loads(x) for x in (d / 'o' / 'snapshots.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual(out[0]['candidate_ids'], [f'{LEC}_T0001'])
            self.assertEqual(json.loads((d / 'o' / 'report.json').read_text(encoding='utf-8'))['unmapped_count'], 0)
            with self.assertRaises(SystemExit):
                sn.parse_sessions(['no-equals'])


if __name__ == '__main__':
    unittest.main()

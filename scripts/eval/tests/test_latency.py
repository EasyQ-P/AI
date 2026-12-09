"""latency.py 시험(서비스 없이). 실행(레포 루트): python -m pytest scripts/eval/tests"""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import latency as lt

KST = timezone(timedelta(hours=9))
T0 = datetime(2026, 12, 10, 10, 0, 0, tzinfo=KST)
WORDS = ['가나다라마바사아자차', '카타파하거너더러머버', '서어저처커터퍼허고노', '도로모보소오조초코토']


def finals(n=8, length=10_000, gap=0):
    """녹음 시각의 확정 발화 n개(서로 다른 글)."""
    out, t = [], 0
    for i in range(n):
        out.append({'start_ms': t, 'end_ms': t + length, 'text': f'{WORDS[i % 4]} {i:03d}번 발화 {WORDS[(i + 1) % 4]}'})
        t += length + gap
    return out


def service(fs, offset, index_s=3.0, per=3):
    """발화 per개씩 묶은 서비스 조각(시각 = 오프셋 + 녹음 시각)."""
    out = []
    for k in range(0, len(fs), per):
        part = fs[k:k + per]
        s, e = offset + part[0]['start_ms'], offset + part[-1]['end_ms']
        cap = T0 + timedelta(milliseconds=e + 1000)
        out.append({'chunk_id': f'c{k}', 'source_type': 'TRANSCRIPT', 'session_id': 's', 'start_ms': s, 'end_ms': e,
                    'content': ' '.join(f['text'] for f in part), 'captured_at': cap.isoformat(),
                    'indexed_at': (cap + timedelta(seconds=index_s)).isoformat()})
    return out


class ParseTimeTest(unittest.TestCase):
    def test_db_formats(self):
        for s in ('2026-12-10T10:00:00+09:00', '2026-12-10 10:00:00+09', '2026-12-10T01:00:00Z',
                  '2026-12-10 10:00:00.000+09'):
            self.assertEqual(lt.parse_time(s), T0)

    def test_naive_rejected(self):
        with self.assertRaises(ValueError):
            lt.parse_time('2026-12-10 10:00:00')


class ProbeTest(unittest.TestCase):
    def test_pick_spread_and_skip_short(self):
        fs = finals(40)
        fs[0]['text'] = '네'
        p = lt.pick_probes(fs, n=10)
        self.assertEqual([x['probe_no'] for x in p], list(range(1, 11)))
        self.assertNotIn(0, [x['final_index'] for x in p])
        self.assertEqual(len({x['final_index'] for x in p}), 10)
        starts = [x['rec_start_ms'] for x in p]
        self.assertEqual(starts, sorted(starts))

    def test_make_probes_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'finals.jsonl'
            f.write_text(''.join(json.dumps(x, ensure_ascii=False) + '\n' for x in finals(40)), encoding='utf-8')
            out = Path(d) / 'probes.jsonl'
            self.assertEqual(lt.main(['--finals', str(f), '--make-probes', str(out)]), 0)
            with self.assertRaises(SystemExit):
                lt.main(['--finals', str(f), '--make-probes', str(out)])


class MeasureTest(unittest.TestCase):
    def test_offset_and_delays(self):
        fs = finals(9)
        chunks = service(fs, offset=5_000)
        probes = lt.pick_probes(fs, n=3)
        s, rows, crow = lt.measure(chunks, T0, fs, probes)
        self.assertEqual(s['offset_ms'], 5_000)
        self.assertEqual(s['probes']['measured'], 3)
        for r in rows:   # 발화 끝 → 조각 끝(+1초 저장 +3초 색인)까지
            chunk_end = chunks[r['chunk_index']]['end_ms']
            self.assertAlmostEqual(r['delay_from_end_s'], (chunk_end - r['service_end_ms']) / 1000 + 4.0)
            self.assertAlmostEqual(r['delay_from_start_s'] - r['delay_from_end_s'], 10.0)
        self.assertEqual(s['chunks']['wait_min_s']['max'], 4.0)          # 마지막 발화 끝 → READY
        self.assertEqual(s['chunks']['wait_max_s']['max'], 34.0)         # 첫 발화 시작 → READY(30초 묶음)
        self.assertEqual(s['chunks']['index_s']['p50'], 3.0)
        self.assertTrue(s['chunks']['all_speech_within_target'])
        self.assertTrue(s['probes']['pass_from_start'])
        self.assertEqual(s['pass'], s['probes']['pass_from_start'])

    def test_not_indexed_and_changed_finals(self):
        fs = finals(9)
        chunks = service(fs, offset=0)
        chunks[0]['indexed_at'] = None
        probes = lt.pick_probes(fs, n=3)
        s, rows, _ = lt.measure(chunks, T0, fs, probes)
        self.assertEqual(s['chunks']['not_indexed'], 1)
        self.assertFalse(s['chunks']['all_speech_within_target'])
        self.assertEqual(s['probes']['errors']['not_indexed'], sum(r.get('error') == 'not_indexed' for r in rows))
        fs[probes[0]['final_index']]['text'] += ' 바뀜'
        with self.assertRaises(SystemExit):
            lt.measure(chunks, T0, fs, probes)


if __name__ == '__main__':
    unittest.main()

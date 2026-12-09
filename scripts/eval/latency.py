"""9.1 6) 발화 반영 지연 (목표 ≤ 45초). 서비스 호출 없음, 백-1 내보내기 + PC STT 파일만 읽는다.

설계: 확인용 문장 20개를 넣은 시험 음성 → 말한 시각과 그 문장이 든 조각의 indexed_at 차이. 우리 자체 녹음에는
확인용 문장이 없어(12-04) 12-05 방안대로 **녹음 속 STT 확정 발화 20개를 재생 전에 골라** 확인용으로 쓴다.

시각은 모두 서버 시계 하나로 계산한다(사람이 적은 시각을 쓰지 않음).
  서비스 start_ms · end_ms = 강연 시작(lecture_sessions.started_at)부터의 ms (backend live/connection.py base_ms).
  말한 시각  = started_at + 오프셋 + 그 발화의 녹음 속 시각(PC STT finals.jsonl)
               오프셋(녹음 0초 = 서비스 몇 ms)은 조각마다 "조각 start_ms − 그 조각 첫 PC 발화의 녹음 시각"의 중앙값.
  반영 시각  = 그 발화 글이 든 서비스 조각의 indexed_at (READY)
  지연       = 반영 시각 − 말한 시각. 발화 시작 기준 · 끝 기준 둘 다 낸다(PC 발화는 평균 약 14초로 길다).
               통과(pass) = 20개 모두 발화 시작 기준 ≤ 45초(엄격 쪽, 12-09 ai-1). 끝 기준은 참고.

보완(조각 단위, 서비스 데이터만, 오프셋 필요 없음):
  조각은 STT 확정 발화를 30초 넘게 모아 한 번에 저장 · 색인한다(backend live/audio.py TranscriptWindow).
  wait_max = indexed_at − (started_at + start_ms)  조각의 첫 발화가 시작된 뒤 검색될 때까지(가장 오래 기다린 말)
  wait_min = indexed_at − (started_at + end_ms)    조각의 마지막 발화가 끝난 뒤 검색될 때까지(가장 짧게 기다린 말)
  index_s  = indexed_at − captured_at              저장 뒤 임베딩 · 색인 작업 시간
  → 모든 말의 지연이 이 범위 안에 있다. wait_max 최댓값 ≤ 45초면 녹음 속 어떤 말이든 45초 안에 검색됐다는 뜻.

  python scripts/eval/latency.py --make-probes data/interim/eval-9.1/latency_probes.jsonl   # 재생 전에 한 번(고정)
  python scripts/eval/latency.py --chunks 백1_자체녹음_조각.jsonl --started-at 2026-12-10T10:00:00+09:00 \\
      --probes data/interim/eval-9.1/latency_probes.jsonl --out data/interim/eval-9.1/latency
입력 --chunks: 백-1 내보내기(source_type · chunk_id · start_ms · end_ms · content · captured_at · indexed_at).
  started_at 칸이 행에 있으면 --started-at 없이도 된다. 발화 글은 화면에 찍지 않는다.
"""
import argparse
import difflib
import hashlib
import json
import re
import statistics
import sys
from datetime import datetime, timedelta
from pathlib import Path

TARGET_S = 45.0
N_PROBES = 20
MIN_PROBE_CHARS = 20          # 너무 짧은 발화는 조각에서 찾기 어려워 확인용으로 고르지 않는다
MATCH_MIN = 0.8               # 발화 글이 조각 글에 이 비율 이상 들어 있으면 그 조각으로 본다
TOLERANCE_MS = 3000           # 계산한 말한 시각이 조각 시각 범위를 이만큼 벗어나면 표시
FINALS = Path('data/raw/selfrec-meta/stt/finals.jsonl')
_PUNCT = re.compile(r'[\s\W_]')


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def norm(text):
    return _PUNCT.sub('', text or '')


def parse_time(value):
    """DB 시각 글 → aware datetime. '2026-12-10 10:00:00.123+09' · 'Z' 도 받는다."""
    if isinstance(value, (int, float)):
        raise ValueError(f'시각은 ISO 글이어야 함: {value!r}')
    s = str(value).strip().replace(' ', 'T', 1).replace('Z', '+00:00')
    if re.search(r'[+-]\d\d$', s):
        s += ':00'
    t = datetime.fromisoformat(s)
    if t.tzinfo is None:
        raise ValueError(f'시간대가 없는 시각: {value!r} (내보내기에 +09 등 시간대를 넣어 달라고 할 것)')
    return t


def pick_probes(finals, n=N_PROBES):
    """녹음 전체에 고르게: 구간 n개의 가운데 시각에 가장 가까운 발화(짧은 발화 · 이미 고른 발화 제외)."""
    cands = [(i, f) for i, f in enumerate(finals) if len(norm(f['text'])) >= MIN_PROBE_CHARS]
    if len(cands) < n:
        raise SystemExit(f'확인용으로 쓸 발화가 {len(cands)}개뿐(필요 {n})')
    total = max(f['end_ms'] for f in finals)
    used, out = set(), []
    for k in range(n):
        target = (k + 0.5) * total / n
        i, f = min(((i, f) for i, f in cands if i not in used),
                   key=lambda x: abs((x[1]['start_ms'] + x[1]['end_ms']) / 2 - target))
        used.add(i)
        out.append({'final_index': i, 'rec_start_ms': f['start_ms'], 'rec_end_ms': f['end_ms'],
                    'text_sha1': hashlib.sha1(norm(f['text']).encode()).hexdigest()})
    out.sort(key=lambda p: p['rec_start_ms'])
    for no, p in enumerate(out, 1):
        p['probe_no'] = no
    return out


def coverage(text, content):
    """정규화한 text 글자 중 content와 맞는 비율(순서 유지)."""
    a, b = norm(text), norm(content)
    if not a:
        return 0.0
    return sum(m.size for m in difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()) / len(a)


def locate(text, chunks):
    """발화 글이 들어 있는 조각 번호와 비율. 못 찾으면 (None, 최고 비율)."""
    best = max(range(len(chunks)), key=lambda j: coverage(text, chunks[j]['content']))
    cov = coverage(text, chunks[best]['content'])
    return (best if cov >= MATCH_MIN else None), cov


def estimate_offset(finals, chunks):
    """조각마다 그 조각에 든 첫 PC 발화 → start_ms − 녹음 시각. 중앙값과 퍼짐."""
    first = {}
    for f in finals:
        if len(norm(f['text'])) < MIN_PROBE_CHARS:
            continue
        j, _ = locate(f['text'], chunks)
        if j is not None and (j not in first or f['start_ms'] < first[j]['start_ms']):
            first[j] = f
    samples = [chunks[j]['start_ms'] - f['start_ms'] for j, f in first.items()]
    if not samples:
        raise SystemExit('PC 발화를 서비스 조각에서 하나도 못 찾음: 같은 녹음 · 같은 강연인지 확인')
    return int(statistics.median(samples)), {'samples': len(samples), 'min': min(samples), 'max': max(samples)}


def service_chunks(rows, session_id=None):
    if any('source_type' in r for r in rows):
        rows = [r for r in rows if r.get('source_type') == 'TRANSCRIPT']
    if session_id:
        rows = [r for r in rows if r.get('session_id') == session_id]
    if len({r.get('session_id') for r in rows}) > 1:
        raise SystemExit('강연(session_id)이 여러 개 섞여 있음 → --session-id로 하나만')
    if not rows:
        raise SystemExit('TRANSCRIPT 조각이 없음')
    return sorted(rows, key=lambda r: r['start_ms'])


def seconds(a, b):
    return round((a - b).total_seconds(), 3)


def stats(values):
    if not values:
        return {'n': 0}
    s = sorted(values)
    return {'n': len(s), 'min': s[0], 'p50': statistics.median(s), 'p95': s[max(0, -(-95 * len(s) // 100) - 1)],
            'max': s[-1], 'over_target': sum(v > TARGET_S for v in s)}


def measure(chunks, started_at, finals, probes):
    at = [None if not c.get('indexed_at') else parse_time(c['indexed_at']) for c in chunks]
    chunk_rows = []
    for c, t in zip(chunks, at, strict=True):
        row = {'chunk_id': c.get('chunk_id'), 'start_ms': c['start_ms'], 'end_ms': c['end_ms'],
               'indexed': t is not None}
        if t is not None:
            row.update(wait_max_s=seconds(t, started_at + timedelta(milliseconds=c['start_ms'])),
                       wait_min_s=seconds(t, started_at + timedelta(milliseconds=c['end_ms'])))
            if c.get('captured_at'):
                row['index_s'] = seconds(t, parse_time(c['captured_at']))
        chunk_rows.append(row)

    offset, spread = estimate_offset(finals, chunks)
    probe_rows = []
    for p in probes:
        f = finals[p['final_index']]
        if hashlib.sha1(norm(f['text']).encode()).hexdigest() != p['text_sha1']:
            raise SystemExit(f'확인용 발화 {p["probe_no"]}번이 고정 파일과 다름: finals.jsonl이 바뀜')
        j, cov = locate(f['text'], chunks)
        row = {'probe_no': p['probe_no'], 'rec_start_ms': p['rec_start_ms'], 'rec_end_ms': p['rec_end_ms'],
               'match': round(cov, 3)}
        if j is None:
            row['error'] = 'not_found'
        elif at[j] is None:
            row['error'] = 'not_indexed'
        else:
            s_ms, e_ms = offset + p['rec_start_ms'], offset + p['rec_end_ms']
            row.update(chunk_index=j, service_start_ms=s_ms, service_end_ms=e_ms,
                       delay_from_start_s=seconds(at[j], started_at + timedelta(milliseconds=s_ms)),
                       delay_from_end_s=seconds(at[j], started_at + timedelta(milliseconds=e_ms)))
            if s_ms < chunks[j]['start_ms'] - TOLERANCE_MS or e_ms > chunks[j]['end_ms'] + TOLERANCE_MS:
                row['warning'] = 'outside_chunk_time'   # 오프셋이 이 부분에서 안 맞음 → 사람 확인
        probe_rows.append(row)

    ok = [r for r in probe_rows if 'error' not in r]
    by_start, by_end = [r['delay_from_start_s'] for r in ok], [r['delay_from_end_s'] for r in ok]
    waits = [r for r in chunk_rows if r['indexed']]
    full = len(ok) == len(probes)
    summary = {
        'pass': full and all(v <= TARGET_S for v in by_start),   # 통과 판정 = 발화 시작 기준(엄격, 12-09 ai-1)
        'target_s': TARGET_S, 'offset_ms': offset, 'offset_spread_ms': spread,
        'probes': {'n': len(probes), 'measured': len(ok),
                   'errors': {e: sum(r.get('error') == e for r in probe_rows) for e in ('not_found', 'not_indexed')},
                   'warnings': sum('warning' in r for r in probe_rows),
                   'delay_from_start_s': stats(by_start), 'delay_from_end_s': stats(by_end),
                   'pass_from_start': full and all(v <= TARGET_S for v in by_start),
                   'pass_from_end': full and all(v <= TARGET_S for v in by_end)},
        'chunks': {'n': len(chunks), 'not_indexed': len(chunks) - len(waits),
                   'wait_max_s': stats([r['wait_max_s'] for r in waits]),
                   'wait_min_s': stats([r['wait_min_s'] for r in waits]),
                   'index_s': stats([r['index_s'] for r in waits if 'index_s' in r]),
                   'all_speech_within_target': len(waits) == len(chunks)
                   and all(r['wait_max_s'] <= TARGET_S for r in waits)},
    }
    return summary, probe_rows, chunk_rows


def main(argv=None):
    ap = argparse.ArgumentParser(description='9.1 6) 발화 반영 지연')
    ap.add_argument('--make-probes', type=Path, metavar='경로',
                    help='확인용 발화 20개를 골라 이 파일에 쓰고 끝(재생 전)')
    ap.add_argument('--finals', type=Path, default=FINALS, help='PC STT 확정 발화(녹음 시각)')
    ap.add_argument('--chunks', type=Path, help='백-1 내보내기: 자체 녹음 강연 TRANSCRIPT 조각')
    ap.add_argument('--session-id')
    ap.add_argument('--started-at', help='강연 started_at(ISO, 시간대 포함). 내보내기 행에 started_at이 있으면 생략')
    ap.add_argument('--probes', type=Path, help='--make-probes로 만든 고정 파일')
    ap.add_argument('--playback-offset-ms', type=int, help='(대조용) 백-1이 적은 재생 시작 = 서비스 몇 ms')
    ap.add_argument('--out', type=Path)
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    finals = read_jsonl(a.finals)

    if a.make_probes:
        if a.make_probes.exists():
            raise SystemExit(f'{a.make_probes} 이미 있음: 재생 전에 고정한 파일은 다시 만들지 않는다')
        probes = pick_probes(finals)
        a.make_probes.parent.mkdir(parents=True, exist_ok=True)
        a.make_probes.write_text(''.join(json.dumps(p) + '\n' for p in probes), encoding='utf-8')
        print(f'확인용 발화 {len(probes)}개 → {a.make_probes} (녹음 시각 '
              f'{probes[0]["rec_start_ms"] // 1000}초 ~ {probes[-1]["rec_end_ms"] // 1000}초)')
        return 0

    if not (a.chunks and a.probes and a.out):
        ap.error('--chunks · --probes · --out이 필요함(재생 전에는 --make-probes)')
    rows = read_jsonl(a.chunks)
    chunks = service_chunks(rows, a.session_id)
    started = a.started_at or next((r.get('started_at') for r in chunks if r.get('started_at')), None)
    if not started:
        ap.error('강연 started_at이 필요함(--started-at 또는 내보내기 started_at 칸)')
    summary, probe_rows, chunk_rows = measure(chunks, parse_time(started), finals, read_jsonl(a.probes))
    if a.playback_offset_ms is not None:
        summary['playback_offset_ms'] = a.playback_offset_ms
        summary['offset_minus_playback_ms'] = summary['offset_ms'] - a.playback_offset_ms
    summary['inputs'] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (a.chunks, a.finals, a.probes)}
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding='utf-8')
    for name, data in (('probes.jsonl', probe_rows), ('chunks.jsonl', chunk_rows)):
        (a.out / name).write_text(''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in data), encoding='utf-8')
    p, c = summary['probes'], summary['chunks']
    print(json.dumps({'pass': summary['pass'], 'offset_ms': summary['offset_ms'],
                      'probes_measured': f"{p['measured']}/{p['n']}",
                      'probe_max_from_start_s': p['delay_from_start_s'].get('max'),
                      'probe_max_from_end_s': p['delay_from_end_s'].get('max'),
                      'pass_from_start': p['pass_from_start'], 'pass_from_end': p['pass_from_end'],
                      'chunk_wait_max_s': c['wait_max_s'].get('max'), 'chunk_wait_min_s': c['wait_min_s'].get('min'),
                      'all_speech_within_target': c['all_speech_within_target']}, ensure_ascii=False))
    return 0 if p['measured'] == p['n'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

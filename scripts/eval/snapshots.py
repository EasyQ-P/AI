"""9.1 3) 보조 지표용 판정 기록 변환: 서비스 판정 기록(decision_snapshot)의 chunk_id → 시험셋 근거 ID.

서비스는 후보를 knowledge_chunks.chunk_id(UUID)로 기록하고, 시험셋(test.jsonl)의 정답 근거 · 후보는 평가용 근거 ID
({강의}_D{쪽}_{순번} · {강의}_T{번호})다. 백-1이 내보낸 질문 기록 · 조각 기록을 받아 routing.py --snapshots
형식으로 바꾼다. 서비스 호출 없음.

입력(백-1 내보내기, UTF-8 JSONL. 칸 이름은 서비스 DB 그대로)
  --questions  질문 기록: question_id · session_id · status · escalation_reason · decision_snapshot(객체 또는 JSON 글)
  --chunks     후보로 나온 조각: chunk_id · session_id · source_type(TRANSCRIPT/DOCUMENT) · page_no · start_ms · end_ms
               · content. lecture_id 칸이 있으면 그걸 쓰고, 없으면 --session으로 강의를 붙인다.
  --session    강의ID=session_id (여러 번). 내보내기에 강의 ID가 없을 때.
  --results    (선택) response_time.py results.jsonl. question_id → eval_question_id를 붙인다
               (없어도 routing.py가 이어 줌).
근거 ID를 만들 PC 파일(기본값은 시험 방법 문서 3절 경로)
  --transcript  6.172 발화(seed-transcript-v1): evidence_id · start_ms 그대로 서비스에 넣었으므로 start_ms로 찾는다.
  --slides      6.172 한국어 교안 조각(ko_chunks.jsonl): source_key에서 `_ko`를 빼면 근거 ID.
  --self-slides 자체 녹음 교안 조각(eval_reference_chunks.jsonl의 SELF 행): source_key가 근거 ID.
  --self-transcript 자체 녹음 PC STT 30초 조각(stt/chunks.jsonl, 순서대로 T0001…). 서비스 녹음 재생 조각은 시각이
               다르므로 시간이 가장 많이 겹치는 PC 조각으로 맞춘다. --self-offset-ms = 서비스 시각 − 녹음 시각.

맞추는 방법(조각마다 method를 남김)
  DOCUMENT    같은 강의 · 같은 쪽 PC 조각 중 글이 같은 것(text) → 쪽에 조각이 하나뿐이면 그것(page) →
              글이 가장 비슷한 것(similar). 쪽이 PC에 없으면 {강의}_D{쪽}_1(page_guess).
  TRANSCRIPT  6.172: start_ms가 같은 것(start) → 시간이 가장 많이 겹치는 것(overlap). 자체 녹음: overlap.
  못 맞추면 근거 ID = None(routing.py는 후보에서 빼고 셈).

출력: --out 폴더에 snapshots.jsonl(routing.py --snapshots 입력) · report.json(맞춘 방법별 개수 · 못 맞춘 것).
  python scripts/eval/snapshots.py --questions q.jsonl --chunks c.jsonl --session 6.172_F18_L02=<uuid> ... \\
      --results data/interim/eval-9.1/run1/results.jsonl --out data/interim/eval-9.1/snapshots
"""
import argparse
import difflib
import json
import re
import sys
from collections import Counter
from pathlib import Path

SELF_LECTURE = 'SELF_META_F26_L01'
AI = Path('data')
DEFAULTS = {
    'transcript': AI / 'interim/test-6172/seed-transcript-v1',
    'slides': AI / 'interim/test-6172/slides-ko-pdf/ko_chunks.jsonl',
    'self_slides': AI / 'upload_bundle/ds-draft-8-inputs/eval_reference_chunks.jsonl',
    'self_transcript': AI / 'raw/selfrec-meta/stt/chunks.jsonl',
}


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def squash(text):
    return re.sub(r'\s+', '', text or '')


def overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


class EvidenceIndex:
    """PC 근거 파일 → (강의, 쪽) 교안 조각 · 강의별 발화 조각."""

    def __init__(self, slide_rows, transcript_rows, self_transcript_rows=(), self_offset_ms=0):
        self.pages = {}
        for r in slide_rows:
            eid = r['source_key'].replace('_ko_D', '_D')
            self.pages.setdefault((r['lecture_id'], r['page_no']), []).append((eid, squash(r['text'])))
        self.talk = {}
        for r in transcript_rows:
            self.talk.setdefault(r['lecture_id'], []).append((r['evidence_id'], r['start_ms'], r['end_ms']))
        for i, r in enumerate(self_transcript_rows, 1):
            self.talk.setdefault(SELF_LECTURE, []).append(
                (f'{SELF_LECTURE}_T{i:04d}', r['start_ms'] + self_offset_ms, r['end_ms'] + self_offset_ms))

    def document(self, lecture, page, content):
        rows = self.pages.get((lecture, page))
        if page is None:
            return self.document_by_text(lecture, content)
        if not rows:
            return f'{lecture}_D{page}_1', 'page_guess'
        text = squash(content)
        same = [eid for eid, t in rows if t == text]
        if len(same) == 1:
            return same[0], 'text'
        if len(rows) == 1:
            return rows[0][0], 'page'
        best = max(rows, key=lambda r: difflib.SequenceMatcher(None, text, r[1], autojunk=False).ratio())
        return best[0], 'similar'

    def document_by_text(self, lecture, content, min_ratio=0.9):
        """내보내기에 page_no가 없을 때(12-09 백-1 파일): 그 강의 교안 조각 전체에서 글로 찾는다."""
        rows = [row for (lec, _), page_rows in self.pages.items() if lec == lecture for row in page_rows]
        text = squash(content)
        same = [eid for eid, t in rows if t == text]
        if len(same) == 1:
            return same[0], 'text_no_page'
        if not rows:
            return None, 'no_page'
        ratio, eid = max((difflib.SequenceMatcher(None, text, t, autojunk=False).ratio(), e) for e, t in rows)
        if ratio >= min_ratio:
            return eid, 'similar_no_page'
        return None, 'no_page'

    def transcript(self, lecture, start, end):
        rows = self.talk.get(lecture) or []
        if start is None or end is None or not rows:
            return None, 'no_time' if rows else 'no_transcript'
        if lecture != SELF_LECTURE:
            same = [eid for eid, s, _ in rows if s == start]
            if len(same) == 1:
                return same[0], 'start'
        eid, s, e = max(rows, key=lambda r: overlap(start, end, r[1], r[2]))
        if overlap(start, end, s, e) == 0:
            return None, 'no_overlap'
        return eid, 'overlap'

    def evidence_id(self, lecture, chunk):
        if chunk.get('source_type') == 'DOCUMENT':
            return self.document(lecture, chunk.get('page_no'), chunk.get('content'))
        return self.transcript(lecture, chunk.get('start_ms'), chunk.get('end_ms'))


def snapshot_of(q):
    s = q.get('decision_snapshot')
    if isinstance(s, str):
        s = json.loads(s) if s.strip() else None
    return s or {}


def score_and_threshold(s):
    """routing.py가 '판정이 답하기로 함'을 볼 값. CUSTOM은 판정 모델 점수 · τ, LLM_ONLY는 LLM 점수 · τ_LLM(0~100)."""
    if s.get('route') == 'CUSTOM':
        return s.get('max_score'), s.get('threshold')
    if s.get('mode') == 'LLM_ONLY' or s.get('llm_score') is not None:
        return s.get('llm_score'), s.get('llm_only_threshold')
    return None, None


def convert(questions, chunks, index, sessions=None, results=None):
    """질문 기록 · 조각 기록 → (snapshots 행, report)."""
    sess_lec = {sid: lec for lec, sid in (sessions or {}).items()}
    qid_eval = {r['question_id']: r['eval_question_id'] for r in results or [] if r.get('question_id')}
    by_chunk = {c['chunk_id']: c for c in chunks}
    methods, unmapped, missing_chunks, no_lecture = Counter(), [], set(), 0
    cache = {}
    rows = []
    for q in questions:
        lecture = q.get('lecture_id') or sess_lec.get(q.get('session_id'))
        if not lecture:
            no_lecture += 1
            continue
        s = snapshot_of(q)
        cands = sorted(s.get('candidate_scores') or [], key=lambda c: c.get('rank') or 0)

        def map_id(chunk_id, lecture=lecture):
            if chunk_id is None:
                return None
            if chunk_id not in cache:
                c = by_chunk.get(chunk_id)
                if c is None:
                    missing_chunks.add(chunk_id)
                    cache[chunk_id] = (None, 'chunk_not_exported')
                else:
                    cache[chunk_id] = index.evidence_id(c.get('lecture_id') or lecture, c)
                eid, how = cache[chunk_id]
                methods[how] += 1
                if eid is None:
                    unmapped.append({'chunk_id': chunk_id, 'why': how})
            return cache[chunk_id][0]

        top, thr = score_and_threshold(s)
        row = {'question_id': q.get('question_id'), 'lecture_id': lecture,
               'route': s.get('route'), 'mode': s.get('mode'), 'model_version': s.get('model_version'),
               'threshold': thr, 'top_score': top,
               'top_evidence_id': map_id(s.get('top_evidence_id')),
               'candidate_ids': [map_id(c.get('evidence_id')) for c in cands],
               'selected_evidence_ids': [map_id(x) for x in s.get('selected_evidence_ids') or []],
               'fallback_reason': s.get('fallback_reason'), 'status': q.get('status'),
               'escalation_reason': q.get('escalation_reason')}
        if row['question_id'] in qid_eval:
            row['eval_question_id'] = qid_eval[row['question_id']]
        rows.append(row)
    report = {'questions': len(questions), 'converted': len(rows), 'no_lecture': no_lecture,
              'chunks_mapped_by': dict(methods), 'unmapped': unmapped[:50], 'unmapped_count': len(unmapped),
              'chunks_not_exported': len(missing_chunks),
              'routes': dict(Counter(r['route'] for r in rows)),
              'with_eval_question_id': sum('eval_question_id' in r for r in rows)}
    return rows, report


def parse_sessions(values):
    out = {}
    for v in values or []:
        lec, sep, sid = v.partition('=')
        if not sep or not lec or not sid:
            raise SystemExit(f'--session 형식은 강의ID=session_id: {v!r}')
        out[lec] = sid
    return out


def load_index(a):
    transcript = [r for p in sorted(Path(a.transcript).glob('*.jsonl')) for r in read_jsonl(p)]
    slides = read_jsonl(a.slides)
    slides += [r for r in read_jsonl(a.self_slides) if r['lecture_id'] == SELF_LECTURE]
    self_talk = read_jsonl(a.self_transcript) if a.self_transcript else []
    return EvidenceIndex(slides, transcript, self_talk, a.self_offset_ms)


def main(argv=None):
    ap = argparse.ArgumentParser(description='서비스 판정 기록 → 시험셋 근거 ID(routing.py --snapshots 입력)')
    ap.add_argument('--questions', type=Path, required=True)
    ap.add_argument('--chunks', type=Path, required=True)
    ap.add_argument('--session', action='append', metavar='LECTURE_ID=SESSION_ID')
    ap.add_argument('--results', action='append', type=Path, help='results.jsonl (여러 번)')
    ap.add_argument('--transcript', type=Path, default=DEFAULTS['transcript'])
    ap.add_argument('--slides', type=Path, default=DEFAULTS['slides'])
    ap.add_argument('--self-slides', type=Path, default=DEFAULTS['self_slides'])
    ap.add_argument('--self-transcript', type=Path, default=DEFAULTS['self_transcript'])
    ap.add_argument('--self-offset-ms', type=int, default=0, help='서비스 시각 − 녹음 시각(ms)')
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    results = [r for p in a.results or [] for r in read_jsonl(p)]
    rows, report = convert(read_jsonl(a.questions), read_jsonl(a.chunks), load_index(a),
                           parse_sessions(a.session), results)
    a.out.mkdir(parents=True, exist_ok=True)
    with open(a.out / 'snapshots.jsonl', 'w', encoding='utf-8') as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + '\n')
    (a.out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({k: report[k] for k in ('questions', 'converted', 'no_lecture', 'chunks_mapped_by',
                                             'unmapped_count', 'chunks_not_exported', 'routes')}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

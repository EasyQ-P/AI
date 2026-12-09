"""9.1 3) AI 처리율 · 오답 즉답률 · 의견 질문 이관율 집계(+ 보조 지표). 서비스 호출 없음.

입력
  --questions 이름=경로  시험셋 test.jsonl(AI 레포 학습서버 형식: eval_question_id · label · target · question_source,
                          보조 지표에는 gold_evidence_ids). 검증셋도 넣으면 이름별로 따로 집계(9.1 3) 절차 5).
  --results 경로        scripts/eval/response_time.py의 results.jsonl(질문마다 status · escalation_reason · 오류).
                          여러 번 줘도 됨. 같은 질문이 여러 번 있으면 마지막 줄을 쓴다(--resume 재시도).
  --snapshots 경로      (선택) 판정 단계 기록. 한 줄 = {eval_question_id 또는 question_id, route, threshold,
                          top_score, top_evidence_id, candidate_ids}. 근거 ID는 시험셋 근거 ID로 바꾼 값
                          (서비스 questions.decision_snapshot + knowledge_chunks에서 만듦). 없으면 보조 지표는 null.

지표(설계서 9.1 3), 판정 모델 + Sonnet 2차 확인을 거친 최종 처리 기준)
  AI 처리율      정답 처리가 AI 답변(target 1)인 질문 중 최종 AI_ANSWERED 비율 ≥ 50%
  오답 즉답률    정답 처리가 이관(target 0)인 질문 중 최종 AI_ANSWERED 비율 ≤ 5%   (둘 다 만족해야 AI 처리율 통과)
  의견 질문 이관율  OPINION 중 최종 ESCALATED 비율 ≥ 95%
  95% 구간은 윌슨(학습서버 9.2 `modules/evaluate/stats.wilson`과 같은 식).
  보조(목표 없음, 판정 단계): 검색 성공률 · 검색 실패 시 즉답률 · 근거 적중률(top-1).
  최종 처리가 없는 질문(제출 실패 · 시간 초과 · 결과 없음)은 분모에서 빼고 개수를 따로 보고한다.

출력: --out 폴더에 summary.json(세트별 지표 · 통과) · routing.jsonl(질문별 정답 처리 · 최종 처리).
  python scripts/eval/routing.py --questions test=test.jsonl --results out/results.jsonl --out out/routing
"""
import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

Z95 = 1.959963984540054
TARGETS = {'ai_rate_min': 0.50, 'false_answer_max': 0.05, 'opinion_escalation_min': 0.95}
FINAL = ('AI_ANSWERED', 'ESCALATED')


def wilson(k, n, z=Z95):
    """k/n과 윌슨 95% 구간. n = 0이면 모두 None."""
    if n == 0:
        return {'k': 0, 'n': 0, 'value': None, 'ci_low': None, 'ci_high': None}
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {'k': k, 'n': n, 'value': round(p, 6), 'ci_low': round(max(0.0, centre - half), 6),
            'ci_high': round(min(1.0, centre + half), 6)}


def read_jsonl(path):
    return [json.loads(line) for line in Path(path).read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def target_of(q):
    """정답 처리: 1 = AI 답변, 0 = 이관. target이 없으면 label에서(ANSWERABLE만 1)."""
    t = q.get('target')
    if t in (0, 1):
        return t
    return 1 if q.get('label') == 'ANSWERABLE' else 0


def final_of(r):
    """최종 처리. 질문 상세(status)가 우선, 없으면 이벤트로 본 outcome. 확정 안 됐으면 None."""
    if r is None or r.get('error') and r.get('status') not in FINAL:
        return None
    s = r.get('status') or r.get('outcome')
    return s if s in FINAL else None


def latest_by_question(rows):
    out = {}
    for r in rows:
        out[r['eval_question_id']] = r
    return out


def snapshot_index(rows, results):
    """eval_question_id → 판정 기록. question_id로만 온 기록은 results로 이어 줌."""
    qid_to_eval = {r.get('question_id'): k for k, r in results.items() if r.get('question_id')}
    out = {}
    for s in rows:
        key = s.get('eval_question_id') or qid_to_eval.get(s.get('question_id'))
        if key:
            out[key] = s
    return out


def aux_metrics(questions, snaps):
    """설계서 9.1 3) 보조 지표(답변 가능 질문, 판정 단계). 판정 기록이 없는 질문은 뺀다."""
    have = [(q, snaps[q['eval_question_id']]) for q in questions
            if target_of(q) == 1 and q['eval_question_id'] in snaps]
    gold_in, miss = [], []
    for q, s in have:
        gold = set(q.get('gold_evidence_ids') or [])
        (gold_in if gold & set(c for c in s.get('candidate_ids') or [] if c) else miss).append((q, s, gold))

    def answered(s):
        return s.get('top_score') is not None and s.get('threshold') is not None and s['top_score'] >= s['threshold']

    hit_base = [(q, s, g) for q, s, g in gold_in if answered(s)]
    return {
        'answerable_with_snapshot': len(have),
        'search_success': wilson(len(gold_in), len(have)),
        'immediate_answer_when_search_failed': wilson(sum(answered(s) for _, s, _ in miss), len(miss)),
        'top1_evidence_hit': wilson(sum(s.get('top_evidence_id') in g for _, s, g in hit_base), len(hit_base)),
        'routes': dict(Counter(s.get('route') for _, s in have)),
    }


def summarize_set(questions, results, snaps=None):
    rows, unfinished = [], Counter()
    for q in questions:
        r = results.get(q['eval_question_id'])
        f = final_of(r)
        if f is None:
            unfinished['no_result' if r is None else (r.get('error') or 'not_final')] += 1
        rows.append({'eval_question_id': q['eval_question_id'], 'label': q.get('label'),
                     'question_source': q.get('question_source'), 'target': target_of(q), 'final': f,
                     'escalation_reason': (r or {}).get('escalation_reason')})
    done = [x for x in rows if x['final']]
    pos = [x for x in done if x['target'] == 1]
    neg = [x for x in done if x['target'] == 0]
    op = [x for x in done if x['label'] == 'OPINION']
    ai_rate = wilson(sum(x['final'] == 'AI_ANSWERED' for x in pos), len(pos))
    false_ans = wilson(sum(x['final'] == 'AI_ANSWERED' for x in neg), len(neg))
    op_esc = wilson(sum(x['final'] == 'ESCALATED' for x in op), len(op))
    by_label = {}
    for lab in sorted({x['label'] for x in done}, key=str):
        xs = [x for x in done if x['label'] == lab]
        by_label[lab] = {'escalated': wilson(sum(x['final'] == 'ESCALATED' for x in xs), len(xs)),
                         'escalation_reasons': dict(Counter(x['escalation_reason'] for x in xs
                                                            if x['final'] == 'ESCALATED'))}
    op_by_source = {}
    for src in sorted({x['question_source'] for x in op}, key=str):
        xs = [x for x in op if x['question_source'] == src]
        op_by_source[src] = wilson(sum(x['final'] == 'ESCALATED' for x in xs), len(xs))

    def ok(v, lo=None, hi=None):
        if v['value'] is None:
            return None
        return (lo is None or v['value'] >= lo) and (hi is None or v['value'] <= hi)

    a, b = ok(ai_rate, lo=TARGETS['ai_rate_min']), ok(false_ans, hi=TARGETS['false_answer_max'])
    summary = {
        'questions': len(rows), 'finalized': len(done), 'unfinished': dict(unfinished),
        'ai_rate': ai_rate, 'false_answer_rate': false_ans, 'opinion_escalation_rate': op_esc,
        'opinion_escalation_by_question_source': op_by_source, 'by_label': by_label,
        'pass': {'ai_rate': None if a is None or b is None else a and b,
                 'ai_rate_alone': a, 'false_answer_rate': b,
                 'opinion_escalation_rate': ok(op_esc, lo=TARGETS['opinion_escalation_min'])},
        'aux': aux_metrics(questions, snaps) if snaps is not None else None,
    }
    return summary, rows


def parse_named(values):
    out = {}
    for v in values:
        name, sep, path = v.partition('=')
        if not sep or not name or not path:
            raise SystemExit(f'--questions는 이름=경로: {v}')
        out[name] = Path(path)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description='9.1 3) AI 처리율 · 오답 즉답률 · 의견 질문 이관율 집계')
    ap.add_argument('--questions', action='append', required=True, help='이름=test.jsonl (여러 번)')
    ap.add_argument('--results', action='append', required=True, type=Path, help='results.jsonl (여러 번)')
    ap.add_argument('--snapshots', type=Path, help='판정 단계 기록 JSONL(보조 지표용, 선택)')
    ap.add_argument('--out', type=Path, required=True)
    a = ap.parse_args(argv)
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    results = latest_by_question([r for p in a.results for r in read_jsonl(p)])
    snaps = snapshot_index(read_jsonl(a.snapshots), results) if a.snapshots else None
    sets, all_rows, known = {}, [], set()
    for name, path in parse_named(a.questions).items():
        qs = read_jsonl(path)
        ids = [q['eval_question_id'] for q in qs]
        if len(set(ids)) != len(ids):
            raise SystemExit(f'{name}: 질문 번호 중복')
        known.update(ids)
        sets[name], rows = summarize_set(qs, results, snaps)
        all_rows += [{'set': name, **x} for x in rows]
    a.out.mkdir(parents=True, exist_ok=True)
    out = {'targets': TARGETS, 'sets': sets,
           'results_not_in_questions': len(set(results) - known)}
    (a.out / 'summary.json').write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    with open(a.out / 'routing.jsonl', 'w', encoding='utf-8') as f:
        for x in all_rows:
            f.write(json.dumps(x, ensure_ascii=False) + '\n')
    for name, s in sets.items():
        print(f"{name}: 질문 {s['questions']} · 확정 {s['finalized']} · AI 처리율 {s['ai_rate']['value']} · "
              f"오답 즉답률 {s['false_answer_rate']['value']} · 의견 이관율 {s['opinion_escalation_rate']['value']} · "
              f"통과 {s['pass']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

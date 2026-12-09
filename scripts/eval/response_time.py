"""9.1 1) 시스템 응답 속도 시험 스크립트 (설계서 9.1 표 1번, N-01).

청중(게스트)처럼 강연에 입장해 서비스 평가셋 질문을 하나씩 제출하고, WebSocket 이벤트를 받은 시각을 잰다.
  - 진행 상태 표시: 제출 → question.progress(stage=SEARCHING)          목표: 최댓값 ≤ 1초
  - 답변 첫 글자:   제출 → 첫 answer.delta (AI가 답한 질문만)          목표: p50 ≤ 5초
  - 최종 확정:     제출 → answer.completed 또는 question.updated(ESCALATED)  목표: p50 ≤ 8초 · p95 ≤ 15초
확정 뒤 질문 상세(API-29)로 답변 · 인용(answer_citations)을 함께 저장한다 → 9.1 2) 충실도(RAGAS) · 3) · 4) 집계 입력.

입력
  --questions  9.2 시험셋 test.jsonl(AI 레포 학습서버 형식: eval_question_id · lecture_id · question_text · label)
  --join       강의 ID=입장 코드 (여러 번). 이 강의들의 질문만 낸다. 강연은 미리 LIVE · 교안 · 발화 색인을 마쳐 둔다.
  --origin     서비스 주소(예: https://easyq.example). Origin 헤더 · REST · WebSocket 모두 이 주소로.
출력(--out 폴더)
  results.jsonl  질문마다 시각 · 처리 결과 · 답변 · 인용 · 오류
  summary.json   세 시간의 통계(전체 · 처리 결과별)와 목표 통과 여부

실행 예(레포 루트):
  python scripts/eval/response_time.py --origin https://easyq.example --questions test.jsonl \
      --join 6.172_F18_L02=ABC123 --out data/interim/eval-9.1/run1   (다음 강연은 --join만 바꾸고 --resume)

필요: Python 3.12 · websockets(uvicorn[standard]에 들어 있음). 질문 내용 · 답변은 로그(stdout)에 찍지 않는다.
"""
import argparse
import asyncio
import json
import math
import statistics
import sys
import time
import urllib.error
import urllib.request
import uuid
from http.cookies import SimpleCookie
from pathlib import Path

API = '/api/v1'
FINAL_STATUSES = {'AI_ANSWERED', 'ESCALATED', 'COMPLETED', 'FAILED'}
TARGETS = {'progress_max_s': 1.0, 'first_char_p50_s': 5.0, 'final_p50_s': 8.0, 'final_p95_s': 15.0}


# ------------------------------------------------------------------ REST --
class ServiceError(RuntimeError):
    """서비스에 닿지 못함(연결 거부 · 시간 초과 · 주소 오류). traceback 대신 한 줄로 알리고 멈춘다."""


class Guest:
    """게스트 한 명: 입장(API-11) 쿠키 · CSRF 토큰을 들고 REST를 부른다(표준 라이브러리만)."""

    def __init__(self, origin, timeout=30.0):
        self.origin = origin.rstrip('/')
        self.timeout = timeout
        self.cookies = {}
        self.csrf = None
        self.session_id = None

    def request(self, method, path, body=None, headers=None):
        h = {'Origin': self.origin, 'Accept': 'application/json'}
        if self.cookies:
            h['Cookie'] = '; '.join(f'{k}={v}' for k, v in self.cookies.items())
        if self.csrf and method not in ('GET', 'HEAD'):
            h['X-CSRF-Token'] = self.csrf
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h['Content-Type'] = 'application/json'
        h.update(headers or {})
        req = urllib.request.Request(self.origin + API + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status, raw, set_cookies = resp.status, resp.read(), resp.headers.get_all('Set-Cookie') or []
        except urllib.error.HTTPError as exc:
            status, raw, set_cookies = exc.code, exc.read(), exc.headers.get_all('Set-Cookie') or []
        except (urllib.error.URLError, OSError) as exc:   # 연결 거부 · DNS · 시간 초과(HTTPError는 위에서)
            raise ServiceError(f'{method} {API}{path} 연결 실패: {getattr(exc, "reason", exc)}') from None
        for line in set_cookies:   # Secure 쿠키도 직접 들고 다닌다(로컬 http 시험 대비)
            c = SimpleCookie()
            c.load(line)
            for k, m in c.items():
                if m.value:
                    self.cookies[k] = m.value
                else:
                    self.cookies.pop(k, None)
        try:
            payload = json.loads(raw) if raw else {}
        except ValueError:   # 프록시 오류 페이지(HTML 502 등)
            payload = {'error': {'code': 'NOT_JSON'}}
        return status, payload

    def join(self, join_code, nickname):
        status, payload = self.request('POST', '/participations',
                                       {'join_code': join_code, 'nickname': nickname, 'service_consent': True,
                                        'training_consent': False},
                                       {'Idempotency-Key': str(uuid.uuid4())})
        if status not in (200, 201):
            raise RuntimeError(f'입장 실패 {status} {payload.get("error", {}).get("code")}')
        data = payload['data']
        self.csrf = data.get('csrf_token')
        self.session_id = data['session_id']
        if data.get('session_status') != 'LIVE':
            raise RuntimeError(f'강연이 LIVE가 아님: {data.get("session_status")}')
        if 'easyq_session' not in self.cookies or not self.csrf:
            raise RuntimeError('입장 응답에 세션 쿠키 · CSRF 토큰이 없음')
        return data

    def submit(self, content):
        return self.request('POST', f'/sessions/{self.session_id}/questions', {'content': content},
                            {'Idempotency-Key': str(uuid.uuid4())})

    def detail(self, question_id):
        return self.request('GET', f'/sessions/{self.session_id}/questions/{question_id}')


# ------------------------------------------------------------- WebSocket --
async def ws_connect(url, headers):
    try:   # websockets ≥ 14 (새 asyncio 구현)
        from websockets.asyncio.client import connect
        return await connect(url, additional_headers=headers, max_size=2 ** 20)
    except ImportError:
        import websockets
        return await websockets.connect(url, extra_headers=headers, max_size=2 ** 20)


class EventStream:
    """한 게스트의 WebSocket. 이벤트를 질문 ID별로 받은 시각과 함께 쌓는다(질문 제출 응답보다 먼저 와도 잃지 않게)."""

    def __init__(self, guest):
        self.guest = guest
        self.ws = None
        self.events = {}         # question_id -> [(monotonic, type, data)]
        self.changed = asyncio.Condition()
        self.task = None
        self.closed = None

    async def open(self):
        scheme = 'wss' if self.guest.origin.startswith('https') else 'ws'
        host = self.guest.origin.split('://', 1)[1]
        url = f'{scheme}://{host}{API}/ws/sessions/{self.guest.session_id}'
        cookie = '; '.join(f'{k}={v}' for k, v in self.guest.cookies.items())
        self.ws = await ws_connect(url, {'Origin': self.guest.origin, 'Cookie': cookie})
        self.task = asyncio.create_task(self._read())

    async def _read(self):
        try:
            async for raw in self.ws:
                now = time.monotonic()
                if isinstance(raw, bytes):
                    continue
                msg = json.loads(raw)
                kind, data = msg.get('type'), msg.get('data') or {}
                if kind == 'ping':
                    await self.ws.send(json.dumps({'type': 'pong', 'data': {}}))
                    continue
                qid = data.get('question_id')
                if not qid:
                    continue
                async with self.changed:
                    self.events.setdefault(qid, []).append((now, kind, data))
                    self.changed.notify_all()
        except Exception as exc:  # noqa: BLE001 — 연결이 끊긴 이유를 기다리는 쪽에 알린다
            self.closed = repr(exc)
        finally:
            if self.closed is None:
                self.closed = 'closed'
            async with self.changed:
                self.changed.notify_all()

    async def wait_final(self, qid, deadline):
        """확정 이벤트(answer.completed 또는 최종 상태의 question.updated)까지 기다린다. 시간 초과면 False."""
        async with self.changed:
            while True:
                if any(final_event(k, d) for _, k, d in self.events.get(qid, [])):
                    return True
                left = deadline - time.monotonic()
                if left <= 0 or self.closed:
                    return False
                try:
                    await asyncio.wait_for(self.changed.wait(), left)
                except TimeoutError:
                    return False

    async def close(self):
        if self.ws is not None:
            await self.ws.close()
        if self.task:
            await asyncio.gather(self.task, return_exceptions=True)


def final_event(kind, data):
    return kind == 'answer.completed' or (kind == 'question.updated' and data.get('status') in FINAL_STATUSES)


def timings(t0, events):
    """제출 시각 t0와 이벤트 목록 → 세 시간(초)과 처리 결과."""
    progress = first_char = final = None
    outcome = None
    for t, kind, data in events:
        if kind == 'question.progress' and data.get('stage') == 'SEARCHING' and progress is None:
            progress = t - t0
        elif kind == 'answer.delta' and first_char is None:
            first_char = t - t0
        elif kind == 'answer.completed' and final is None:
            final, outcome = t - t0, 'AI_ANSWERED'
        elif kind == 'question.updated' and data.get('status') in FINAL_STATUSES and final is None:
            final, outcome = t - t0, data['status']
    if outcome != 'AI_ANSWERED':
        first_char = None   # 첫 글자는 AI가 답한 질문만(근거 부족으로 버린 임시 답변은 화면에서 지워짐)
    return {'progress_s': progress, 'first_char_s': first_char, 'final_s': final, 'outcome': outcome}


# ---------------------------------------------------------------- 실행 --
async def run_lecture(origin, lecture_id, join_code, items, out, timeout, gap):
    guest = Guest(origin)
    await asyncio.to_thread(guest.join, join_code, f'perf-{lecture_id[-3:]}')
    stream = EventStream(guest)
    try:
        await stream.open()
    except Exception as exc:  # noqa: BLE001 — websockets 버전마다 예외 종류가 달라 한 줄로 알린다
        raise ServiceError(f'WebSocket 연결 실패: {type(exc).__name__}: {exc}') from None
    print(f'{lecture_id}: 입장 · WebSocket 연결, 질문 {len(items)}', flush=True)
    try:
        for n, it in enumerate(items, 1):
            row = {'eval_question_id': it['eval_question_id'], 'lecture_id': lecture_id, 'label': it.get('label'),
                   'session_id': guest.session_id, 'submitted_at': time.time()}
            t0 = time.monotonic()
            try:
                status, payload = await asyncio.to_thread(guest.submit, it['question_text'])
            except ServiceError as exc:   # 서비스가 끊김: 이 질문을 오류로 남기고 멈춘다(--resume으로 이어 감)
                row.update(submit_http_s=time.monotonic() - t0, error=f'submit {exc}')
                out.write(json.dumps(row, ensure_ascii=False) + '\n')
                out.flush()
                raise
            row['submit_http_s'] = time.monotonic() - t0
            if status != 202:
                row.update(error=f'submit {status} {payload.get("error", {}).get("code")}')
                out.write(json.dumps(row, ensure_ascii=False) + '\n')
                out.flush()
                continue
            qid = payload['data']['resource_id']
            row['question_id'] = qid
            ok = await stream.wait_final(qid, t0 + timeout)
            row.update(timings(t0, stream.events.get(qid, [])))
            row['events'] = [[round(t - t0, 3), k, d.get('status') or d.get('stage')]
                             for t, k, d in stream.events.get(qid, []) if k != 'answer.delta'] + \
                [[None, 'answer.delta.count', sum(k == 'answer.delta' for _, k, _ in stream.events.get(qid, []))]]
            if not ok:
                row['error'] = 'timeout' if not stream.closed else f'websocket {stream.closed}'
            try:
                st, det = await asyncio.to_thread(guest.detail, qid)
            except ServiceError as exc:
                st, det = None, str(exc)
            if st == 200:
                d = det['data']
                row.update(status=d.get('status'), escalation_reason=d.get('escalation_reason'),
                           answer=(d.get('answer') or {}).get('content'),
                           citations=(d.get('answer') or {}).get('citations') or [])
            else:
                row.setdefault('error', f'detail {st if st is not None else det}')
            out.write(json.dumps(row, ensure_ascii=False) + '\n')
            out.flush()
            print(f'{lecture_id} {n}/{len(items)} {row.get("outcome")} final={fmt(row.get("final_s"))}'
                  + (f' error={row["error"]}' if row.get('error') else ''), flush=True)
            if stream.closed:
                raise RuntimeError(f'{lecture_id}: WebSocket 끊김 {stream.closed}')
            if gap:
                await asyncio.sleep(gap)
    finally:
        await stream.close()


def fmt(v):
    return '-' if v is None else f'{v:.2f}s'


def percentile(values, q):
    """가장 가까운 순위 방식(nearest-rank)."""
    if not values:
        return None
    s = sorted(values)
    return s[max(0, math.ceil(q / 100 * len(s)) - 1)]


def stats(values):
    if not values:
        return {'n': 0}
    return {'n': len(values), 'min': min(values), 'p50': percentile(values, 50), 'p95': percentile(values, 95),
            'max': max(values), 'mean': statistics.fmean(values)}


def summarize(rows):
    done = [r for r in rows if r.get('final_s') is not None]
    by_outcome = {}
    for r in done:
        by_outcome.setdefault(r['outcome'], []).append(r['final_s'])
    progress = [r['progress_s'] for r in rows if r.get('progress_s') is not None]
    first = [r['first_char_s'] for r in rows if r.get('first_char_s') is not None]
    final = [r['final_s'] for r in done]
    s = {'questions': len(rows), 'finalized': len(done), 'errors': sum(1 for r in rows if r.get('error')),
         'no_progress_event': sum(1 for r in done if r.get('progress_s') is None),
         'progress_s': stats(progress), 'first_char_s': stats(first), 'final_s': stats(final),
         'final_s_by_outcome': {k: stats(v) for k, v in sorted(by_outcome.items())},
         'outcomes': {k: len(v) for k, v in sorted(by_outcome.items())}, 'targets': TARGETS}
    s['pass'] = {
        'progress_max': bool(progress) and len(progress) == len(done) and max(progress) <= TARGETS['progress_max_s'],
        'first_char_p50': bool(first) and percentile(first, 50) <= TARGETS['first_char_p50_s'],
        'final_p50': bool(final) and percentile(final, 50) <= TARGETS['final_p50_s'],
        'final_p95': bool(final) and percentile(final, 95) <= TARGETS['final_p95_s'],
    }
    return s


def load_items(path, lectures, limit=None):
    by_lec = {lec: [] for lec in lectures}
    with open(path, encoding='utf-8-sig') as f:
        for line in f:
            if not line.strip():
                continue
            r = json.loads(line)
            if r['lecture_id'] in by_lec:
                by_lec[r['lecture_id']].append({k: r.get(k) for k in ('eval_question_id', 'question_text', 'label')})
    for lec, items in by_lec.items():
        if not items:
            raise SystemExit(f'{lec}: 질문 없음')
        too_long = [it['eval_question_id'] for it in items if len(it['question_text']) > 200]
        if too_long:
            raise SystemExit(f'{lec}: 200자 넘는 질문 {too_long[:3]}')   # API-12 content ≤ 200
        if limit:
            by_lec[lec] = items[:limit]
    return by_lec


def parse_join(values):
    out = {}
    for v in values:
        lec, sep, code = v.partition('=')
        if not sep or not lec or not code:
            raise SystemExit(f'--join 형식은 강의ID=입장코드: {v!r}')
        out[lec] = code
    return out


async def main_async(a):
    joins = parse_join(a.join)
    items = load_items(a.questions, list(joins), a.limit)
    a.out.mkdir(parents=True, exist_ok=True)
    path = a.out / 'results.jsonl'
    if not a.resume and path.exists() and path.stat().st_size:   # 두 번째 강연에서 --resume을 빼먹어도 안 지움
        raise SystemExit(f'{path}에 이미 결과가 있음: 이어서 내려면 --resume, 새로 재려면 다른 --out')
    if a.resume and path.exists():   # 오류 없이 확정된 질문은 건너뛰고, 나머지 줄은 지운 뒤 다시 낸다
        kept = [json.loads(line) for line in path.open(encoding='utf-8-sig') if line.strip()]
        kept = [r for r in kept if not r.get('error') and r.get('final_s') is not None]
        done = {r['eval_question_id'] for r in kept}
        items = {lec: [it for it in its if it['eval_question_id'] not in done] for lec, its in items.items()}
        with path.open('w', encoding='utf-8') as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + '\n' for r in kept)
    stopped = None
    with path.open('a' if a.resume else 'w', encoding='utf-8') as out:
        for lec, code in joins.items():   # 강연마다 차례로, 질문도 하나씩(설계 절차 2)
            if not items[lec]:
                continue
            try:
                await run_lecture(a.origin, lec, code, items[lec], out, a.timeout, a.gap)
            except RuntimeError as exc:   # 입장 실패 · 연결 실패 · WebSocket 끊김: 여기까지 쓴 줄은 남긴다
                stopped = f'{lec}: {exc}'
                break
    rows = [json.loads(line) for line in path.open(encoding='utf-8-sig') if line.strip()]
    summary = summarize(rows)
    (a.out / 'summary.json').write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding='utf-8')
    print(json.dumps({k: summary[k] for k in ('questions', 'finalized', 'errors', 'outcomes', 'pass')},
                     ensure_ascii=False))
    if stopped:
        print(f'멈춤 — {stopped}\n고친 뒤 같은 명령에 --resume을 붙여 다시 실행(확정된 질문은 건너뜀)', file=sys.stderr)
        return 1
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--origin', required=True)
    ap.add_argument('--questions', type=Path, required=True)
    ap.add_argument('--join', action='append', required=True, metavar='LECTURE_ID=CODE')
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--timeout', type=float, default=60.0, help='질문 하나 확정까지 기다릴 최대 초')
    ap.add_argument('--gap', type=float, default=1.0, help='질문 사이 쉬는 초(이전 답변이 끝난 뒤)')
    ap.add_argument('--limit', type=int, help='강의마다 앞에서 n개만(시범)')
    ap.add_argument('--resume', action='store_true', help='results.jsonl에 이어 쓰기')
    return asyncio.run(main_async(ap.parse_args(argv)))


if __name__ == '__main__':
    sys.exit(main())

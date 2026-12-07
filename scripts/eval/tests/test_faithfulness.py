"""faithfulness.py 단위 시험 (가짜 LLM, API 호출 없음): python -m pytest scripts/eval/tests"""
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import faithfulness as f

LEC = 'LEC_L01'
TRANSCRIPT = [{'lecture_id': LEC, 'start_ms': i * 30000, 'text': t}
              for i, t in enumerate(['앞 발화', '가운데 발화', '뒤 발화'])]
LONG = '가' * 600
SLIDES = [{'lecture_id': LEC, 'page_no': 1, 'chunk_index': 0, 'text': LONG},
          {'lecture_id': LEC, 'page_no': 2, 'chunk_index': 1, 'text': '둘째 쪽'}]


def cite(source_type='TRANSCRIPT', excerpt='가운데 발화', start_ms=30000, page_no=None):
    return {'citation_no': 1, 'source_type': source_type, 'location_label': '위치', 'excerpt': excerpt,
            'start_ms': start_ms if source_type == 'TRANSCRIPT' else None, 'page_no': page_no}


def item(qid='q1', **kw):
    return {'eval_question_id': qid, 'lecture_id': LEC, 'label': 'ANSWERABLE', 'question_text': '질문?',
            'answer': '답 [1]', 'citations': [cite()], **kw}


class FakeLLM:
    """주장 목록을 돌려주고, 근거 글에 주장 속 글이 있으면 지지됨으로 판정."""

    def __init__(self, claims):
        self.claims, self.calls = claims, 0

    def __call__(self, system, prompt, schema):
        self.calls += 1
        if schema is f.CLAIMS_SCHEMA:
            return {'claims': self.claims}
        evidence, listing = prompt.split('</근거>')
        claims = [line.split('. ', 1)[1] for line in listing.split('\n') if '. ' in line]
        return {'verdicts': [{'index': i, 'reason': 'r', 'supported': c in evidence}
                             for i, c in enumerate(claims, 1)]}


class CorpusTest(unittest.TestCase):
    corpus = f.Corpus(TRANSCRIPT, SLIDES)

    def test_transcript_full_text_and_neighbors(self):
        e = self.corpus.resolve(LEC, cite())
        self.assertEqual((e['text'], e['before'], e['after']), ('가운데 발화', '앞 발화', '뒤 발화'))

    def test_truncated_slide_excerpt_restored(self):
        e = self.corpus.resolve(LEC, cite('DOCUMENT', LONG[:500], page_no=1))
        self.assertEqual((e['text'], e['before'], e['after']), (LONG, '', '둘째 쪽'))

    def test_prefix_of_another_chunk_picks_exact(self):
        slides = [{'lecture_id': LEC, 'page_no': 1, 'chunk_index': i, 'text': t} for i, t in enumerate(['글', '글 더'])]
        e = f.Corpus([], slides).resolve(LEC, cite('DOCUMENT', '글', page_no=1))
        self.assertEqual((e['text'], e['after'], e.get('unmatched')), ('글', '글 더', None))

    def test_unmatched_short_excerpt_is_kept(self):
        e = self.corpus.resolve(LEC, cite('DOCUMENT', '파일에 없는 글', page_no=9))
        self.assertEqual((e['text'], e['unmatched']), ('파일에 없는 글', True))

    def test_unmatched_truncated_excerpt_fails(self):
        with self.assertRaises(ValueError):
            self.corpus.resolve(LEC, cite('DOCUMENT', '나' * 500, page_no=1))


class ScoreTest(unittest.TestCase):
    corpus = f.Corpus(TRANSCRIPT, SLIDES)

    def test_strict_and_context_scores(self):
        llm = FakeLLM(['가운데', '앞 발화', '없는 말', '뒤 발화'])
        row = f.score_answer(llm, item(), self.corpus)
        self.assertEqual((row['score'], row['score_context'], llm.calls), (0.25, 0.75, 3))

    def test_all_supported_skips_context_call(self):
        llm = FakeLLM(['가운데'])
        row = f.score_answer(llm, item(), self.corpus)
        self.assertEqual((row['score'], row['score_context'], llm.calls), (1.0, 1.0, 2))

    def test_no_claims_has_no_score(self):
        row = f.score_answer(FakeLLM([]), item(), self.corpus)
        self.assertIsNone(row['score'])
        self.assertEqual(f.summarize([row])['no_claims'], 1)

    def test_verdict_count_mismatch(self):
        with self.assertRaises(RuntimeError):
            f.verify(lambda *a: {'verdicts': []}, '근거', ['주장'])


class PipelineTest(unittest.TestCase):
    corpus = f.Corpus(TRANSCRIPT, SLIDES)

    def test_load_items_takes_latest_answered_only(self):
        results = [{'eval_question_id': 'q1', 'lecture_id': LEC, 'outcome': None},
                   {'eval_question_id': 'q1', 'lecture_id': LEC, 'outcome': 'AI_ANSWERED', 'answer': 'a'},
                   {'eval_question_id': 'q2', 'lecture_id': LEC, 'outcome': 'ESCALATED'}]
        tests = [{'eval_question_id': q, 'question_text': q + '?'} for q in ('q1', 'q2')]
        items = f.load_items(results, tests)
        self.assertEqual([(i['eval_question_id'], i['question_text']) for i in items], [('q1', 'q1?')])

    def test_run_resume_summary_and_review(self):
        from openpyxl import load_workbook
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'faithfulness.jsonl'
            items = [item('q1'), item('q2', citations=[])]
            rows = f.run(FakeLLM(['가운데', '=없음']), items, self.corpus, path)
            s = f.summarize(rows)
            ans = s['answerable']
            self.assertEqual((s['errors'], ans['answers'], ans['mean'], ans['pass']),
                             (1, 1, 0.5, False))
            self.assertNotIn('pass', s['all_reference'])
            again = FakeLLM(['가운데'])
            f.run(again, items, self.corpus, path)
            self.assertEqual(again.calls, 0)           # q1 재사용, q2는 인용이 없어 호출 전 오류
            self.assertEqual(len([json.loads(x) for x in path.read_text(encoding='utf-8').splitlines()]), 2)

            xlsx = Path(tmp) / 'r.xlsx'
            other = dict(rows[0], eval_question_id='q3', label='NEEDS_SPEAKER')
            self.assertEqual(f.write_review(xlsx, [*rows, other]), 1)     # 표본은 ANSWERABLE에서만
            book = load_workbook(xlsx)
            self.assertEqual(book.sheetnames, ['안내', '검증', 'LLM판정'])
            self.assertEqual(book['검증']['H3'].value, '=없음')
            self.assertEqual(book['검증']['H3'].data_type, 's')
            self.assertIsNone(book['검증']['I2'].value)

    def test_self_recording_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            def put(name, rows):
                (d / name).write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
                return d / name
            put('t.jsonl', TRANSCRIPT)
            (d / 'k').mkdir()
            ko = put('k/ko.txt', SLIDES)
            stt = put('stt.txt', [{'start_ms': 0, 'text': '나' * 900}])
            es = put('es.txt', [{'lecture_id': LEC, 'page_no': 1, 'chunk_index': 0, 'text': LONG},
                                {'lecture_id': f.SELF_LECTURE, 'page_no': 1, 'chunk_index': 1, 'text': '녹음 교안'}])
            corpus = f.load_corpus(d, ko, stt, es)
            e = corpus.resolve(f.SELF_LECTURE, cite(excerpt='나' * 500, start_ms=0))
            self.assertEqual(len(e['text']), 900)
            doc = corpus.resolve(f.SELF_LECTURE, cite('DOCUMENT', '녹음 교안', page_no=1))
            self.assertEqual(doc['text'], '녹음 교안')
            self.assertNotIn('unmatched', corpus.resolve(LEC, cite('DOCUMENT', LONG[:500], page_no=1)))
            # 백-1 내보내기 형식(knowledge_chunks: content, 교안 행 섞임)도 그대로 받는다
            svc = put('svc.txt', [{'chunk_id': 'c1', 'source_type': 'TRANSCRIPT', 'start_ms': 5000, 'end_ms': 35000,
                                     'content': '서비스 발화'},
                                    {'chunk_id': 'c2', 'source_type': 'DOCUMENT', 'start_ms': None, 'page_no': 1,
                                     'content': '교안 행'}])
            corpus = f.load_corpus(d, ko, svc, es)
            got = corpus.resolve(f.SELF_LECTURE, cite(excerpt='서비스', start_ms=5000))
            self.assertEqual(got['text'], '서비스 발화')
            self.assertEqual(len(corpus.transcript[f.SELF_LECTURE]), 1)


class HaikuTest(unittest.TestCase):
    def test_sdk_call_and_errors(self):
        class APIStatusError(Exception):
            status_code, message = 400, 'bad'

        sdk = types.SimpleNamespace(APIStatusError=APIStatusError, AuthenticationError=type('A', (APIStatusError,), {}),
                                    PermissionDeniedError=type('P', (APIStatusError,), {}),
                                    NotFoundError=type('N', (APIStatusError,), {}),
                                    APIConnectionError=type('C', (Exception,), {}))
        usage = types.SimpleNamespace(input_tokens=10, output_tokens=5)
        res = types.SimpleNamespace(stop_reason='end_turn', usage=usage,
                                    content=[types.SimpleNamespace(type='thinking'),
                                             types.SimpleNamespace(type='text', text='{"claims": []}')])
        sent = {}
        outcome = [res]

        def create(**kw):
            sent.update(kw)
            if isinstance(outcome[0], Exception):
                raise outcome[0]
            return outcome[0]

        client = types.SimpleNamespace(messages=types.SimpleNamespace(create=create))
        with mock.patch.dict(sys.modules, {'anthropic': sdk}):
            llm = f.Haiku(client=client)
        self.assertEqual(llm('s', 'p', f.CLAIMS_SCHEMA), {'claims': []})
        self.assertEqual((llm.input_tokens, llm.output_tokens), (10, 5))
        self.assertFalse({'temperature', 'top_p', 'top_k'} & set(sent))     # Haiku 5.5는 샘플링 값을 받지 않는다
        outcome[0] = APIStatusError()
        with self.assertRaises(RuntimeError):
            llm('s', 'p', f.CLAIMS_SCHEMA)
        outcome[0] = sdk.AuthenticationError()
        with self.assertRaises(sdk.AuthenticationError):
            llm('s', 'p', f.CLAIMS_SCHEMA)


class FakeMetric:
    """ragas Faithfulness 대신: 같은 이름의 프롬프트 속성과 내부 함수 두 개(비동기)."""

    def __init__(self, claims, fail=None):
        self.claims, self.fail, self.calls = claims, fail, []
        self.statement_generator_prompt = types.SimpleNamespace(instruction='S.')
        self.nli_statement_prompt = types.SimpleNamespace(instruction='N.')

    async def _create_statements(self, question, answer):
        self.calls.append('statements')
        if self.fail:
            raise self.fail
        return [f' {c} ' for c in self.claims] + ['  ']

    async def _create_verdicts(self, statements, context):
        self.calls.append('verdicts')
        v = [types.SimpleNamespace(statement=s, reason='r', verdict=int(s in context)) for s in statements]
        return types.SimpleNamespace(statements=v[:-1] if '짧게' in context else v)


class RagasJudgeTest(unittest.TestCase):
    corpus = f.Corpus(TRANSCRIPT, SLIDES)

    def test_scores_like_direct_engine(self):
        metric = FakeMetric(['가운데', '앞 발화', '없는 말', '뒤 발화'])
        judge = f.RagasJudge(metric=metric)
        self.assertIn('Korean', metric.statement_generator_prompt.instruction)
        self.assertIn('한 단계', metric.nli_statement_prompt.instruction)     # 사람 검증과 같은 기준
        row = f.score_answer(judge, item(), self.corpus)
        self.assertEqual((row['score'], row['score_context']), (0.25, 0.75))
        self.assertEqual(metric.calls, ['statements', 'verdicts', 'verdicts'])
        self.assertEqual(judge.usage()['api_calls'], 0)
        self.assertEqual(judge.engine, 'ragas')

    def test_count_mismatch_and_errors_become_runtime_errors(self):
        judge = f.RagasJudge(metric=FakeMetric(['가']))
        with self.assertRaises(RuntimeError):
            judge.verify('짧게', ['가', '나'])
        judge = f.RagasJudge(metric=FakeMetric([], fail=ValueError('json')))
        with self.assertRaises(RuntimeError):
            judge.decompose('q', 'a')


@unittest.skipUnless(importlib.util.find_spec('ragas') and importlib.util.find_spec('anthropic'),
                     'ragas · anthropic 설치된 환경에서만(채점 PC)')
class RealRagasMockServerTest(unittest.TestCase):
    """실제 ragas 0.4.4 + anthropic SDK, 가짜 서버(API 호출 없음): 요청 형식 · 토큰 집계 · 판정 연결."""

    def test_through_ragas(self):
        import anthropic
        try:
            import httpx2 as httpx
        except ImportError:
            import httpx
        sent = []

        def fake(request):
            body = json.loads(request.content)
            sent.append(body)
            prompt = json.dumps(body, ensure_ascii=False)
            if 'verdict' in prompt:
                out = {'statements': [{'statement': '캐시 라인은 64바이트다', 'reason': '근거에 있음', 'verdict': 1},
                                      {'statement': '추가 메모리가 필요 없다', 'reason': '근거에 없음', 'verdict': 0}]}
            else:
                out = {'statements': ['캐시 라인은 64바이트다', '추가 메모리가 필요 없다']}
            return httpx.Response(200, json={
                'id': 'msg_x', 'type': 'message', 'role': 'assistant', 'model': body['model'],
                'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': json.dumps(out, ensure_ascii=False)}],
                'usage': {'input_tokens': 7, 'output_tokens': 3}})

        client = anthropic.AsyncAnthropic(api_key='test', max_retries=0,
                                          http_client=httpx.AsyncClient(transport=httpx.MockTransport(fake)))
        judge = f.RagasJudge(client=client)
        claims = judge.decompose('캐시 라인?', '캐시 라인은 64바이트입니다. [1]')
        verdicts = judge.verify('캐시 라인은 64바이트입니다.', claims)
        self.assertEqual([v['supported'] for v in verdicts], [True, False])
        self.assertEqual(judge.usage()['api_calls'], 2)
        self.assertEqual((judge.input_tokens, judge.output_tokens), (14, 6))
        self.assertEqual(sent[0]['model'], f.MODEL)
        self.assertEqual(sent[0]['max_tokens'], 16000)
        self.assertFalse({'temperature', 'top_p', 'top_k'} & set(sent[0]))
        self.assertIn('한 단계', json.dumps(sent[1], ensure_ascii=False))


if __name__ == '__main__':
    unittest.main()

"""Tests for cointos_scheduler.metrics numeric-only telemetry collector and snapshot."""
import json
from pathlib import Path
import secrets
import tempfile
import unittest

from cointos_scheduler import metrics, store


def _sentinel(label):
    return f'SENTINEL_{label}_{secrets.token_hex(8)}'


class MetricsCollectorTests(unittest.TestCase):
    def test_sse_spanning_chunks_and_transient_buffer_not_persisted(self):
        prompt_secret = _sentinel('PROMPT')
        content_secret = _sentinel('CONTENT')
        cred_secret = _sentinel('CREDENTIAL')

        m = metrics.new()
        # Role-only and empty content deltas must not set first_output_seconds.
        metrics.observe(m, b': keepalive comment ' + prompt_secret.encode() + b'\n', 0.05)
        metrics.observe(m, b'data: {"choices":[{"delta":{"role":"assistant","content":""}}]}\n\n', 0.10)
        self.assertIsNone(m['first_output_seconds'])

        # Split an SSE JSON line mid-key and mid-UTF-8 multibyte sequence (euro sign e2 82 ac).
        full_line = (
            b'data: {"choices":[{"delta":{"content":"'
            + content_secret.encode()
            + b' \xe2\x82\xac"}}],"extra_secret":"'
            + cred_secret.encode()
            + b'"}\n\n'
        )
        split1 = full_line.index(b'\xe2') + 1
        metrics.observe(m, full_line[:18], 0.15)
        self.assertIsNone(m['first_output_seconds'])
        metrics.observe(m, full_line[18:split1], 0.20)
        self.assertIsNone(m['first_output_seconds'])
        metrics.observe(m, full_line[split1:], 0.35)
        self.assertEqual(m['first_output_seconds'], 0.35)

        # Later content chunk must not overwrite first_output_seconds.
        metrics.observe(m, b'data: {"choices":[{"delta":{"content":"more ' + prompt_secret.encode() + b'"}}]}\n', 0.80)
        self.assertEqual(m['first_output_seconds'], 0.35)

        # Usage chunk with whitelisted fields + forbidden extra keys.
        usage_chunk = json.dumps({
            'choices': [],
            'usage': {
                'prompt_tokens': 200,
                'completion_tokens': 50,
                'total_tokens': 250,
                'prompt_tokens_details': {
                    'cached_tokens': 120,
                    'raw_prompt': prompt_secret,
                },
                'api_key': cred_secret,
            },
        }).encode()
        metrics.observe(m, b'data: ' + usage_chunk + b'\n\ndata: [DONE]\n\n', 1.25)

        result = metrics.finish(m, 2.0, 'complete')
        self.assertEqual(m['_buffer'], bytearray())
        self.assertNotIn('_buffer', result)
        self.assertEqual(result['state'], 'complete')
        self.assertEqual(result['wall_seconds'], 2.0)
        self.assertEqual(result['first_output_seconds'], 0.35)
        self.assertEqual(result['prompt_tokens'], 200)
        self.assertEqual(result['completion_tokens'], 50)
        self.assertEqual(result['total_tokens'], 250)
        self.assertEqual(result['cached_tokens'], 120)
        self.assertAlmostEqual(result['cache_reuse_ratio'], 0.6)
        self.assertAlmostEqual(result['generation_tps'], 50 / (2.0 - 0.35))

        serialized = json.dumps(result)
        for forbidden in (prompt_secret, content_secret, cred_secret):
            self.assertNotIn(forbidden, serialized)

    def test_first_output_triggers_on_reasoning_and_tool_calls(self):
        reasoning_secret = _sentinel('REASONING')
        tool_secret = _sentinel('TOOL_ARGS')

        m_reason = metrics.new()
        metrics.observe(
            m_reason,
            ('data: ' + json.dumps({'choices': [{'delta': {'reasoning': reasoning_secret}}]}) + '\n').encode(),
            0.42,
        )
        res_reason = metrics.finish(m_reason, 1.0, 'complete')
        self.assertEqual(res_reason['first_output_seconds'], 0.42)
        self.assertNotIn(reasoning_secret, json.dumps(res_reason))

        m_reason_content = metrics.new()
        metrics.observe(
            m_reason_content,
            ('data: ' + json.dumps({'choices': [{'delta': {'reasoning_content': reasoning_secret}}]}) + '\n').encode(),
            0.27,
        )
        res_rc = metrics.finish(m_reason_content, 1.0, 'complete')
        self.assertEqual(res_rc['first_output_seconds'], 0.27)
        self.assertNotIn(reasoning_secret, json.dumps(res_rc))

        m_tool = metrics.new()
        metrics.observe(m_tool, b'data: {"choices":[{"delta":{"tool_calls":[]}}]}\n', 0.11)
        self.assertIsNone(m_tool['first_output_seconds'])
        metrics.observe(
            m_tool,
            ('data: ' + json.dumps({'choices': [{'delta': {'tool_calls': [{'function': {'name': 'run', 'arguments': tool_secret}}]}}]}) + '\n').encode(),
            0.61,
        )
        res_tool = metrics.finish(m_tool, 1.5, 'complete')
        self.assertEqual(res_tool['first_output_seconds'], 0.61)
        self.assertNotIn(tool_secret, json.dumps(res_tool))

    def test_cached_token_aliases_and_exact_numeric_whitelist(self):
        m1 = metrics.new()
        metrics.observe(m1, b'data: {"usage":{"prompt_tokens":100,"cached_prompt_tokens":40}}\n', 0.2)
        r1 = metrics.finish(m1, 1.0, 'complete')
        self.assertEqual(r1['cached_tokens'], 40)
        self.assertAlmostEqual(r1['cache_reuse_ratio'], 0.4)

        m2 = metrics.new()
        metrics.observe(m2, b'data: {"usage":{"prompt_tokens":80,"cache_read_tokens":20}}\n', 0.2)
        r2 = metrics.finish(m2, 1.0, 'complete')
        self.assertEqual(r2['cached_tokens'], 20)
        self.assertAlmostEqual(r2['cache_reuse_ratio'], 0.25)

        # Non-exact-int values (bool, float, str, negative) must be rejected.
        m3 = metrics.new()
        metrics.observe(
            m3,
            b'data: {"usage":{"prompt_tokens":true,"completion_tokens":12.5,"total_tokens":"99","cached_prompt_tokens":-3}}\n',
            0.2,
        )
        r3 = metrics.finish(m3, 1.0, 'complete')
        self.assertIsNone(r3['prompt_tokens'])
        self.assertIsNone(r3['completion_tokens'])
        self.assertIsNone(r3['total_tokens'])
        self.assertIsNone(r3['cached_tokens'])
        self.assertIsNone(r3['cache_reuse_ratio'])
        self.assertIsNone(r3['generation_tps'])

    def test_queued_and_uncertain_states_never_invent_throughput(self):
        for state in ('queued', 'uncertain', 'failed'):
            m = metrics.new('inf-1', instance='run-a', backend='local-llm', location='local')
            metrics.observe(m, b'data: {"usage":{"prompt_tokens":50,"completion_tokens":25,"total_tokens":75}}\n', 0.5)
            res = metrics.finish(m, 1.0, state)
            self.assertEqual(res['state'], state)
            self.assertIsNone(res['generation_tps'])

        # Complete without usage also never invents throughput or reuse ratio.
        m_empty = metrics.new('inf-2', instance='run-a', backend='local-llm', location='local')
        res_empty = metrics.finish(m_empty, 1.5, 'complete')
        self.assertIsNone(res_empty['generation_tps'])
        self.assertIsNone(res_empty['cache_reuse_ratio'])

    def test_non_streaming_json_payload_supported(self):
        secret = _sentinel('NONSTREAM_TEXT')
        m = metrics.new()
        payload = json.dumps({
            'choices': [{'message': {'role': 'assistant', 'content': secret}}],
            'usage': {'prompt_tokens': 30, 'completion_tokens': 10, 'total_tokens': 40},
        }).encode()
        metrics.observe(m, payload, 0.75)
        res = metrics.finish(m, 0.75, 'complete')
        self.assertEqual(res['first_output_seconds'], 0.75)
        self.assertEqual(res['total_tokens'], 40)
        self.assertNotIn(secret, json.dumps(res))

    def test_plain_openai_streaming_deltas_drive_live_stream_tokens(self):
        m = metrics.new('inf-plain', instance='run-a', backend='local', location='local')
        for chunk in (
            b'data: {"id":"c1","choices":[{"index":0,"delta":{"role":"assistant"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","choices":[{"index":0,"delta":{"reasoning_content":"The"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","choices":[{"index":0,"delta":{"reasoning_content":" user"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","choices":[{"index":0,"delta":{"content":"Hi"},"finish_reason":null}]}\n\n',
            b'data: {"id":"c1","choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}\n\n',
        ):
            metrics.observe(m, chunk, 0.2)
        self.assertEqual(m['live']['phase'], 'decode')
        self.assertEqual(m['live']['stream_tokens'], 3)
        self.assertEqual(m['live']['generated_tokens'], 3)

    def test_reasoning_model_stream_tokens_match_usage_completion_tokens_without_double_counting(self):
        # 1. Plain OpenAI streaming reasoning + content deltas (no logprobs, no timings)
        m = metrics.new('inf-reason', instance='run-a', backend='local', location='local')
        reasoning_toks = ['First', ' think', ' step', ' one', '.']
        content_toks = ['Answer', ':', ' 42']
        for tok in reasoning_toks:
            metrics.observe(m, f'data: {{"id":"r1","choices":[{{"index":0,"delta":{{"reasoning_content":"{tok}"}},"finish_reason":null}}]}}\n\n'.encode(), 0.1)
        for tok in content_toks:
            metrics.observe(m, f'data: {{"id":"r1","choices":[{{"index":0,"delta":{{"content":"{tok}"}},"finish_reason":null}}]}}\n\n'.encode(), 0.2)
        expected = len(reasoning_toks) + len(content_toks)
        metrics.observe(m, f'data: {{"id":"r1","choices":[],"usage":{{"prompt_tokens":20,"completion_tokens":{expected},"total_tokens":{20 + expected}}}}}\n\n'.encode(), 0.3)
        self.assertEqual(m['live']['stream_tokens'], expected)
        self.assertEqual(m['usage']['completion_tokens'], expected)

        # 2. Same stream WITH per-chunk timings.predicted_n must not double-count deltas + timings
        m2 = metrics.new('inf-reason-timings', instance='run-a', backend='local', location='local')
        for idx, tok in enumerate(reasoning_toks + content_toks, start=1):
            field = 'reasoning_content' if idx <= len(reasoning_toks) else 'content'
            metrics.observe(m2, f'data: {{"id":"r2","choices":[{{"index":0,"delta":{{"{field}":"{tok}"}},"finish_reason":null}}],"timings":{{"predicted_n":{idx},"predicted_ms":{idx * 10}}}}}\n\n'.encode(), 0.1)
        self.assertEqual(m2['live']['stream_tokens'], expected)


class MetricsSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = store.initialize(Path(self.tmp.name) / 'runtime')

    def tearDown(self):
        self.tmp.cleanup()

    def persist(self, ident, summary):
        with store.transaction(self.root) as db:
            store.put(db, 'metrics', ident, summary)

    def test_snapshot_aggregates_kind_metrics_only_and_never_reads_chunks(self):
        chunk_secret = _sentinel('CHUNK_EVENT')
        transcript_secret = _sentinel('TRANSCRIPT')
        dirty_prompt = _sentinel('DIRTY_PROMPT')
        dirty_cred = _sentinel('DIRTY_CRED')

        # Seed raw chunk events and transcripts that snapshot must NEVER read.
        with store.transaction(self.root) as db:
            store.emit(db, 'inf-1', 'chunk', {'chunk': 'data: {"choices":[{"delta":{"content":"' + chunk_secret + '"}}]}\n'})
            store.put(db, 'transcripts', 'run-alpha', {'text': transcript_secret})

        # Record two inferences for run-alpha (one complete with usage, one failed without usage).
        m1 = metrics.new('inf-1', instance='run-alpha', backend='local-qwen', location='local')
        metrics.observe(m1, b'data: {"choices":[{"delta":{"content":"ok"}}],"usage":{"prompt_tokens":100,"completion_tokens":40,"total_tokens":140,"prompt_tokens_details":{"cached_tokens":50}}}\n', 0.2)
        s1 = metrics.finish(m1, 2.0, 'complete')
        s1['recorded_at'] = 1000.0
        self.persist('inf-1', s1)

        m2 = metrics.new('inf-2', instance='run-alpha', backend='local-qwen', location='local')
        metrics.observe(m2, b'data: {"choices":[{"delta":{"content":"ok"}}],"usage":{"prompt_tokens":300,"completion_tokens":60,"total_tokens":360,"cache_read_tokens":150}}\n', 0.4)
        s2 = metrics.finish(m2, 4.0, 'complete')
        s2['recorded_at'] = 1010.0
        # Snapshot must whitelist externally written records too.
        s2['prompt'] = dirty_prompt
        s2['api_key'] = dirty_cred
        self.persist('inf-2', s2)

        m3 = metrics.new('inf-3', instance='run-alpha', backend='local-qwen', location='local')
        s3 = metrics.finish(m3, 3.0, 'failed')
        s3['recorded_at'] = 1020.0
        self.persist('inf-3', s3)

        # Record one uncertain inference for run-beta without usage data.
        m4 = metrics.new('inf-4', instance='run-beta', backend='hosted-api', location='hosted')
        s4 = metrics.finish(m4, 5.0, 'uncertain')
        s4['recorded_at'] = 1030.0
        self.persist('inf-4', s4)

        with store.transaction(self.root) as db:
            for ident, tokens in [('inf-1', 50), ('inf-2', 0)]:
                sample = store.get(db, 'metrics', ident)
                sample.update(native_prefill_tokens=tokens, native_prefill_seconds=0.1)
                store.put(db, 'metrics', ident, sample)

        snap = metrics.snapshot(self.root)
        self.assertEqual(snap['totals']['requests'], 4)
        self.assertEqual(snap['totals']['completed'], 2)
        self.assertEqual(snap['totals']['failed'], 1)
        self.assertEqual(snap['totals']['uncertain'], 1)
        self.assertAlmostEqual(snap['totals']['wall_seconds_avg'], 3.5)
        self.assertAlmostEqual(snap['totals']['first_output_seconds_avg'], 0.3)
        self.assertAlmostEqual(snap['totals']['cache_reuse_ratio'], 200 / 400)

        alpha = snap['instances']['run-alpha']
        self.assertAlmostEqual(alpha['prefill_tps_ewma'], 500.0)
        self.assertAlmostEqual(alpha['generation_tps_ewma'], 0.75 * 40 / 1.8 + 0.25 * 60 / 3.6)
        self.assertEqual(alpha['backend'], 'local-qwen')
        self.assertEqual(alpha['location'], 'local')
        self.assertEqual(alpha['requests'], 3)
        self.assertEqual(alpha['completed'], 2)
        self.assertEqual(alpha['failed'], 1)
        self.assertEqual(alpha['uncertain'], 0)
        self.assertEqual(alpha['tokens']['total'], {
            'prompt_tokens': 400,
            'completion_tokens': 100,
            'total_tokens': 500,
            'cached_tokens': 200,
        })
        self.assertEqual(alpha['tokens']['latest'], {
            'prompt_tokens': 300,
            'completion_tokens': 60,
            'total_tokens': 360,
            'cached_tokens': 150,
        })
        self.assertAlmostEqual(alpha['cache_reuse_ratio'], 0.5)
        self.assertAlmostEqual(alpha['wall_seconds_avg'], 3.0)
        self.assertAlmostEqual(alpha['first_output_seconds_avg'], 0.3)

        beta = snap['instances']['run-beta']
        self.assertEqual(beta['backend'], 'hosted-api')
        self.assertEqual(beta['location'], 'hosted')
        self.assertEqual(beta['requests'], 1)
        self.assertEqual(beta['uncertain'], 1)
        self.assertIsNone(beta['cache_reuse_ratio'])
        self.assertIsNone(beta['first_output_seconds_avg'])
        self.assertEqual(beta['tokens']['total']['prompt_tokens'], None)

        serialized = json.dumps(snap)
        for forbidden in (chunk_secret, transcript_secret, dirty_prompt, dirty_cred):
            self.assertNotIn(forbidden, serialized)

    def test_snapshot_empty_nonexistent_root(self):
        missing = Path(self.tmp.name) / 'does-not-exist'
        snap = metrics.snapshot(missing)
        self.assertEqual(snap['totals']['requests'], 0)
        self.assertEqual(snap['instances'], {})
        self.assertIsNone(snap['totals']['cache_reuse_ratio'])


if __name__ == '__main__':
    unittest.main()

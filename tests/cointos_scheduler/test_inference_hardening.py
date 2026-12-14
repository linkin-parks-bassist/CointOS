import unittest

from cointos_scheduler import control_socket, model


class InferenceHardeningTests(unittest.TestCase):
    def test_halogen_prompt_longer_than_context_is_context_error(self):
        msg = 'HTTPException: 400: the engine refused this request: prompt longer than the context'
        self.assertTrue(model.is_context_error(msg))
        self.assertTrue(model.is_context_error({'error': {'message': msg}}))

    def test_llama_cpp_exceeds_available_context_size_is_context_error(self):
        msg = ('request (131318 tokens) exceeds the available context size '
               '(131072 tokens), try increasing it')
        self.assertTrue(model.is_context_error(msg))
        self.assertTrue(model.is_context_error({'error': {'message': msg}}))
        # The provider may wrap the upstream text inside a retry record.
        self.assertTrue(model.is_context_error({'response': {'body': msg}}))
        self.assertFalse(model.is_context_error('upstream refused request (HTTP 400): credential invalid'))

    def test_qwen4serve_native_batch_context_refusal_is_context_error(self):
        # qwen4_serve validate_batch: tokens.size() > opt.context - next
        msg = 'native control: qwen4_serve: native batch tokens or context'
        self.assertTrue(model.is_context_error(msg))
        # The worker sees it wrapped in the scheduler's inference failure envelope.
        wrapped = {'message': 'inference failed (' + msg + ')', 'type': 'provider.unknown'}
        self.assertTrue(model.is_context_error(wrapped))
        self.assertTrue(model.is_context_error(
            {'message': 'inference failed (' + msg + ')',
             'response': {'body': '{"error": {"message": "' + msg + '"}}'}}))
        self.assertFalse(model.is_context_error('native control: qwen4_serve: backend busy'))

    def test_hosted_gateway_body_size_rejection_is_context_error(self):
        # GitHub Copilot answers HTTP 413 with a plain-text body when the serialized
        # request exceeds its size cap. OpenCode surfaces it as provider.invalid-request,
        # which must not be treated as an unhealable schema rejection.
        msg = 'Provider request failed with HTTP 413: Request Entity Too Large'
        self.assertTrue(model.is_context_error(msg))
        self.assertTrue(model.is_context_error(
            {'message': msg, 'status': 413, 'type': 'provider.invalid-request'}))
        self.assertTrue(model.is_context_error({'response': {'body': 'Request Entity Too Large\n'}}))
        # An ordinary body-size refusal from another transport is the same condition.
        self.assertTrue(model.is_context_error('upstream refused request: request body too large'))
        # A schema rejection stays a schema rejection.
        self.assertFalse(model.is_context_error(
            {'message': 'Provider request failed with HTTP 400: invalid request body',
             'type': 'provider.invalid-request'}))

    def test_repetition_loop_detector_catches_token_and_alternating_line_loops(self):
        # Exact repeating token cycle (period 10 repeated 10 times)
        unit = [101, 202, 303, 404, 505, 606, 707, 808, 909, 1010]
        self.assertTrue(control_socket._repetition_loop_detected(unit * 10))
        # Alternating 2-line reasoning loop (like the Aehr Test Systems / Aehr loop)
        alt_lines = '\n'.join(
            'Also: "ADS1000" from "Aehr Test Systems"? Hmm.' if i % 2 == 0
            else 'Also: "ADS1000" from "Aehr"? Hmm.'
            for i in range(14)
        )
        self.assertTrue(control_socket._repetition_loop_detected([1, 2, 3], alt_lines))
        # Normal diverse prose and token stream should never trigger
        normal_tokens = list(range(1, 200))
        normal_text = '\n'.join(f'Step {i}: checking unique item number {i * 7}.' for i in range(20))
        self.assertFalse(control_socket._repetition_loop_detected(normal_tokens, normal_text))


if __name__ == '__main__':
    unittest.main()

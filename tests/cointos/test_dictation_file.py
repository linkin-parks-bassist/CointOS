"""The model venv supplies numpy; the controller need not install it."""
import pytest

from cointos.dictation_file import transcribe_file, windows


def test_whole_file_and_vocabulary():
    samples = bytes(25 * 16000)

    def decode(chunk):
        assert chunk is samples
        return ' Do not stop the Coin ToS Sherbunks worker. '

    assert transcribe_file(samples, 16000, decode) == 'Do not stop the CointOS sherpa ONNX worker.'
    assert transcribe_file(samples, 16000, lambda _: "Onks runtime") == "ONNX runtime"
    literal = 'A coin toss. Flip a coin to see. Sherpunks played first.'
    assert transcribe_file(samples, 16000, lambda _: literal) == literal
    assert transcribe_file(b'', 16000, pytest.fail) == ''


@pytest.mark.slow  # Import the model dependency and partition over two minutes of PCM.
def test_pauses_and_unbroken_speech_preserve_every_sample():
    np = pytest.importorskip('numpy')
    rate = 16000
    samples = np.random.default_rng(7).random(131 * rate + 17, dtype=np.float32)
    samples[19 * rate:20 * rate] *= .001
    sizes = [len(x) for x in windows(samples, rate)]
    assert 19 * rate < sizes[0] < 20 * rate
    assert max(sizes) <= 25 * rate
    assert np.array_equal(np.concatenate(list(windows(samples, rate))), samples)
    replies = iter([' start ', '', *['middle'] * (len(sizes) - 3), ' end '])
    assert transcribe_file(samples, rate, lambda _: next(replies)) == 'start ' + 'middle ' * (len(sizes) - 3) + 'end'

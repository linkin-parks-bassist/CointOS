"""Focused tests for cointos/chat.html UI features, XSS safety, and JS syntax."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

CHAT_HTML = Path(__file__).resolve().parents[2] / 'cointos' / 'chat.html'


def _extract_script():
    html = CHAT_HTML.read_text()
    matches = re.findall(r'<script>([\s\S]*?)</script>', html)
    assert len(matches) == 1, 'Expected exactly one inline <script> block in chat.html'
    return html, matches[0]


def _extract_js_functions(script, names):
    """Extract top-level named function declarations from the inline script."""
    chunks = []
    for name in names:
        pattern = re.compile(rf'^function {re.escape(name)}\([^)]*\)\s*\{{', re.MULTILINE)
        match = pattern.search(script)
        assert match, f'Missing JS function {name}'
        start = match.start()
        depth = 0
        end = start
        for idx in range(match.end() - 1, len(script)):
            ch = script[idx]
            if ch == '{':
                depth += 1
            elif ch == '}':
                depth -= 1
                if depth == 0:
                    end = idx + 1
                    break
        assert depth == 0, f'Unbalanced braces in JS function {name}'
        chunks.append(script[start:end])
    return '\n'.join(chunks)


def test_chat_html_script_has_valid_js_syntax():
    _, script = _extract_script()
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=True) as handle:
        handle.write(script)
        handle.flush()
        result = subprocess.run(['node', '--check', handle.name], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_chat_html_preserves_palette_and_core_controls():
    html, script = _extract_script()
    for token in ('--bg:#fff9f5', '--paper:#fffdfb', '--accent:#9f3b52', '--accent-wash:#f9eae6'):
        assert token in html
    # Reply composer UI
    assert 'id="reply-bar"' in html
    assert 'id="reply-cancel"' in html
    assert 'reply-btn' in script
    assert 'payload.reply_to' in script
    # File upload UI (Attach button + paste/drop + /dashboard/chat/attachments endpoint)
    assert 'id="attach"' in html
    assert 'id="file-input"' in html
    assert 'id="attachments-bar"' in html
    assert '/dashboard/chat/attachments?' in script
    assert "addEventListener('paste'" in script
    assert "addEventListener('drop'" in script
    # Inline audio controls and PDF card
    assert "element('audio')" in script
    assert 'audio.controls = true' in script
    assert 'pdf-card' in script
    # Browser dictation button with graceful MediaRecorder / mediaDevices guard
    assert 'id="mic"' in html
    assert 'navigator.mediaDevices' in script
    assert 'MediaRecorder' in script
    assert '/dashboard/chat/dictate' in script
    assert 'mic.hidden = true' in script


def test_chat_markdown_rendering_and_xss_safety():
    _, script = _extract_script()
    js_helpers = _extract_js_functions(script, ['escapeHtml', 'renderMarkdown'])
    harness = js_helpers + r"""
const cases = {
  xss_script: renderMarkdown('<script>alert(1)</script>'),
  xss_img: renderMarkdown('<img src=x onerror="alert(1)">'),
  js_url: renderMarkdown('click javascript:alert(1) now'),
  https_url: renderMarkdown('see https://example.com/a_b?x=1&y=2.'),
  http_url: renderMarkdown('plain http://example.org/test'),
  url_attr_break: renderMarkdown('https://example.com/"onclick="alert(1)'),
  fenced: renderMarkdown('before\n```py\n**not_bold** <tag>\n```\nafter'),
  inline_code: renderMarkdown('use `**raw**` and **bold** and *ital* and _ital2_ and snake_case_var'),
};
process.stdout.write(JSON.stringify(cases));
"""
    result = subprocess.run(['node', '-e', harness], capture_output=True, text=True, check=True)
    out = json.loads(result.stdout)

    assert '<script>' not in out['xss_script']
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' == out['xss_script']
    assert '<img' not in out['xss_img']
    assert '<a ' not in out['js_url']
    assert 'javascript:alert(1)' in out['js_url']

    assert '<a href="https://example.com/a_b?x=1&amp;y=2" target="_blank" rel="noopener noreferrer">https://example.com/a_b?x=1&amp;y=2</a>.' in out['https_url']
    assert '<em>' not in out['https_url']
    assert '<a href="http://example.org/test" target="_blank" rel="noopener noreferrer">http://example.org/test</a>' in out['http_url']
    assert 'onclick=' not in out['url_attr_break'].split('</a>')[0]

    assert '<pre><code>**not_bold** &lt;tag&gt;</code></pre>' in out['fenced']
    assert '<code>**raw**</code>' in out['inline_code']
    assert '<strong>bold</strong>' in out['inline_code']
    assert '<em>ital</em>' in out['inline_code']
    assert '<em>ital2</em>' in out['inline_code']
    assert 'snake_case_var' in out['inline_code']


def test_chat_delivery_state_and_media_kind():
    _, script = _extract_script()
    js_helpers = _extract_js_functions(script, ['deliveryState', 'mediaKind'])
    harness = js_helpers + r"""
const out = {
  handled: deliveryState({mine: true, handled: true}),
  delivered: deliveryState({mine: true, handled: false}),
  sent: deliveryState({mine: true}),
  incoming: deliveryState({mine: false, handled: true}),
  audioMime: mediaKind({mime: 'audio/mpeg', name: 'clip'}),
  pdfMime: mediaKind({mime: 'application/pdf', name: 'doc'}),
  audioOctet: mediaKind({mime: 'application/octet-stream', name: 'voice.ogg'}),
  pdfOctet: mediaKind({mime: 'application/octet-stream', name: 'report.pdf'}),
  imgMime: mediaKind({mime: 'image/png', name: 'pic.png'}),
  videoMime: mediaKind({mime: 'video/mp4', name: 'vid.mp4'}),
};
process.stdout.write(JSON.stringify(out));
"""
    result = subprocess.run(['node', '-e', harness], capture_output=True, text=True, check=True)
    out = json.loads(result.stdout)

    assert out['handled']['state'] == 'handled'
    assert out['delivered']['state'] == 'delivered'
    assert out['sent']['state'] == 'sent'
    assert out['incoming'] is None
    assert out['audioMime'] == 'audio'
    assert out['pdfMime'] == 'pdf'
    assert out['audioOctet'] == 'audio'
    assert out['pdfOctet'] == 'pdf'
    assert out['imgMime'] == 'img'
    assert out['videoMime'] == 'video'

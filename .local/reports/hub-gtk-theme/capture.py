"""Render the real Hub on a private Xvfb display with synthetic data only."""
import os
from pathlib import Path
from unittest.mock import patch

from PIL import ImageGrab
from cointos import hub

assert os.environ['HUB_TEST_XVFB'] == '1'
Hub = hub.window_type()
from gi.repository import GLib

agents = [dict(id=name.lower(), name=name, title=name, state=state, parent=parent,
               temporary=bool(parent)) for name, state, parent in [
    ('Planner', 'running', None), ('Studio', 'idle', None),
    ('Field notes', 'waiting', None), ('Maps', 'idle', 'planner')]]
messages = [dict(id=str(i), seq=i, at=1798621200 + i*60, text=text,
                 publisher='planner' if i % 2 else 'mailbox:dashboard-chat',
                 recipient='you' if i % 2 else 'planner') for i, text in enumerate([
    'Which walk has the best view of the bay?',
    'Take the ridge trail from the lighthouse. The first lookout faces east, so it’s a good place to catch the sunrise.',
    'Is there a shorter route?',
    'Yes. Start at the north gate and follow the blue markers for 600 metres.',
])]


def fixture(self):
    self.set_default_size(1024, 768)
    self.roster(agents)
    self.select('planner')
    self.receive('message', dict(reset=True, messages=messages))
    self.buffer.set_text('How steep is the path?')
    GLib.timeout_add(700, capture, self)


def capture(window):
    image = ImageGrab.grab(xdisplay=os.environ['DISPLAY'])
    image.save(Path(__file__).with_name('hub.png'))
    window.close()
    return False


Path(__file__).with_name("hub.png").unlink(missing_ok=True)
with patch.object(hub, 'window_type', return_value=Hub), patch.object(Hub, 'refresh', fixture), \
        patch.object(hub.ChatStream, 'read', lambda *_: None), patch.object(hub, 'request') as request:
    hub.main()
    request.assert_not_called()

# Check the rendered pixels, including the hard shadows and selected row rule.
from PIL import Image, ImageColor
with Image.open(Path(__file__).with_name('hub.png')) as image:
    for region, box, colors in [
        ('roster', (0, 125, 280, 600), 'fffdfb 28262b f9eae6 c23b56 9f3b52 4d8152'),
        ('conversation', (300, 130, 1010, 610), 'fff9f5 fffdfb 9a858a e9d9d6 29272c fff5ef e8b7b8 766d71'),
        ('composer', (300, 680, 1010, 760), 'fffdfb 9f3b52 28262b'),
    ]:
        pixels = set(image.crop(box).getdata())
        for value in colors.split():
            assert ImageColor.getrgb('#' + value) in pixels, (region, value)
        print(region, colors, 'passed')

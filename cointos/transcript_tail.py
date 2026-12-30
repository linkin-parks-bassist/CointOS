"""Short-lived presentation overlay for unfinished native transcript parts."""
import asyncio
import logging

from cointos_scheduler import client


class Tail:
    def __init__(self):
        self.key = None
        self.chunks = []
        self.expiry = None

    def accept(self, kind, data):
        _, part, action = kind.split('.')
        key = data['assistantMessageID'], part, data['ordinal']
        if action == 'started' or self.key != key:
            self.key = key
            self.chunks.clear()
        if action == 'delta':
            self.chunks.append(data['delta'])
        elif action == 'ended':
            self.chunks.clear()

    def overlay(self, messages):
        if not self.chunks:
            return
        ident, kind, _ = self.key
        message = messages[-1] if messages else {}
        if (message.get('info') or {}).get('id', message.get('id')) != ident:
            message = {'id': ident, 'role': 'assistant', 'parts': []}
            messages.append(message)
        parts = message.setdefault('parts', [])
        text = ''.join(self.chunks)
        if parts and isinstance(parts[-1], dict) and parts[-1].get('type') == kind and not parts[-1].get('text'):
            parts[-1] = {'type': kind, 'text': text}
        else:
            parts.append({'type': kind, 'text': text})

    async def observe(self, service, execution):
        config = service['config']
        try:
            async for kind, data in client.viewer_deltas(config['scheduler_url'], config['scheduler_token_file'], execution):
                self.accept(kind, data)
        except Exception as error:
            logging.warning('Transcript using retained turns only for %s (%s)', execution, type(error).__name__)
        finally:
            self.chunks.clear()


def watch(service, execution):
    if not service.get('config', {}).get('scheduler_token_file'):
        return None
    tails = service.setdefault('transcript_tails', {})
    tail = tails.get(execution)
    if tail is None:
        tail = tails[execution] = Tail()
        tail.task = asyncio.create_task(tail.observe(service, execution))
        tail.task.add_done_callback(lambda task: tails.pop(execution, None))
    if tail.expiry:
        tail.expiry.cancel()
    tail.expiry = asyncio.get_running_loop().call_later(8, tail.task.cancel)
    return tail

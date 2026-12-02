"""Durable inference outcomes; advertised models are not proof of availability."""
import time
from . import store


def category(error):
    text = str(error).lower()
    if any(term in text for term in ('model unavailable', 'model not found', 'model_not_found', 'unknown model', 'providermodelnotfound')):
        return 'model_unavailable'
    if any(term in text for term in ('unauthorized', 'authentication', 'invalid api key', 'permission denied', 'access denied',
                                     'sign-in has expired', 'sign in has expired', 'sign-in was revoked',
                                     'invalid_grant', 'refresh_token_reused', 'refresh token has already been used')):
        return 'access_refused'
    return 'inference_error'


def failure(db, instance, request, error):
    reason = category(error)
    backend = instance['backend']
    now = time.time()
    # Every error is observable, even if the native worker retries it. Coalesce
    # identical retries per input, but preserve distinct failure categories.
    if request.get('inference_failure') != reason:
        store.emit(db, instance['id'], 'inference.failed', {
            'id': request['id'], 'backend': backend, 'reason': reason,
            'retrying': reason == 'inference_error'})
    request['inference_failure'] = reason
    store.put(db, 'backend_health', backend, {
        'backend': backend, 'available': False, 'reason': reason,
        'checked_at': now, 'retry_at': now + 300})
    return reason != 'inference_error'


def success(db, instance):
    store.put(db, 'backend_health', instance['backend'], {
        'backend': instance['backend'], 'available': True, 'checked_at': time.time()})


def advertised(root, backends):
    with store.connect(root) as db:
        health = {item['backend']: item for item in store.all_records(db, 'backend_health')}
    now = time.time()
    return {name: {**info, **({'availability': health[name], 'available':
                (True if health[name]['available'] else False if now < health[name].get('retry_at', 0) else None)} if name in health else {})}
            for name, info in backends.items()}


class ProgressWatchdog:
    """Report a silent native wait once per progress interval; never cancel work."""
    def __init__(self, seconds=300, now=None):
        self.seconds = max(1, float(seconds))
        self.changed_at = time.monotonic() if now is None else now
        self.signature = None
        self.reported = False

    def observe(self, signature, *, waiting=False, now=None):
        now = time.monotonic() if now is None else now
        if waiting or signature != self.signature:
            self.signature, self.changed_at, self.reported = signature, now, False
        if not waiting and not self.reported and now - self.changed_at >= self.seconds:
            self.reported = True
            return True
        return False

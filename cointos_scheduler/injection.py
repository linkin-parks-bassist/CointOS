"""Local generation yielding at output boundaries without interrupting tool protocols."""
import contextlib
from . import store


class ContextInjected(RuntimeError):
    """An intentional local generation boundary, not uncertain upstream acceptance."""


def pending(service, instance, started_at):
    if instance['id'] not in service['input_notices']:
        return []
    with contextlib.closing(store.connect(service['root'])) as db:
        waiting=[value for value in store.instance_requests(db,instance['id'],states=('queued','running'))
            if value['instance']==instance['id'] and value['id']!=instance.get('active_request')
            and (value.get('mode')=='inject' or value.get('wakes_wait')) and value['state'] in ('queued','running')]
    if not waiting:
        service['input_notices'].discard(instance['id'])
    return [value['id'] for value in waiting if value.get('admitted_at',0)>started_at]

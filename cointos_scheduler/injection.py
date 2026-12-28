"""Local generation yielding at output boundaries without interrupting tool protocols."""
import contextlib
from . import store


class ContextInjected(RuntimeError):
    """An intentional local generation boundary, not uncertain upstream acceptance."""


def pending(service, instance, started_at):
    if instance['id'] not in service['input_notices']:
        return []
    # The controller checks on its event loop. Exhaust each SELECT here
    # so no read transaction spans a model step or pins the WAL.
    reader = service.get('injection_reader')
    with (contextlib.nullcontext(reader) if reader is not None
          else contextlib.closing(store.reader(service['root']))) as db:
        # This runs at generation boundaries. Exclude the active request
        # by indexed id before reading its potentially large prompt.
        waiting = db.execute(
            "SELECT id, coalesce(json_extract(body,'$.admitted_at'),0) "
            "FROM records INDEXED BY requests_admission_status "
            "WHERE kind='requests' AND json_extract(body,'$.instance')=? "
            "AND json_extract(body,'$.state') IN ('queued','running') AND id IS NOT ? "
            "AND (json_extract(body,'$.mode')='inject' OR json_extract(body,'$.wakes_wait')=1) "
            "ORDER BY rowid",
            (instance['id'], instance.get('active_request')),
        ).fetchall()
    if not waiting:
        service['input_notices'].discard(instance['id'])
    return [key for key, admitted in waiting if admitted > started_at]

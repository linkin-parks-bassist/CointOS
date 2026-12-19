"""Private execution keeps operational inputs and canonical native state, not diagnostics."""
import contextlib
import json
from pathlib import Path
import sqlite3
from . import store


def policy(value=None):
    value={} if value is None else value
    if not isinstance(value,dict) or set(value)-{'diagnostics','completed_turns'}:
        raise ValueError('unsupported privacy policy')
    diagnostics=value.get('diagnostics',True)
    if type(diagnostics) is not bool:raise ValueError('diagnostics must be boolean')
    turns=value.get('completed_turns','retain')
    if turns not in ('retain','discard'):raise ValueError('completed_turns must be retain or discard')
    if diagnostics and turns=='discard':raise ValueError('discarded private turns require diagnostics disabled')
    return {'diagnostics':diagnostics,'completed_turns':turns}


def diagnostics(instance):return policy(instance.get('privacy'))['diagnostics']


def scrub_completed(root,ident):
    changed=False
    with store.transaction(root) as db:
        db.execute('PRAGMA secure_delete=ON')
        instance=store.require(db,'instances',ident)
        if diagnostics(instance):return
        # The episode anchor is operational input, not a diagnostic copy. Without
        # it the next recent event silently projects a new cold conversation.
        episode=store.get(db,'context_episodes',ident) or {}
        anchor=episode.get('request') if policy(instance.get('privacy'))['completed_turns']=='retain' else None
        for row in db.execute(
            "SELECT body FROM records WHERE kind='requests' AND json_extract(body,'$.instance')=? "
            "AND json_extract(body,'$.state')='complete' "
            "AND (json_extract(body,'$.text') IS NOT NULL "
            "OR json_extract(body,'$.context') IS NOT NULL "
            "OR json_extract(body,'$.history') IS NOT NULL "
            "OR json_extract(body,'$.content_retained') IS NULL) ORDER BY rowid",
            (ident,),
        ):
            request=json.loads(row['body'])
            req_changed=False
            for key in (('history',) if request['id']==anchor else ('text','context','history')):
                if key in request:changed=True;req_changed=True;request.pop(key)
            retained=request['id']==anchor
            if req_changed or request.get('content_retained')!=retained:
                request['content_retained']=retained;store.put(db,'requests',request['id'],request)
        for kind in ('transcripts',):
            changed=bool(db.execute('DELETE FROM records WHERE kind=? AND id=?',(kind,ident)).rowcount) or changed
        for row in db.execute(
            "SELECT body FROM records WHERE kind='inference' AND json_extract(body,'$.instance')=? "
            "AND json_extract(body,'$.state')='complete' AND json_extract(body,'$.native') IS NOT NULL ORDER BY rowid",
            (ident,),
        ):
            inference=json.loads(row['body'])
            inference.pop('native');store.put(db,'inference',inference['id'],inference);changed=True
        changed=bool(db.execute("DELETE FROM events WHERE owner=? AND kind='output'",(ident,)).rowcount) or changed
    (Path(root)/'instances'/ident/'transcript.json').unlink(missing_ok=True)
    if changed:
        with store.connect(root) as db:
            # secure_delete above overwrites removed cells, including overflow
            # pages. Retire their old WAL frames without rewriting every other
            # instance's retained database after each private turn.
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')


def compact_native(directory):
    """Reclaim deleted canonical session content after native API removal at idle."""
    database=Path(directory)/'data/opencode/opencode.db'
    if database.exists():
        with sqlite3.connect(database.absolute().as_uri() + '?mode=rw', uri=True,timeout=30,isolation_level=None) as db:
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            db.execute('VACUUM')
            db.execute('PRAGMA wal_checkpoint(TRUNCATE)')

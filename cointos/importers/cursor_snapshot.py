"""Transfer polling position into an explicitly prepared clean bundle, without history."""
import json
from pathlib import Path
import sqlite3


def export(root, bundle_path):
    bundle = json.loads(Path(bundle_path).expanduser().read_text())
    if bundle.get('history_events'):
        raise ValueError('clean transfer must not contain historical events')
    database = Path(root).expanduser() / 'events.sqlite3'
    with sqlite3.connect(database.as_uri() + '?mode=ro', uri=True) as db:
        unresolved = db.execute("SELECT COUNT(*) FROM deliveries WHERE status NOT IN ('accepted','undeliverable','cancelled')").fetchone()[0]
        if unresolved:
            raise ValueError('source has unresolved delivery; reconcile before switching')
        seeds = {}
        for source in bundle.get('sources', []):
            row = db.execute("SELECT body FROM objects WHERE kind='cursors' AND id=?", (source['id'],)).fetchone()
            if row is None:
                raise ValueError('source polling cursor is unavailable')
            seeds[source['id']] = json.loads(row[0])
    bundle['cursor_seeds'] = seeds
    return bundle

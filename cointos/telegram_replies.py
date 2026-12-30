"""Backwards-compatible re-export shim for cointos.reply_tracking."""
from . import reply_tracking as _reply_tracking
from .reply_tracking import (
    DEFAULT_ESCALATION_KIND,
    DEFAULT_TIMEOUT_SECONDS,
    KIND,
    LEGACY_ESCALATION_KIND,
    channel_label,
    event_flags,
    format_unhandled_line,
    mailbox_channel,
    mark_handled,
    normalize_message_ids,
    reply_timeout_seconds,
    resolve_event_ids,
    telegram_message_id,
    track_delivery,
)

# Backwards-compatible aliases for internal helpers previously defined in this module.
_extract_message_id = telegram_message_id
_extract_mailbox_channel = mailbox_channel
_now_iso = _reply_tracking._now_iso
_requested_records = _reply_tracking._requested_records


def check_unhandled(service, publish_fn, *, now=None, kind=LEGACY_ESCALATION_KIND):
    return _reply_tracking.check_unhandled(service, publish_fn, now=now, kind=kind)

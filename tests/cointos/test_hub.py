"""Generated projections only. No desktop, service or persistent store required."""
from cointos import hub


def test_branches_preserve_nested_addresses_and_orphans():
    agents = [{"id": name, "parent": parent} for name, parent in
              [("leaf", "job"), ("parent", None), ("job", "parent"), ("lost", "missing")]]
    assert [(a["id"], level) for a, level in hub.branches(agents)] == [
        ("parent", 0), ("job", 1), ("leaf", 2), ("lost", 0)]


def test_retry_stays_bound_to_the_exact_message():
    first = hub.submission("a", "one", None)
    assert hub.submission("a", "one", first) == first
    assert hub.submission("a", "one ", first)["id"] != first["id"]
    assert hub.submission("b", "one", first)["id"] != first["id"]


def test_overview_distinguishes_unknown_from_idle_and_sorts_due_times():
    data = {"identities": [{"name": "Agent", "actual_phase": None, "desired_phase": "paused"}],
            "schedules": [{"enabled": True, "finished": False, "next_due": due, "label": label}
                          for due, label in [(300, "later"), (60, "first"), (None, "undated")]]}
    text = hub.overview(data)
    assert "unknown / paused" in text and "unavailable" in text
    assert text.index("first") < text.index("later") and "undated" not in text
    data["telemetry"] = {"host": {"gpu_busy_percent": 0}}
    assert "0%" in hub.overview(data)


def test_conversation_preserves_third_party_attribution():
    text = hub.conversation([{"at": 1, "publisher": "a", "recipient": "b", "text": "<hello>"}])
    assert "a → b\n<hello>" in text

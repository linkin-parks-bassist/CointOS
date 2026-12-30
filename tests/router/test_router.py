"""Unit tests for the ``cointos_router`` policy engine.

The router is deliberately pure: given a backend catalog, a station, a request
description and a resource snapshot it returns a :class:`RoutingDecision`
without touching a GPU or the network.  Every test here is
therefore synthetic and runs in well under the 100 ms quick-test budget.

Synthetic catalog
-----------------
``qfn``                     local, high-throughput default (60 GiB resident)
``Lemonade/Other-70B``      competing local large model (48 GiB)
``local/whisper-tiny``      local tiny model (1 GiB, ``size_class: "tiny"``)
``opencode/...``            hosted provider used outside ``~/Work``
``github-copilot/...``      hosted provider authorised for ``~/Work``

Station records mirror the CointOS database shape: a ``directory`` plus an
optional ``allowed_providers`` list.  Directory policy is therefore expressed
through a real path under the user's home, never through an ad-hoc flag.
"""

from pathlib import Path

import pytest

from cointos_router import (
    ResourceSnapshot,
    RoutingDecision,
    TaskProfile,
    classify_task,
    effective_providers,
    from_telemetry,
    route,
)

GiB = 1024 ** 3

HOME = Path.home()
WORK_DIR = HOME / "Work" / "proj"
PERSONAL_DIR = HOME / "Personal" / "notes"
NEUTRAL_DIR = HOME / "Projects" / "scratch"

ARCHITECTURE_TEXT = (
    "Design the distributed architecture for the migration and plan the phases."
)
ORDINARY_TEXT = "Refactor the parser module and keep the public behaviour."
GENERAL_TEXT = "Summarize the meeting notes for the team."
CHECK_TEXT = "Quick check: is the service healthy?"
BUILD_TEXT = "Build the project and report any warnings."

ALL_PROVIDERS = ["local", "opencode", "github-copilot", "openai"]
WORK_PROVIDERS = ["local", "github-copilot"]
PERSONAL_PROVIDERS = ["local"]


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


def make_backends():
    """Return a fresh synthetic backend catalog for one test."""
    return {
        "qfn": {
            "location": "local",
            "provider": "local",
            "model": "qfn",
            "mode": "step",
            "context": 131072,
            "output": 32768,
            "weights_bytes": 60 * GiB,
            "memory_bytes": 60 * GiB,
            "estimated_bytes": 60 * GiB,
            "size_class": "large",
            "default": True,
        },
        "Lemonade/Other-70B": {
            "location": "local",
            "provider": "Lemonade",
            "model": "Other-70B",
            "mode": "opencode",
            "context": 32768,
            "output": 8192,
            "weights_bytes": 48 * GiB,
            "memory_bytes": 48 * GiB,
            "estimated_bytes": 48 * GiB,
            "size_class": "large",
        },
        "local/whisper-tiny": {
            "location": "local",
            "provider": "local",
            "model": "whisper-tiny",
            "mode": "opencode",
            "context": 8192,
            "output": 2048,
            "weights_bytes": 1 * GiB,
            "memory_bytes": 1 * GiB,
            "estimated_bytes": 1 * GiB,
            "size_class": "tiny",
        },
        "openai/gpt-6.1-sol": {
            "location": "hosted",
            "provider": "openai",
            "model": "gpt-6.1-sol",
            "mode": "opencode",
            "context": 1000000,
            "output": 65536,
        },
        "github-copilot/claude-sonnet-5.5": {
            "location": "hosted",
            "provider": "github-copilot",
            "model": "claude-sonnet-5.5",
            "mode": "opencode",
            "context": 1000000,
            "output": 65536,
        },
        "opencode/deepseek-v4.1-flash": {
            "location": "hosted",
            "provider": "opencode",
            "model": "deepseek-v4.1-flash",
            "mode": "opencode",
            "context": 131072,
            "output": 32768,
        },
        "github-copilot/deepseek-v4.1-flash": {
            "location": "hosted",
            "provider": "github-copilot",
            "model": "deepseek-v4.1-flash",
            "mode": "opencode",
            "context": 131072,
            "output": 32768,
        },
    }


def make_station(directory, allowed_providers=None, ident="test-station"):
    """Build a station record in the same shape CointOS stores."""
    station = {"id": ident, "directory": str(directory)}
    if allowed_providers is not None:
        station["allowed_providers"] = list(allowed_providers)
    return station


def idle_resources():
    return ResourceSnapshot()


def contended_resources():
    """Fifty local agents: ten decoding and forty queued."""
    return ResourceSnapshot(
        local_running=10,
        local_queued=40,
        local_active_instances=5,
    )


def _route(backends, **kwargs):
    """Call route with the catalog's declared local default."""
    kwargs.setdefault("default_local_backend", "qfn")
    return route(backends, **kwargs)


def _labels(items):
    """Flatten a candidate collection into comparable string labels.

    The contract only says these fields are collections, so tolerate backend
    names, ``(name, reason)`` pairs or per-candidate dicts.
    """
    if isinstance(items, dict):
        items = list(items.keys())
    labels = []
    for item in items or ():
        if isinstance(item, str):
            labels.append(item)
        elif isinstance(item, dict):
            name = item.get("backend") or item.get("name") or item.get("id")
            labels.append(str(name if name is not None else item))
        elif isinstance(item, (tuple, list)) and item:
            labels.append(str(item[0]))
        else:
            labels.append(str(item))
    return labels


@pytest.fixture
def backends():
    return make_backends()


def test_public_api_is_callable():
    assert callable(route)
    assert callable(classify_task)
    assert callable(effective_providers)
    assert callable(from_telemetry)
    assert isinstance(ResourceSnapshot(), ResourceSnapshot)


# ---------------------------------------------------------------------------
# 1. Local-first baseline
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,title,instructions",
    [
        (ORDINARY_TEXT, "Parser cleanup", ""),
        ("What does this function do?", "Explain", ""),
        (CHECK_TEXT, "Health check", ""),
        (BUILD_TEXT, "Build", ""),
    ],
)
def test_local_first_baseline_chooses_qfn(backends, text, title, instructions):
    decision = _route(backends, text=text, title=title, instructions=instructions)

    assert isinstance(decision, RoutingDecision)
    assert decision.backend == "qfn"
    assert decision.provider == "local"
    assert decision.location == "local"
    assert isinstance(decision.profile, TaskProfile)
    assert isinstance(decision.reason, str) and decision.reason
    assert isinstance(decision.reasons, list) and decision.reasons


def test_decision_exposes_candidates_and_serialises(backends):
    decision = _route(backends, text=ORDINARY_TEXT)

    assert isinstance(decision.candidates_considered, (list, tuple, set, dict))
    assert isinstance(decision.candidates_excluded, (list, tuple, set, dict))

    payload = decision.to_dict()
    assert isinstance(payload, dict)
    assert payload["backend"] == decision.backend
    assert payload["provider"] == decision.provider
    assert payload["location"] == decision.location
    assert payload["tier"] == decision.tier
    assert "reason" in payload
    assert "reasons" in payload
    assert "profile" in payload


# ---------------------------------------------------------------------------
# 2. Hard privacy rules
# ---------------------------------------------------------------------------


def test_work_station_never_selects_opencode(backends):
    decision = _route(
        backends,
        station=make_station(WORK_DIR, WORK_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
    )

    assert decision.location == "hosted"
    assert decision.provider == "github-copilot"
    assert decision.backend == "github-copilot/claude-sonnet-5.5"
    assert "opencode" not in decision.backend
    assert not any(
        "opencode" in label for label in _labels(decision.candidates_considered)
    )


@pytest.mark.parametrize('directory', [HOME, HOME / 'Personal', HOME / 'Work-other', None])
def test_copilot_cannot_be_selected_outside_work_even_when_allowlisted(backends, directory):
    from cointos_router import policy
    from cointos_scheduler.service import station_backend_error
    station = {'allowed_providers': ALL_PROVIDERS}
    if directory is not None:
        station['directory'] = str(directory)
    name = 'github-copilot/claude-sonnet-5.5'
    assert station_backend_error(station, name, backends[name])
    permitted, excluded = policy.filter_permitted_backends(backends, allowed_providers=None, directory=directory)
    assert name not in permitted and name in excluded


@pytest.mark.parametrize('directory', [HOME / 'Projects' / 'CointOS', HOME / 'Projects' / 'hub-banner-calm', HOME / 'Projects'])
def test_copilot_allowed_in_cointos_repo(backends, directory):
    from cointos_router import policy
    from cointos_scheduler.service import station_backend_error
    cointos_dir = str(directory)
    station = {'directory': cointos_dir, 'allowed_providers': ALL_PROVIDERS}
    name = 'github-copilot/claude-sonnet-5.5'
    assert station_backend_error(station, name, backends[name]) is None
    permitted, excluded = policy.filter_permitted_backends(backends, allowed_providers=None, directory=cointos_dir)
    assert name in permitted and name not in excluded


@pytest.mark.parametrize(
    "resources",
    [
        None,
        contended_resources(),
    ],
)
def test_personal_station_stays_local_under_pressure(backends, resources):
    decision = _route(
        backends,
        station=make_station(PERSONAL_DIR, PERSONAL_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
        resources=resources,
    )

    assert decision.location == "local"
    assert decision.provider == "local"
    assert decision.backend == "qfn"
    assert "opencode" not in decision.backend
    assert "github-copilot" not in decision.backend


def test_station_and_directory_provider_policy_intersect(backends):
    # The ~/Work directory rule permits local + github-copilot.  The station
    # additionally permits opencode, so the intersection leaves local only.
    decision = _route(
        backends,
        station=make_station(WORK_DIR, ["local", "opencode"]),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
    )

    assert decision.location == "local"
    assert decision.backend == "qfn"
    assert "opencode" not in decision.backend
    assert "github-copilot" not in decision.backend


def test_allowed_providers_argument_narrows_hosted_choice(backends):
    decision = _route(
        backends,
        station=make_station(WORK_DIR, ALL_PROVIDERS),
        allowed_providers=["local", "github-copilot"],
        text=ARCHITECTURE_TEXT,
        title="Architecture",
    )

    assert decision.location == "hosted"
    assert decision.provider == "github-copilot"
    assert decision.backend == "github-copilot/claude-sonnet-5.5"


def test_raises_when_no_backend_is_permitted(backends):
    hosted_only = {
        name: info
        for name, info in backends.items()
        if info.get("location") == "hosted"
    }

    with pytest.raises(ValueError):
        _route(
            hosted_only,
            station=make_station(PERSONAL_DIR, PERSONAL_PROVIDERS),
            text=ORDINARY_TEXT,
        )

    with pytest.raises(ValueError):
        _route(
            backends,
            station=make_station(NEUTRAL_DIR, ["provider-that-does-not-exist"]),
            text=ORDINARY_TEXT,
        )


def test_compaction_disabled_excludes_hosted_backends(backends):
    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
        compaction=False,
    )

    assert decision.location == "local"
    assert decision.backend == "qfn"


def test_effective_providers_applies_directory_and_station_policy():
    providers = effective_providers(
        make_station(WORK_DIR, ["local", "github-copilot", "opencode"])
    )

    assert "local" in providers
    assert "github-copilot" in providers
    assert "opencode" not in providers


# ---------------------------------------------------------------------------
# 3. Physical resource awareness
# ---------------------------------------------------------------------------


def test_resident_large_model_excludes_competing_large_local(backends):
    resources = ResourceSnapshot(
        resident_models=[
            {"id": "qfn", "weights_bytes": 60 * GiB, "memory_bytes": 60 * GiB}
        ],
        headroom_bytes=4 * GiB,
        server_used_bytes=60 * GiB,
        server_limit_bytes=64 * GiB,
        local_running=1,
        local_active_instances=1,
    )

    decision = _route(backends, text=ORDINARY_TEXT, resources=resources)

    assert decision.location == "local"
    assert decision.backend == "qfn"

    considered = _labels(decision.candidates_considered)
    excluded = _labels(decision.candidates_excluded)

    assert any("Other-70B" in label for label in excluded)
    assert not any("Other-70B" in label for label in considered)
    assert any("whisper-tiny" in label for label in considered)
    assert "Lemonade/Other-70B" not in decision.backend


def test_no_resident_large_model_does_not_exclude_other_local(backends):
    # Only the tiny model is resident, so the "competing large model" rule
    # must not fire even though headroom is small.
    resources = ResourceSnapshot(
        resident_models=[{"id": "local/whisper-tiny", "weights_bytes": 1 * GiB}],
        headroom_bytes=4 * GiB,
        local_running=1,
        local_active_instances=1,
    )

    decision = _route(backends, text=ORDINARY_TEXT, resources=resources)

    assert decision.backend == "qfn"
    assert any(
        "Other-70B" in label for label in _labels(decision.candidates_considered)
    )
    assert not any(
        "Other-70B" in label for label in _labels(decision.candidates_excluded)
    )


def test_qfn_remains_eligible_while_resident(backends):
    resources = ResourceSnapshot(
        resident_models=[{"id": "qfn", "weights_bytes": 60 * GiB}],
        headroom_bytes=4 * GiB,
        local_running=1,
        local_active_instances=1,
    )

    decision = _route(backends, text=ORDINARY_TEXT, resources=resources)

    assert decision.backend == "qfn"
    assert any("qfn" in label for label in _labels(decision.candidates_considered))


# ---------------------------------------------------------------------------
# 4. Purpose and intelligence routing
# ---------------------------------------------------------------------------


def test_high_complexity_outside_work_uses_configured_hosted_smart(backends):
    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
        config={"roles": {"hosted_smart": "openai/gpt-6.1-sol"}},
    )

    assert decision.location == "hosted"
    assert decision.provider == "openai"
    assert decision.backend == "openai/gpt-6.1-sol"
    assert decision.tier == "hosted_smart"


def test_high_complexity_inside_work_uses_github_copilot_sonnet(backends):
    decision = _route(
        backends,
        station=make_station(WORK_DIR, WORK_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
    )

    assert decision.location == "hosted"
    assert decision.provider == "github-copilot"
    assert decision.backend == "github-copilot/claude-sonnet-5.5"
    assert decision.tier == "hosted_smart"


def test_swarm_hint_stays_local_when_gpu_is_idle(backends):
    decision = _route(
        backends,
        hints={"purpose": "swarm"},
        text="Coordinate the swarm workers on this batch.",
        resources=idle_resources(),
    )

    assert decision.location == "local"
    assert decision.backend == "qfn"


def test_swarm_hint_offloads_under_moderate_gpu_load(backends):
    decision = _route(
        backends,
        hints={"purpose": "swarm"},
        text="Coordinate the swarm workers on this batch.",
        resources=ResourceSnapshot(local_running=5, local_active_instances=1),
    )

    assert decision.location == "hosted"
    assert decision.backend == "opencode/deepseek-v4.1-flash"
    assert decision.tier == "hosted_fast"


@pytest.mark.parametrize(
    "text,title,tier,backend",
    [
        (
            CHECK_TEXT,
            "Health check",
            "hosted_fast",
            "opencode/deepseek-v4.1-flash",
        ),
        (
            "Build the release and research the outstanding risks.",
            "Build",
            "hosted_smart",
            "openai/gpt-6.1-sol",
        ),
    ],
)
def test_time_sensitive_tasks_go_hosted(backends, text, title, tier, backend):
    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=text,
        title=title,
        hints={"time_sensitive": True},
        config={"roles": {"hosted_smart": "openai/gpt-6.1-sol", "hosted_fast": "opencode/deepseek-v4.1-flash"}},
    )

    assert decision.location == "hosted"
    assert decision.tier == tier
    assert decision.backend == backend


# ---------------------------------------------------------------------------
# 5. Load balancing under heavy contention
# ---------------------------------------------------------------------------


def test_fifty_agents_bias_general_task_to_hosted_fast(backends):
    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=GENERAL_TEXT,
        resources=contended_resources(),
    )

    assert decision.location == "hosted"
    assert decision.tier == "hosted_fast"
    assert decision.backend == "opencode/deepseek-v4.1-flash"


def test_fifty_agents_bias_hard_task_to_hosted_smart(backends):
    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
        resources=contended_resources(),
        config={"roles": {"hosted_smart": "openai/gpt-6.1-sol"}},
    )

    assert decision.location == "hosted"
    assert decision.tier == "hosted_smart"
    assert decision.backend == "openai/gpt-6.1-sol"


def test_fifty_agents_under_work_policy_use_github_copilot(backends):
    cfg = {"roles": {"hosted_smart": "github-copilot/claude-sonnet-5.5", "hosted_fast": "github-copilot/deepseek-v4.1-flash"}}
    hard = _route(
        backends,
        station=make_station(WORK_DIR, WORK_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
        resources=contended_resources(),
        config=cfg,
    )
    ordinary = _route(
        backends,
        station=make_station(WORK_DIR, WORK_PROVIDERS),
        text=GENERAL_TEXT,
        resources=contended_resources(),
        config=cfg,
    )

    assert hard.backend == "github-copilot/claude-sonnet-5.5"
    assert hard.tier == "hosted_smart"
    assert ordinary.backend == "github-copilot/deepseek-v4.1-flash"
    assert ordinary.tier == "hosted_fast"


# ---------------------------------------------------------------------------
# 6. Telemetry parsing
# ---------------------------------------------------------------------------


def telemetry_snapshot():
    """The dashboard-visible CointOS telemetry snapshot shape."""
    return {
        "sampled_at": 1700000000.0,
        "host": {
            "ram_total_bytes": 128 * GiB,
            "ram_available_bytes": 8 * GiB,
            "gpu_busy_percent": 42.0,
        },
        "generation": {
            "available": True,
            "native_chunk_tps": 77.0,
            "live_ewma_tps": 68.5,
            "queued": 40,
            "running": 10,
            "prompt_tokens": 4096,
            "generated_tokens": 512,
        },
        "memory": {
            "available": True,
            "headroom_bytes": 4 * GiB,
            "server_used_bytes": 60 * GiB,
            "server_limit_bytes": 64 * GiB,
            "models": [
                {
                    "id": "qfn",
                    "weights_bytes": 60 * GiB,
                    "memory_bytes": 60 * GiB,
                    "weights_reclaimable": True,
                }
            ],
        },
        "scheduler": {
            "chunk_tokens": 512,
            "read_chunk_tokens": 2048,
            "slice_seconds": 5,
            "available": True,
            "can_control": True,
        },
        "instances": {
            "inst-alpha": {
                "active": True,
                "queued": 30,
                "running": 6,
                "live_ewma_tps": 68.5,
            },
            "inst-beta": {
                "active": True,
                "queued": 10,
                "running": 4,
                "live_ewma_tps": None,
            },
        },
        "local_generation": {"tps": 68.5, "agents": 2},
    }


def test_from_telemetry_parses_snapshot_shape():
    snapshot = from_telemetry(telemetry_snapshot())

    assert isinstance(snapshot, ResourceSnapshot)
    assert [model["id"] for model in snapshot.resident_models] == ["qfn"]
    assert snapshot.headroom_bytes == 4 * GiB
    assert snapshot.server_used_bytes == 60 * GiB
    assert snapshot.server_limit_bytes == 64 * GiB
    assert snapshot.local_running == 10
    assert snapshot.local_queued == 40
    assert snapshot.local_active_instances == 2
    assert snapshot.live_ewma_tps == 68.5


def test_from_telemetry_ignores_configured_catalog_models():
    resources = from_telemetry({
        'memory': {'models': [
            {'id': 'Qwen3.8-Flash-Next-Halogen', 'weights_bytes': 60 * GiB, 'source': 'native'},
            {'id': 'Lemonade/Other-70B', 'weights_bytes': None, 'source': 'configured'},
        ]},
        'generation': {}, 'instances': {},
    })
    assert [model['id'] for model in resources.resident_models] == [
        'Qwen3.8-Flash-Next-Halogen'
    ]


def test_from_telemetry_handles_none():
    snapshot = from_telemetry(None)

    assert isinstance(snapshot, ResourceSnapshot)
    assert list(snapshot.resident_models) == []
    assert snapshot.headroom_bytes is None
    assert snapshot.server_used_bytes is None
    assert snapshot.server_limit_bytes is None
    assert snapshot.local_running == 0
    assert snapshot.local_queued == 0
    assert snapshot.local_active_instances == 0
    assert snapshot.live_ewma_tps is None


def test_route_accepts_resources_parsed_from_telemetry(backends):
    raw = telemetry_snapshot()
    # Keep this assertion about resource filtering, not load offloading.
    raw["generation"].update(running=1, queued=0)
    raw["instances"] = {"inst-alpha": {"active": True, "running": 1, "queued": 0}}
    resources = from_telemetry(raw)

    decision = _route(backends, text=GENERAL_TEXT, resources=resources)

    assert decision.backend == "qfn"
    # The snapshot reports qfn resident with only 4 GiB headroom, so the
    # competing 48 GiB local model stays excluded through the parsed path.
    assert any(
        "Other-70B" in label for label in _labels(decision.candidates_excluded)
    )


# ---------------------------------------------------------------------------
# 7. Graceful fallback
# ---------------------------------------------------------------------------


def test_missing_preferred_hosted_backend_falls_back_to_available_hosted(backends):
    del backends["openai/gpt-6.1-sol"]

    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
        config={"roles": {"hosted_smart": "openai/gpt-6.1-sol"}},
    )

    assert decision.location == "hosted"
    assert decision.provider != "github-copilot"
    assert decision.backend in backends
    assert decision.backend != "openai/gpt-6.1-sol"


def test_missing_all_smart_hosted_backends_degrades_without_raising(backends):
    del backends["openai/gpt-6.1-sol"]
    del backends["github-copilot/claude-sonnet-5.5"]

    decision = _route(
        backends,
        station=make_station(NEUTRAL_DIR, ALL_PROVIDERS),
        text=ARCHITECTURE_TEXT,
        title="Architecture",
    )

    # A missing preferred model must degrade to something actually present,
    # never raise and never fabricate an unavailable backend name.
    assert decision.backend in backends
    assert decision.backend != "openai/gpt-6.1-sol"
    assert decision.backend != "github-copilot/claude-sonnet-5.5"


# ---------------------------------------------------------------------------
# Hosted standard tier (prefer_hosted hint / hosted_default config)
# ---------------------------------------------------------------------------


STANDARD = {"github-copilot": "github-copilot/claude-sonnet-5.5", "openai": "openai/gpt-6.1-sol"}


def _with_standard(backends):
    for name in STANDARD.values():
        provider = name.split("/")[0]
        backends[name] = {
            "location": "hosted", "provider": provider, "model": name.split("/")[1],
            "mode": "opencode", "context": 131072, "output": 32768,
        }
    return backends


def _station(**extra):
    return {"directory": str(WORK_DIR), "allowed_providers": WORK_PROVIDERS, **extra}


def _cfg(**extra):
    return {"standard_models": STANDARD, **extra}


def test_prefer_hosted_hint_uses_configured_standard_model(backends):
    decision = _route(
        _with_standard(backends), station=_station(), text=GENERAL_TEXT,
        hints={"prefer_hosted": True}, config=_cfg(), resources=idle_resources())
    assert decision.backend == STANDARD["github-copilot"]
    assert decision.tier == "hosted_standard"


def test_station_hosted_default_is_station_specific(backends):
    _with_standard(backends)
    on = _route(backends, station=_station(hosted_default=True), text=GENERAL_TEXT,
                config=_cfg(), resources=idle_resources())
    off = _route(backends, station=_station(), text=GENERAL_TEXT,
                 config=_cfg(), resources=idle_resources())
    local = _route(backends, station=_station(hosted_default=True), text=GENERAL_TEXT,
                   hints={"prefer_local": True}, config=_cfg(), resources=idle_resources())
    assert on.tier == "hosted_standard"
    assert off.tier == "local"
    assert local.tier == "local"


def test_station_provider_choice_selects_that_providers_standard(backends):
    _with_standard(backends)
    decision = _route(
        backends,
        station={"directory": str(NEUTRAL_DIR), "hosted_default": True,
                 "hosted_providers": ["openai", "github-copilot"]},
        text=GENERAL_TEXT, config=_cfg(), resources=idle_resources())
    assert decision.backend == STANDARD["openai"]


def test_station_provider_list_skips_unpermitted_provider(backends):
    _with_standard(backends)
    decision = _route(
        backends, station=_station(hosted_default=True, hosted_providers=["openai", "github-copilot"]),
        text=GENERAL_TEXT, config=_cfg(), resources=idle_resources())
    assert decision.backend == STANDARD["github-copilot"]


def test_station_explicit_standard_backend_wins(backends):
    _with_standard(backends)
    decision = _route(
        backends, station=_station(hosted_default=True, hosted_standard="github-copilot/claude-sonnet-5.5"),
        text=GENERAL_TEXT, config=_cfg(), resources=idle_resources())
    assert decision.backend == "github-copilot/claude-sonnet-5.5"


def test_no_standard_model_configured_falls_back_without_naming_a_provider(backends):
    decision = _route(
        _with_standard(backends), station=_station(hosted_default=True), text=GENERAL_TEXT,
        resources=idle_resources())
    assert decision.location == "hosted"
    assert decision.provider == "github-copilot"
    assert decision.backend in backends


def test_hosted_default_never_leaves_personal_local(backends):
    decision = _route(
        _with_standard(backends),
        station={"directory": str(PERSONAL_DIR), "allowed_providers": PERSONAL_PROVIDERS,
                 "hosted_default": True},
        text=GENERAL_TEXT, config=_cfg(), resources=idle_resources())
    assert decision.tier == "local"


def test_router_level_provider_order_applies_unless_station_overrides(backends):
    _with_standard(backends)
    config = _cfg(hosted_default=True, hosted_providers=["openai", "github-copilot"])
    neutral = _route(backends, station={"directory": str(NEUTRAL_DIR)}, text=GENERAL_TEXT,
                     config=config, resources=idle_resources())
    work = _route(backends, station=_station(hosted_providers=["github-copilot"]), text=GENERAL_TEXT,
                  config=config, resources=idle_resources())
    work_by_directory = _route(backends, station=_station(), text=GENERAL_TEXT,
                               config=config, resources=idle_resources())
    assert neutral.backend == STANDARD["openai"]
    assert work.backend == STANDARD["github-copilot"]
    assert work_by_directory.backend == STANDARD["github-copilot"]


def test_hosted_fallbacks_use_deepseek_before_local_and_respect_provider_limits():
    from cointos_router import alternatives
    backends = {
        'openai/sol': {'location':'hosted','provider':'openai','model':'gpt-6.1-sol'},
        'opencode/deepseek-v4.1-flash': {'location':'hosted','provider':'opencode','model':'deepseek-v4.1-flash'},
        'qfn': {'location':'local','model':'qfn'},
    }
    options = {'station':{'directory':str(NEUTRAL_DIR)}, 'selector':'hosted_default'}
    assert alternatives(backends, 'openai/sol', **options) == ['opencode/deepseek-v4.1-flash', 'qfn']
    assert alternatives(backends, 'openai/sol', allowed_providers=['local'], **options) == ['qfn']
    backends['github-copilot/claude-sonnet-5.5'] = {
        'location':'hosted','provider':'github-copilot','model':'claude-sonnet-5.5'}
    assert alternatives(backends, 'openai/sol', station={'directory':str(WORK_DIR)},
                        selector='hosted_smart') == ['github-copilot/claude-sonnet-5.5', 'qfn']
    assert alternatives(backends, 'openai/sol', station={'directory':str(PERSONAL_DIR)},
                        selector='hosted_default') == ['qfn']

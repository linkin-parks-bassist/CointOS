"""Choose a backend for a task from privacy, resource, and task-shape signals."""
from dataclasses import dataclass, field

from . import classifier, policy, resources as resource_policy

_LONG_PURPOSES = ('build', 'research', 'long_horizon')
_PROVIDER_RANK = {'opencode': 0, 'github-copilot': 1}


@dataclass
class RoutingDecision:
    backend: str
    provider: str | None
    model: str | None
    location: str
    tier: str
    reason: str
    reasons: list[str] = field(default_factory=list)
    profile: classifier.TaskProfile = field(default_factory=classifier.TaskProfile)
    candidates_considered: list[str] = field(default_factory=list)
    candidates_excluded: dict[str, str] = field(default_factory=dict)

    def to_dict(self):
        return {
            'backend': self.backend,
            'provider': self.provider,
            'model': self.model,
            'location': self.location,
            'tier': self.tier,
            'reason': self.reason,
            'reasons': list(self.reasons),
            'profile': self.profile.to_dict(),
            'candidates_considered': list(self.candidates_considered),
            'candidates_excluded': dict(self.candidates_excluded),
        }


def _signature(name, info):
    values = [name, info.get('id'), info.get('model')]
    return ' '.join(str(value) for value in values if value).lower()


def _provider(name, info):
    return policy.backend_provider(name, info)


def _pick_local(names, backends, default_local_backend):
    if default_local_backend in names:
        return default_local_backend
    ordered = sorted(names)
    for name in ordered:
        if 'qfn' in _signature(name, backends[name]):
            return name
    for name in ordered:
        if backends[name].get('default'):
            return name
    return ordered[0]


def _pick_standard(names, backends, station, standard_models, default_providers=None):
    explicit = station.get('hosted_standard')
    if explicit in names:
        return explicit
    providers = station.get('hosted_providers', default_providers)
    if providers is None:
        providers = list(standard_models)
    for provider in providers:
        model = standard_models.get(provider)
        if isinstance(model, dict):
            model = model.get('model')
        matches = [name for name in names if _provider(name, backends[name]) == provider
                   and backends[name].get('model') == model]
        if matches:
            return sorted(matches)[0]
        if model in names and _provider(model, backends[model]) == provider:
            return model
    return None


def _pick_hosted(names, backends, tier, roles, station=None, standard_models=None,
                 default_providers=None):
    if tier == 'hosted_standard':
        chosen = _pick_standard(names, backends, station or {}, standard_models or {}, default_providers)
        if chosen:
            return chosen
        if roles.get(tier) in names:
            return roles[tier]
        tier = 'hosted_fast'
    explicit = roles.get(tier)
    if explicit in names:
        return explicit

    if tier == 'hosted_smart':
        standard = _pick_standard(names, backends, station or {}, standard_models or {}, default_providers)
        if standard:
            return standard
        for name in sorted(names):
            if _provider(name, backends[name]) == 'openai' and backends[name].get('model') == 'gpt-6.1-sol':
                return name

    ranked = sorted(
        names,
        key=lambda name: (_PROVIDER_RANK.get(_provider(name, backends[name]), 2), name),
    )
    groups = {}
    for name in ranked:
        groups.setdefault(_provider(name, backends[name]), []).append(name)
    group = next(
        (groups[provider] for provider in ('opencode', 'github-copilot') if provider in groups),
        ranked,
    )
    for name in (ranked if tier == 'hosted_smart' else group):
        signature = _signature(name, backends[name])
        if tier == 'hosted_smart' and _provider(name, backends[name]) == 'github-copilot' and backends[name].get('model') == 'claude-sonnet-5.5':
            return name
        if tier == 'hosted_fast' and 'deepseek' in signature and 'flash' in signature:
            return name
    return None


def _tier_order(tier):
    if tier == 'local':
        return ('local', 'hosted_fast', 'hosted_smart')
    if tier == 'hosted_standard':
        return ('hosted_standard', 'hosted_smart', 'hosted_fast', 'local')
    if tier == 'hosted_smart':
        return ('hosted_smart', 'hosted_fast', 'local')
    return ('hosted_fast', 'hosted_smart', 'local')


def alternatives(backends, selected, **options):
    """Order permitted fallbacks using the same policy as the initial choice."""
    remaining = {name: info for name, info in backends.items() if name != selected}
    result = []
    while remaining:
        try:
            decision = route(remaining, **options)
        except ValueError:
            break
        result.append(decision.backend)
        remaining.pop(decision.backend)
    return result


def route(backends, *, station=None, allowed_providers=None, text='', title='', instructions='',
          hints=None, selector=None, resources=None, config=None, compaction=True, default_local_backend=None):
    """Return the best permitted backend for the described task."""
    config = config or {}
    roles = config.get('roles') or {}
    standard_models = config.get('standard_models') or {}
    station = station or {}

    permitted_providers = policy.effective_providers(
        station, allowed_providers, config.get('directory_rules'))
    permitted, excluded = policy.filter_permitted_backends(
        backends, allowed_providers=permitted_providers, compaction=compaction,
        directory=station.get('directory'))
    if not permitted:
        raise ValueError('no backends remain after privacy and compaction filtering')
    permitted = {name: (info or {}) for name, info in permitted.items()}

    eligible, resource_excluded = resource_policy.filter_local_by_resources(
        permitted, resources, default_local_backend=default_local_backend)
    excluded.update(resource_excluded)

    profile = classifier.classify_task(text, title, instructions, hints)
    cfg = config
    load = (resources.local_running + resources.local_queued) if resources is not None else 0
    gpu_soft_threshold = cfg.get('gpu_soft_threshold', 4)
    gpu_hard_threshold = cfg.get('gpu_hard_threshold', 12)

    local_names = [name for name, info in eligible.items() if _provider(name, info) == 'local']
    hosted_names = [name for name, info in eligible.items() if _provider(name, info) != 'local']

    if selector not in (None, 'auto', 'hosted_default', 'local_default', 'hosted_fast', 'hosted_smart'):
        raise ValueError('unknown routing selector')
    if selector and selector not in ('auto',):
        tier = {'hosted_default': 'hosted_standard', 'local_default': 'local'}.get(selector, selector)
        tier_reason = f'requested routing selector {selector}'
    elif not hosted_names:
        tier = 'local'
        tier_reason = 'no hosted backends are eligible; using local inference'
    elif profile.prefer_hosted is True and hosted_names and profile.prefer_local is not True:
        tier = 'hosted_standard'
        tier_reason = 'task prefers hosted inference; using the hosted standard tier'
    elif profile.prefer_local is True and local_names and load < gpu_hard_threshold:
        tier = 'local'
        tier_reason = (
            f'task prefers local inference and GPU load {load} is below '
            f'hard threshold {gpu_hard_threshold}')
    elif profile.needs_intelligence:
        tier = 'hosted_smart'
        tier_reason = 'task needs high intelligence; using the hosted smart tier'
    elif profile.time_sensitive:
        tier = 'hosted_smart' if profile.purpose in _LONG_PURPOSES else 'hosted_fast'
        tier_reason = (
            f'task is time sensitive; using the hosted {tier.split("_")[1]} tier '
            f'for purpose {profile.purpose!r}')
    elif load >= gpu_hard_threshold:
        tier = 'hosted_smart' if profile.purpose in _LONG_PURPOSES else 'hosted_fast'
        tier_reason = (
            f'GPU load {load} is at or above hard threshold {gpu_hard_threshold}; '
            f'offloading to the hosted {tier.split("_")[1]} tier')
    elif profile.is_swarm and load >= gpu_soft_threshold:
        tier = 'hosted_fast'
        tier_reason = (
            f'swarm task with GPU load {load} at or above soft threshold '
            f'{gpu_soft_threshold}; using the hosted fast tier')
    elif station.get('hosted_default', cfg.get('hosted_default')) and profile.prefer_hosted is not False and profile.prefer_local is not True:
        tier = 'hosted_standard'
        tier_reason = 'hosted_default is set for this station or router; using the hosted standard tier'
    else:
        tier = 'local'
        tier_reason = 'local-first baseline: task is neither urgent nor intelligence-heavy'

    requested_tier = tier
    selected = None
    for candidate_tier in _tier_order(tier):
        if candidate_tier == 'local':
            names = local_names
            if not names:
                continue
            selected = _pick_local(names, eligible, default_local_backend)
        else:
            names = hosted_names
            if not names:
                continue
            selected = _pick_hosted(
                names, eligible, candidate_tier, roles, station or {}, standard_models,
                config.get('hosted_providers'))
        if selected is None:
            continue
        tier = candidate_tier
        break

    if selected is None:  # Defensive: every tier was empty despite the policy check.
        raise ValueError('no backend is available for the requested tiers')

    info = eligible[selected]
    provider = _provider(selected, info)
    location = info.get('location') or ('local' if provider == 'local' else 'hosted')

    reasons = [
        f'profile: purpose={profile.purpose}, needs_intelligence={profile.needs_intelligence}, '
        f'time_sensitive={profile.time_sensitive}, is_swarm={profile.is_swarm}, '
        f'prefer_local={profile.prefer_local}, prefer_hosted={profile.prefer_hosted}',
        tier_reason,
        f'selected {selected} from the {tier} tier',
    ]
    if tier != requested_tier:
        reasons.append(f'preferred {requested_tier} tier had no eligible backend; fell back to {tier}')
    if excluded:
        reasons.append(
            f'filtered out {len(excluded)} backend(s): {", ".join(sorted(excluded))}')

    return RoutingDecision(
        backend=selected,
        provider=provider,
        model=info.get('model'),
        location=location,
        tier=tier,
        reason=f'{tier_reason}; selected {selected}',
        reasons=reasons,
        profile=profile,
        candidates_considered=sorted(eligible),
        candidates_excluded=excluded,
    )

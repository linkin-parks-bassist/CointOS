"""Locate public system documentation in a verified checkout or installed package."""
from pathlib import Path
import tomllib

_PROJECT_NAMES = {}


def _project_name(pyproject):
    """Parse pyproject.toml once per content change; root() runs on every knowledge call."""
    stat = pyproject.stat()
    key = (str(pyproject), stat.st_mtime_ns, stat.st_size)
    if key not in _PROJECT_NAMES:
        name = tomllib.loads(pyproject.read_text())['project']['name']
        _PROJECT_NAMES.clear()
        _PROJECT_NAMES[key] = name
    return _PROJECT_NAMES[key]


def root():
    package = Path(__file__).resolve().parent
    checkout = package.parent
    source = checkout / '.knowledge'
    try:
        project = _project_name(checkout / 'pyproject.toml')
        if (project in ("cointos", "cointos-scheduler", "cointos_scheduler") and source.resolve().is_relative_to(checkout)
                and (source / 'where/am/i.md').is_file()):
            return source
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return package / 'knowledge_tree'

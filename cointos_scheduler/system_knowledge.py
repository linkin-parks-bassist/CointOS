"""Locate public system documentation in a verified checkout or installed package."""
from pathlib import Path
import tomllib


def root():
    package = Path(__file__).resolve().parent
    checkout = package.parent
    source = checkout / '.knowledge'
    try:
        project = tomllib.loads((checkout / 'pyproject.toml').read_text())['project']['name']
        if (project in ("cointos", "cointos-scheduler", "cointos_scheduler") and source.resolve().is_relative_to(checkout)
                and (source / 'where/am/i.md').is_file()):
            return source
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return package / 'knowledge_tree'

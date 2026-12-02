"""Standalone task-aware backend routing for CointOS.

This package depends only on the standard library and plain data structures so
it can be reused by CointOS, the scheduler, or external callers.
"""
from .classifier import TaskProfile, classify_task
from .policy import effective_providers
from .resources import ResourceSnapshot, from_telemetry
from .router import RoutingDecision, route

__all__ = [
    'route',
    'RoutingDecision',
    'TaskProfile',
    'ResourceSnapshot',
    'from_telemetry',
    'classify_task',
    'effective_providers',
]

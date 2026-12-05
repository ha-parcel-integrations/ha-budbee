"""Compatibility module for the tracking-code normaliser.

New code imports from :mod:`budbee.tracking.parcels`; this keeps the import path
from before the account source existed working for custom automations.
"""

from .tracking import parcels as _tracking

globals().update(
    {
        name: value
        for name, value in vars(_tracking).items()
        if not name.startswith("__")
    }
)

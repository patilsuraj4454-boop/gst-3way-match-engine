"""Compatibility shim: the engine now lives in the ``gst_match`` package.

Existing imports keep working unchanged::

    from matcher import reconcile, parse_text, load_doc

New code should prefer ``from gst_match import reconcile``.
"""

from gst_match import (
    ToleranceConfig,
    load_doc,
    parse_text,
    reconcile,
    render_json,
    render_text,
    validate_gstin,
)

__all__ = [
    "ToleranceConfig",
    "load_doc",
    "parse_text",
    "reconcile",
    "render_json",
    "render_text",
    "validate_gstin",
]

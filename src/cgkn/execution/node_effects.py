"""Compatibility imports for the shared Core effect scope (one ContextVar owner)."""
from veriarbor.execution_effects import (
    execution_scope, guard_effect, require_provider_context,
    guard_provider_transport, perform_scoped_effect, governed_provider_open,
)


def child_environment():
    """Minimal default child environment, never inherited Provider credentials.

    This controls inheritance only; it does not claim OS isolation from files.
    """
    import os
    allowed={'SYSTEMROOT','WINDIR','PATH','TEMP','TMP','COMSPEC'}
    result = {k:v for k,v in os.environ.items() if k.upper() in allowed}
    guard = os.environ.get('CGKN_OFFLINE_GUARD_PATH')
    if guard:
        from pathlib import Path
        path = Path(guard).resolve()
        if not (path/'sitecustomize.py').is_file():
            raise ValueError('OFFLINE_GUARD_MISSING')
        result.update(CGKN_OFFLINE_GUARD_PATH=str(path), PYTHONPATH=str(path))
    return result

"""Environment variable helpers with backward-compatible legacy fallbacks."""

from __future__ import annotations

import os
from typing import Optional

ENV_PREFIX = "MAC_CONTROL_"
# Pre-rebrand prefix; still honoured so existing LaunchAgents/scripts keep working.
LEGACY_ENV_PREFIX = "MINI_CONTROL_"


def get_env(suffix: str, default: Optional[str] = None) -> Optional[str]:
    """Return MAC_CONTROL_<suffix>, falling back to legacy MINI_CONTROL_<suffix>.

    An empty value is treated as unset so the legacy variable (or default) can apply.
    """
    for prefix in (ENV_PREFIX, LEGACY_ENV_PREFIX):
        value = os.environ.get(prefix + suffix)
        if value:
            return value
    return default

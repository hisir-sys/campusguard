# Copyright (c) 2026 CampusGuard. All rights reserved. Proprietary and confidential; see LICENSE.
"""Model file aliases: a model file that ships under two names can be listed here so a missing one falls back
to the other. There are none at the moment; the mechanism stays for future renames.
"""

from __future__ import annotations

from pathlib import Path

DUPLICATE_MODEL_ALIASES: dict[str, str] = {}


def with_aliases(raw: Path) -> list[Path]:
    """The requested path first, then its identical-checkpoint alias (if any)."""
    candidates = [raw]
    alias = DUPLICATE_MODEL_ALIASES.get(raw.name)
    if alias:
        candidates.append(raw.with_name(alias))
    return candidates

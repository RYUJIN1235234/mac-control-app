"""Shared generic sample fixtures (no real user data).

The shipped default config registers no apps and only the internal disk, so tests that
exercise launchers, Wine detection and ejection seed these sample entries explicitly.
"""

from __future__ import annotations

import copy
from typing import Any, Dict, List

SAMPLE_VOLUME_PATH = "/Volumes/게임디스크"

SAMPLE_APPS: List[Dict[str, Any]] = [
    {
        "id": "sample-launcher",
        "name": "Sample Launcher",
        "app_path": "/Applications/Sample Launcher.app",
        "data_path": f"{SAMPLE_VOLUME_PATH}/Sample Launcher",
        "volume_id": "game-disk",
        "category": "game",
    },
    {
        "id": "sample-wine-game",
        "name": "SampleWineGame",
        "app_path": "/Applications/SampleWineGame.app",
        "data_path": f"{SAMPLE_VOLUME_PATH}/SampleWineGame",
        "volume_id": "game-disk",
        "category": "game",
    },
]

SAMPLE_VOLUMES: List[Dict[str, Any]] = [
    {"id": "internal-disk", "name": "내장 디스크", "path": "/", "ejectable": False},
    {"id": "game-disk", "name": "외장 SD카드 (게임디스크)", "path": SAMPLE_VOLUME_PATH, "ejectable": True},
]


def seed_sample_storage(config_store: Any) -> None:
    """Replace game_storage apps/volumes with the generic sample fixtures."""

    def _mutator(section: Dict[str, Any]) -> None:
        section["apps"] = copy.deepcopy(SAMPLE_APPS)
        section["volumes"] = copy.deepcopy(SAMPLE_VOLUMES)

    config_store.mutate_section("game_storage", _mutator)

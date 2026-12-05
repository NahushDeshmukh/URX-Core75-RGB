"""Schema migrations for saved scenes.

`MIGRATIONS[n]` upgrades a scene dict from schema version n to n+1. There are none yet (version 1 is the first schema). When the scene
structure changes: bump `models.scene.SCHEMA_VERSION`, add `MIGRATIONS[old] = function`, add a test with a saved old-format file.
`migrate` never mutates its input and refuses data it cannot bring to the current version.
"""
from __future__ import annotations

import copy
from typing import Callable

from ..models.scene import SCHEMA_VERSION, SceneError

MIGRATIONS: dict[int, Callable[[dict], dict]] = {}


def migrate(data, *, current: int = SCHEMA_VERSION, migrations: dict | None = None) -> dict:
    steps = MIGRATIONS if migrations is None else migrations
    if not isinstance(data, dict):
        raise SceneError("a scene file must contain a JSON object")
    v = data.get("schema_version")
    if type(v) is not int or v < 1:
        raise SceneError(f"missing or invalid schema_version {v!r}")
    if v > current:
        raise SceneError(f"scene schema version {v} is newer than this build supports ({current}): upgrade LayerLight")
    out = copy.deepcopy(data)
    for ver in range(v, current):
        if ver not in steps:
            raise SceneError(f"no migration from schema version {ver} to {ver + 1}")
        out = steps[ver](out)
        if not isinstance(out, dict):
            raise SceneError(f"migration {ver} -> {ver + 1} did not return an object")
        out["schema_version"] = ver + 1
    return out

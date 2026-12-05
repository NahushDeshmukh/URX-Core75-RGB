"""Local JSON scene storage: save / load / list / rename / delete, atomic and never silently overwriting.

Files: `<directory>/<scene_id>.scene.json` (UTF-8, indented). The scene ID is the file name, so IDs are restricted to a safe character
set (no paths). This module touches ONLY its own directory and imports no hardware code: it cannot open the keyboard, send packets,
touch hardware backups, trigger recovery or apply a scene to a device.

Saving: validate -> serialise -> write a temporary file in the same directory -> re-read and re-validate it -> `os.replace` onto the
destination. On any failure the temporary file is removed and the destination is left exactly as it was.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from ..models.layer_models import ModelError, check_id, check_name
from ..models.scene import SceneError, SceneModel, scene_from_dict, scene_to_dict, validate_scene
from .migrations import migrate

SUFFIX = ".scene.json"
MAX_FILE_BYTES = 5 * 1024 * 1024
_PROTECTED_DIR_NAMES = {"backups", "captures"}        # hardware evidence: scenes must never be stored there


class SceneStorageError(RuntimeError):
    """A storage operation was refused or failed. The message says why."""


APP_DIR_NAME = "LayerLight"
SCENES_DIR_NAME = "scenes"


def default_scenes_dir(env: Mapping[str, str] | None = None, platform: str | None = None, home: Path | None = None) -> Path:
    """Standard per-user application-data location for scenes (resolved dynamically, never hardcoded, never inside the repo).

    Windows: %LOCALAPPDATA%/LayerLight/scenes (falls back to <home>/AppData/Local)
    macOS:   ~/Library/Application Support/LayerLight/scenes
    Linux:   $XDG_DATA_HOME/LayerLight/scenes (falls back to ~/.local/share)
    Pure function: it creates nothing. `env`/`platform`/`home` can be injected for tests.
    """
    env = os.environ if env is None else env
    platform = sys.platform if platform is None else platform
    home = Path.home() if home is None else Path(home)
    if platform.startswith("win"):
        local = env.get("LOCALAPPDATA")
        base = Path(local) if local else home / "AppData" / "Local"
    elif platform == "darwin":
        base = home / "Library" / "Application Support"
    else:
        xdg = env.get("XDG_DATA_HOME")
        base = Path(xdg) if xdg and Path(xdg).is_absolute() else home / ".local" / "share"
    return base / APP_DIR_NAME / SCENES_DIR_NAME


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class SceneSummary:
    scene_id: str
    name: str | None
    modified: str | None
    layer_count: int | None
    path: Path
    error: str | None = None          # set for files that exist but are not valid scenes (they are listed, never hidden)


def parse_scene_text(text: str) -> SceneModel:
    """JSON text -> validated SceneModel (migrating older schema versions first)."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SceneStorageError(f"not valid JSON: {e}") from None
    try:
        return scene_from_dict(migrate(data))
    except SceneError as e:
        raise SceneStorageError(f"invalid scene: {e}") from None


class SceneStorage:
    def __init__(self, directory=None, now: Callable[[], str] = _utc_now, scene_check: Callable | None = None):
        """directory=None uses the standard per-user location (created if missing). Pass a directory to use another one (tests)."""
        # scene_check(scene) may raise to reject a scene (e.g. an unknown device_layout); storage itself imports no device code.
        self._scene_check = scene_check
        default = directory is None
        self.directory = default_scenes_dir() if default else Path(directory)
        if {p.lower() for p in self.directory.parts} & _PROTECTED_DIR_NAMES:
            raise SceneStorageError(f"refusing to store scenes under a protected evidence folder ({self.directory})")
        self._now = now
        if default:
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise SceneStorageError(f"cannot create the scenes folder {self.directory}: {e}") from None

    # --- paths --------------------------------------------------------------------------------------------------
    def path_for(self, scene_id: str) -> Path:
        try:
            check_id(scene_id, "scene_id")
        except ModelError as e:
            raise SceneStorageError(str(e)) from None
        return self.directory / (scene_id + SUFFIX)

    def exists(self, scene_id: str) -> bool:
        return self.path_for(scene_id).is_file()

    def _read(self, path: Path) -> SceneModel:
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                raise SceneStorageError(f"{path.name} is larger than {MAX_FILE_BYTES} bytes")
            text = path.read_bytes().decode("utf-8")
        except UnicodeDecodeError:
            raise SceneStorageError(f"{path.name} is not UTF-8 text") from None
        except OSError as e:
            raise SceneStorageError(f"cannot read {path.name}: {e}") from None
        scene = parse_scene_text(text)
        self._check(scene)
        if path.name != scene.scene_id + SUFFIX:
            raise SceneStorageError(f"{path.name} contains scene id {scene.scene_id!r}: file name and scene id must match")
        return scene

    def _check(self, scene: SceneModel) -> None:
        if self._scene_check is not None:
            try:
                self._scene_check(scene)
            except (ValueError, SceneError) as e:
                raise SceneStorageError(f"scene {scene.scene_id!r} rejected: {e}") from None

    # --- operations ---------------------------------------------------------------------------------------------
    def load(self, scene_id: str) -> SceneModel:
        path = self.path_for(scene_id)
        if not path.is_file():
            raise SceneStorageError(f"no saved scene with id {scene_id!r}")
        return self._read(path)

    def save(self, scene: SceneModel, overwrite: bool = False) -> SceneModel:
        """Save `scene` (stamping `modified`, and `created` if unset). Returns the saved scene. Refuses to replace an existing file
        unless overwrite=True, and even then only a valid scene file with the SAME scene id."""
        try:
            validate_scene(scene)
        except SceneError as e:
            raise SceneStorageError(f"refusing to save an invalid scene: {e}") from None
        self._check(scene)
        dest = self.path_for(scene.scene_id)
        now = self._now()
        try:
            stamped = replace(scene, created=scene.created or now, modified=now)
            text = json.dumps(scene_to_dict(stamped), indent=2, ensure_ascii=False, allow_nan=False) + "\n"
            if parse_scene_text(text) != stamped:
                raise SceneStorageError("scene does not survive serialisation unchanged")
        except (SceneError, TypeError, ValueError) as e:
            raise SceneStorageError(f"scene cannot be serialised: {e}") from None
        if dest.exists():
            if not overwrite:
                raise SceneStorageError(f"a scene with id {scene.scene_id!r} already exists: refusing to overwrite it")
            try:
                existing = self._read(dest)
            except SceneStorageError as e:
                raise SceneStorageError(f"existing file {dest.name} is not a valid scene ({e}): refusing to overwrite it") from None
            if existing.scene_id != scene.scene_id:
                raise SceneStorageError(f"existing file {dest.name} holds a different scene: refusing to overwrite it")
        self.directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=self.directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            if parse_scene_text(Path(tmp).read_text(encoding="utf-8")) != stamped:      # what is on disk must be what we mean to publish
                raise SceneStorageError("temporary file does not match the scene: nothing was saved")
            os.replace(tmp, dest)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return stamped

    def list_scenes(self) -> list[SceneSummary]:
        if not self.directory.is_dir():
            return []
        out = []
        for p in sorted(self.directory.glob("*" + SUFFIX)):
            if p.name.startswith("."):
                continue
            try:
                s = self._read(p)
                out.append(SceneSummary(s.scene_id, s.name, s.modified, len(s.layers), p))
            except SceneStorageError as e:
                out.append(SceneSummary(p.name[:-len(SUFFIX)], None, None, None, p, str(e)))
        return sorted(out, key=lambda x: (x.error is not None, (x.name or "").lower(), x.scene_id))      # invalid files last

    def rename(self, scene_id: str, new_name: str) -> SceneModel:
        """Change the scene's display NAME (its id and file name stay the same)."""
        scene = self.load(scene_id)
        try:
            check_name(new_name, "scene name")
        except ModelError as e:
            raise SceneStorageError(str(e)) from None
        return self.save(scene.rename(new_name), overwrite=True)

    def delete(self, scene_id: str, force: bool = False) -> None:
        """Delete one scene file. Only a valid scene with a matching id is deleted unless force=True (for a corrupt file)."""
        path = self.path_for(scene_id)
        if not path.is_file():
            raise SceneStorageError(f"no saved scene with id {scene_id!r}")
        if not force:
            self._read(path)                                  # refuses to delete something that is not a valid scene of that id
        try:
            path.unlink()
        except OSError as e:
            raise SceneStorageError(f"cannot delete {path.name}: {e}") from None

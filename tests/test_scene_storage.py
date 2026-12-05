"""Scene storage: save/load/list/rename/delete, atomic save, no silent overwrite, migrations, protected folders."""
import copy
import json
import os
from dataclasses import replace
from pathlib import Path

import pytest

from src.engine import BlendMode, compose
from src.models import BaseLayerModel, LayerModel, SceneError, SceneModel, new_scene, scene_to_dict
from src.storage import MIGRATIONS, SUFFIX, SceneStorage, SceneStorageError, migrate, parse_scene_text
from src.storage import scene_storage as SS
from tests.test_scene_models import AQUA, YELLOW, lay, scene

NOW = "2026-12-05T10:00:00Z"
LATER = "2026-12-06T11:30:00Z"


def store(tmp_path, now=NOW):
    return SceneStorage(tmp_path / "scenes", now=lambda: now)


def files(tmp_path):
    d = tmp_path / "scenes"
    return sorted(p.name for p in d.iterdir()) if d.exists() else []


# ------------------------------------------------------------------ save / load round trip
def test_save_and_load_round_trip_preserves_everything_and_order(tmp_path):
    st = store(tmp_path)
    saved = st.save(scene())
    assert saved.created == NOW and saved.modified == NOW
    loaded = st.load("demo")
    assert loaded == saved and [l.layer_id for l in loaded.layers] == ["tint", "glow"]
    assert loaded.base.color(45) == AQUA and loaded.base.color(46) == YELLOW and loaded.get_layer("glow").palette == scene().get_layer("glow").palette
    assert files(tmp_path) == ["demo.scene.json"]                         # no temp files left behind
    assert compose(loaded.to_stack()) == compose(scene().to_stack())      # the compositor sees the same result after a reload


def test_layer_order_survives_every_permutation(tmp_path):
    st = store(tmp_path)
    s = scene().add_layer(lay("c", "#00FF00")).add_layer(lay("d", "#FF0000"))
    for i, ids in enumerate((["tint", "glow", "c", "d"], ["d", "c", "glow", "tint"], ["glow", "d", "tint", "c"])):
        cur = s
        for pos, lid in enumerate(ids):
            cur = cur.move_layer(lid, pos)
        assert [l.layer_id for l in cur.layers] == ids
        sid = replace(cur, scene_id=f"order{i}")
        st.save(sid)
        assert [l.layer_id for l in st.load(f"order{i}").layers] == ids


def test_saved_file_is_readable_utf8_json_with_schema_version(tmp_path):
    st = store(tmp_path)
    st.save(replace(scene(), name="Café ☕"))
    raw = (tmp_path / "scenes" / "demo.scene.json").read_text(encoding="utf-8")
    d = json.loads(raw)
    assert d["schema_version"] == 1 and d["name"] == "Café ☕" and raw.endswith("\n") and "\r" not in raw
    assert st.load("demo").name == "Café ☕"


def test_save_does_not_change_the_callers_scene_and_stamps_modified(tmp_path):
    s = scene()
    st = store(tmp_path)
    a = st.save(s)
    assert s.created is None and s.modified is None
    st2 = SceneStorage(tmp_path / "scenes", now=lambda: LATER)
    b = st2.save(a, overwrite=True)
    assert b.created == NOW and b.modified == LATER


# ------------------------------------------------------------------ never silently overwrite
def test_saving_an_existing_id_is_refused_unless_overwrite_is_explicit(tmp_path):
    st = store(tmp_path)
    st.save(scene())
    before = (tmp_path / "scenes" / "demo.scene.json").read_bytes()
    other = replace(scene(), name="Different scene, same id")
    with pytest.raises(SceneStorageError, match="already exists"):
        st.save(other)
    assert (tmp_path / "scenes" / "demo.scene.json").read_bytes() == before
    st.save(other, overwrite=True)
    assert st.load("demo").name == "Different scene, same id"


def test_overwrite_refuses_an_unrelated_or_corrupt_file_at_the_destination(tmp_path):
    st = store(tmp_path)
    st.save(scene())
    d = tmp_path / "scenes"
    dest = d / "demo.scene.json"
    # a file named demo but holding a DIFFERENT scene id
    other = json.loads(dest.read_text()); other["scene_id"] = "unrelated"
    dest.write_text(json.dumps(other))
    snap = dest.read_bytes()
    with pytest.raises(SceneStorageError, match="refusing to overwrite"):
        st.save(scene(), overwrite=True)
    # a corrupt file
    dest.write_text("{ not json")
    snap2 = dest.read_bytes()
    with pytest.raises(SceneStorageError, match="refusing to overwrite"):
        st.save(scene(), overwrite=True)
    assert dest.read_bytes() == snap2 and snap != snap2


def test_saving_one_scene_never_touches_another(tmp_path):
    st = store(tmp_path)
    st.save(replace(scene(), scene_id="one"))
    before = (tmp_path / "scenes" / "one.scene.json").read_bytes()
    st.save(replace(scene(), scene_id="two", name="Two"))
    assert (tmp_path / "scenes" / "one.scene.json").read_bytes() == before and files(tmp_path) == ["one.scene.json", "two.scene.json"]


# ------------------------------------------------------------------ atomic save behaviour
def test_failure_when_replacing_leaves_the_original_untouched_and_no_temp_file(tmp_path, monkeypatch):
    st = store(tmp_path)
    st.save(scene())
    dest = tmp_path / "scenes" / "demo.scene.json"
    before = dest.read_bytes()
    def boom(src, dst): raise OSError("disk exploded")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError, match="exploded"):
        st.save(replace(scene(), name="New name"), overwrite=True)
    assert dest.read_bytes() == before and files(tmp_path) == ["demo.scene.json"]


def test_failure_while_writing_the_temp_file_leaves_nothing_behind(tmp_path, monkeypatch):
    st = store(tmp_path)
    def boom(fd): raise OSError("fsync failed")
    monkeypatch.setattr(os, "fsync", boom)
    with pytest.raises(OSError, match="fsync"):
        st.save(scene())
    assert files(tmp_path) == []                                           # no half-written file, no temp file


def test_serialisation_failure_writes_nothing(tmp_path, monkeypatch):
    st = store(tmp_path)
    st.save(scene())
    dest = tmp_path / "scenes" / "demo.scene.json"
    before = dest.read_bytes()
    s = scene()                                                            # built BEFORE the patch (construction also serialises)
    monkeypatch.setattr(SS.json, "dumps", lambda *a, **k: (_ for _ in ()).throw(TypeError("cannot serialise")))
    with pytest.raises(SceneStorageError, match="serialised"):
        st.save(s, overwrite=True)
    assert dest.read_bytes() == before and files(tmp_path) == ["demo.scene.json"]


def test_temp_file_is_validated_before_it_replaces_the_destination(tmp_path, monkeypatch):
    st = store(tmp_path)
    st.save(scene())
    dest = tmp_path / "scenes" / "demo.scene.json"
    before = dest.read_bytes()
    real_write = os.fdopen
    def corrupting(fd, *a, **k):
        f = real_write(fd, *a, **k)
        orig = f.write
        f.write = lambda t: orig(t[:-5])                                   # simulate a truncated write
        return f
    monkeypatch.setattr(os, "fdopen", corrupting)
    with pytest.raises(SceneStorageError):
        st.save(replace(scene(), name="Truncated"), overwrite=True)
    assert dest.read_bytes() == before and files(tmp_path) == ["demo.scene.json"]


def test_an_invalid_scene_object_is_refused_before_anything_is_written(tmp_path):
    forged = copy.deepcopy(scene())
    object.__setattr__(forged.layers[0], "opacity", 5.0)
    with pytest.raises(SceneStorageError, match="invalid scene"):
        store(tmp_path).save(forged)
    assert files(tmp_path) == []
    with pytest.raises(SceneStorageError):
        store(tmp_path).save("not a scene")


# ------------------------------------------------------------------ loading bad files
def put(tmp_path, name, text):
    d = tmp_path / "scenes"
    d.mkdir(exist_ok=True)
    (d / name).write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


def test_invalid_json_and_non_utf8_are_rejected_clearly(tmp_path):
    st = store(tmp_path)
    put(tmp_path, "bad.scene.json", "{ nope")
    with pytest.raises(SceneStorageError, match="not valid JSON"):
        st.load("bad")
    put(tmp_path, "bin.scene.json", b"\xff\xfe\x00")
    with pytest.raises(SceneStorageError, match="UTF-8"):
        st.load("bin")
    put(tmp_path, "arr.scene.json", "[1, 2]")
    with pytest.raises(SceneStorageError, match="JSON object"):
        st.load("arr")
    with pytest.raises(SceneStorageError, match="no saved scene"):
        st.load("missing")


def test_unsupported_schema_versions_are_rejected(tmp_path):
    st = store(tmp_path)
    d = scene_to_dict(scene())
    for v, needle in ((2, "newer than this build"), (99, "newer than this build"), (0, "schema_version"), ("1", "schema_version"), (None, "schema_version")):
        d["schema_version"] = v
        put(tmp_path, "demo.scene.json", json.dumps(d))
        with pytest.raises(SceneStorageError, match=needle):
            st.load("demo")
    d.pop("schema_version")
    put(tmp_path, "demo.scene.json", json.dumps(d))
    with pytest.raises(SceneStorageError, match="schema_version"):
        st.load("demo")


@pytest.mark.parametrize("mutate,needle", [
    (lambda d: d["layers"][0].__setitem__("opacity", 3), "opacity"), (lambda d: d["layers"][0].__setitem__("blend_mode", "burn"), "blend mode"),
    (lambda d: d["layers"][0].__setitem__("effect_type", "plasma"), "unsupported effect type"),
    (lambda d: d["layers"][0].__setitem__("mask", [128]), "mask"), (lambda d: d["layers"].append(copy.deepcopy(d["layers"][0])), "duplicate layer ids"),
    (lambda d: d["base_layer"]["colors"].__setitem__("3", "#GG0000"), "hex string"), (lambda d: d.pop("name"), "missing required"),
])
def test_invalid_content_is_rejected_when_loading(tmp_path, mutate, needle):
    d = scene_to_dict(scene())
    mutate(d)
    put(tmp_path, "demo.scene.json", json.dumps(d))
    with pytest.raises(SceneStorageError, match=needle):
        store(tmp_path).load("demo")


def test_file_name_and_scene_id_must_match(tmp_path):
    put(tmp_path, "other.scene.json", json.dumps(scene_to_dict(scene())))         # holds id 'demo'
    with pytest.raises(SceneStorageError, match="must match"):
        store(tmp_path).load("other")


def test_oversized_file_is_refused(tmp_path, monkeypatch):
    st = store(tmp_path)
    st.save(scene())
    monkeypatch.setattr(SS, "MAX_FILE_BYTES", 10)
    with pytest.raises(SceneStorageError, match="larger than"):
        st.load("demo")


def test_scene_ids_cannot_escape_the_directory(tmp_path):
    st = store(tmp_path)
    for bad in ("../x", "a/b", "..", "", "a.b", "C:\\x"):
        with pytest.raises(SceneStorageError):
            st.load(bad)
        with pytest.raises(SceneStorageError):
            st.delete(bad)
    with pytest.raises(SceneError):
        new_scene("n", 4, scene_id="../x")
    assert files(tmp_path) == []


# ------------------------------------------------------------------ list / rename / delete
def test_list_scenes_sorted_and_reports_invalid_files_instead_of_hiding_them(tmp_path):
    st = store(tmp_path)
    assert st.list_scenes() == []
    st.save(replace(scene(), scene_id="b1", name="beta"))
    st.save(replace(scene(), scene_id="a1", name="Alpha"))
    put(tmp_path, "broken.scene.json", "{")
    put(tmp_path, "notes.txt", "ignore me")
    put(tmp_path, ".tmp-xyz.scene.json", "ignored temp")
    out = st.list_scenes()
    assert [(s.scene_id, s.name, s.error is None) for s in out] == [("a1", "Alpha", True), ("b1", "beta", True), ("broken", None, False)]
    assert out[0].layer_count == 2 and out[0].modified == NOW and "not valid JSON" in out[2].error


def test_rename_changes_the_name_only(tmp_path):
    st = store(tmp_path)
    st.save(scene())
    r = SceneStorage(tmp_path / "scenes", now=lambda: LATER).rename("demo", "Renamed!")
    assert r.name == "Renamed!" and r.scene_id == "demo" and r.created == NOW and r.modified == LATER
    assert files(tmp_path) == ["demo.scene.json"] and st.load("demo").layers == scene().layers
    for bad in ("", "  ", "x" * 101):
        with pytest.raises(SceneStorageError):
            st.rename("demo", bad)
    with pytest.raises(SceneStorageError, match="no saved scene"):
        st.rename("ghost", "x")
    assert st.load("demo").name == "Renamed!"


def test_delete_removes_only_the_named_valid_scene(tmp_path):
    st = store(tmp_path)
    st.save(replace(scene(), scene_id="keep"))
    st.save(replace(scene(), scene_id="gone"))
    st.delete("gone")
    assert files(tmp_path) == ["keep.scene.json"] and not st.exists("gone") and st.exists("keep")
    with pytest.raises(SceneStorageError, match="no saved scene"):
        st.delete("gone")
    put(tmp_path, "corrupt.scene.json", "{")
    with pytest.raises(SceneStorageError):
        st.delete("corrupt")                                               # not a valid scene: refused without force
    assert (tmp_path / "scenes" / "corrupt.scene.json").exists()
    st.delete("corrupt", force=True)
    assert files(tmp_path) == ["keep.scene.json"]


# ------------------------------------------------------------------ migrations
def test_current_version_needs_no_migration_and_input_is_never_mutated():
    d = scene_to_dict(scene())
    snap = copy.deepcopy(d)
    assert migrate(d) == d and d == snap and MIGRATIONS == {}


def test_migration_chain_runs_in_order_and_is_validated():
    calls = []
    def v1_to_v2(d):
        calls.append(1); d = dict(d); d["renamed"] = d.pop("old"); return d
    def v2_to_v3(d):
        calls.append(2); d = dict(d); d["extra"] = 3; return d
    out = migrate({"schema_version": 1, "old": "x"}, current=3, migrations={1: v1_to_v2, 2: v2_to_v3})
    assert calls == [1, 2] and out == {"schema_version": 3, "renamed": "x", "extra": 3}
    assert migrate({"schema_version": 2, "old": "y"}, current=3, migrations={2: v2_to_v3})["schema_version"] == 3
    with pytest.raises(SceneError, match="no migration from schema version 1"):
        migrate({"schema_version": 1}, current=3, migrations={2: v2_to_v3})
    with pytest.raises(SceneError, match="did not return an object"):
        migrate({"schema_version": 1}, current=2, migrations={1: lambda d: None})
    with pytest.raises(SceneError, match="newer"):
        migrate({"schema_version": 5}, current=3, migrations={})
    for bad in (None, [], {"schema_version": True}, {"schema_version": 0}, {}):
        with pytest.raises(SceneError):
            migrate(bad)


def test_parse_scene_text_applies_registered_migrations(monkeypatch):
    # simulate an old-format file: schema 1 is current, so a fake older step is only reachable by lowering `current` -> covered above
    assert parse_scene_text(json.dumps(scene_to_dict(scene()))) == scene()


# ------------------------------------------------------------------ protected folders and no hardware access
def test_scenes_cannot_be_stored_in_the_evidence_folders(tmp_path):
    for name in ("backups", "captures", "Backups"):
        with pytest.raises(SceneStorageError, match="protected"):
            SceneStorage(tmp_path / name)
        with pytest.raises(SceneStorageError, match="protected"):
            SceneStorage(tmp_path / name / "sub")


def test_storage_operations_only_touch_their_own_directory(tmp_path):
    bk = tmp_path / "hardware"
    bk.mkdir()
    sentinel = bk / "rgb_backup_x.json"
    sentinel.write_text("{}")
    st = store(tmp_path)
    st.save(scene()); st.rename("demo", "n"); st.list_scenes(); st.delete("demo")
    assert sorted(p.name for p in bk.iterdir()) == ["rgb_backup_x.json"] and sentinel.read_text() == "{}"


def test_the_real_evidence_files_are_untouched_by_the_scene_tests():
    root = Path(__file__).resolve().parent.parent
    import hashlib
    real = root / "backups" / "rgb_backup_20261205_090749.json"
    if real.exists():
        assert hashlib.sha256(real.read_bytes()).hexdigest() == "2da2b3de2122f900859ff098c2c258ede45173d06b1e95e501475e7978a1575f"
    assert not list((root / "backups").glob("*.scene.json")) and not list((root / "captures").glob("*.scene.json"))


# ---------------------------------------------------------------- default location
def test_default_dir_windows_uses_localappdata():
    from pathlib import Path
    from src.storage import default_scenes_dir
    p = default_scenes_dir({"LOCALAPPDATA": r"C:\X\Local"}, "win32", Path("H"))
    assert p == Path(r"C:\X\Local") / "LayerLight" / "scenes"


def test_default_dir_windows_fallback_macos_linux():
    from pathlib import Path
    from src.storage import default_scenes_dir
    h = Path("/home/u")
    assert default_scenes_dir({}, "win32", h) == h / "AppData" / "Local" / "LayerLight" / "scenes"
    assert default_scenes_dir({}, "darwin", h) == h / "Library" / "Application Support" / "LayerLight" / "scenes"
    assert default_scenes_dir({}, "linux", h) == h / ".local" / "share" / "LayerLight" / "scenes"
    x = Path(__file__).resolve().parent            # any absolute path works on every OS
    assert default_scenes_dir({"XDG_DATA_HOME": str(x)}, "linux", h) == x / "LayerLight" / "scenes"


def test_default_storage_creates_folder_and_is_outside_repo(tmp_path, monkeypatch):
    from src.storage import SceneStorage
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: tmp_path))
    st = SceneStorage()
    assert st.directory.is_dir() and st.directory.name == "scenes" and st.directory.parent.name == "LayerLight"
    assert st.list_scenes() == []


def test_explicit_directory_is_not_created_until_save(tmp_path):
    from src.storage import SceneStorage
    d = tmp_path / "custom"
    st = SceneStorage(d)
    assert st.directory == d and not d.exists()

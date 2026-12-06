"""GUI Step 1: widgets, run headless (offscreen). Needs PySide6 (installed in the project's .venv only); skipped otherwise.
Offline: no HID, no packets. Dialogs are replaced by a scripted stub so nothing blocks."""
import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt                       # noqa: E402
from PySide6.QtTest import QTest                            # noqa: E402
from PySide6.QtWidgets import QApplication                  # noqa: E402

from gui import theme                                       # noqa: E402
from gui.app import build_session                           # noqa: E402
from gui.key_info import describe_selection                # noqa: E402
from gui.keyboard_widget import KeyboardWidget              # noqa: E402
from gui.main_window import MainWindow                      # noqa: E402
from src.app import BASE_LAYER                              # noqa: E402
from src.engine import BlendMode                            # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


class StubDialogs:
    def __init__(self, confirm=True, text=None, unsaved="discard"):
        self.confirm_answer, self.text_answer, self.unsaved_answer = confirm, text, unsaved
        self.errors, self.asked = [], []

    def confirm(self, title, text):
        self.asked.append(("confirm", text))
        return self.confirm_answer

    def ask_text(self, title, label, default=""):
        self.asked.append(("text", default))
        return self.text_answer

    def ask_unsaved(self, text):
        self.asked.append(("unsaved", text))
        return self.unsaved_answer

    def error(self, text):
        self.errors.append(text)


@pytest.fixture
def win(qapp, tmp_path):
    d = StubDialogs()
    w = MainWindow(build_session(tmp_path), dialogs=d)
    w.resize(1500, 800)
    w.d = d
    yield w
    w.session._listeners.clear()
    w.close()


def kbd(win, w, h):
    """A standalone KeyboardWidget of an exact size (inside the window a splitter layout owns the size)."""
    k = KeyboardWidget(win.session, win.preview)
    win.session.subscribe(k.refresh)
    k.resize(w, h)
    return k


def center(widget, key):
    return widget.key_rect(key).center().toPoint()


def click(kb, key, mods=Qt.NoModifier):
    QTest.mouseClick(kb, Qt.LeftButton, mods, center(kb, key))


# ------------------------------------------------------------------ rendering
def test_window_starts_with_an_empty_software_scene_and_no_selection(win):
    assert win.session.scene.led_count == 128 and win.session.selection == () and not win.session.can_undo
    assert "nothing is sent" in win.statusBar().currentMessage()
    assert "Untitled scene" in win.windowTitle()


def test_keyboard_draws_every_key_and_the_knob_inside_the_widget(win):
    kb = kbd(win, 1000, 430)
    assert len(kb.layout_.keys) == 81 and [e.element_id for e in kb.layout_.elements] == ["knob"]
    for k in kb.layout_.keys:
        r = kb.key_rect(k.key_id)
        assert r.left() >= 0 and r.top() >= 0 and r.right() <= kb.width() and r.bottom() <= kb.height() and r.width() > 0
    img = kb.grab().toImage()
    assert img.width() == 1000 and img.height() == 430


def test_mapped_keys_show_preview_colours_and_unmapped_keys_are_dim_and_dashed(win):
    kb = kbd(win, 1000, 430)
    win.session.set_selection(["Esc", "A"])
    win.session.apply_color((0, 255, 170))
    win.session.clear_selection()
    img = kb.grab().toImage()

    def sample(key):
        r = kb.key_rect(key)
        return img.pixelColor(int(r.left() + 0.12 * r.width()), int(r.center().y())).getRgb()[:3]
    assert sample("A") == (0, 255, 170) and sample("Esc") == (0, 255, 170)
    assert sample("Q") == (0, 0, 0)                                        # mapped, black: shown as black, solid
    unmapped = tuple(int(theme.UNMAPPED_FILL[i:i + 2], 16) for i in (1, 3, 5))
    for k in ("Tab", "Z", "Space", "F1"):
        assert sample(k) == unmapped
    assert kb.displayed_color("Tab") is None and kb.displayed_color("a") == (0, 255, 170)


def test_tooltips_state_mapping_and_confidence(win):
    kb = win.keyboard
    assert "physically confirmed (user-reported)" in kb.tooltip_for("A") and "offset 135" in kb.tooltip_for("A")
    assert "capture-supported, not physically confirmed" in kb.tooltip_for("Q")
    assert "No RGB mapping" in kb.tooltip_for("Tab")


def test_keyboard_scales_with_the_window_and_keeps_proportions(win):
    kb = kbd(win, 700, 350)
    a, ra = kb.transform(), kb.key_rect("Enter")
    kb.resize(1400, 700)
    b, rb = kb.transform(), kb.key_rect("Enter")
    assert abs(b.scale / a.scale - 2) < 0.15 and abs(rb.width() / ra.width() - 2) < 0.2
    assert abs(ra.width() / ra.height() - rb.width() / rb.height()) < 0.05
    kb.resize(1800, 300)                                                      # wide and short: limited by height, not stretched
    r = kb.key_rect("A")
    assert abs(r.width() - r.height()) < 1.5
    img = kb.grab().toImage()
    assert img.width() == 1800


# ------------------------------------------------------------------ selection
def test_click_selects_one_key_and_ctrl_click_builds_a_multi_selection(win):
    kb = win.keyboard
    kb.resize(1000, 430)
    click(kb, "A")
    assert win.session.selection == ("A",)
    click(kb, "S", Qt.ControlModifier)
    click(kb, "Q", Qt.ControlModifier)
    assert win.session.selection == ("Q", "A", "S")
    click(kb, "A", Qt.ControlModifier)
    assert win.session.selection == ("Q", "S")
    click(kb, "D")
    assert win.session.selection == ("D",)
    click(kb, "Z", Qt.ShiftModifier)
    assert win.session.selection == ("D", "Z")                                # shift also adds (equivalent interaction)


def test_clicking_empty_space_clears_and_the_knob_is_not_selectable(win):
    kb = win.keyboard
    kb.resize(1000, 430)
    click(kb, "A")
    knob = kb.layout_.elements[0]
    t = kb.transform()
    px, py = t.to_px(knob.x + knob.width / 2, knob.y + knob.height / 2)
    assert kb.key_at(px, py) is None
    QTest.mouseClick(kb, Qt.LeftButton, Qt.ControlModifier, QPoint(int(px), int(py)))
    assert win.session.selection == ("A",)                                    # ctrl-click on the knob changes nothing
    QTest.mouseClick(kb, Qt.LeftButton, Qt.NoModifier, QPoint(3, 3))
    assert win.session.selection == ()


def test_unmapped_key_can_be_selected_but_the_info_and_picker_say_it_is_not_editable(win):
    click(win.keyboard, "Tab")
    title, detail = describe_selection(win.session, {})
    assert title == "Tab" and "No RGB mapping" in detail
    assert not win.picker.apply_btn.isEnabled()


def test_select_all_mapped_and_clear_selection_actions(win):
    win.toolbar.act_all.trigger()
    assert len(win.session.selection) == 16 and win.session.selected_unmapped == ()
    assert win.toolbar.act_clear.isEnabled()
    win.toolbar.act_clear.trigger()
    assert win.session.selection == () and not win.toolbar.act_clear.isEnabled()


def test_selection_info_text(win):
    s = win.session
    assert describe_selection(s, {})[0] == "No key selected"
    s.set_selection(["A"])
    assert "LED 45" in describe_selection(s, {"A": (1, 2, 3)})[1] and "#010203" in describe_selection(s, {"A": (1, 2, 3)})[1]
    s.set_selection(["A", "S", "Z"])
    t, d = describe_selection(s, {})
    assert t == "3 keys selected" and "2 editable" in d and "1 without RGB mapping" in d


# ------------------------------------------------------------------ colour picker + live preview
def test_picker_applies_hex_to_all_selected_mapped_keys_as_one_undo_and_preview_updates_immediately(win):
    kb, p = win.keyboard, win.picker
    kb.resize(1000, 430)
    for k in ("Esc", "A", "S", "Z"):
        click(kb, k, Qt.ControlModifier)
    p.hex.setText("")
    QTest.keyClicks(p.hex, "#00FFAA")
    assert p.current_color() == (0, 255, 170) and not p.error.text() and p.apply_btn.isEnabled()
    assert [sp.value() for sp in p.spins] == [0, 255, 170]
    assert kb.displayed_color("A") == (0, 0, 0)
    p.apply_btn.click()
    assert kb.displayed_color("A") == (0, 255, 170) and kb.displayed_color("S") == (0, 255, 170) and kb.displayed_color("Esc") == (0, 255, 170)
    assert kb.displayed_color("Z") is None and kb.displayed_color("D") == (0, 0, 0)
    assert len(win.session._undo) == 1 and "skipped" in win.statusBar().currentMessage()
    win.toolbar.act_undo.trigger()
    assert kb.displayed_color("A") == (0, 0, 0) and not win.toolbar.act_undo.isEnabled() and win.toolbar.act_redo.isEnabled()
    win.toolbar.act_redo.trigger()
    assert kb.displayed_color("A") == (0, 255, 170)


def test_picker_rgb_spinboxes_and_rgb_text(win):
    p = win.picker
    win.session.set_selection(["A"])
    p.spins[0].setValue(10), p.spins[1].setValue(20), p.spins[2].setValue(30)
    assert p.current_color() == (10, 20, 30) and p.hex.text() == "#0A141E"
    p.hex.setText("")
    QTest.keyClicks(p.hex, "255, 0, 128")
    assert p.current_color() == (255, 0, 128) and [sp.value() for sp in p.spins] == [255, 0, 128]
    QTest.keyClick(p.hex, Qt.Key_Return)                                        # Enter applies
    assert win.keyboard.displayed_color("A") == (255, 0, 128)


@pytest.mark.parametrize("bad", ["#GGGGGG", "#12", "256, 0, 0", "red", "#1234567", "1,2"])
def test_picker_rejects_invalid_input_and_applies_nothing(win, bad):
    p = win.picker
    win.session.set_selection(["A"])
    p.hex.setText("")
    QTest.keyClicks(p.hex, bad)
    assert p.error.text() and not p.apply_btn.isEnabled() and p.hex.property("invalid") is True
    assert p.apply() is False
    QTest.keyClick(p.hex, Qt.Key_Return)
    assert not win.session.can_undo and win.session.scene.base.colors == ()


def test_picker_recovers_after_an_invalid_entry_and_needs_a_mapped_selection(win):
    p = win.picker
    assert not p.apply_btn.isEnabled()                                          # nothing selected
    win.session.set_selection(["Z"])
    assert not p.apply_btn.isEnabled()                                          # only an unmapped key
    win.session.set_selection(["A"])
    assert p.apply_btn.isEnabled()
    p.hex.setText("")
    QTest.keyClicks(p.hex, "#ZZ")
    assert not p.apply_btn.isEnabled()
    p.hex.setText("#112233")
    p._on_text("#112233")
    assert p.apply_btn.isEnabled() and not p.error.text()


# ------------------------------------------------------------------ layer panel
def test_layer_panel_lists_base_and_effect_layers_top_first(win):
    s, lp = win.session, win.layers
    s.add_static_layer((1, 1, 1), use_selection=False)
    s.add_static_layer((2, 2, 2), use_selection=False)
    ids = [lp.list.item(i).data(Qt.UserRole) for i in range(lp.list.count())]
    assert ids == ["layer-2", "layer-1", BASE_LAYER] and s.selected_layer == "layer-2"
    s.select_layer(BASE_LAYER)
    assert lp.list.currentItem().data(Qt.UserRole) == BASE_LAYER
    assert not lp.opacity.isEnabled() and not lp.blend.isEnabled() and not lp.remove.isEnabled() and not lp.up.isEnabled()


def test_layer_panel_enable_disable_ordering_and_selection(win):
    s, lp = win.session, win.layers
    s.add_static_layer((1, 1, 1), use_selection=False)
    s.add_static_layer((2, 2, 2), use_selection=False)
    lp.list.setCurrentRow(1)                                                    # layer-1 (the lower effect layer)
    assert s.selected_layer == "layer-1" and lp.up.isEnabled() and not lp.down.isEnabled()
    lp.up.click()
    assert [l.layer_id for l in s.scene.layers] == ["layer-2", "layer-1"]
    item = lp.list.item(0)
    assert item.data(Qt.UserRole) == "layer-1"
    item.setCheckState(Qt.Unchecked)
    assert not s.scene.get_layer("layer-1").enabled
    s.undo()
    assert s.scene.get_layer("layer-1").enabled and lp.list.item(0).checkState() == Qt.Checked
    base_item = lp.list.item(lp.list.count() - 1)
    assert not (base_item.flags() & Qt.ItemIsUserCheckable)                     # the base layer cannot be disabled
    lp.remove.click()
    assert [l.layer_id for l in s.scene.layers] == ["layer-2"]


def test_opacity_is_disabled_for_replace_and_enabled_otherwise(win):
    s, lp = win.session, win.layers
    s.add_static_layer((1, 1, 1), use_selection=False)
    assert lp.opacity.isEnabled() and lp.blend.currentData() == "alpha"
    lp.blend.setCurrentIndex(lp.blend.findData(BlendMode.REPLACE.value))
    lp.blend.activated.emit(lp.blend.currentIndex())
    assert s.scene.get_layer("layer-1").blend_mode is BlendMode.REPLACE
    assert not lp.opacity.isEnabled() and "Replace ignores opacity" in lp.note.text()
    lp.blend.setCurrentIndex(lp.blend.findData(BlendMode.ADDITIVE.value))
    lp.blend.activated.emit(lp.blend.currentIndex())
    assert lp.opacity.isEnabled()
    lp.opacity.setValue(40)
    assert s.scene.get_layer("layer-1").opacity == 0.4


def test_layer_changes_update_the_preview_and_undo_keeps_the_configuration(win):
    s, kb = win.session, win.keyboard
    s.set_selection(["A"])
    s.apply_color((0, 0, 100))
    s.add_static_layer((100, 0, 0))
    assert kb.displayed_color("A") == (100, 0, 0)
    win.layers.list.item(0).setCheckState(Qt.Unchecked)
    assert kb.displayed_color("A") == (0, 0, 100)
    win.toolbar.mode.setCurrentIndex(win.toolbar.mode.findData("base"))
    win.toolbar.mode.activated.emit(win.toolbar.mode.currentIndex())
    s.undo()
    assert kb.displayed_color("A") == (0, 0, 100)                                # base-only preview
    win.toolbar.mode.setCurrentIndex(win.toolbar.mode.findData("composite"))
    win.toolbar.mode.activated.emit(win.toolbar.mode.currentIndex())
    assert kb.displayed_color("A") == (100, 0, 0)
    assert s.scene.get_layer("layer-1").enabled and s.scene.get_layer("layer-1").mask == (45,)


# ------------------------------------------------------------------ scenes: save / load / rename / delete / new
def test_scene_workflow_save_list_load_rename_delete(win):
    s, sp, d = win.session, win.scenes, win.d
    s.set_selection(["A", "S"])
    s.apply_color((0, 255, 170))
    s.rename("First")
    assert win.windowTitle().startswith("First*")
    assert win.save() is True and not win.windowTitle().startswith("First*")
    assert sp.list.count() == 1 and sp.list.item(0).text().startswith("First")
    sid = s.scene.scene_id
    s.new_scene("Second")
    s.set_selection(["Esc"])
    s.apply_color((255, 0, 0))
    assert win.save()
    assert sp.list.count() == 2
    sp.list.setCurrentRow([sp.list.item(i).data(Qt.UserRole) for i in range(2)].index(sid))
    sp.open_btn.click()                                                          # open "First" (the stub discards nothing: Second is saved)
    assert s.scene.name == "First" and win.keyboard.displayed_color("A") == (0, 255, 170) and win.keyboard.displayed_color("Esc") == (0, 0, 0)
    d.text_answer = "First renamed"
    sp.rename_btn.click()
    assert s.scene.name == "First renamed" and sid in [x.scene_id for x in s.list_saved()] and not s.is_dirty
    d.confirm_answer = False
    sp.delete_btn.click()
    assert len(s.list_saved()) == 2 and d.asked[-1][0] == "confirm"              # declined: nothing deleted
    d.confirm_answer = True
    sp.delete_btn.click()
    assert [x.scene_id for x in s.list_saved()] != [] and sid not in [x.scene_id for x in s.list_saved()]


def test_unsaved_changes_prompt_save_discard_cancel(win):
    s, sp, d = win.session, win.scenes, win.d
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    first = s.scene.scene_id
    d.unsaved_answer = "cancel"
    sp.new_btn.click()
    assert s.scene.scene_id == first and d.asked[-1][0] == "unsaved"
    d.unsaved_answer = "discard"
    sp.new_btn.click()
    assert s.scene.scene_id != first and s.list_saved() == []                    # discarded: never saved
    s.set_selection(["A"])
    s.apply_color((1, 2, 3))
    second = s.scene.scene_id
    d.unsaved_answer = "save"
    sp.new_btn.click()
    assert s.scene.scene_id != second and [x.scene_id for x in s.list_saved()] == [second]


def test_untouched_new_scene_does_not_prompt(win):
    win.d.asked.clear()
    win.scenes.new_btn.click()
    assert win.d.asked == []


def test_rename_via_toolbar_is_undoable_and_invalid_names_are_rejected(win):
    tb, s = win.toolbar, win.session
    tb.name.setText("Bright")
    tb.name.editingFinished.emit()
    assert s.scene.name == "Bright" and s.undo_label == "Rename scene"
    tb.name.setText("   ")
    tb.name.editingFinished.emit()
    assert s.scene.name == "Bright" and tb.name.text() == "Bright"
    s.undo()
    assert s.scene.name == "Untitled scene"


def test_save_errors_are_reported_not_raised(win):
    win.session.scene = win.session.scene.__class__(**{**win.session.scene.__dict__, "device_layout": "no_such_kb"})
    assert win.save() is False and "unknown device profile" in win.d.errors[-1]


def test_unreadable_scene_files_are_listed_and_cannot_be_opened_or_renamed(win, tmp_path):
    (tmp_path / "broken.scene.json").write_text("{", encoding="utf-8")
    sp = win.scenes
    sp.refresh()
    assert sp.list.count() == 1 and "unreadable" in sp.list.item(0).text()
    sp.list.setCurrentRow(0)
    assert not sp.open_btn.isEnabled() and not sp.rename_btn.isEnabled() and sp.delete_btn.isEnabled()


def test_close_asks_about_unsaved_changes(win):
    win.session.set_selection(["A"])
    win.session.apply_color((1, 2, 3))
    win.d.unsaved_answer = "cancel"
    assert win.confirm_discard() is False
    win.d.unsaved_answer = "discard"
    assert win.confirm_discard() is True


# ------------------------------------------------------------------ separation and safety
def _imported_names(path):
    names = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            names |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            names.add(("." * n.level) + (n.module or ""))
            names |= {("." * n.level) + (n.module or "") + "." + a.name for a in n.names}
    return names


def test_gui_does_not_import_hardware_protocol_recovery_or_controller_code():
    forbidden = ("hid", "hid_device", "hid_enumerate", "protocol", "recovery", "controller", "rgb_buffer", "live_stage", "dry_run", "usb")
    for f in (ROOT / "gui").glob("*.py"):
        for name in _imported_names(f):
            parts = {p for p in name.replace("src.", "src ").split(".") if p}
            assert not (parts & set(forbidden)), (f.name, name)
            assert not name.startswith(("hid", "src.hid", "src.protocol", "src.recovery", "src.controller")), (f.name, name)


def test_engine_models_storage_devices_and_app_do_not_import_the_gui_or_qt():
    for d in ("engine", "models", "storage", "devices", "app"):
        for f in (ROOT / "src" / d).glob("*.py"):
            for name in _imported_names(f):
                assert "gui" not in name.split(".") and "PySide6" not in name, (f.name, name)


def test_gui_logic_lives_in_the_app_layer_not_in_widgets():
    """Widgets display state and call the session; blending, rendering and offsets are not re-implemented in gui/."""
    text = chr(10).join(p.read_text(encoding="utf-8") for p in (ROOT / "gui").glob("*.py"))
    for needle in ("blend_pixel", "compose(", "check_rgb", "offset_for_key", "scene.render(", "with_base_color", "with_color(", "set_key_colors"):
        assert needle not in text, needle


def test_startup_and_preview_touch_no_hardware_in_a_clean_process(tmp_path):
    code = f"""
import os, sys
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
sys.path.insert(0, r'{ROOT}')
sys.modules['hid'] = None                      # any attempt to import the HID library raises ImportError
sys.modules['usb'] = None
from PySide6.QtWidgets import QApplication
app = QApplication([])
from gui.app import build_session
from gui.main_window import MainWindow
w = MainWindow(build_session(r'{tmp_path}'))
w.session.set_selection(['A', 'S']); w.session.apply_color((1, 2, 3)); w.keyboard.grab(); w.session.undo(); w.show(); app.processEvents()
bad = [m for m in sys.modules if m.startswith(('src.hid_device', 'src.recovery', 'src.controller', 'src.rgb_buffer',
                                               'src.live_stage', 'src.hid_enumerate', 'src.dry_run', 'src.key_mapping_live'))]
print('BAD', bad)
"""
    r = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert r.returncode == 0, r.stderr
    assert "BAD []" in r.stdout, r.stdout


def test_startup_creates_no_files_outside_the_given_scene_folder(win, tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    win.session.set_selection(["A"])
    win.session.apply_color((1, 2, 3))
    win.keyboard.grab()
    assert sorted(p.name for p in tmp_path.iterdir()) == before                  # editing and preview write nothing to disk

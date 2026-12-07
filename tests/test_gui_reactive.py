"""GUI Step 2d (and the Step 2c transport-label fix): simulated key presses in the preview. Headless (offscreen); needs PySide6 (project .venv
only), skipped otherwise. Offline: no HID, no packets, no physical keyboard input of any kind (presses are simulated mouse clicks / buttons)."""
import os
import random
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtCore import Qt                                   # noqa: E402
from PySide6.QtTest import QTest                                # noqa: E402
from PySide6.QtWidgets import QApplication                      # noqa: E402

from tests.test_gui_effects import add, hist, qapp, run_frames, win, make_window    # noqa: E402,F401  (fixtures + helpers)

ROOT = Path(__file__).resolve().parent.parent
WHITE = (255, 255, 255)


def click_key(w, key_id, modifiers=Qt.NoModifier):
    QTest.mouseClick(w.keyboard, Qt.LeftButton, modifiers, w.keyboard.key_rect(key_id).center().toPoint())


def colour(w, key_id):
    return w.preview.key_colors(w.session.display_scene)[key_id]


def reactive(w, **cfg):
    lid = add(w, "reactive")
    for k, v in cfg.items():
        w.session.set_layer_param(lid, k, v)
    return lid


# ================================================================== Step 2c correction: the button shows the real playback state
def test_transport_button_says_play_when_nothing_is_animated(win):
    assert win.transport.play.text() == "Play" and win.transport.status.text() == "Idle: no animated layer"
    add(win, "static")
    assert win.transport.play.text() == "Play" and "Idle: no animated layer" in win.transport.status.text()


def test_transport_button_follows_the_actual_state_through_every_change(win):
    s, t = win.session, win.transport
    w = add(win, "wave")
    assert win.driver.running and t.play.text() == "Pause" and t.status.text() == "Playing"
    t.play.click()                                                    # pause
    assert not win.driver.running and t.play.text() == "Play" and t.status.text() == "Paused"
    t.play.click()                                                    # play
    assert win.driver.running and t.play.text() == "Pause"
    s.set_layer_enabled(w, False)                                     # nothing left that moves: idle, so the button offers Play
    assert not win.driver.running and t.play.text() == "Play" and t.status.text() == "Idle: no animated layer"
    s.set_layer_enabled(w, True)
    assert t.play.text() == "Pause"
    s.undo()                                                          # back to disabled
    assert t.play.text() == "Play" and t.status.text() == "Idle: no animated layer"
    s.undo()                                                          # enabled again
    assert t.play.text() == "Pause"
    s.undo()                                                          # the wave layer itself is gone
    assert t.play.text() == "Play" and t.status.text() == "Idle: no animated layer"


def test_clicking_play_while_idle_does_not_turn_the_preview_into_paused(win):
    assert win.transport.play.text() == "Play"
    win.transport.play.click()
    assert win.preview.playing and win.transport.status.text() == "Idle: no animated layer"
    add(win, "wave")
    assert win.driver.running                                         # still playing: the wave starts at once


def test_play_button_after_pausing_an_idle_scene_resumes_playback(win):
    win.preview.pause()
    win.transport.refresh()
    assert win.transport.play.text() == "Play" and win.transport.status.text() == "Paused"
    win.transport.play.click()
    assert win.preview.playing


# ================================================================== simulate-presses toggle
def test_clicks_select_keys_normally_while_the_toggle_is_off(win):
    reactive(win)
    click_key(win, "A")
    assert win.session.selection == ("A",) and len(win.preview.events) == 0 and not win.transport.simulate.isChecked()


def test_clicks_press_keys_instead_of_selecting_while_the_toggle_is_on(win):
    reactive(win)
    win.session.select_key("Esc", False)
    win.transport.simulate.setChecked(True)
    click_key(win, "A")
    assert win.session.selection == ("Esc",)                          # unchanged
    assert len(win.preview.events) == 1 and colour(win, "A") == WHITE
    win.transport.simulate.setChecked(False)
    click_key(win, "S")
    assert win.session.selection == ("S",) and len(win.preview.events) == 1


def test_toggle_state_is_explained_in_the_ui_and_the_extra_row_only_shows_while_on(win):
    win.show()
    assert not win.transport.sim_row.isVisible()
    win.transport.simulate.setChecked(True)
    assert win.transport.sim_row.isVisible() and "preview only" in win.transport.sim_note.text().lower()
    assert "Simulating key presses" in win.statusBar().currentMessage()
    win.transport.simulate.setChecked(False)
    assert not win.transport.sim_row.isVisible() and "nothing is sent" in win.statusBar().currentMessage()


def test_pressing_an_unmapped_key_says_why_and_records_nothing(win):
    reactive(win)
    win.transport.simulate.setChecked(True)
    click_key(win, "Tab")                                             # visible but has no RGB mapping
    assert len(win.preview.events) == 0 and "no RGB mapping" in win.statusBar().currentMessage()
    assert not win.driver.running


def test_pressing_without_an_enabled_reactive_layer_says_what_is_needed(win):
    add(win, "static")
    win.transport.simulate.setChecked(True)
    click_key(win, "A")
    assert len(win.preview.events) == 0 and "Key press flash" in win.statusBar().currentMessage()
    assert not win.driver.running


# ================================================================== timer lifecycle for presses
def test_a_press_is_accepted_with_the_timer_stopped_starts_it_and_the_last_expiry_stops_it(win):
    reactive(win, fade_seconds=1.0)
    d = win.driver
    assert not d.running                                              # configured reactive layer, no live events: stopped
    assert d.press("A")                                               # accepted although the timer was not running
    assert len(win.preview.events) == 1 and d.running and colour(win, "A") == WHITE
    assert win.transport.play.text() == "Pause" and win.transport.status.text() == "Playing"
    run_frames(win, 3, 0.25)
    assert d.running and 0 < colour(win, "A")[0] < 255 or colour(win, "A") != WHITE
    run_frames(win, 2, 0.25)                                          # one second in total: the flash is gone
    assert len(win.preview.events) == 0 and not d.running
    assert win.transport.play.text() == "Play" and win.transport.status.text() == "Idle: no animated layer"
    assert d.press("S") and d.running                                 # and it can start again


def test_with_no_live_events_the_timer_stays_stopped_even_with_several_reactive_layers(win):
    reactive(win)
    reactive(win, decay="exponential")
    assert not win.driver.running
    win.driver.step(0.1)
    assert not win.driver.running and len(win.preview.events) == 0


def test_a_press_while_paused_is_recorded_but_the_timer_stays_stopped_until_play(win):
    reactive(win, fade_seconds=1.0)
    win.transport.play.click()                                        # nothing animated: this only makes sure playback is on
    win.preview.pause()
    win.transport.refresh()
    assert win.driver.press("A")
    assert len(win.preview.events) == 1 and not win.driver.running and win.transport.status.text() == "Paused"
    run_frames(win, 4, 0.25)
    assert len(win.preview.events) == 1 and colour(win, "A") == WHITE         # frozen
    win.transport.play.click()
    assert win.driver.running
    run_frames(win, 4, 0.25)
    assert len(win.preview.events) == 0 and not win.driver.running


def test_presses_are_ignored_by_the_driver_when_the_window_is_closing(win):
    reactive(win)
    win.driver.shutdown()
    win.driver.press("A")
    assert not win.driver.running


def test_closing_the_window_with_live_events_stops_the_timer(win):
    reactive(win, fade_seconds=5.0)
    win.driver.press("A")
    assert win.driver.running
    win.close()
    assert not win.driver.running


def test_the_real_timer_ticks_and_expires_a_flash_by_itself(win):
    reactive(win, fade_seconds=0.2)
    win.driver.press("A")
    t0 = time.perf_counter()
    while win.driver.running and time.perf_counter() - t0 < 3:
        QApplication.processEvents()
    assert not win.driver.running and len(win.preview.events) == 0 and win.driver.ticks >= 2


# ================================================================== several presses, simulated bursts
def test_press_selected_keys_presses_every_mapped_selected_key_at_once(win):
    reactive(win)
    win.transport.simulate.setChecked(True)
    win.transport.press_selected.click()
    assert "Select one or more keys" in win.statusBar().currentMessage() and len(win.preview.events) == 0
    win.session.set_selection(["Esc", "A", "S", "Tab"])               # Tab is unmapped
    win.transport.press_selected.click()
    assert len(win.preview.events) == 3 and win.driver.running
    assert all(colour(win, k) == WHITE for k in ("Esc", "A", "S"))


def test_random_burst_presses_several_distinct_mapped_keys(win):
    reactive(win)
    win._rng = random.Random(7)
    win.transport.simulate.setChecked(True)
    win.transport.burst.click()
    leds = [e.led for e in win.preview.events.events]
    assert len(leds) == len(set(leds)) == 6 and win.driver.running
    mapped = {m.led_index for m in win.session.profile.mappings}
    assert set(leds) <= mapped


def test_a_burst_without_a_reactive_layer_records_nothing(win):
    win._rng = random.Random(7)
    win.transport.simulate.setChecked(True)
    win.transport.burst.click()
    assert len(win.preview.events) == 0 and "Key press flash" in win.statusBar().currentMessage()


def test_simultaneous_presses_fade_independently_in_the_window(win):
    reactive(win, fade_seconds=1.0)
    win.driver.press("A")
    run_frames(win, 2, 0.25)
    win.driver.press_many(["S", "Esc"])
    run_frames(win, 2, 0.25)
    assert colour(win, "A") != WHITE and len(win.preview.events) == 2     # A expired; S and Esc still fading
    assert colour(win, "S") != WHITE


# ================================================================== editing while flashes are live
def test_editing_a_reactive_slider_while_flashes_are_live_is_one_undo_step_and_keeps_the_events(win):
    lid = reactive(win, fade_seconds=1.0)
    win.driver.press("A")
    run_frames(win, 1, 0.1)
    h, events = hist(win), win.preview.events.events
    win.session.preview_layer_param(lid, "fade_seconds", 2.0)
    win.session.preview_layer_param(lid, "fade_seconds", 3.0)
    assert hist(win) == h and win.preview.events.events == events
    win.session.commit_preview("Change fade")
    assert hist(win) == h + 1 and win.preview.events.events == events
    win.session.undo()
    assert win.session.scene.get_layer(lid).config["fade_seconds"] == 1.0 and win.preview.events.events == events


def test_removing_the_reactive_layer_drops_live_events_and_stops_the_timer(win):
    lid = reactive(win, fade_seconds=5.0)
    win.driver.press("A")
    assert win.driver.running
    win.session.remove_layer(lid)
    assert not win.driver.running and colour(win, "A") != WHITE
    run_frames(win, 1, 0.1)
    assert len(win.preview.events) == 0


def test_resetting_the_preview_clears_flashes_and_repaints_at_once(win):
    reactive(win, fade_seconds=5.0)
    win.driver.press("A")
    win.transport.reset.click()
    assert len(win.preview.events) == 0 and colour(win, "A") != WHITE and not win.driver.running
    assert win.keyboard.displayed_color("A") == colour(win, "A")


def test_new_scene_clears_flashes(win):
    reactive(win)
    win.driver.press("A")
    win.session.new_scene("Fresh")
    assert len(win.preview.events) == 0 and not win.driver.running


def test_other_layers_keep_their_phase_while_flashes_come_and_go(win):
    reactive(win, fade_seconds=0.5)
    wave = add(win, "wave")
    before = win.preview.phase_clock.phases.get(wave, 0.0)
    win.driver.press("A")
    run_frames(win, 4, 0.25)
    after = win.preview.phase_clock.phases[wave]
    assert after == pytest.approx(before + 1.0 / win.preview.settings.base_period_s)       # speed 1: one second of phase, flash or not


def test_the_flash_repaints_only_the_pressed_key(win):
    reactive(win, fade_seconds=5.0)
    win.show()
    QApplication.processEvents()
    before = dict(win.keyboard._colors)
    win.driver.press("A")
    changed = [k for k, c in win.keyboard._colors.items() if before.get(k) != c]
    assert changed == ["A"]


# ================================================================== generated controls (no hard-coded reactive form)
def test_reactive_settings_are_generated_from_the_registry_and_speed_rows_are_hidden(win):
    lid = reactive(win)
    win.show()
    e = win.effects
    QApplication.processEvents()
    assert set(e._controls) == {"fade_seconds", "decay", "trail_radius", "colour_mode"}
    assert not e.speed.isVisible() and not e.direction_row.isVisible() and e.palette.isVisible()
    assert [e.type_combo.itemData(i) for i in range(e.type_combo.count())].count("reactive") == 1
    src = (ROOT / "gui" / "effect_panel.py").read_text(encoding="utf-8")
    assert "reactive" not in src.lower() and "trail" not in src.lower() and "fade_seconds" not in src       # nothing per-effect in the GUI


def test_changing_reactive_settings_from_the_generated_controls_is_one_undo_step_each(win):
    lid = reactive(win)
    e = win.effects
    h = hist(win)
    combo = e._controls["decay"].combo
    i = combo.findData("exponential")
    combo.setCurrentIndex(i)
    combo.activated.emit(i)
    assert win.session.scene.get_layer(lid).config["decay"] == "exponential" and hist(win) == h + 1
    win.session.undo()
    assert win.session.scene.get_layer(lid).config["decay"] == "linear"


def test_a_colour_palette_edit_changes_the_flash_colour(win):
    lid = reactive(win)
    win.session.set_layer_palette(lid, [(255, 0, 0)])
    win.driver.press("A")
    assert colour(win, "A") == (255, 0, 0)


# ================================================================== performance with 64 live events
def test_complete_preview_frame_cost_with_64_live_events(win):
    reactive(win, fade_seconds=10.0, trail_radius=3.0)
    for t in ("wave", "breathing"):
        add(win, t, opacity=0.6)
    win.show()
    QApplication.processEvents()
    mapped = [m.key_id for m in win.session.profile.mappings]
    for i in range(64):
        win.driver.press(mapped[i % len(mapped)])
        win.preview.tick(win.session.display_scene, 0.01)
    assert len(win.preview.events) == 64
    win.driver.timer.stop()                                                   # frames are stepped by hand: real timer ticks (wall time) would add work and age the events
    run_frames(win, 10, 1 / 30)
    medians = []
    for _ in range(3):                                                        # best of three batches: a busy machine must not fail a code test
        times = []
        for _ in range(40):
            t0 = time.perf_counter()
            win.driver.step(1 / 30)
            QApplication.processEvents()
            times.append((time.perf_counter() - t0) * 1000)
        times.sort()
        medians.append(times[len(times) // 2])
    assert len(win.preview.events) == 64
    assert min(medians) < 33, medians                                         # median frame stays inside the 30 fps budget


# ================================================================== key mask (review correction)
def test_clicking_a_key_outside_the_reactive_mask_is_rejected_with_an_explanation(win):
    lid = reactive(win, fade_seconds=5.0)
    win.session.set_layer_mask(lid, ["Q", "W"])
    win.transport.simulate.setChecked(True)
    click_key(win, "E")
    assert len(win.preview.events) == 0 and not win.driver.running
    assert "outside the key mask" in win.statusBar().currentMessage()
    click_key(win, "Q")                                                    # inside the mask: accepted, timer starts
    assert len(win.preview.events) == 1 and win.driver.running and colour(win, "Q") == WHITE


def test_press_selected_and_burst_only_record_keys_the_mask_admits(win):
    lid = reactive(win, fade_seconds=5.0)
    win.session.set_layer_mask(lid, ["Q", "W"])
    win.transport.simulate.setChecked(True)
    win.session.set_selection(["Q", "E", "A", "Tab"])
    win.transport.press_selected.click()
    assert len(win.preview.events) == 1                                    # only Q
    win._rng = random.Random(3)
    win.transport.burst.click()
    admitted = {win.session.profile.mapping(k).led_index for k in ("Q", "W")}
    assert {e.led for e in win.preview.events.events} <= admitted


def test_the_message_for_keys_that_are_both_unmapped_and_masked_names_both_reasons(win):
    lid = reactive(win)
    win.session.set_layer_mask(lid, ["Q"])
    win.transport.simulate.setChecked(True)
    win.session.set_selection(["E", "Tab"])
    win.transport.press_selected.click()
    msg = win.statusBar().currentMessage()
    assert len(win.preview.events) == 0 and "no RGB mapping" in msg and "mask" in msg


def test_undo_and_redo_of_unrelated_edits_keep_live_flashes_in_the_window(win):
    lid = reactive(win, fade_seconds=5.0)
    wave = add(win, "wave")
    win.driver.press("A")
    events = win.preview.events.events
    win.session.set_layer_speed(wave, 2.0)
    win.session.undo()
    win.session.redo()
    assert win.preview.events.events == events and win.driver.running


def test_removing_the_last_reactive_layer_in_the_window_clears_flashes_and_stops_the_timer(win):
    lid = reactive(win, fade_seconds=5.0)
    win.driver.press("A")
    assert win.driver.running
    win.session.set_layer_enabled(lid, False)
    assert len(win.preview.events) == 0 and not win.driver.running
    assert win.transport.play.text() == "Play" and win.keyboard.displayed_color("A") == colour(win, "A")


# ================================================================== hardware independence
def test_no_physical_keyboard_hook_or_hardware_import_in_the_new_gui_code():
    for rel in ("gui/keyboard_widget.py", "gui/transport_bar.py", "gui/main_window.py", "gui/preview_driver.py", "gui/effect_panel.py"):
        text = (ROOT / rel).read_text(encoding="utf-8").lower()
        for needle in ("import hid", "import usb", "pynput", "import keyboard\n", "import keyboard as", "from keyboard import", "win32api", "getasynckeystate", "setwindowshookex",
                       "src.protocol", "src.hid_device", "src.controller", "src.recovery", "installeventfilter", "grabkeyboard"):
            assert needle not in text, (rel, needle)

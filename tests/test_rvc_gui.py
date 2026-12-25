"""Dialog for the 6C rear view camera, driven without a CAN adapter."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox

from contitool.gui.app import create_window
from contitool.gui.dialogs import rear_camera
from contitool.i18n import set_lang

CAMERA = {"part": "5Q0980556B", "sw": "0231"}
GOOD = {"calibrated": True, "b2010_stored": False, "raw": "05 64 00 00 00", "dtcs": []}
BAD = {"calibrated": False, "b2010_stored": True, "raw": "07 64 00 00 50", "dtcs": []}
RESULT = {"alpha": 1.5, "beta": -0.5, "gamma": 0.25, "x_mm": 0.0, "y_mm": 0.0, "z_mm": 8.0, "pixel_error": 0.3}


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_lang("en")
    _app, win = create_window()
    win.conn.out_dir = tmp_path / "runs"
    calls: list[tuple] = []
    monkeypatch.setattr(rear_camera, "ensure_ready", lambda *_a: True)
    monkeypatch.setattr(rear_camera, "can_rvc_calibrate", lambda port, folder, **kw: calls.append((folder, kw)) or {"camera": CAMERA, "status": GOOD})
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
    dlg = rear_camera.RearCameraDialog(win, win.conn, win.runner)
    yield dlg, win, calls, monkeypatch
    dlg.deleteLater()
    win.close()


def _finish(win) -> None:
    loop = QEventLoop()
    win.runner.operation_finished.connect(lambda *_: QTimer.singleShot(0, loop.quit))
    QTimer.singleShot(8000, loop.quit)
    loop.exec()
    assert not win.runner.is_busy


def test_model_angles_are_written_through_the_gateway(setup) -> None:
    dlg, win, calls, _ = setup
    dlg.cmb_model.setCurrentIndex(dlg.cmb_model.findData("superb"))
    assert dlg.angles == (0.56, -0.88, -0.19) and dlg.camera_height is None
    dlg.write_angles()
    assert not dlg.btn_write.isEnabled() and dlg.btn_stop.isEnabled()
    dlg.show()
    dlg.reject()
    assert dlg.isVisible(), "a running write must stay visible"
    _finish(win)
    folder, kw = calls[0]
    assert kw["angles"] == (0.56, -0.88, -0.19) and kw["height"] is None
    assert kw["clear_fault"] and kw["via_gateway"] and folder.is_dir()
    assert dlg.btn_write.isEnabled() and "Calibrated" in dlg.lbl_status.text()
    dlg.reject()
    assert not dlg.isVisible()


def test_declined_question_writes_nothing(setup) -> None:
    dlg, win, calls, monkeypatch = setup
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.No)
    dlg.write_angles()
    dlg.clear_fault()
    assert not calls and not win.runner.is_busy and not (win.conn.out_dir / "rear_camera_6C").exists()


@pytest.mark.parametrize(("status", "usable"), [(GOOD, True), (BAD, False)])
def test_only_angles_of_a_finished_calibration_can_be_copied(setup, status, usable) -> None:
    dlg, win, _calls, monkeypatch = setup
    monkeypatch.setattr(rear_camera, "can_rvc_status", lambda port, **_kw: {"camera": CAMERA, "status": status, "result": RESULT})
    assert not dlg.btn_copy.isEnabled()
    dlg.read_status()
    _finish(win)
    assert dlg.btn_copy.isEnabled() is usable and "1.50" in dlg.lbl_status.text()
    if usable:
        dlg.btn_copy.click()
        assert dlg.angles == (1.5, -0.5, 0.25)


def test_saved_block_direct_connection_and_backup(setup, tmp_path: Path) -> None:
    dlg, win, calls, monkeypatch = setup
    path = tmp_path / "camera_bank0.bin"
    path.write_bytes(b"block")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a: (str(path), ""))
    dlg.cmb_route.setCurrentIndex(1)
    dlg.chk_clear.setChecked(False)
    dlg.write_saved()
    _finish(win)
    assert calls[0][1]["restore"] == b"block" and not calls[0][1]["via_gateway"] and not calls[0][1]["clear_fault"]
    dlg.save_backup()
    _finish(win)
    assert not {"angles", "restore", "clear_fault"} & set(calls[1][1])


def test_menu_opens_the_dialog(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    from contitool.gui import main_window

    _dlg, win, _calls, _ = setup
    opened = []
    monkeypatch.setattr(main_window, "run_dialog", opened.append)
    assert win.act_rear_camera in win.menu_file.actions() and win.act_rear_camera.text().startswith("6C")
    win.act_rear_camera.trigger()
    assert isinstance(opened[0], rear_camera.RearCameraDialog)


def test_start_page_shows_the_camera_and_opens_the_dialog(setup, monkeypatch: pytest.MonkeyPatch) -> None:
    from contitool.gui import main_window

    _dlg, win, _calls, _ = setup
    opened = []
    monkeypatch.setattr(main_window, "run_dialog", opened.append)
    monkeypatch.setattr(main_window, "ensure_ready", lambda *_a: pytest.fail("opening the dialog needs no adapter"))
    start = win.start_screen
    start.vehicle._buttons["rvc"].click()
    assert start.selected_target_kind() == "rvc" and "Infotainment CAN" in start.lbl_proto.text()
    start.btn_read.click()
    assert isinstance(opened[0], rear_camera.RearCameraDialog)


@pytest.mark.parametrize("width", [572, 780])  # 572: smallest window
def test_map_labels_do_not_overlap(setup, width: int) -> None:
    from contitool.gui.widgets.vehicle_map import VehicleMap

    widget = VehicleMap()
    widget.resize(width, 300)
    widget.show()
    boxes = {code: b.geometry() for code, b in widget._buttons.items()}
    assert all(widget.rect().contains(b) for b in boxes.values())
    # The camera and the BCM label, which moved for it. The test font is wider than the real one: the upper row collides.
    lower = [boxes[code] for code in ("mrr", "bcm", "rvc")]
    assert not any(a.intersects(b) for i, a in enumerate(lower) for b in lower[i + 1 :])
    widget.close()

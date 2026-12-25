"""Route of the 6C rear view camera: link check, backup, workspace. Driven without a CAN adapter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QFileDialog, QMessageBox

from contitool.can.ecus import ECU_SPEC_BY_KIND, _build_slave_ecu, can_scan_bus
from contitool.can.rvc import RVC_REPORT
from contitool.gui import main_window
from contitool.gui.app import create_window
from contitool.gui.dialogs.identified import EcuFoundDialog
from contitool.gui.recent import summarize_recent_folder
from contitool.gui.screens import rvc as screen
from contitool.i18n import set_lang
from test_rvc import CameraBus

GOOD = {"calibrated": True, "b2010_stored": False, "raw": "05 64 00 00 00", "dtcs": []}
BAD = {"calibrated": False, "b2010_stored": True, "raw": "07 64 00 00 50", "dtcs": ["A01000:2F"]}
RESULT = {"alpha": 1.5, "beta": -0.5, "gamma": 0.25, "x_mm": 0.0, "y_mm": 0.0, "z_mm": 8.0, "pixel_error": 0.3}
BANKS = [{"valid": False, "calibrated": False}, {"valid": True, "calibrated": True, "number": 2, "dataset": "TEST0_00001A"}]


def _report(status: dict) -> dict:
    return {"camera": {"part": "5Q0980556B", "sw": "0231"}, "status": status, "result": RESULT, "banks": BANKS}


def _ecu(*, sw: str = "0231", part: str = "5Q0980556B", via_gateway: bool = True, bridge: bool = True):
    ident = [{"did": d, "value": v, "label_ru": d, "label_en": d} for d, v in (("F187", part), ("F189", sw), ("F17C", "TST-1"))]
    return _build_slave_ecu(
        ECU_SPEC_BY_KIND["rvc"], ident, via_gateway=via_gateway, gateway_bridge_capable=bridge, interface="slcan",
        bus_injected=False, in_fbl=False, bridge_adapter_ok=bridge,
    )  # fmt: skip


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    set_lang("en")
    _app, win = create_window()
    win.conn.out_dir = tmp_path / "runs"
    calls: list[tuple] = []

    def calibrate(_port, folder, **kw):
        calls.append((folder, kw))
        (folder / RVC_REPORT).write_text(json.dumps(_report(GOOD)), encoding="utf-8")
        return _report(GOOD if kw.get("clear_fault") else BAD)

    for module in (main_window, screen):
        monkeypatch.setattr(module, "ensure_ready", lambda *_a: True)
        monkeypatch.setattr(module, "can_rvc_calibrate", calibrate)
    monkeypatch.setattr(main_window, "_remember_recent", lambda *_a: None)
    monkeypatch.setattr(screen, "_remember_recent", lambda *_a: None)
    monkeypatch.setattr(type(win.conn), "ready", property(lambda _s: True))
    monkeypatch.setattr(type(win.conn), "busy_reason", lambda _s: "")
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
    yield win, calls, monkeypatch
    win.close()


def _finish(win) -> None:
    loop = QEventLoop()
    win.runner.operation_finished.connect(lambda *_: QTimer.singleShot(50, loop.quit))
    QTimer.singleShot(8000, loop.quit)
    loop.exec()
    assert not win.runner.is_busy


def _open(win, **kw) -> screen.RvcScreen:
    win._read_rvc_over_can(_ecu(**kw).to_ident_dict())
    _finish(win)
    return win.rvc_screen


def test_scan_finds_the_camera_and_shows_what_it_can_do() -> None:
    found = can_scan_bus("", target_kind="rvc", bus=CameraBus()).ecus[0]
    assert (found.kind, found.diag_addr, found.via_gateway) == ("rvc", "6C", False)
    assert found.can_read_memory and found.part_number == "5Q0980556B"
    behind = _ecu()
    assert behind.gateway_channel == 4 and behind.can_read_memory and behind.bridge_available
    assert not _ecu(bridge=False).can_read_memory


@pytest.mark.parametrize(("part", "sw"), [("5Q0980556B", "0230"), ("5Q0980566", "0231"), ("5Q0907556", "0231")])
def test_other_cameras_and_area_view_stay_read_only(part: str, sw: str) -> None:
    ecu = _ecu(part=part, sw=sw)
    assert not ecu.can_read_memory and part in str(ecu.support_warning) and not ecu.officially_supported


def test_start_page_checks_the_link_then_saves_a_backup_then_opens(setup) -> None:
    win, calls, monkeypatch = setup
    shown = []

    class Scan:
        ecus = [_ecu()]

    monkeypatch.setattr(main_window, "can_scan_bus", lambda *_a, **kw: shown.append(kw["target_kind"]) or Scan)
    monkeypatch.setattr(main_window, "run_dialog", lambda dlg: shown.append(type(dlg)) or not calls)
    win.start_screen.vehicle._buttons["rvc"].click()
    win.start_screen.btn_read.click()
    _finish(win)
    if win.runner.is_busy or not win.rvc_screen.is_open:
        _finish(win)
    assert shown == ["rvc", EcuFoundDialog]
    folder, kw = calls[0]
    assert not {"angles", "restore", "clear_fault"} & set(kw), "opening must not write"
    assert kw["via_gateway"] and kw["gateway_channel"] == 4 and folder.parent.name == "dumps"
    assert win.stack.currentWidget() is win.rvc_screen and win.rvc_screen.folder == folder
    win.close_ecu()
    assert not win.rvc_screen.is_open and win.stack.currentWidget() is win.start_screen


def test_declined_link_check_reads_nothing(setup) -> None:
    win, calls, monkeypatch = setup
    monkeypatch.setattr(main_window, "run_dialog", lambda _dlg: False)
    win._confirm_read(_ecu().to_ident_dict())
    assert not calls and not win.runner.is_busy


def test_write_uses_the_same_route(setup) -> None:
    win, calls, _ = setup
    s = _open(win)
    assert s.angles == (0.0, 0.0, 0.0), "angles of a failed calibration must not be offered"
    s.cmb_model.setCurrentIndex(s.cmb_model.findData("superb"))
    assert s.angles == (0.56, -0.88, -0.19) and s.height_mm is None
    set_lang("ru")
    set_lang("en")
    assert s.angles == (0.56, -0.88, -0.19) and s.cmb_model.currentData() == "superb"
    s.btn_write.click()
    assert win.runner.is_busy and not s.btn_write.isEnabled()
    _finish(win)
    folder, kw = calls[1]
    assert kw["angles"] == (0.56, -0.88, -0.19) and kw["clear_fault"] and kw["via_gateway"] and kw["gateway_channel"] == 4
    assert folder.parent.name == "writes" and s.status["calibrated"] and s.folder == calls[0][0]


def test_nothing_is_written_without_backup_or_confirmation(setup) -> None:
    win, calls, monkeypatch = setup
    monkeypatch.setattr(main_window, "can_rvc_status", lambda *_a, **_kw: {k: v for k, v in _report(BAD).items() if k != "banks"})
    s = _open(win, bridge=False)
    assert not calls and s.is_open and not s.btn_write.isEnabled()
    s.write_angles()
    s.clear_fault()
    assert not calls and not win.runner.is_busy
    s = _open(win)
    assert len(calls) == 1 and s.btn_write.isEnabled()
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.No)
    s.write_angles()
    s.clear_fault()
    assert len(calls) == 1 and not win.runner.is_busy


def test_saved_block_and_faults(setup, tmp_path: Path) -> None:
    win, calls, monkeypatch = setup
    s = _open(win, via_gateway=False)
    path = tmp_path / "camera_bank0.bin"
    path.write_bytes(b"block")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a: (str(path), ""))
    s.select("block")
    s.also_clear = False
    s.btn_restore.click()
    _finish(win)
    assert calls[1][1]["restore"] == b"block" and not calls[1][1]["clear_fault"] and not calls[1][1]["via_gateway"]
    s.select("dtc")
    s.btn_clear.click()
    _finish(win)
    assert calls[2][1]["clear_fault"] and "angles" not in calls[2][1] and s.nav_rows["dtc"].pill.text() == "0"


@pytest.mark.parametrize(("status", "usable"), [(GOOD, True), (BAD, False)])
def test_angles_from_another_car_need_a_finished_calibration(setup, tmp_path: Path, status, usable) -> None:
    win, _calls, monkeypatch = setup
    s = _open(win)
    other = tmp_path / RVC_REPORT
    other.write_text(json.dumps(_report(status)), encoding="utf-8")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_a: (str(other), ""))
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *_a: warned.append(1))
    s.use_other_camera()
    assert s.angles == ((1.5, -0.5, 0.25) if usable else (0.0, 0.0, 0.0)) and bool(warned) is not usable


def test_saved_folder_opens_read_only(setup, tmp_path: Path) -> None:
    win, calls, _ = setup
    folder = tmp_path / "5Q0980556B_TST-1" / "dumps" / "2026-12-25_10-00-00_camera_backup"
    folder.mkdir(parents=True)
    (folder / RVC_REPORT).write_text(json.dumps(_report(GOOD)), encoding="utf-8")
    (folder / "camera_bank0.bin").write_bytes(b"x")
    meta = summarize_recent_folder(folder)
    assert (meta["addr"], meta["tags"]) == ("6C", ["CAL"])
    win.open_folder(str(folder))
    s = win.rvc_screen
    assert win.stack.currentWidget() is s and s.angles == (1.5, -0.5, 0.25) and not s.btn_write.isEnabled()
    s.write_angles()
    assert not calls
    (folder / RVC_REPORT).write_text("[]", encoding="utf-8")
    warned = []
    setup[2].setattr(QMessageBox, "warning", lambda *_a: warned.append(1))
    win.open_folder(str(folder))
    assert warned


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

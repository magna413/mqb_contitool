"""Workspace of the `6C` rear view camera: opened by a read that saves both calibration blocks, then angles and faults."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid as _qt_valid

from contitool.can.rvc import RVC_GATEWAY_CHANNEL, can_rvc_calibrate, can_rvc_status, rvc_load_report
from contitool.core.dtc import sae_code, status_text
from contitool.core.rvc import RVC_DTC_NOT_CALIBRATED, RVC_MAX_ANGLE, RVC_TYPICAL_ANGLES
from contitool.gui.connection import CanConnection, ensure_ready
from contitool.gui.theme import mono_font, set_tone
from contitool.gui.widgets.commands import CommandMenu
from contitool.gui.widgets.fields import ledger_row, metric_strip
from contitool.gui.widgets.page import Callout, Section, button, clear_layout, hint, row, set_pill
from contitool.gui.widgets.unit_screen import UnitScreen
from contitool.gui.worker import OperationRunner
from contitool.gui.workspace import _remember_recent
from contitool.i18n import subscribe_lang_change, tr
from contitool.storage import new_session, unit_name

ANGLES = ("alpha", "beta", "gamma")
RVC_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("main", ("angles", "block")),
    ("service", ("dtc",)),
)
_NO_HEIGHT = 299  # below the allowed range: take the height from the dataset


class RvcScreen(UnitScreen):
    changed = Signal()
    open_terminal_requested = Signal(str)
    note = Signal(str)

    def __init__(self, conn: CanConnection, runner: OperationRunner, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.conn, self.runner = conn, runner
        self._key = "angles"
        self._can_buttons: list[tuple[QPushButton, bool]] = []
        self._reset()
        self._build_workspace("6C", RVC_GROUPS, self._workspace_actions())
        self.conn.changed.connect(self._sync)
        self.runner.busy_changed.connect(lambda _busy: self._sync())
        self._unsub = subscribe_lang_change(lambda _l: _qt_valid(self) and self.refresh())
        self.destroyed.connect(lambda *_a, u=self._unsub: u())
        self.select("angles")
        self.refresh()

    # state ──
    def _reset(self) -> None:
        self._is_open = False
        self._offline = False
        self._via_gateway = False
        self._gateway_channel = RVC_GATEWAY_CHANNEL
        self._memory = False  # the way to the camera carries XCP
        self.report: dict[str, Any] = {}
        self.folder: Path | None = None
        self.fazit = ""
        self.angles: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.height_mm: float | None = None
        self.also_clear = True
        self._model = ""

    @property
    def is_open(self) -> bool:
        return self._is_open

    @property
    def part_number(self) -> str:
        return str((self.report.get("camera") or {}).get("part") or "6C")

    @property
    def status(self) -> dict[str, Any]:
        return self.report.get("status") or {}

    @property
    def banks(self) -> list[dict[str, Any]]:
        return self.report.get("banks") or []

    def open_from_read(
        self,
        report: dict[str, Any],
        folder: Path,
        *,
        via_gateway: bool,
        gateway_channel: int,
        memory: bool,
        fazit: str = "",
    ) -> None:
        self._reset()
        self._is_open = True
        self.report, self.folder, self.fazit = report, folder, fazit
        self._via_gateway, self._gateway_channel, self._memory = via_gateway, gateway_channel, memory
        self._opened()

    def open_offline(self, folder: Path) -> None:
        report = rvc_load_report(folder)
        self._reset()
        self._is_open = self._offline = True
        self.report, self.folder = report, folder
        self._opened()

    def _opened(self) -> None:
        self.angles = self._read_angles(self.report) or self.angles
        self.select("angles")
        self.refresh()
        self.changed.emit()

    def close_rvc(self) -> None:
        self._reset()
        self.refresh()
        self.changed.emit()

    @staticmethod
    def _read_angles(report: dict[str, Any]) -> tuple[float, float, float] | None:
        """Angles of a finished calibration. A failed one stores its angles too: those must not be used."""
        result = report.get("result")
        if not result or not (report.get("status") or {}).get("calibrated"):
            return None
        alpha, beta, gamma = (float(result[name]) for name in ANGLES)
        return (alpha, beta, gamma) if all(abs(v) <= RVC_MAX_ANGLE for v in (alpha, beta, gamma)) else None

    def _can_enabled(self) -> bool:
        return bool(not self._offline and self.conn.ready and not self.conn.busy_reason() and not self.runner.is_busy)

    def _write_enabled(self) -> bool:
        return self._can_enabled() and self._memory and bool(self.banks)  # never without a saved backup

    # frame ──
    def _workspace_actions(self) -> CommandMenu:
        return self._device_commands(
            self.action_read_status, self.action_export_json, lambda: self.open_terminal_requested.emit("rvc")
        )

    def select(self, key: str) -> None:
        if key in self._nav_items:
            self.nav.setCurrentItem(self._nav_items[key])

    def refresh(self) -> None:
        self._refresh_identity()
        self._refresh_nav()
        self._render_page()

    def _sync(self) -> None:
        if not self._is_open or not _qt_valid(self):
            return
        self._refresh_identity()
        self._can_buttons = [(b, w) for b, w in self._can_buttons if _qt_valid(b)]
        for btn, writes in self._can_buttons:
            btn.setEnabled(self._write_enabled() if writes else self._can_enabled())

    def _can_btn(self, text: str, slot: Any, name: str = "", *, writes: bool = True) -> QPushButton:
        btn = button(text, name, slot=slot)
        self._can_buttons.append((btn, writes))
        btn.setEnabled(self._write_enabled() if writes else self._can_enabled())
        return btn

    def _refresh_identity(self) -> None:
        camera = self.report.get("camera") or {}
        self.lbl_pn.setText(self.part_number)
        self.lbl_sys.set_path(tr("labels.targets.rear_camera"))
        if self._offline:
            self.pill_source.setText(tr("ui.rear_camera.from_folder"))
            set_tone(self.pill_source, "muted")
        elif not self._memory:
            self.pill_source.setText(tr("common.direct_can_uds_only") if not self._via_gateway else tr("can.ecus.via_gateway_uds_only"))
            set_tone(self.pill_source, "warn")
        elif self._via_gateway:
            self.pill_source.setText(tr("can.ecus.via_j533_gateway_ram_bridge_ch_ch", ch=self._gateway_channel))
            set_tone(self.pill_source, "ok")
        else:
            self.pill_source.setText(tr("common.direct_can"))
            set_tone(self.pill_source, "info")
        self.lbl_folder.set_path(str(self.folder or ""))
        self.btn_poll_top.setText(tr("ui.rear_camera.read_status"))
        self.btn_poll_top.setEnabled(self._can_enabled())
        self.btn_export_top.setText(tr("common.save_data_as_json"))
        self.btn_export_top.setEnabled(bool(self.report))
        self.btn_term_top.setText(tr("common.open_can_terminal"))
        self.btn_term_top.setEnabled(not self.runner.is_busy)
        self.btn_close_top.setEnabled(not self.runner.is_busy)
        fields = [(tr("common.software"), str(camera.get("sw") or "—")), ("CAN / XCP", "0x769 · 0x1BFF4E00")]
        if self.fazit:
            fields.append(("FAZIT", self.fazit))
        self._set_passport(fields if self._is_open else ())

    @staticmethod
    def _nav_title(key: str) -> str:
        return {
            "angles": tr("ui.rear_camera.angles"),
            "block": tr("ui.rear_camera.backup"),
            "dtc": tr("common.fault_codes_dtc"),
        }[key]

    def _refresh_nav(self) -> None:
        self._group_labels["main"].setText(tr("common.main"))
        self._group_labels["service"].setText(tr("common.service"))
        for key, entry in self.nav_rows.items():
            entry.lbl_name.setText(self._nav_title(key))
            entry.set_active(key == self._key)
        status = self.status
        good = bool(status.get("calibrated"))
        state = tr("ui.rear_camera.calibrated" if good else "ui.rear_camera.not_calibrated") if status else "—"
        tone = ("ok" if good else "err") if status else "muted"
        set_pill(self.nav_rows["angles"].pill, state, tone)
        saved = bool(self.banks)
        set_pill(self.nav_rows["block"].pill, tr("common.saved" if saved else "common.not_read"), "ok" if saved else "muted")
        dtcs = status.get("dtcs")
        set_pill(self.nav_rows["dtc"].pill, "—" if dtcs is None else str(len(dtcs)), "muted" if dtcs is None else "warn" if dtcs else "ok")
        self.ledger_title.setText(tr("ui.rear_camera.data"))
        clear_layout(self.ledger)
        self.ledger.addWidget(ledger_row(tr("ui.rear_camera.angles"), state, tone))
        stored = status.get("b2010_stored")
        self.ledger.addWidget(
            ledger_row("B2010", "—" if stored is None else tr("ui.rear_camera.stored" if stored else "ui.rear_camera.not_stored"),
                       "muted" if stored is None else "err" if stored else "ok")
        )
        self.ledger.addWidget(ledger_row(tr("ui.rear_camera.backup"), "2" if saved else "—", "ok" if saved else "muted"))

    # pages ──
    def _render_page(self) -> None:
        self._can_buttons = []
        page, lay = self._new_page()
        title = QLabel(self._nav_title(self._key))
        title.setObjectName("PageTitle")
        lay.addWidget(title)
        if self._is_open:
            if self._offline:
                self._callout(lay, "info", tr("ui.rear_camera.read_first"))
            elif not self._memory:
                self._callout(lay, "warn", tr("can.rvc.uds_only"))
            {"angles": self._angles_page, "block": self._block_page, "dtc": self._dtc_page}[self._key](lay)
        lay.addStretch(1)
        self.page_area.setWidget(page)

    @staticmethod
    def _callout(lay: QVBoxLayout, tone: str, text: str) -> None:
        box = Callout(tone)
        box.label.setText(text)
        lay.addWidget(box)

    def _angles_page(self, lay: QVBoxLayout) -> None:
        now = Section()
        now.set_text(tr("ui.rear_camera.in_camera"))
        good = bool(self.status.get("calibrated"))
        result = self.report.get("result")
        items = [(
            tr("ui.rear_camera.status"),
            tr("ui.rear_camera.calibrated" if good else "ui.rear_camera.not_calibrated"),
            "ok" if good else "err",
        )]  # fmt: skip
        items += [(tr(f"ui.rear_camera.{n}"), f"{result[n]:.2f}°" if result else "—", "info" if good else "muted") for n in ANGLES]
        now.body.addWidget(metric_strip(items))
        now.add_footer(self._can_btn(tr("ui.rear_camera.read_status"), self.action_read_status, writes=False))
        lay.addWidget(now)

        new = Section()
        new.set_text(tr("ui.rear_camera.new_angles"), tr("ui.rear_camera.new_angles_hint"))
        self.cmb_model = QComboBox()
        self.cmb_model.addItem(tr("ui.rear_camera.own_values"), "")
        for model in RVC_TYPICAL_ANGLES:
            self.cmb_model.addItem(tr("ui.rear_camera.typical_for", model=model.capitalize()), model)
        self.cmb_model.setCurrentIndex(max(0, self.cmb_model.findData(self._model)))
        self.cmb_model.currentIndexChanged.connect(lambda _i: self._use_model())
        new.body.addLayout(row(self.cmb_model, button(tr("ui.rear_camera.from_other"), slot=self.use_other_camera)))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        self.fields: dict[str, QDoubleSpinBox] = {}
        for col, (name, value) in enumerate(zip(ANGLES, self.angles, strict=True)):
            field = QDoubleSpinBox()
            field.setRange(-RVC_MAX_ANGLE, RVC_MAX_ANGLE)
            field.setDecimals(2)
            field.setSingleStep(0.1)
            field.setSuffix(" °")
            field.setValue(value)
            field.valueChanged.connect(lambda _v: self._store_draft())
            self.fields[name] = field
            grid.addWidget(QLabel(tr(f"ui.rear_camera.{name}")), 0, col)
            grid.addWidget(field, 1, col)
        self.ed_height = QDoubleSpinBox()
        self.ed_height.setRange(_NO_HEIGHT, 2000)
        self.ed_height.setDecimals(0)
        self.ed_height.setSuffix(" mm")
        self.ed_height.setSpecialValueText(tr("ui.rear_camera.from_dataset"))
        self.ed_height.setValue(self.height_mm or _NO_HEIGHT)
        self.ed_height.valueChanged.connect(lambda _v: self._store_draft())
        grid.addWidget(QLabel(tr("ui.rear_camera.height")), 0, len(ANGLES))
        grid.addWidget(self.ed_height, 1, len(ANGLES))
        new.body.addLayout(grid)
        new.body.addWidget(self._clear_box())
        self.btn_write = self._can_btn(tr("ui.rear_camera.write_angles"), self.write_angles, "PrimaryBtn")
        new.add_footer(self.btn_write)
        lay.addWidget(new)
        self._callout(lay, "warn", tr("cli.rvc.check_lines"))

    def _block_page(self, lay: QVBoxLayout) -> None:
        saved = Section()
        saved.set_text(tr("ui.rear_camera.saved_blocks"), str(self.folder or "") if self.banks else tr("ui.rear_camera.no_backup"))
        for i, bank in enumerate(self.banks):
            text = tr("ui.rear_camera.block_invalid")
            if bank.get("valid"):
                state = tr("ui.rear_camera.calibrated" if bank["calibrated"] else "ui.rear_camera.not_calibrated")
                text = f"#{bank['number']}   ·   {state}   ·   {bank['dataset']}"
            label = QLabel(f"camera_bank{i}.bin      {text}")
            label.setFont(mono_font(12))
            label.setWordWrap(True)
            set_tone(label, "ok" if bank.get("calibrated") else "muted")
            saved.body.addWidget(label)
        self.btn_backup = self._can_btn(tr("ui.rear_camera.save_backup"), self.save_backup)
        saved.add_footer(self.btn_backup)
        lay.addWidget(saved)
        restore = Section()
        restore.set_text(tr("ui.rear_camera.write_saved_title"), tr("ui.rear_camera.write_saved_hint"))
        restore.body.addWidget(self._clear_box())
        self.btn_restore = self._can_btn(tr("ui.rear_camera.write_saved"), self.write_saved, "PrimaryBtn")
        restore.add_footer(self.btn_restore)
        lay.addWidget(restore)

    def _dtc_page(self, lay: QVBoxLayout) -> None:
        faults = Section()
        dtcs = self.status.get("dtcs")
        faults.set_text(tr("common.fault_codes_dtc"), "" if dtcs else tr("ui.rear_camera.no_faults") if dtcs == [] else "—")
        for entry in dtcs or ():
            code, state = (int(part, 16) for part in str(entry).split(":"))
            text = sae_code(code)
            if code == RVC_DTC_NOT_CALIBRATED:
                text += "   ·   " + tr("ui.rear_camera.b2010")
            label = QLabel(text)
            label.setFont(mono_font(13))
            set_tone(label, "err")
            faults.body.addWidget(label)
            faults.body.addWidget(hint(status_text(state)))
        faults.add_footer(self._can_btn(tr("common.read_fault_codes"), self.action_read_status, writes=False))
        lay.addWidget(faults)
        clear = Section()
        clear.set_text(tr("ui.rear_camera.clear_title"), tr("ui.rear_camera.clear_hint"))
        self.btn_clear = self._can_btn(tr("ui.rear_camera.only_clear"), self.clear_fault, "PrimaryBtn")
        clear.add_footer(self.btn_clear)
        lay.addWidget(clear)

    def _clear_box(self) -> QCheckBox:
        box = QCheckBox(tr("ui.rear_camera.also_clear"))
        box.setChecked(self.also_clear)
        box.toggled.connect(lambda on: setattr(self, "also_clear", on))
        return box

    # angles ──
    def _store_draft(self) -> None:
        alpha, beta, gamma = (round(self.fields[name].value(), 2) for name in ANGLES)
        self.angles = (alpha, beta, gamma)
        height = self.ed_height.value()
        self.height_mm = None if height == _NO_HEIGHT else height

    def _set_angles(self, angles: tuple[float, float, float], model: str = "") -> None:
        self._model = model
        for name, value in zip(ANGLES, angles, strict=True):
            self.fields[name].setValue(value)

    def _use_model(self) -> None:
        model = self.cmb_model.currentData()
        self._model = model
        if model:
            self._set_angles(RVC_TYPICAL_ANGLES[model], model)

    def use_other_camera(self) -> None:
        """Take the angles from the saved read of another car's camera."""
        path, _ = QFileDialog.getOpenFileName(
            self, tr("ui.rear_camera.from_other"), str(self.conn.out_dir), "camera_report.json (camera_report.json)"
        )
        if not path:
            return
        try:
            angles = self._read_angles(rvc_load_report(Path(path).parent))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            QMessageBox.critical(self, tr("common.file_read_error"), str(exc))
            return
        if angles is None:
            QMessageBox.warning(self, tr("ui.rear_camera.from_other"), tr("ui.rear_camera.other_not_calibrated"))
            return
        self.cmb_model.setCurrentIndex(0)
        self._set_angles(angles)

    # operations ──
    def _ready(self, *, writes: bool) -> bool:
        if self.runner.is_busy or self._offline or not self._is_open or not ensure_ready(self.conn, self):
            return False
        return self._write_enabled() if writes else True

    def action_read_status(self) -> None:
        if not self._ready(writes=False):
            return
        port, interface = self.conn.port, self.conn.interface

        def done(res: dict[str, Any]) -> None:
            self.report = {**self.report, **res}
            self.refresh()
            self.changed.emit()

        self.runner.run_task(
            tr("ui.rear_camera.read_status"),
            lambda rep: can_rvc_status(port, interface=interface, reporter=rep),
            on_success=done,
        )

    def _session_dir(self, kind: str, *, dumps: bool) -> Path | None:
        unit = unit_name(self.part_number, self.fazit)
        try:
            return new_session(self.conn.out_dir, unit if unit != "unknown" else "rear_camera_6C", kind, dumps=dumps)
        except OSError as exc:
            QMessageBox.warning(self, tr("common.session_folder_error"), str(exc))
            return None

    def _calibrate(self, title: str, kind: str, confirm: str = "", **kwargs: Any) -> None:
        if not self._ready(writes=True):
            return
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
        if confirm and QMessageBox.question(self, title, confirm, yes | no, no) != yes:
            return
        folder = self._session_dir(kind, dumps=not confirm)
        if folder is None:
            return
        port, interface = self.conn.port, self.conn.interface
        via_gateway, channel = self._via_gateway, self._gateway_channel

        def task(rep: Any) -> dict[str, Any]:
            return can_rvc_calibrate(
                port,
                folder,
                interface=interface,
                log_path=folder / "can_trace.jsonl",
                via_gateway=via_gateway,
                gateway_channel=channel,
                reporter=rep,
                **kwargs,
            )

        def done(res: dict[str, Any]) -> None:
            self.report = res
            if not confirm:
                self.folder = folder
                _remember_recent(folder)
            self.refresh()
            self.changed.emit()

        self.runner.run_task(title, task, on_success=done, resolve_path=lambda _res: folder)

    def save_backup(self) -> None:
        self._calibrate(tr("ui.rear_camera.save_backup"), "camera_backup")

    def write_angles(self) -> None:
        angles = self.angles
        shown = {name: f"{value:.2f}" for name, value in zip(ANGLES, angles, strict=True)}
        self._calibrate(
            tr("ui.rear_camera.write_angles"),
            "camera_angles",
            tr("ui.rear_camera.confirm_angles", **shown),
            angles=angles,
            height=self.height_mm,
            clear_fault=self.also_clear,
        )

    def write_saved(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("ui.rear_camera.write_saved"), str(self.folder or self.conn.out_dir), "camera_bank*.bin (*.bin);;* (*)"
        )
        if not path:
            return
        try:
            block = Path(path).read_bytes()
        except OSError as exc:
            QMessageBox.critical(self, tr("common.file_read_error"), str(exc))
            return
        self._calibrate(
            tr("ui.rear_camera.write_saved"),
            "camera_restore",
            tr("ui.rear_camera.confirm_saved", file=Path(path).name),
            restore=block,
            clear_fault=self.also_clear,
        )

    def clear_fault(self) -> None:
        self._calibrate(
            tr("ui.rear_camera.only_clear"), "camera_clear_fault", tr("ui.rear_camera.confirm_clear"), clear_fault=True
        )

    def action_export_json(self) -> None:
        if not self.report:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, tr("common.save_data_as_json"), f"{self.part_number}_camera.json".replace(" ", ""), "JSON (*.json)"
        )
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            QMessageBox.critical(self, tr("common.save_data_as_json"), str(exc))
            return
        self.note.emit(str(path))

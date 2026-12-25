"""Calibration of the `6C` rear view camera: status, backup, angles, saved block and fault."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QLabel,
    QMessageBox,
    QWidget,
)

from contitool.can.rvc import can_rvc_calibrate, can_rvc_status
from contitool.core.rvc import RVC_MAX_ANGLE, RVC_TYPICAL_ANGLES
from contitool.gui.connection import CanConnection, ensure_ready
from contitool.gui.theme import set_tone
from contitool.gui.widgets.page import Callout, Dialog, button, divider, group_label, hint, row
from contitool.gui.worker import OperationRunner
from contitool.i18n import tr
from contitool.progress import LogEntry
from contitool.storage import new_session

ANGLES = ("alpha", "beta", "gamma")


class RearCameraDialog(Dialog):
    def __init__(self, parent: QWidget | None, conn: CanConnection, runner: OperationRunner) -> None:
        super().__init__(parent, tr("ui.rear_camera.title"), tr("ui.rear_camera.subtitle"), 680)
        self.conn, self.runner = conn, runner
        self._read_angles: tuple[float, float, float] | None = None

        self.cmb_route = QComboBox()
        self.cmb_route.addItem(tr("ui.rear_camera.route_obd"), True)
        self.cmb_route.addItem(tr("ui.rear_camera.route_direct"), False)
        self.body.addLayout(row(QLabel(tr("ui.rear_camera.connected")), self.cmb_route))
        self.lbl_route = hint(tr("cli.rvc.via_gateway"))
        self.body.addWidget(self.lbl_route)
        self.cmb_route.currentIndexChanged.connect(lambda _i: self.lbl_route.setVisible(self.via_gateway))

        self.body.addWidget(divider())
        self.body.addWidget(group_label(tr("ui.rear_camera.camera")))
        self.lbl_status = QLabel(tr("ui.rear_camera.not_read"))
        self.lbl_status.setWordWrap(True)
        self.body.addWidget(self.lbl_status)
        self.btn_status = button(tr("ui.rear_camera.read_status"), slot=self.read_status)
        self.btn_backup = button(tr("ui.rear_camera.save_backup"), slot=self.save_backup)
        self.btn_copy = button(tr("ui.rear_camera.use_read_angles"), slot=self._use_read_angles)
        self.body.addLayout(row(self.btn_status, self.btn_backup, self.btn_copy))

        self.body.addWidget(divider())
        self.body.addWidget(group_label(tr("ui.rear_camera.angles")))
        self.cmb_model = QComboBox()
        self.cmb_model.addItem(tr("ui.rear_camera.own_values"), "")
        for model in RVC_TYPICAL_ANGLES:
            self.cmb_model.addItem(tr("ui.rear_camera.typical_for", model=model.capitalize()), model)
        self.cmb_model.currentIndexChanged.connect(lambda _i: self._use_model())
        self.body.addLayout(row(self.cmb_model))
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        self.fields: dict[str, QDoubleSpinBox] = {}
        for col, name in enumerate(ANGLES):
            field = QDoubleSpinBox()
            field.setRange(-RVC_MAX_ANGLE, RVC_MAX_ANGLE)
            field.setDecimals(2)
            field.setSingleStep(0.1)
            field.setSuffix(" °")
            self.fields[name] = field
            grid.addWidget(QLabel(tr(f"ui.rear_camera.{name}")), 0, col)
            grid.addWidget(field, 1, col)
        self.height_mm = QDoubleSpinBox()
        self.height_mm.setRange(299, 2000)  # 299 = take it from the dataset
        self.height_mm.setDecimals(0)
        self.height_mm.setSuffix(" mm")
        self.height_mm.setSpecialValueText(tr("ui.rear_camera.from_dataset"))
        grid.addWidget(QLabel(tr("ui.rear_camera.height")), 0, len(ANGLES))
        grid.addWidget(self.height_mm, 1, len(ANGLES))
        self.body.addLayout(grid)
        self.chk_clear = QCheckBox(tr("ui.rear_camera.also_clear"))
        self.chk_clear.setChecked(True)
        self.body.addWidget(self.chk_clear)
        self.btn_write = button(tr("ui.rear_camera.write_angles"), "PrimaryBtn", slot=self.write_angles)
        self.btn_restore = button(tr("ui.rear_camera.write_saved"), slot=self.write_saved)
        self.btn_clear = button(tr("ui.rear_camera.only_clear"), slot=self.clear_fault)
        self.body.addLayout(row(self.btn_write, self.btn_restore, self.btn_clear))

        note = Callout("warn")
        note.label.setText(tr("cli.rvc.check_lines"))
        self.body.addWidget(note)
        self.lbl_progress = hint()
        self.body.addWidget(self.lbl_progress)

        self.btn_stop = button(tr("ui.rear_camera.stop"), slot=self.runner.cancel_current)
        self.finish(self.btn_stop, cancel_text=tr("common.close"))
        runner.busy_changed.connect(self._on_busy)
        runner.log_added.connect(self._on_log)
        self._on_busy(runner.is_busy)

    # state ──
    @property
    def via_gateway(self) -> bool:
        return bool(self.cmb_route.currentData())

    @property
    def angles(self) -> tuple[float, float, float]:
        alpha, beta, gamma = (round(self.fields[name].value(), 2) for name in ANGLES)
        return alpha, beta, gamma

    @property
    def camera_height(self) -> float | None:
        value = self.height_mm.value()
        return None if value == self.height_mm.minimum() else value

    def _on_busy(self, busy: bool) -> None:
        for control in (
            self.cmb_route, self.btn_status, self.btn_backup, self.btn_write, self.btn_restore, self.btn_clear, self._btn_cancel,
        ):  # fmt: skip
            if control is not None:
                control.setEnabled(not busy)
        self.btn_copy.setEnabled(not busy and self._read_angles is not None)
        self.btn_stop.setEnabled(busy)

    def _on_log(self, entry: LogEntry) -> None:
        if entry.level in ("info", "success", "warning", "error"):
            self.lbl_progress.setText(entry.message)

    def reject(self) -> None:
        if not self.runner.is_busy:  # Escape must not hide a running write
            super().reject()

    def _set_angles(self, angles: tuple[float, float, float]) -> None:
        for name, value in zip(ANGLES, angles, strict=True):
            self.fields[name].setValue(value)

    def _use_model(self) -> None:
        if model := self.cmb_model.currentData():
            self._set_angles(RVC_TYPICAL_ANGLES[model])

    def _use_read_angles(self) -> None:
        if self._read_angles is not None:
            self.cmb_model.setCurrentIndex(0)
            self._set_angles(self._read_angles)

    def _show_status(self, camera: dict[str, str], status: dict[str, Any], result: dict[str, float] | None = None) -> None:
        good = status["calibrated"] and not status["b2010_stored"]
        lines = [
            f"{camera['part']}   ·   SW {camera['sw']}",
            tr("ui.rear_camera.calibrated" if status["calibrated"] else "ui.rear_camera.not_calibrated", raw=status["raw"]),
            tr("ui.rear_camera.fault_stored" if status["b2010_stored"] else "ui.rear_camera.no_fault"),
        ]
        if result is not None:
            lines.append(tr("ui.rear_camera.read_angles", **{name: f"{result[name]:.2f}" for name in ANGLES}))
        self.lbl_status.setText("\n".join(lines))
        set_tone(self.lbl_status, "ok" if good else "warn")
        self.fit_height()

    # operations ──
    def read_status(self) -> None:
        if self.runner.is_busy or not ensure_ready(self.conn, self):
            return
        port, interface = self.conn.port, self.conn.interface

        def done(res: dict[str, Any]) -> None:
            result = res["result"]
            angles = tuple(result[name] for name in ANGLES) if result and res["status"]["calibrated"] else None
            # A failed calibration stores its angles too: only finished ones may be copied.
            self._read_angles = angles if angles and all(abs(v) <= RVC_MAX_ANGLE for v in angles) else None  # type: ignore[assignment]
            self._show_status(res["camera"], res["status"], result)
            self._on_busy(self.runner.is_busy)

        self.runner.run_task(
            tr("ui.rear_camera.read_status"),
            lambda rep: can_rvc_status(port, interface=interface, reporter=rep),
            on_success=done,
        )

    def _calibrate(self, title: str, kind: str, confirm: str = "", **kwargs: Any) -> None:
        if self.runner.is_busy or not ensure_ready(self.conn, self):
            return
        if confirm and not self._confirm(title, confirm):
            return
        try:
            folder: Path = new_session(self.conn.out_dir, "rear_camera_6C", kind, dumps=not confirm)
        except OSError as exc:
            QMessageBox.warning(self, tr("common.session_folder_error"), str(exc))
            return
        port, interface, via_gateway = self.conn.port, self.conn.interface, self.via_gateway
        task: Callable[[Any], dict[str, Any]] = lambda rep: can_rvc_calibrate(  # noqa: E731
            port,
            folder,
            interface=interface,
            log_path=folder / "can_trace.jsonl",
            via_gateway=via_gateway,
            reporter=rep,
            **kwargs,
        )
        self.runner.run_task(
            title,
            task,
            on_success=lambda res: self._show_status(res["camera"], res["status"]),
            resolve_path=lambda _res: folder,
        )

    def _confirm(self, title: str, text: str) -> bool:
        yes, no = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
        return QMessageBox.question(self, title, text, yes | no, no) == yes

    def save_backup(self) -> None:
        self._calibrate(tr("ui.rear_camera.save_backup"), "backup")

    def write_angles(self) -> None:
        angles = self.angles
        shown = {name: f"{value:.2f}" for name, value in zip(ANGLES, angles, strict=True)}
        self._calibrate(
            tr("ui.rear_camera.write_angles"),
            "angles",
            tr("ui.rear_camera.confirm_angles", **shown),
            angles=angles,
            height=self.camera_height,
            clear_fault=self.chk_clear.isChecked(),
        )

    def write_saved(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, tr("ui.rear_camera.write_saved"), str(self.conn.out_dir), "camera_bank*.bin (*.bin);;* (*)"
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
            "restore",
            tr("ui.rear_camera.confirm_saved", file=Path(path).name),
            restore=block,
            clear_fault=self.chk_clear.isChecked(),
        )

    def clear_fault(self) -> None:
        self._calibrate(
            tr("ui.rear_camera.only_clear"), "clear_fault", tr("ui.rear_camera.confirm_clear"), clear_fault=True
        )

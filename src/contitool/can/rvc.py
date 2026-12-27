"""Live calibration of the `6C` rear view camera (`5Q0 980 556`, SW `0231`).

UDS (`0x769 -> 0x7D3`) identifies the camera and handles its faults. Memory goes over the camera's own XCP channel
(`0x1BFF4E00 -> 0x1BFF4E01`), which needs no unlock. A gateway in normal operation is not known to route these 29-bit
IDs, so behind a `19 J533` the RAM bridge to Infotainment CAN carries them.

Derived from the firmware of SW `0231`; not yet confirmed on a real camera.
"""

from __future__ import annotations

import contextlib
import json
import struct
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from contitool.can.bridge import ensure_dpdu_rx_allowlist, j533_can_bridge
from contitool.can.transport import TRANSPORT_ERRORS, J533CanLink, UdsNegativeResponse, UnexpectedUdsResponse
from contitool.core.rvc import (
    RVC_BANK_SIZE,
    RVC_BANKS,
    RVC_CALIBRATED_STATE,
    RVC_DTC_NOT_CALIBRATED,
    RVC_FACTORY_SIZE,
    RVC_FLASH,
    RVC_LENS_ADDR,
    RVC_LENS_SIZE,
    RVC_PART_PREFIX,
    RVC_PROJECT_ADDR,
    RVC_PROJECT_SIZE,
    RVC_SECTOR,
    RVC_SW_VERSION,
    RvcCamera,
    RvcRefused,
    rvc_active_bank,
    rvc_bank_calibrated,
    rvc_bank_info,
    rvc_block_from_angles,
    rvc_check_angles,
    rvc_check_restore,
    rvc_parse_project,
    rvc_seal_bank,
)
from contitool.i18n import tr
from contitool.progress import NULL_REPORTER, OperationReporter

RVC_UDS_TX_ID, RVC_UDS_RX_ID = 0x769, 0x7D3
RVC_XCP_TX_ID, RVC_XCP_RX_ID = 0x1BFF4E00, 0x1BFF4E01
RVC_REPORT = "camera_report.json"
RVC_GATEWAY_CHANNEL = 4  # Infotainment CAN
RVC_BRIDGE_RX_FILTER: tuple[tuple[int, bool], ...] = ((RVC_UDS_RX_ID, False), (RVC_XCP_RX_ID, True))

_STATUS_RAM = 0x10000DFF  # state, progress, restarts, flags, error (DID 0x1A14)
_STATUS_EEPROM = (0x70019B, 0x7003DB)
# The picture chip uses the same flash. It has to be stopped, and stays so for about 10 s after each keep-alive.
_HOLD_REQUEST, _HOLD_KEEP, _HOLD_BUSY, _HOLD_MODE = 0x100055C8, 0x100055CD, 0x100055CE, 0x100055CF
_SESSION_KEY = 0x0001D6C6  # key = seed + this, session 0x4F
_WAKE_INTERVAL = 0.2
_LINK_ERRORS = (*TRANSPORT_ERRORS, UdsNegativeResponse, UnexpectedUdsResponse, RvcRefused)


def _send_wake(link: J533CanLink, n: int) -> None:
    """Network management and terminal 15, as the gateway sends them."""
    from contitool.can.fpke import build_fpke_drive_frame

    link.send_frame(0x17F00010, bytes.fromhex("20100000000000") + (b"\x80" if n & 1 else b"\x00"))
    link.send_frame(0x1B000010, bytes.fromhex("1040000000000000"))
    link.send_frame(0x3C0, build_fpke_drive_frame(0x3C0, n & 0x0F, kl15=True))


def probe_rvc_with_wake(link: J533CanLink, *, may_wake: bool) -> tuple[bool, bool]:
    """For the bus scan: does a camera without a gateway answer? A sleeping one on the bench is woken first."""
    from contitool.can.ecus import _probe_uds_1003

    ok, in_fbl = _probe_uds_1003(link, RVC_UDS_TX_ID, RVC_UDS_RX_ID, timeout=0.5)
    for attempt in range(3 if may_wake and not ok else 0):
        for n in range(4):
            _send_wake(link, 4 * attempt + n)
            time.sleep(_WAKE_INTERVAL)
        ok, in_fbl = _probe_uds_1003(link, RVC_UDS_TX_ID, RVC_UDS_RX_ID, timeout=0.5)
        if ok:
            break
    return ok, in_fbl


class RvcCanLink(J533CanLink):
    """UDS and XCP of the camera. With `keep_awake` it replaces the silent gateway's wake-up frames."""

    UDS_TX_ID = RVC_UDS_TX_ID
    UDS_RX_ID = RVC_UDS_RX_ID
    UDS_FC_PAD = 0xAA

    def __init__(self, port: str, *, keep_awake: bool = False, **kwargs: Any) -> None:
        self.keep_awake = keep_awake
        self._wake_count = 0
        self._last_wake = 0.0
        super().__init__(port, **kwargs)

    # wake-up ──
    def wake(self) -> None:
        _send_wake(self, self._wake_count)
        self._wake_count += 1
        self._last_wake = time.monotonic()

    def _refresh_wake(self) -> None:
        if self.keep_awake and time.monotonic() - self._last_wake >= _WAKE_INTERVAL:
            self.wake()

    def wait(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            self._refresh_wake()
            time.sleep(min(left, 0.05))

    # UDS ──
    def uds(self, request: bytes, *, timeout: float = 2.0, resend: bool = True) -> bytes:
        self._refresh_wake()
        return self.request_uds(request, timeout=timeout, resend=resend)

    def read_did(self, did: int) -> bytes:
        return self.uds(b"\x22" + did.to_bytes(2, "big"))[3:]

    # XCP: one 8 byte frame per command, numbers low byte first ──
    def xcp(self, command: bytes, *, timeout: float = 1.0) -> bytes:
        self._refresh_wake()
        self.send_frame(RVC_XCP_TX_ID, command, pad=0x00)
        reply = bytes(self.receive_frame(RVC_XCP_RX_ID, timeout=timeout).data)
        if reply[:1] != b"\xff":
            raise RuntimeError(tr("can.rvc.xcp_refused", command=f"{command[0]:02X}", reply=reply.hex(" ").upper()))
        return reply

    def xcp_connect(self) -> None:
        self.drain_rx(quick=True)
        try:
            self.xcp(b"\xff\x00")
        except TimeoutError as exc:
            raise TimeoutError(tr("can.rvc.no_xcp_answer")) from exc

    def _set_address(self, address: int) -> None:
        self.xcp(struct.pack("<B3xI", 0xF6, address))

    def read(self, address: int, size: int) -> bytes:
        self._set_address(address)
        out = b""
        while len(out) < size:
            n = min(7, size - len(out))
            part = self.xcp(bytes((0xF5, n)))[1 : 1 + n]
            if len(part) != n:
                raise RuntimeError(tr("can.rvc.xcp_refused", command="F5", reply=part.hex(" ").upper()))
            out += part
        return out

    def write(self, address: int, data: bytes) -> None:
        self._set_address(address)
        while data:
            n = min(6, len(data), 256 - address % 256)  # never across a flash page
            self.xcp(bytes((0xF0, n)) + data[:n])
            address, data = address + n, data[n:]

    # flash ──
    def hold_flash(self) -> None:
        self.write(_HOLD_MODE, b"\x01")
        self.write(_HOLD_BUSY, b"\x01")
        self.write(_HOLD_REQUEST, b"\x01")
        for _ in range(100):
            self.wait(0.02)
            if self.read(_HOLD_BUSY, 1) == b"\x00":
                self.check_hold()
                return
        raise RuntimeError(tr("can.rvc.picture_not_stopped"))

    def check_hold(self) -> None:
        if self.read(_HOLD_MODE, 1) != b"\x01":
            raise RuntimeError(tr("can.rvc.picture_not_stopped"))

    def keep_hold(self) -> None:
        self.write(_HOLD_KEEP, b"\x01")

    def read_flash(self, address: int, size: int, reporter: OperationReporter = NULL_REPORTER) -> bytes:
        out = b""
        while len(out) < size:
            reporter.check_cancelled()
            self.keep_hold()
            self.check_hold()
            out += self.read(address + len(out), min(0x200, size - len(out)))
        self.check_hold()
        return out

    def erase_bank(self, address: int) -> None:
        if address not in RVC_BANKS:
            raise ValueError("only the two calibration banks may be erased")
        self._set_address(address)
        self.xcp(struct.pack("<B3xI", 0xD1, RVC_SECTOR), timeout=5.0)


# ── Steps ──
def _status(link: RvcCanLink) -> dict[str, Any]:
    raw = link.read_did(0x1A14)
    if len(raw) != 5:
        raise RuntimeError(tr("can.rvc.unexpected_answer", did="1A14"))
    out: dict[str, Any] = {
        "calibrated": raw[0] == RVC_CALIBRATED_STATE and raw[4] == 0,
        "state": raw[0],
        "progress": raw[1],
        "error": raw[4],
        "raw": raw.hex(" ").upper(),
    }
    dtcs = link.uds(b"\x19\x02\xff")
    codes = {int.from_bytes(dtcs[i : i + 3], "big"): dtcs[i + 3] for i in range(3, len(dtcs) - 3, 4)}
    out["b2010_stored"] = RVC_DTC_NOT_CALIBRATED in codes
    out["dtcs"] = [f"{code:06X}:{status:02X}" for code, status in codes.items()]
    return out


def _identify(link: RvcCanLink) -> dict[str, str]:
    part, sw = (link.read_did(did).decode("ascii", "replace").strip(" \x00") for did in (0xF187, 0xF189))
    return {"part": part, "sw": sw}


def _result_angles(link: RvcCanLink) -> dict[str, float] | None:
    """DID `0x1500`: result of the last calibration run, also of a failed one."""
    try:
        raw = link.read_did(0x1500)
    except UdsNegativeResponse:
        return None
    if len(raw) != 28:
        return None
    names = ("alpha", "beta", "gamma", "x_mm", "y_mm", "z_mm", "pixel_error")
    return dict(zip(names, (round(v, 3) for v in struct.unpack(">7f", raw)), strict=True))


@contextlib.contextmanager
def _open(
    port: str,
    *,
    interface: str,
    bus: Any | None,
    log_path: Path | None,
    via_gateway: bool,
    gateway_channel: int,
    reporter: OperationReporter,
) -> Iterator[RvcCanLink]:
    if not via_gateway:
        with RvcCanLink(port, interface=interface, bus=bus, log_path=log_path) as link:
            if bus is None:
                ensure_dpdu_rx_allowlist(interface, link.bus, RVC_BRIDGE_RX_FILTER)
            yield link
        return
    with (
        j533_can_bridge(
            port,
            interface=interface,
            target_channel=gateway_channel,
            bus=bus,
            target_rx_filter=RVC_BRIDGE_RX_FILTER,
            reporter=reporter,
        ) as bridge,
        RvcCanLink(port, interface=interface, bus=bridge.bus, log_path=log_path, keep_awake=True) as link,
    ):
        yield link


def _connect(link: RvcCanLink) -> dict[str, str]:
    """Wake the camera and make sure that all addresses are right for it."""
    for attempt in range(4):
        try:
            link.wait(0.6)
            link.uds(b"\x10\x03", timeout=0.6)
            break
        except TimeoutError as exc:
            if attempt == 3:
                raise TimeoutError(tr("can.rvc.camera_does_not_answer")) from exc
            link.keep_awake = True  # a camera on the bench. In a car the gateway sends these frames itself
    ident = _identify(link)
    if not ident["part"].replace(" ", "").startswith(RVC_PART_PREFIX) or ident["sw"] != RVC_SW_VERSION:
        raise RvcRefused(tr("can.rvc.unsupported_camera", part=ident["part"], sw=ident["sw"]))
    return ident


def _restart(link: RvcCanLink) -> None:
    link.uds(b"\x10\x03")
    link.uds(b"\x11\x02", resend=False)
    link.wait(5.0)


def _backup(link: RvcCanLink, out_dir: Path, ident: dict[str, str], reporter: OperationReporter) -> list[bytes]:
    link.hold_flash()
    banks = [link.read_flash(a, RVC_BANK_SIZE, reporter) for a in RVC_BANKS]
    status = link.read(_STATUS_RAM, 5)
    out_dir.mkdir(parents=True, exist_ok=True)
    for i, bank in enumerate(banks):
        with (out_dir / f"camera_bank{i}.bin").open("xb") as f:  # never overwrite an earlier backup
            f.write(bank)
    info = {"camera": ident, "status": status.hex(" ").upper(), "banks": [rvc_bank_info(b) for b in banks]}
    with (out_dir / "camera.json").open("x", encoding="utf-8") as f:
        json.dump(info, f, ensure_ascii=False, indent=2)
    reporter.success(tr("can.rvc.backup_saved", folder=out_dir))
    return banks


def _write_bank(link: RvcCanLink, banks: list[bytes], block: bytes, reporter: OperationReporter) -> bytes:
    """Write to the bank that is not in use, so the present calibration survives a failed write."""
    used = rvc_active_bank(banks)
    target = RVC_BANKS[1 - used]
    block = rvc_seal_bank(block, banks[used][0] + 1)
    reporter.info(tr("can.rvc.writing_bank", bank=1 - used, kept=used))
    with reporter.uninterruptible():
        link.keep_hold()
        link.check_hold()
        try:
            link.erase_bank(target)
            if link.read(target, RVC_BANK_SIZE) != b"\xff" * RVC_BANK_SIZE:
                raise RuntimeError(tr("can.rvc.bank_not_written"))
            for pos in range(1, RVC_BANK_SIZE, 60):
                link.keep_hold()
                link.write(target + pos, block[pos : pos + 60])
            link.write(target, block[:1])  # the number last: without it the camera ignores the bank
            link.keep_hold()
            if link.read(target, RVC_BANK_SIZE) != block:
                raise RuntimeError(tr("can.rvc.bank_not_written"))
            link.check_hold()
        except BaseException:
            with contextlib.suppress(*_LINK_ERRORS, RuntimeError):
                link.erase_bank(target)
            raise
    reporter.success(tr("can.rvc.bank_written"))
    return block


def _set_calibrated(link: RvcCanLink, banks: list[bytes], reporter: OperationReporter) -> None:
    if not rvc_bank_calibrated(banks[rvc_active_bank(banks)]):
        raise RvcRefused(tr("can.rvc.nothing_calibrated"))
    old = link.read(_STATUS_RAM, 5)
    new = bytes((RVC_CALIBRATED_STATE, 100, old[2], old[3], 0))
    link.write(_STATUS_RAM, new)
    if link.read_did(0x1A14) != new:
        raise RuntimeError(tr("can.rvc.status_not_saved"))
    link.wait(1.0)  # the camera's own check has to pass first, or the fault comes back
    link.uds(b"\x14\xff\xff\xff", timeout=5.0)
    # A correct key makes the camera save the status to its EEPROM. One try only: three wrong keys block the access.
    link.uds(b"\x10\x03")
    link.uds(b"\x10\x4f")
    seed = int.from_bytes(link.uds(b"\x27\x03")[2:6], "big")
    if seed == 0:
        raise RuntimeError(tr("can.rvc.status_not_saved"))
    link.uds(b"\x27\x04" + ((seed + _SESSION_KEY) & 0xFFFFFFFF).to_bytes(4, "big"), resend=False)
    link.wait(1.0)
    if any(link.read(a, 5) != new for a in _STATUS_EEPROM):
        raise RuntimeError(tr("can.rvc.status_not_saved"))
    reporter.success(tr("can.rvc.status_saved"))


# ── Report of a session ──
def _save_report(folder: Path, report: dict[str, Any]) -> None:
    (folder / RVC_REPORT).write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def rvc_load_report(folder: Path) -> dict[str, Any]:
    """What an earlier read saved. Raises `ValueError` when it is not a camera report."""
    report = json.loads((folder / RVC_REPORT).read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not all(isinstance(report.get(k), dict) for k in ("camera", "status")):
        raise ValueError(tr("can.rvc.no_report", file=RVC_REPORT))
    return report


# ── Operations ──
def can_rvc_status(
    port: str,
    *,
    interface: str = "slcan",
    bus: Any | None = None,
    log_path: Path | None = None,
    out_dir: Path | None = None,
    reporter: OperationReporter = NULL_REPORTER,
) -> dict[str, Any]:
    """Identification, calibration status and angles. UDS only, any software version, no bridge needed."""
    with RvcCanLink(port, interface=interface, bus=bus, log_path=log_path) as link, link.uds_session():
        report = {"camera": _identify(link), "status": _status(link), "result": _result_angles(link)}
    if out_dir is not None:
        _save_report(out_dir, report)
    return report


def can_rvc_calibrate(
    port: str,
    out_dir: Path,
    *,
    angles: tuple[float, float, float] | None = None,
    height: float | None = None,
    restore: bytes | None = None,
    clear_fault: bool = False,
    interface: str = "slcan",
    bus: Any | None = None,
    log_path: Path | None = None,
    via_gateway: bool = False,
    gateway_channel: int = RVC_GATEWAY_CHANNEL,
    reporter: OperationReporter = NULL_REPORTER,
) -> dict[str, Any]:
    """Back up both banks, then optionally write angles or a saved bank, and set the status to calibrated.

    Without `angles`, `restore` and `clear_fault` it is only the backup."""
    if angles is not None and restore is not None:
        raise ValueError("angles and restore exclude each other")
    if angles is not None:
        rvc_check_angles(*angles, height)
    with _open(
        port,
        interface=interface,
        bus=bus,
        log_path=log_path,
        via_gateway=via_gateway,
        gateway_channel=gateway_channel,
        reporter=reporter,
    ) as link:
        ident = _connect(link)
        reporter.info(tr("can.rvc.camera_found", part=ident["part"], sw=ident["sw"]))
        try:
            link.xcp_connect()
            banks = _backup(link, out_dir, ident, reporter)
            if angles is not None or restore is not None:
                project = rvc_parse_project(link.read_flash(RVC_PROJECT_ADDR, RVC_PROJECT_SIZE, reporter))
                if restore is not None:
                    rvc_check_restore(restore, project)
                    block = restore
                else:
                    assert angles is not None
                    camera = RvcCamera.parse(
                        link.read_flash(RVC_FLASH, RVC_FACTORY_SIZE, reporter),
                        link.read_flash(RVC_LENS_ADDR, RVC_LENS_SIZE, reporter),
                    )
                    block = rvc_block_from_angles(banks[rvc_active_bank(banks)], camera, project, angles, height)
                target = 1 - rvc_active_bank(banks)
                banks[target] = _write_bank(link, banks, block, reporter)
            if clear_fault:
                _set_calibrated(link, banks, reporter)
        except BaseException:
            try:
                _restart(link)  # starts the picture again
            except (*_LINK_ERRORS, RuntimeError):
                reporter.warning(tr("can.rvc.restart_failed"))
            raise
        _restart(link)
        result = {
            "camera": ident,
            "backup": str(out_dir),
            "banks": [rvc_bank_info(b) for b in banks],
            "status": _status(link),
            "result": _result_angles(link),
        }
    _save_report(out_dir, result)
    if clear_fault and (not result["status"]["calibrated"] or result["status"]["b2010_stored"]):
        raise RuntimeError(tr("can.rvc.fault_came_back", status=result["status"]["raw"]))
    return result

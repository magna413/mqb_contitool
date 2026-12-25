"""6C rear view camera: calibration block, picture geometry and the live sequence on a simulated camera."""

from __future__ import annotations

import contextlib
import json
import math
import struct
from pathlib import Path
from types import SimpleNamespace

import can
import pytest

from contitool.can import rvc as live
from contitool.can.hw_applets import build_j533_can_bridge_applet
from contitool.can.payloads import build_loader_packet
from contitool.cli.main import build_arg_parser, main
from contitool.core import rvc
from contitool.core.rvc import RvcRefused

PROJECT = b"TEST0_00001A"
STATUS_EEPROM = (0x70019B, 0x7003DB)
RAM, RAM_SIZE = 0x10000000, 0x7DC0


def _factory() -> bytes:
    out = bytearray(rvc.RVC_FACTORY_SIZE)
    struct.pack_into("<2H6f", out, 0x70, 640, 488, 0.0056, 0.0056, 319.5, 243.5, 1.0, 0.84812)
    a = math.radians(30)
    r = (1, 0, 0, 0, math.cos(a), -math.sin(a), 0, math.sin(a), math.cos(a))
    height, back = 850.0, 70.0
    t = (0.0, math.cos(a) * height - math.sin(a) * back, math.sin(a) * height + math.cos(a) * back)
    struct.pack_into("<3f9f", out, 0x160, *t, *r)
    points = [(x, z) for z in (600, 1100, 1700, 2500) for x in (-1200, -400, 400, 1200)]
    struct.pack_into("<3H", out, 0x132, len(points), 0, 1000)
    x = z = None
    for i, point in enumerate(points):
        if x is None or z is None:
            x, z = 0, 1000  # the first point comes from the header
        else:
            struct.pack_into("<b", out, 0x19F + i, (point[0] - x) // 100)
            struct.pack_into("<b", out, 0x1BF + i, (point[1] - z) // 100)
            x, z = point
    struct.pack_into("<H", out, 0x1E0, rvc.rvc_crc16(out[:0x1E0]))
    return bytes(out)


def _lens() -> bytes:
    angles = [math.radians(i / 10) for i in range(900)]
    return struct.pack("<1800f", *(v for a in angles for v in (0.84812 * a, 0.84812 * math.tan(a))))


def _bank(number: int, *, calibrated: bool, project: bytes = PROJECT) -> bytes:
    raw = bytearray(rvc.RVC_BANK_SIZE)
    raw[0x1A4:0x1B0] = project if calibrated else b"CALIB_INCOMP"
    return rvc.rvc_seal_bank(bytes(raw), number)


class CameraBus:
    """The camera as its firmware reads. It proves that the code fits the notes, not that the notes are right."""

    def __init__(self, *, own_xcp: bool = True, awake: bool = True, calibrated: bool = False) -> None:
        self.own_xcp, self.awake = own_xcp, awake
        self.part, self.sw = b"5Q0980556B ", b"0231"
        self.flash = {rvc.RVC_FLASH: bytearray(_factory()), rvc.RVC_LENS_ADDR: bytearray(_lens())}
        self.flash[rvc.RVC_PROJECT_ADDR] = bytearray(PROJECT + struct.pack("<H", rvc.rvc_crc16(PROJECT)))
        self.flash[rvc.RVC_BANKS[0]] = bytearray(b"\xff" * rvc.RVC_SECTOR)
        self.flash[rvc.RVC_BANKS[1]] = bytearray(_bank(2, calibrated=calibrated).ljust(rvc.RVC_SECTOR, b"\xff"))
        self.eeprom = bytearray(0x800)
        for a in STATUS_EEPROM:
            self.eeprom[a - 0x700000 : a - 0x700000 + 5] = bytes.fromhex("00000000FF")
        self.now, self.rx, self.wakes = 0.0, [], 0
        self.break_after: int | None = None
        self.fault, self.restarts = True, 0
        self.boot()

    def boot(self) -> None:
        self.ram = bytearray(RAM_SIZE)
        start = STATUS_EEPROM[0] - 0x700000
        self.ram[0xDFF:0xE04] = self.eeprom[start : start + 5]
        self.session, self.seed, self.mta, self.connected, self.held_until = 1, 0, 0, False, -1.0
        self.pending = b""
        self.pass_time(0.0)

    def pass_time(self, seconds: float) -> None:
        self.now += seconds
        if self.ram[0xDFF] != 5:
            self.fault = True

    def bank(self, i: int) -> bytes:
        return bytes(self.flash[rvc.RVC_BANKS[i]][: rvc.RVC_BANK_SIZE])

    def _hold(self) -> bool:
        r = self.ram
        if r[0x55CF] and (r[0x55C8] or r[0x55CD]):
            r[0x55C8] = r[0x55CD] = r[0x55CE] = 0
            self.held_until = self.now + 10
        if 0 <= self.held_until < self.now:
            r[0x55C8:0x55D0] = bytes(8)
            self.held_until = -1.0
        return self.held_until >= 0

    def _area(self, address: int, size: int) -> tuple[bytearray, int]:
        for start, mem in ((RAM, self.ram), (0x700000, self.eeprom)):
            if start <= address and address + size <= start + len(mem):
                return mem, address - start
        for start, mem in self.flash.items():
            if start <= address and address + size <= start + len(mem):
                assert self._hold(), "flash used while the picture chip runs"
                return mem, address - start
        raise AssertionError(f"address {address:X}")

    # python-can bus ──
    def send(self, msg: can.Message, timeout: float | None = None) -> None:
        self.now += 0.001
        data = bytes(msg.data)
        if msg.arbitration_id in (0x17F00010, 0x1B000010, 0x3C0):
            self.wakes, self.awake = self.wakes + 1, True
        elif not self.awake:
            return
        elif msg.arbitration_id == live.RVC_XCP_TX_ID:
            assert msg.is_extended_id and len(data) == 8
            if self.own_xcp:
                self.rx.append((live.RVC_XCP_RX_ID, self._xcp(data).ljust(8, b"\0")))
        elif msg.arbitration_id == live.RVC_UDS_TX_ID and data[0] >> 4 == 0:
            self._answer(self._uds(data[1 : 1 + data[0]]))
        elif msg.arbitration_id == live.RVC_UDS_TX_ID and data[0] >> 4 == 3 and self.pending:
            for n, pos in enumerate(range(0, len(self.pending), 7), 1):
                self.rx.append((live.RVC_UDS_RX_ID, (bytes((0x20 | n & 15,)) + self.pending[pos : pos + 7]).ljust(8, b"\xaa")))
            self.pending = b""

    def recv(self, timeout: float | None = None) -> can.Message | None:
        if not self.rx:
            return None
        arb, data = self.rx.pop(0)
        return can.Message(arbitration_id=arb, data=data, is_extended_id=arb > 0x7FF)

    def shutdown(self) -> None:
        pass

    def _answer(self, reply: bytes) -> None:
        if len(reply) <= 7:
            self.rx.append((live.RVC_UDS_RX_ID, (bytes((len(reply),)) + reply).ljust(8, b"\xaa")))
        else:
            self.rx.append((live.RVC_UDS_RX_ID, struct.pack(">H", 0x1000 | len(reply)) + reply[:6]))
            self.pending = reply[6:]

    def _uds(self, q: bytes) -> bytes:
        status = bytes(self.ram[0xDFF:0xE04])
        if q[0] == 0x10:
            self.session, self.seed = q[1], 0
            return bytes((0x50, q[1], 0, 0x32, 1, 0xF4))
        if q == b"\x11\x02":
            self.restarts += 1
            self.boot()
            return b"\x51\x02"
        if q[0] == 0x22:
            values = {0xF187: self.part, 0xF189: self.sw, 0x1A14: status, 0x1500: struct.pack(">7f", 1.5, -0.5, 0.25, 0, 0, 8, 0.3)}
            value = values.get(int.from_bytes(q[1:3], "big"))
            return b"\x62" + q[1:3] + value if value is not None else b"\x7f\x22\x31"
        if q == b"\x27\x03" and self.session == 0x4F:
            self.seed = 0xFFFFFF00
            return b"\x67\x03" + self.seed.to_bytes(4, "big")
        if q[:2] == b"\x27\x04" and self.seed:
            assert int.from_bytes(q[2:], "big") == (self.seed + 0x1D6C6) & 0xFFFFFFFF
            for a in STATUS_EEPROM:
                self.eeprom[a - 0x700000 : a - 0x700000 + 5] = status
            return b"\x67\x04"
        if q == b"\x14\xff\xff\xff":
            self.fault = status[0] != 5
            return b"\x54"
        if q == b"\x19\x02\xff":
            return b"\x59\x02\xff" + (b"\xa0\x10\x00\x2f" if self.fault else b"")
        return bytes((0x7F, q[0], 0x11))

    def _xcp(self, d: bytes) -> bytes:
        value = struct.unpack_from("<I", d, 4)[0]
        self._hold()
        if d[0] == 0xFF:
            self.connected = True
            return b"\xff\x15\x80\x08"
        assert self.connected
        if d[0] == 0xF6:
            self.mta = value
            return b"\xff"
        if d[0] == 0xF5:
            mem, pos = self._area(self.mta, d[1])
            self.mta += d[1]
            return b"\xff" + mem[pos : pos + d[1]]
        if d[0] == 0xD1:
            assert self.mta in rvc.RVC_BANKS and value == rvc.RVC_SECTOR
            mem, pos = self._area(self.mta, value)
            mem[pos : pos + value] = b"\xff" * value
            return b"\xff"
        assert d[0] == 0xF0
        mem, pos = self._area(self.mta, d[1])
        data = d[2 : 2 + d[1]]
        if mem is not self.ram:
            assert self.mta // 256 == (self.mta + d[1] - 1) // 256, "write across a flash page"
            if self.break_after is not None:
                self.break_after -= 1
                if self.break_after == 0:
                    data = b"\xff" * len(data)  # this write is lost
            data = bytes(a & b for a, b in zip(mem[pos:], data, strict=False))
        mem[pos : pos + d[1]] = data
        self.mta += d[1]
        self._hold()
        return b"\xff"


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    def wait(link: live.RvcCanLink, seconds: float) -> None:
        link._refresh_wake()
        link.bus.pass_time(seconds)

    monkeypatch.setattr(live.RvcCanLink, "wait", wait)


def _run(bus: CameraBus, folder: Path, **kwargs):
    return live.can_rvc_calibrate("", folder, bus=bus, **kwargs)


def _different(a: bytes, b: bytes) -> set[int]:
    return {i for i, (x, y) in enumerate(zip(a, b, strict=True)) if x != y}


# ── Offline ──
def test_picture_set_matches_the_reference_calculation() -> None:
    camera = rvc.RvcCamera.parse(_factory(), _lens())
    assert camera.nominal_height == pytest.approx(850, abs=0.01)
    assert camera.angles == pytest.approx((30, 0, 0), abs=1e-4)
    for args, expected in REFERENCE.items():
        assert rvc.rvc_picture_set(camera, *args).hex() == expected


def test_nominal_angles_leave_the_picture_unchanged() -> None:
    raw = rvc.rvc_picture_set(rvc.RvcCamera.parse(_factory(), _lens()), 0, 0, 0)
    x1, y1, o1, g1, h1, i1 = struct.unpack_from("<2hi3h", raw, 6)
    x2, y2, o2, g2, h2, i2 = struct.unpack_from("<2hi3h", raw, 20)
    assert (y1, o1, g1, h1, x2, o2, g2, h2) == (0,) * 8
    assert x1 == y2 and i1 == i2 == 8 * x1


def test_bank_choice_and_checksums() -> None:
    a, b = _bank(4, calibrated=True), _bank(5, calibrated=False)
    assert rvc.rvc_active_bank([a, b]) == 1 and rvc.rvc_active_bank([b, a]) == 0
    broken = bytes((b[0], b[1] ^ 1)) + b[2:]
    assert not rvc.rvc_bank_ok(broken) and rvc.rvc_active_bank([a, broken]) == 0
    assert rvc.rvc_bank_calibrated(a) and not rvc.rvc_bank_calibrated(b)
    with pytest.raises(RvcRefused):
        rvc.rvc_active_bank([broken, broken])
    with pytest.raises(RvcRefused):
        rvc.rvc_active_bank([_bank(0xFD, calibrated=True), a])


@pytest.mark.parametrize("angles", [(5.1, 0, 0), (0, -6, 0), (0, 0, math.nan)])
def test_wrong_angles_are_refused_before_the_bus_is_opened(angles, tmp_path: Path) -> None:
    with pytest.raises(RvcRefused):
        live.can_rvc_calibrate("", tmp_path / "x", angles=angles, bus=None, interface="nonexistent")


# ── Live sequence ──
def test_angles_and_fault(tmp_path: Path) -> None:
    bus = CameraBus()
    before = bus.bank(1)
    result = _run(bus, tmp_path / "s", angles=(1.2, -0.4, 0.3), clear_fault=True)
    assert bus.bank(1) == before, "the bank in use must stay"
    assert rvc.rvc_bank_calibrated(bus.bank(0)) and bus.bank(0)[0] == 3
    assert result["banks"][0]["alpha"] == 1.2 and result["banks"][0]["dataset"] == PROJECT.decode()
    assert result["status"]["calibrated"] and not result["status"]["b2010_stored"]
    assert (tmp_path / "s" / "camera_bank1.bin").read_bytes() == before
    assert bus.wakes == 0, "no gateway frames while the camera answers"
    assert bus.restarts == 1


def test_status_is_not_faked_without_a_calibration(tmp_path: Path) -> None:
    bus = CameraBus()
    with pytest.raises(RvcRefused):
        _run(bus, tmp_path / "s", clear_fault=True)
    assert bus.ram[0xDFF] == 0 and bus.fault and bus.restarts == 1


def test_restore_copies_the_block_and_checks_the_dataset(tmp_path: Path) -> None:
    bus = CameraBus()
    saved = _bank(9, calibrated=True)
    _run(bus, tmp_path / "a", restore=saved, clear_fault=True)
    assert bus.bank(0)[0] == 3 and _different(bus.bank(0), saved) <= {0, 0x16, 0x17, 0x1F2, 0x1F3}
    flash = {k: bytes(v) for k, v in bus.flash.items()}
    for wrong in (_bank(1, calibrated=True, project=b"OTHER_00002B"), _bank(1, calibrated=False), b"", saved[:-1]):
        with pytest.raises(RvcRefused):
            _run(bus, tmp_path / f"b{len(wrong)}{wrong[0x1A4:0x1A6].hex()}", restore=wrong)
    assert flash == {k: bytes(v) for k, v in bus.flash.items()}


def test_failed_write_keeps_the_old_calibration(tmp_path: Path) -> None:
    bus = CameraBus(calibrated=True)
    before, bus.break_after = bus.bank(1), 40
    with pytest.raises(RuntimeError):
        _run(bus, tmp_path / "s", angles=(1.0, 0.0, 0.0), clear_fault=True)
    assert bus.bank(1) == before and not rvc.rvc_bank_ok(bus.bank(0))
    assert bus.fault and bus.restarts == 1


def test_no_xcp_or_other_camera_changes_nothing(tmp_path: Path) -> None:
    for name, bus in (("xcp", CameraBus(own_xcp=False)), ("sw", CameraBus()), ("part", CameraBus())):
        if name == "sw":
            bus.sw = b"0250"
        if name == "part":
            bus.part = b"5Q0980568B "
        flash = {k: bytes(v) for k, v in bus.flash.items()}
        with pytest.raises((RvcRefused, TimeoutError)):
            _run(bus, tmp_path / name, angles=(1.0, 0.0, 0.0))
        assert flash == {k: bytes(v) for k, v in bus.flash.items()} and not (tmp_path / name).exists()


def test_sleeping_bench_camera_is_woken(tmp_path: Path) -> None:
    bus = CameraBus(awake=False)
    _run(bus, tmp_path / "s")
    assert bus.wakes and (tmp_path / "s" / "camera.json").exists()


def test_gateway_bridge_goes_to_infotainment_can(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bus, seen = CameraBus(awake=False), []

    @contextlib.contextmanager
    def bridge(port, **kwargs):
        seen.append(kwargs)
        yield SimpleNamespace(bus=bus)

    monkeypatch.setattr(live, "j533_can_bridge", bridge)
    _run(bus, tmp_path / "s", angles=(1.0, 0.0, 0.0), via_gateway=True)
    assert len(seen) == 1 and seen[0]["target_channel"] == 4 and bus.wakes >= 1
    assert set(seen[0]["target_rx_filter"]) == {(0x7D3, False), (0x1BFF4E01, True)}
    build_loader_packet(build_j533_can_bridge_applet(4, target_rx_filter=seen[0]["target_rx_filter"]))


def test_status_reads_the_angles_to_copy() -> None:
    result = live.can_rvc_status("", bus=CameraBus())
    assert result["result"]["alpha"] == 1.5 and result["result"]["beta"] == -0.5
    assert result["status"]["b2010_stored"] and not result["status"]["calibrated"]


# ── CLI ──
@pytest.mark.parametrize(
    "argv",
    [
        ["angles", "--model", "superb"],  # no --yes
        ["angles", "--alpha", "1", "--yes"],
        ["angles", "--model", "superb", "--alpha", "1", "--yes"],
        ["angles", "--alpha", "9", "--beta", "0", "--gamma", "0", "--yes"],
        ["restore", "--yes"],
    ],
)
def test_cli_refuses_incomplete_commands(argv, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live, "can_rvc_calibrate", lambda *a, **k: pytest.fail("must not reach the camera"))
    assert main(["rvc", *argv]) == 1


def test_cli_passes_model_angles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    calls = []
    monkeypatch.setattr(live, "can_rvc_calibrate", lambda *a, **k: calls.append(k) or {"ok": True})
    argv = ["rvc", "angles", "--model", "superb", "--clear-fault", "--via-gateway", "--yes", "--output-dir", str(tmp_path)]
    assert main(argv) == 0
    assert calls[0]["angles"] == (0.56, -0.88, -0.19) and calls[0]["clear_fault"] and calls[0]["gateway_channel"] == 4
    assert json.loads(capsys.readouterr().out) == {"ok": True}
    assert build_arg_parser().parse_args(["rvc", "status"]).rvc_action == "status"
    assert set(rvc.RVC_TYPICAL_ANGLES) == {"kodiaq", "passat", "superb"}


# Made with an independent numpy version (least squares by SVD) for the synthetic camera above.
REFERENCE: dict[tuple[float, ...], str] = {
    (1.2, -0.4, 0.3): (
        "55ff4800b63d0004f6ffdc3b000000000200ff1f090003040445ffff00000200ff1f000100000000"
        "000100000000aa02ee0100af000000af000000af800c007d0000007d0000007d800c06000600aaff"
    ),
    (0.56, -0.88, -0.19): (
        "55ff4800b63d0004fbff517e000000000100ff1f0400010488a8ffff00000100ff1f000100000000"
        "000100000000aa02ee0100af000000af000000af800c007d0000007d0000007d800c06000600aaff"
    ),
    (-4.5, 3.0, -2.0): (
        "55ff4800b63d000444001c68feff0000faff0620c2fff20391da02000000faff0620000100000000"
        "000100000000aa02ee0100af000000af000000af800c007d0000007d0000007d800c06000600aaff"
    ),
    (1.0, 0.5, 0.0, 930.0): (
        "55ff4800b63d00040500ecb9ffff00000200fd1ffaff0304e162ffff00000200fd1f000100000000"
        "000100000000aa02ee0100af000000af000000af800c007d0000007d0000007d800c06000600aaff"
    ),
}


def test_every_session_leaves_a_report(tmp_path: Path) -> None:
    report = _run(CameraBus(), tmp_path)
    assert live.rvc_load_report(tmp_path) == json.loads(json.dumps(report)) and report["result"]["alpha"] == 1.5
    (tmp_path / "status").mkdir()
    status = live.can_rvc_status("", bus=CameraBus(), out_dir=tmp_path / "status")
    assert live.rvc_load_report(tmp_path / "status") == status and "banks" not in status


def test_adapters_with_a_receive_list_let_the_camera_through() -> None:
    from contitool.can.dpdu import PRIME_ALLOWLIST_PAIRS, PRIME_PAIRS

    assert PRIME_PAIRS[0x769] == (0x769, 0x7D3)
    assert len({rx for _, rx in PRIME_ALLOWLIST_PAIRS} | {i for i, _ in live.RVC_BRIDGE_RX_FILTER}) <= 12


def test_scan_wakes_a_sleeping_camera_only_when_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    from contitool.can.transport import J533CanLink

    monkeypatch.setattr(live.time, "sleep", lambda _s: None)
    for may_wake in (False, True):
        bus = CameraBus(awake=False)
        with J533CanLink("", bus=bus) as link:
            assert live.probe_rvc_with_wake(link, may_wake=may_wake)[0] is may_wake
        assert bool(bus.wakes) is may_wake

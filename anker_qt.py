#!/usr/bin/env python3
"""Desktop app for the Anker Prime Charger 160W (A2687) over Bluetooth LE.

Shows live voltage / current / power per USB-C port and lets you switch ports
on/off or set an auto-off timer. Each port can be logged to its own CSV file
(one file per port per day). Uses the SolixBLE library.
"""
import argparse
import asyncio
import csv
import logging
import sys
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from anker_ble import find_charger
import solix_patch  # noqa: F401  (must precede connecting; stops mode reset)
from SolixBLE.devices.prime_charger_160w import PrimeCharger160w
from SolixBLE.states import PortStatus

from PySide6.QtCharts import QChart, QChartView, QDateTimeAxis, QLineSeries, QValueAxis
from PySide6.QtCore import (QDateTime, QObject, QPointF, QSettings, QStandardPaths, QTimer, QUrl,
                            Qt, Signal)
from PySide6.QtGui import QColor, QDesktopServices, QFont, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
    QDialogButtonBox, QMessageBox, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget,
)

# Charging mode, decoded from HCI snoop captures of the Anker app (2026-11-29).
#   0x4206 a2 = 01 <0 AI | 1 Standard | 2 Custom>; Custom adds
#          a3 = 04 <profile> <auto-exit> <C1 W> <C2 W> <C3 W>
#   0x4205 a2 = 01 <0 C1 Priority | 1 Dual-Laptop>  (verified live; the A2687 notes had it reversed)
# Status: aa = mode, b1 = allocation (same encoding as 0x4205),
#         ab = 04 <profile> <auto-exit> <C1 W> <C2 W> <C3 W> <masks…>, b3 = custom profile.
CMD_MODE = bytes.fromhex("4206")
CMD_ALLOCATION = bytes.fromhex("4205")
MODE_AI, MODE_STANDARD, MODE_CUSTOM = 0, 1, 2
MODE_CHOICES = [("AI Mode 2.0", (MODE_AI, None)),
                ("Standard (Dual-Laptop)", (MODE_STANDARD, 1)),
                ("Standard (C1 Priority)", (MODE_STANDARD, 0)),
                ("Custom", (MODE_CUSTOM, None))]
CUSTOM_MIN_W, CUSTOM_MAX_W, CUSTOM_TOTAL_W = 15, 140, 160


def parse_mode(data):
    """Decode charging-mode settings from raw telemetry; None if missing."""
    aa, b1, ab = data.get("aa"), data.get("b1"), data.get("ab")
    if not (aa and len(aa) >= 2 and b1 and len(b1) >= 2):
        return None
    out = {"mode": aa[1], "allocation": b1[1], "custom": None}
    if ab and len(ab) >= 6:
        out["custom"] = {"profile": ab[1], "auto_exit": ab[2], "watts": list(ab[3:6])}
    return out


def _tlv_u8(key, value):
    return bytes([key, 2, 0x01, value])

# Charging protocol masks (cmd 0x421d), decoded from an HCI snoop of the Anker app.
# Payload: a1=21, a2 = 04 <C1 mask> 00 <C2 mask> 00 <C3 mask> 00 (u16le per port).
CMD_PROTOCOLS = bytes.fromhex("421d")
PROTOCOLS = [("UFCS", 0x02), ("SCP", 0x01), ("PD 12V", 0x04),
             ("5-11V PPS", 0x08), ("5-16V PPS", 0x10), ("4.5-21V PPS", 0x20)]
PD_PPS_BITS = 0x04 | 0x08 | 0x10 | 0x20     # at most 3 of these per port (app rule)
DEFAULT_PROTOCOL_MASK = 0x3B                # everything except PD 12V (factory default)

# ~/.local/share on Linux, ~/Library/Application Support on macOS, %LOCALAPPDATA% on Windows
LOG_DIR = Path(QStandardPaths.writableLocation(QStandardPaths.GenericDataLocation)) / "anker-qt" / "logs"
ICON_PATH = Path(__file__).resolve().parent / "assets" / "icon.png"
LOG_HEADER = ["timestamp", "status", "voltage_v", "current_a", "power_w"]
HISTORY_SECS = 3600     # how much graph history is kept in memory
GRAPH_WINDOWS = [("1 min", 60), ("5 min", 300), ("15 min", 900), ("1 hour", 3600)]
GRAPH_METRICS = [("Power (W)", "w", 5.0), ("Current (A)", "a", 0.5), ("Voltage (V)", "v", 5.0)]
PORT_COLORS = {"c1": "#3b82f6", "c2": "#f59e0b", "c3": "#10b981"}

# Per-port control block (telemetry keys ac/ad/ae), decoded from live data and
# Hyper-Beast/Anker_Prime_160W_WebBLE's A2687 app notes:
#   04 | enabled u8 | timer_running u8 | timer_set u32le | timer_remain u32le | cable u8 | charge_info u8
PORT_CONTROL_KEYS = {"c1": "ac", "c2": "ad", "c3": "ae"}
CABLE_NAMES = {0x00: "3A / 60W cable", 0x01: "5A / 100W cable", 0x02: "EPR / 240W cable"}
CHARGE_INFO = {0x01: "Apple PD fast charging", 0x02: "Samsung fast charging",
               0x03: "Samsung Super Fast Charging"}


def parse_port_control(raw):
    """Decode a port control block; returns None if it is missing or malformed."""
    if not raw or len(raw) < 13 or raw[0] != 0x04:
        return None
    b = raw[1:]
    return {
        "enabled": bool(b[0]),
        "timer_running": bool(b[1]),
        "timer_set": int.from_bytes(b[2:6], "little"),
        "timer_remain": int.from_bytes(b[6:10], "little"),
        "cable": b[10],
        "charge_info": b[11],
    }


def _fmt_duration(secs):
    secs = max(0, int(secs))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"
PORTS = ("c1", "c2", "c3")
SCAN_TIMEOUT = 15
RETRY_DELAY = 5
TIMER_CHOICES = [("15 min", 15 * 60), ("30 min", 30 * 60), ("1 hour", 3600),
                 ("2 hours", 2 * 3600), ("4 hours", 4 * 3600), ("8 hours", 8 * 3600)]


class Backend(QObject):
    """Runs an asyncio loop on a background thread and owns the BLE device."""
    update = Signal(dict)       # snapshot of port readings
    state = Signal(str)         # human-readable connection state
    error = Signal(str)
    found = Signal(str)         # address of the charger once discovered

    def __init__(self, address=None):
        super().__init__()
        self.address = address
        self.dev = None
        self.loop = asyncio.new_event_loop()
        self._stopping = False
        self.thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._main())

    async def _main(self):
        while not self._stopping:
            try:
                self.state.emit("Scanning…")
                ble = await find_charger(self.address, timeout=SCAN_TIMEOUT)
                if ble is None:
                    hint = (" (check System Settings → Privacy & Security → Bluetooth)"
                            if sys.platform == "darwin" else "")
                    self.state.emit(f"Charger not found — retrying{hint}")
                    await asyncio.sleep(RETRY_DELAY)
                    continue
                if self.address is None:
                    self.address = ble.address
                    self.found.emit(ble.address)
                self.state.emit("Connecting…")
                dev = PrimeCharger160w(ble)
                dev.add_callback(self._on_change)
                if not await dev.connect():
                    self.state.emit("Connect failed — retrying")
                    await asyncio.sleep(RETRY_DELAY)
                    continue
                self.dev = dev
                self._on_change()
                # Library handles reconnects itself; just idle until shutdown.
                while not self._stopping:
                    await asyncio.sleep(1)
            except Exception as e:  # noqa: BLE001
                self.state.emit(f"Error: {e} — retrying")
                await asyncio.sleep(RETRY_DELAY)
        if self.dev is not None:
            try:
                await self.dev.disconnect()
            except Exception:  # noqa: BLE001
                pass

    def _on_change(self):
        d = self.dev
        if d is None:
            return
        if not d.connected:
            self.state.emit("Disconnected — reconnecting…")
        elif not d.negotiated:
            self.state.emit("Connected, negotiating…")
        else:
            self.state.emit("Connected")
        if d.last_update is None:
            return
        snap = {"ts": time.time(), "updated": d.last_update}
        for p in PORTS:
            snap[p] = {
                "status": getattr(d, f"usb_port_{p}"),
                "v": getattr(d, f"usb_{p}_voltage"),
                "a": getattr(d, f"usb_{p}_current"),
                "w": getattr(d, f"usb_{p}_power"),
                "ctl": parse_port_control((d._data or {}).get(PORT_CONTROL_KEYS[p])),
            }
        snap["mode"] = parse_mode(d._data or {})
        self.update.emit(snap)

    def submit(self, coro_factory, what):
        """Run a device command on the BLE loop; report failures via error signal."""
        if self.dev is None or not self.dev.negotiated:
            self.error.emit("Not connected to the charger yet.")
            return

        async def run():
            try:
                await coro_factory(self.dev)
            except Exception as e:  # noqa: BLE001
                self.error.emit(f"{what} failed: {e}")

        asyncio.run_coroutine_threadsafe(run(), self.loop)

    def stop(self):
        self._stopping = True
        self.thread.join(timeout=5)


class PortLogger:
    """Appends readings for one port to LOG_DIR/usb-<port>_<YYYY-MM-DD>.csv."""

    def __init__(self, port):
        self.port = port
        self.day = None
        self.fh = None
        self.writer = None
        self.last_sample = None

    def path_for(self, day):
        return LOG_DIR / f"usb-{self.port}_{day}.csv"

    def _open(self, day):
        self.close()
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = self.path_for(day)
        new = not path.exists() or path.stat().st_size == 0
        self.fh = open(path, "a", newline="")
        self.writer = csv.writer(self.fh)
        if new:
            self.writer.writerow(LOG_HEADER)
        self.day = day

    def write(self, sample_time, d):
        # The library can fire callbacks without new telemetry; log each sample once.
        if sample_time == self.last_sample:
            return
        self.last_sample = sample_time
        stamp = sample_time.astimezone() if sample_time else datetime.now().astimezone()
        day = stamp.date().isoformat()
        if day != self.day:
            self._open(day)
        self.writer.writerow([stamp.isoformat(timespec="seconds"), d["status"].name,
                              f"{d['v']:.3f}", f"{d['a']:.3f}", f"{d['w']:.2f}"])
        self.fh.flush()

    def close(self):
        if self.fh:
            self.fh.close()
        self.fh = self.writer = self.day = None


class PortCard(QGroupBox):
    def __init__(self, port, backend, settings):
        super().__init__(f"USB-{port.upper()}")
        self.port = port
        self.backend = backend

        big = QFont()
        big.setPointSize(big.pointSize() * 2)
        big.setBold(True)

        self.watts = QLabel("— W")
        self.watts.setFont(big)
        self.watts.setAlignment(Qt.AlignCenter)
        self.detail = QLabel("— V · — A")
        self.detail.setAlignment(Qt.AlignCenter)
        self.status = QLabel("Unknown")
        self.status.setAlignment(Qt.AlignCenter)
        self.cable = QLabel("Cable: —")
        self.cable.setAlignment(Qt.AlignCenter)
        self.cable.setWordWrap(True)
        self.autooff = QLabel("Auto-off: —")
        self.autooff.setAlignment(Qt.AlignCenter)
        self.ctl = None             # last decoded control block
        self.ctl_at = None          # monotonic time it arrived (for local countdown)

        self.on_btn = QPushButton("On")
        self.off_btn = QPushButton("Off")
        self.on_btn.clicked.connect(lambda: self._switch(True))
        self.off_btn.clicked.connect(lambda: self._switch(False))
        onoff = QHBoxLayout()
        onoff.addWidget(self.on_btn)
        onoff.addWidget(self.off_btn)

        self.timer_combo = QComboBox()
        for label, secs in TIMER_CHOICES:
            self.timer_combo.addItem(label, secs)
        self.timer_btn = QPushButton("Set auto-off")
        self.timer_btn.clicked.connect(self._set_timer)
        timer_row = QHBoxLayout()
        timer_row.addWidget(self.timer_combo, 1)
        timer_row.addWidget(self.timer_btn)

        self.logger = PortLogger(port)
        self.log_cb = QCheckBox("Log to CSV")
        self.log_cb.setChecked(settings.value(f"log/{port}", False, type=bool))
        self.log_cb.toggled.connect(lambda on: self._log_toggled(on, settings))

        lay = QVBoxLayout(self)
        lay.addWidget(self.watts)
        lay.addWidget(self.detail)
        lay.addWidget(self.status)
        lay.addWidget(self.cable)
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setToolTip("Cancel the auto-off timer (the port stays on)")
        self.cancel_btn.setVisible(False)
        self.cancel_btn.clicked.connect(self._cancel_timer)
        autooff_row = QHBoxLayout()
        autooff_row.addStretch(1)
        autooff_row.addWidget(self.autooff)
        autooff_row.addWidget(self.cancel_btn)
        autooff_row.addStretch(1)
        lay.addLayout(autooff_row)
        lay.addLayout(onoff)
        lay.addLayout(timer_row)
        lay.addWidget(self.log_cb)

    def _log_toggled(self, on, settings):
        settings.setValue(f"log/{self.port}", on)
        if not on:
            self.logger.close()

    def log(self, sample_time, d):
        if not self.log_cb.isChecked():
            return
        try:
            self.logger.write(sample_time, d)
        except OSError as e:
            self.log_cb.setChecked(False)
            QMessageBox.warning(self, "Logging stopped",
                                f"Couldn't write the USB-{self.port.upper()} log: {e}")

    def show_data(self, d):
        st = d["status"]
        self.watts.setText(f"{d['w']:.2f} W")
        self.detail.setText(f"{d['v']:.2f} V · {d['a']:.2f} A")
        self.status.setText({
            PortStatus.OUTPUT: "Charging / on",
            PortStatus.NOT_CONNECTED: "Nothing connected",
            PortStatus.INPUT: "Input",
        }.get(st, "Unknown"))

        ctl = d.get("ctl")
        if ctl != self.ctl:
            self.ctl = ctl
            self.ctl_at = time.monotonic()
        # Only offer the switch that would change something; both stay usable if unknown.
        self.on_btn.setEnabled(ctl is None or not ctl["enabled"])
        self.off_btn.setEnabled(ctl is None or ctl["enabled"])
        if ctl is None:
            self.cable.setText("Cable: unknown")
        else:
            if not ctl["enabled"]:
                self.status.setText("Switched off")
            if ctl["cable"] == 0x03:
                self.cable.setText("No cable")
            else:
                text = CABLE_NAMES.get(ctl["cable"], f"Unknown cable (0x{ctl['cable']:02x})")
                extra = CHARGE_INFO.get(ctl["charge_info"])
                self.cable.setText(f"{text}\n{extra}" if extra else text)
        self.tick()

    def tick(self):
        """Refresh the auto-off line, counting down locally between telemetry updates."""
        ctl = self.ctl
        if ctl is None:
            self.autooff.setText("Auto-off: unknown")
        elif ctl["timer_running"]:
            left = ctl["timer_remain"] - (time.monotonic() - self.ctl_at)
            self.autooff.setText(f"Auto-off in {_fmt_duration(left)}")
        else:
            self.autooff.setText("Auto-off: not set")
        self.cancel_btn.setVisible(bool(ctl and ctl["timer_running"]))

    def _switch(self, on):
        if not on:
            r = QMessageBox.question(
                self, "Turn port off",
                f"Turn off USB-{self.port.upper()}? Anything plugged into it will lose power.")
            if r != QMessageBox.Yes:
                return
        name = f"turn_usb_{self.port}_{'on' if on else 'off'}"
        self.backend.submit(lambda dev: getattr(dev, name)(),
                            f"Turning USB-{self.port.upper()} {'on' if on else 'off'}")

    def _set_timer(self):
        secs = self.timer_combo.currentData()
        self.backend.submit(lambda dev: getattr(dev, f"set_timer_usb_{self.port}")(secs),
                            f"Setting timer on USB-{self.port.upper()}")

    def _cancel_timer(self):
        # Verified on hardware: a 0-second timer stops the countdown and leaves the port on.
        self.backend.submit(lambda dev: getattr(dev, f"set_timer_usb_{self.port}")(0),
                            f"Cancelling timer on USB-{self.port.upper()}")


def _nice_ceiling(x):
    """Round up to a tidy axis maximum (1, 2, 2.5, 5 × 10^n)."""
    if x <= 0:
        return 1.0
    mag = 1.0
    while mag * 10 <= x:
        mag *= 10
    while mag > x:
        mag /= 10
    for step in (1, 2, 2.5, 5, 10):
        if step * mag >= x:
            return step * mag
    return 10 * mag


class LiveGraph(QWidget):
    """Scrolling line chart of one metric (W / A / V) for every port."""

    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.history = deque()      # (epoch_ms, {port: {"v", "a", "w"}})
        self.last_sample = None

        self.metric_box = QComboBox()
        for label, key, _ in GRAPH_METRICS:
            self.metric_box.addItem(label, key)
        self.span = QComboBox()
        for label, secs in GRAPH_WINDOWS:
            self.span.addItem(label, secs)
        self.metric_box.setCurrentIndex(settings.value("graph/metric", 0, type=int))
        self.span.setCurrentIndex(settings.value("graph/window", 1, type=int))
        self.metric_box.currentIndexChanged.connect(self._controls_changed)
        self.span.currentIndexChanged.connect(self._controls_changed)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Show"))
        controls.addWidget(self.metric_box)
        controls.addWidget(QLabel("over the last"))
        controls.addWidget(self.span)
        controls.addStretch(1)
        controls.addWidget(QLabel("Click a port in the legend to hide it"))

        self.chart = QChart()
        dark = self.palette().window().color().lightness() < 128
        self.chart.setTheme(QChart.ChartThemeDark if dark else QChart.ChartThemeLight)
        self.chart.setBackgroundBrush(self.palette().base())
        self.chart.setBackgroundRoundness(0)
        self.chart.setMargins(self.chart.margins() * 0)
        self.chart.legend().setAlignment(Qt.AlignTop)

        self.axis_x = QDateTimeAxis()
        self.axis_y = QValueAxis()
        self.axis_y.setLabelFormat("%.1f")
        self.axis_y.setTickCount(6)   # 0..max in fifths; max is always a 1/2/2.5/5 step
        self.chart.addAxis(self.axis_x, Qt.AlignBottom)
        self.chart.addAxis(self.axis_y, Qt.AlignLeft)

        self.series = {}
        for p in PORTS:
            s = QLineSeries()
            s.setName(f"USB-{p.upper()}")
            pen = QPen(QColor(PORT_COLORS[p]))
            pen.setWidthF(2.0)
            s.setPen(pen)
            self.chart.addSeries(s)
            s.attachAxis(self.axis_x)
            s.attachAxis(self.axis_y)
            s.setVisible(settings.value(f"graph/show_{p}", True, type=bool))
            self.series[p] = s
        for marker in self.chart.legend().markers():
            marker.clicked.connect(lambda m=marker: self._toggle_series(m))
            marker.setVisible(True)     # Qt hides markers of series hidden at startup
            self._style_marker(marker)

        view = QChartView(self.chart)
        view.setRenderHint(QPainter.Antialiasing)
        view.setMinimumHeight(240)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(controls)
        lay.addWidget(view, 1)
        self.redraw()

    def _style_marker(self, marker):
        s = marker.series()
        alpha = 255 if s.isVisible() else 70
        for getter, setter in ((marker.labelBrush, marker.setLabelBrush),
                               (marker.brush, marker.setBrush)):
            b = getter()
            c = b.color()
            c.setAlpha(alpha)
            b.setColor(c)
            setter(b)

    def _toggle_series(self, marker):
        s = marker.series()
        s.setVisible(not s.isVisible())
        marker.setVisible(True)     # keep the legend entry so it can be re-enabled
        self._style_marker(marker)
        for p, ser in self.series.items():
            if ser is s:
                self.settings.setValue(f"graph/show_{p}", s.isVisible())
        self.redraw()

    def _controls_changed(self):
        self.settings.setValue("graph/metric", self.metric_box.currentIndex())
        self.settings.setValue("graph/window", self.span.currentIndex())
        self.redraw()

    def add(self, sample_time, snap):
        if sample_time is not None and sample_time == self.last_sample:
            return
        self.last_sample = sample_time
        ms = int((sample_time.timestamp() if sample_time else time.time()) * 1000)
        self.history.append((ms, {p: snap[p] for p in PORTS}))
        cutoff = ms - HISTORY_SECS * 1000
        while self.history and self.history[0][0] < cutoff:
            self.history.popleft()
        self.redraw()

    def redraw(self):
        _, key, floor = GRAPH_METRICS[self.metric_box.currentIndex()]
        now = time.time() * 1000
        start = now - self.span.currentData() * 1000
        peak = 0.0
        for p, s in self.series.items():
            pts = [QPointF(ms, d[p][key]) for ms, d in self.history if ms >= start]
            s.replace(pts)
            if s.isVisible() and pts:
                peak = max(peak, max(pt.y() for pt in pts))
        self.axis_y.setRange(0, _nice_ceiling(max(peak * 1.1, floor)))
        self.axis_x.setFormat("HH:mm:ss" if self.span.currentData() <= 900 else "HH:mm")
        self.axis_x.setRange(QDateTime.fromMSecsSinceEpoch(int(start)),
                             QDateTime.fromMSecsSinceEpoch(int(now)))


class ProtocolDialog(QDialog):
    """Per-port charging protocol switches, mirroring the Anker app's page.

    The charger doesn't report these masks, so the dialog shows what this app
    last saved (or the factory default) and always sends all three ports.
    """

    def __init__(self, parent, backend, settings):
        super().__init__(parent)
        self.backend = backend
        self.settings = settings
        self.setWindowTitle("Charging Protocols")
        self.saved = {p: settings.value(f"protocols/{p}", DEFAULT_PROTOCOL_MASK, type=int)
                      for p in PORTS}
        self.masks = dict(self.saved)
        self.boxes = {}
        self.counts = {}

        self.tabs = QTabWidget()
        for p in PORTS:
            page = QWidget()
            lay = QVBoxLayout(page)
            self.counts[p] = QLabel()
            lay.addWidget(self.counts[p])
            for name, bit in PROTOCOLS:
                cb = QCheckBox(name)
                cb.toggled.connect(lambda on, p=p, bit=bit: self._toggle(p, bit, on))
                self.boxes[(p, bit)] = cb
                lay.addWidget(cb)
            lay.addStretch(1)
            self.tabs.addTab(page, p.upper())

        note = QLabel(
            "Turning off unused protocols can improve charging speed and compatibility.\n"
            "At most three of PD 12V and the PPS ranges can be on per port.\n"
            "Charging on a port pauses briefly after its settings are saved.\n"
            "The charger doesn't report these settings: this shows what was last saved "
            "from this app (default: all on except PD 12V).\n"
            "The Anker phone app re-sends its own protocol settings every time it connects, "
            "which overwrites changes made here.")
        note.setWordWrap(True)

        self.save_btn = QPushButton("Save All Settings")
        self.save_btn.clicked.connect(self._save)
        apply_btn = QPushButton("Apply to All Ports")
        apply_btn.setToolTip("Copy this tab's switches to the other ports (then save)")
        apply_btn.clicked.connect(self._apply_all)
        buttons = QHBoxLayout()
        buttons.addWidget(apply_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.save_btn)

        lay = QVBoxLayout(self)
        lay.addWidget(self.tabs)
        lay.addWidget(note)
        lay.addLayout(buttons)
        self._refresh()

    def _toggle(self, port, bit, on):
        self.masks[port] = (self.masks[port] | bit) if on else (self.masks[port] & ~bit)
        self._refresh()

    def _apply_all(self):
        src = PORTS[self.tabs.currentIndex()]
        for p in PORTS:
            self.masks[p] = self.masks[src]
        self._refresh()

    def _refresh(self):
        for p in PORTS:
            m = self.masks[p]
            pd_pps_full = bin(m & PD_PPS_BITS).count("1") >= 3
            for name, bit in PROTOCOLS:
                cb = self.boxes[(p, bit)]
                cb.blockSignals(True)
                cb.setChecked(bool(m & bit))
                cb.blockSignals(False)
                # Grey out an unchecked PD/PPS switch once three of them are on.
                cb.setEnabled(bool(m & bit) or not (bit & PD_PPS_BITS and pd_pps_full))
            on = sum(1 for _, bit in PROTOCOLS if m & bit)
            self.counts[p].setText(f"Enabled protocols: {on}/{len(PROTOCOLS)}")
        self.save_btn.setEnabled(self.masks != self.saved)

    def _save(self):
        changed = [p.upper() for p in PORTS if self.masks[p] != self.saved[p]]
        r = QMessageBox.question(
            self, "Save charging protocols",
            f"Save protocol settings? Charging on {', '.join(changed)} will pause briefly.")
        if r != QMessageBox.Yes:
            return
        masks = dict(self.masks)
        value = b"\x04" + b"".join(masks[p].to_bytes(2, "little") for p in PORTS)
        payload = bytes.fromhex("a10121") + bytes([0xA2, len(value)]) + value

        async def send(dev):
            await dev._send_command(cmd=CMD_PROTOCOLS, payload=payload)

        self.backend.submit(send, "Saving charging protocols")
        for p in PORTS:
            self.settings.setValue(f"protocols/{p}", masks[p])
        self.saved = masks
        self._refresh()


class CustomModeDialog(QDialog):
    """Per-port power limits for Custom mode (0 or 15-140 W each, 160 W total)."""

    def __init__(self, parent, watts, auto_exit):
        super().__init__(parent)
        self.setWindowTitle("Custom Mode")
        grid = QGridLayout()
        self.spins = []
        for i, p in enumerate(PORTS):
            sb = QSpinBox()
            sb.setRange(0, CUSTOM_MAX_W)
            sb.setSuffix(" W")
            sb.setValue(watts[i])
            sb.valueChanged.connect(self._validate)
            grid.addWidget(QLabel(f"USB-{p.upper()}"), i, 0)
            grid.addWidget(sb, i, 1)
            self.spins.append(sb)
        self.auto_exit = QCheckBox("Auto-exit (as sent by the Anker app; exact effect unknown)")
        self.auto_exit.setChecked(bool(auto_exit))
        self.status = QLabel()
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.buttons.button(QDialogButtonBox.Ok).setText("Apply Custom Mode")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(grid)
        lay.addWidget(self.auto_exit)
        lay.addWidget(self.status)
        lay.addWidget(self.buttons)
        self._validate()

    def watts(self):
        return [sb.value() for sb in self.spins]

    def _validate(self):
        w = self.watts()
        total = sum(w)
        problems = []
        if any(0 < x < CUSTOM_MIN_W for x in w):
            problems.append(f"each port must be 0 or {CUSTOM_MIN_W}–{CUSTOM_MAX_W} W")
        if total > CUSTOM_TOTAL_W:
            problems.append(f"total must be at most {CUSTOM_TOTAL_W} W")
        if total == 0:
            problems.append("at least one port needs power")
        self.status.setText(f"Total: {total} / {CUSTOM_TOTAL_W} W"
                            + (" — " + "; ".join(problems) if problems else ""))
        self.buttons.button(QDialogButtonBox.Ok).setEnabled(not problems)


class ModeBar(QWidget):
    """Charging mode selector; always reflects what the charger reports."""
    PENDING_SECS = 8

    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.current = None          # last decoded mode dict from telemetry
        self.pending = None          # (target (mode, alloc), deadline)
        self.combo = QComboBox()
        for label, target in MODE_CHOICES:
            self.combo.addItem(label, target)
        self.combo.setCurrentIndex(-1)
        self.combo.activated.connect(self._chosen)
        self.edit_btn = QPushButton("Edit custom…")
        self.edit_btn.clicked.connect(self._edit_custom)
        self.info = QLabel("")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(QLabel("Charging mode:"))
        lay.addWidget(self.combo)
        lay.addWidget(self.edit_btn)
        lay.addWidget(self.info, 1)

    def _index_for(self, m):
        if m["mode"] == MODE_AI: return 0
        if m["mode"] == MODE_STANDARD: return 1 if m["allocation"] == 1 else 2
        if m["mode"] == MODE_CUSTOM: return 3
        return -1

    def show_mode(self, m):
        self.current = m
        if m is None:
            self.info.setText("mode unknown")
            return
        if self.pending:
            idx, deadline = self.pending
            if self._index_for(m) == idx or time.monotonic() > deadline:
                self.pending = None
            else:
                return               # don't flip the combo back while a change is in flight
        idx = self._index_for(m)
        self.combo.setCurrentIndex(idx)
        if idx < 0:
            self.info.setText(f"unknown mode value {m['mode']}")
        elif m["mode"] == MODE_CUSTOM and m["custom"]:
            w = m["custom"]["watts"]
            self.info.setText("  ".join(f"C{i + 1} {x} W" for i, x in enumerate(w)))
        else:
            self.info.setText("")

    def _send(self, steps, target_idx, what):
        self.pending = (target_idx, time.monotonic() + self.PENDING_SECS)

        async def run(dev):
            for cmd, payload in steps:
                await dev._send_command(cmd=cmd, payload=payload)
                await asyncio.sleep(0.4)

        self.backend.submit(run, what)

    def _chosen(self, idx):
        mode, alloc = self.combo.itemData(idx)
        cur = self.current
        if mode == MODE_CUSTOM:
            self._edit_custom()
            return
        steps = []
        if cur is None or cur["mode"] != mode:
            steps.append((CMD_MODE, bytes.fromhex("a10121") + _tlv_u8(0xA2, mode)))
        if alloc is not None and (cur is None or cur["allocation"] != alloc):
            steps.append((CMD_ALLOCATION, bytes.fromhex("a10121") + _tlv_u8(0xA2, alloc)))
        if steps:
            self._send(steps, idx, f"Switching to {self.combo.itemText(idx)}")

    def _edit_custom(self):
        cur = self.current
        custom = cur["custom"] if cur else None
        watts = custom["watts"] if custom and any(custom["watts"]) else [60, 50, 50]
        auto_exit = custom["auto_exit"] if custom else 1
        dlg = CustomModeDialog(self, watts, auto_exit)
        if dlg.exec() != QDialog.Accepted:
            if cur: self.show_mode(cur)      # restore combo if the user backed out
            return
        w = dlg.watts()
        params = bytes([0x04, 0x01, 1 if dlg.auto_exit.isChecked() else 0, *w])
        payload = (bytes.fromhex("a10121") + _tlv_u8(0xA2, MODE_CUSTOM)
                   + bytes([0xA3, len(params)]) + params)
        self.combo.setCurrentIndex(3)
        self._send([(CMD_MODE, payload)], 3, "Applying Custom mode")


class MainWindow(QWidget):
    def __init__(self, backend):
        super().__init__()
        self.backend = backend
        self.last_ts = None
        self.setWindowTitle("Anker Prime Charger")
        # Desktop icon theme where there is one (Linux), else the bundled icon (macOS/Windows)
        self.setWindowIcon(QIcon.fromTheme("battery-full-charging", QIcon(str(ICON_PATH))))

        title = QFont()
        title.setPointSize(int(title.pointSize() * 1.4))
        title.setBold(True)
        self.total = QLabel("Total: — W")
        self.total.setFont(title)

        self.settings = QSettings("anker-qt", "anker-qt")
        grid = QGridLayout()
        self.cards = {}
        for i, p in enumerate(PORTS):
            card = PortCard(p, backend, self.settings)
            card.setEnabled(False)
            self.cards[p] = card
            grid.addWidget(card, 0, i)

        self.conn = QLabel("Starting…")
        self.age = QLabel("")
        self.age.setAlignment(Qt.AlignRight)
        logs_btn = QPushButton("Open log folder")
        logs_btn.clicked.connect(self._open_logs)
        self.proto_btn = QPushButton("Charging protocols…")
        self.proto_btn.setEnabled(False)
        self.proto_btn.clicked.connect(lambda: ProtocolDialog(self, backend, self.settings).exec())
        foot = QHBoxLayout()
        foot.addWidget(self.conn, 1)
        foot.addWidget(self.age)
        foot.addWidget(self.proto_btn)
        foot.addWidget(logs_btn)

        self.graph = LiveGraph(self.settings)

        lay = QVBoxLayout(self)
        lay.addWidget(self.total)
        self.mode_bar = ModeBar(backend)
        self.mode_bar.setEnabled(False)
        lay.addWidget(self.mode_bar)
        lay.addLayout(grid)
        lay.addWidget(self.graph, 1)
        lay.addLayout(foot)

        backend.update.connect(self.on_update)
        backend.state.connect(self.on_state)
        backend.error.connect(lambda msg: QMessageBox.warning(self, "Anker Prime Charger", msg))

        self.tick = QTimer(self)
        self.tick.timeout.connect(self._refresh_age)
        self.tick.start(1000)

    def on_state(self, text):
        self.conn.setText(text)
        connected = text == "Connected"
        for c in self.cards.values():
            c.setEnabled(connected)
        self.proto_btn.setEnabled(connected)
        self.mode_bar.setEnabled(connected)

    def on_update(self, snap):
        self.last_ts = snap["ts"]
        total = 0.0
        for p in PORTS:
            self.cards[p].show_data(snap[p])
            self.cards[p].log(snap["updated"], snap[p])
            total += snap[p]["w"]
        self.total.setText(f"Total: {total:.2f} W")
        self.graph.add(snap["updated"], snap)
        self.mode_bar.show_mode(snap.get("mode"))
        self._refresh_age()

    def _refresh_age(self):
        self.graph.redraw()     # keep the time axis scrolling even between samples
        for c in self.cards.values():
            c.tick()
        if self.last_ts is None:
            return
        age = int(time.time() - self.last_ts)
        self.age.setText("Updated just now" if age < 2 else f"Updated {age}s ago")

    def _open_logs(self):
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(LOG_DIR)))

    def closeEvent(self, event):
        self.conn.setText("Disconnecting…")
        QApplication.processEvents()
        self.backend.stop()
        for c in self.cards.values():
            c.logger.close()
        super().closeEvent(event)


def _set_macos_app_name(name):
    """Show `name` instead of "Python" in the macOS menu bar and Dock (unbundled script).

    Uses PyObjC, which Bleak already depends on for CoreBluetooth on macOS.
    Must run before QApplication is created.
    """
    try:
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        if info is not None:
            info["CFBundleName"] = name
    except Exception:  # noqa: BLE001  (cosmetic only)
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--address", help="charger Bluetooth address (default: remembered, or auto-discover)")
    ap.add_argument("--rescan", action="store_true", help="forget the remembered charger and search again")
    ap.add_argument("--debug", action="store_true", help="show SolixBLE debug logging")
    args = ap.parse_args()

    # SolixBLE logs noisy (harmless) decrypt warnings for this model; hide unless debugging.
    logging.basicConfig(level=logging.DEBUG if args.debug else logging.CRITICAL)

    if sys.platform == "darwin":
        _set_macos_app_name("Anker Prime Charger")
    app = QApplication(sys.argv)
    app.setApplicationName("anker-qt")
    app.setDesktopFileName("anker-qt")
    # Application-wide icon: also replaces the Python rocket in the macOS Dock
    app.setWindowIcon(QIcon.fromTheme("battery-full-charging", QIcon(str(ICON_PATH))))
    settings = QSettings("anker-qt", "anker-qt")
    if args.rescan:
        settings.remove("address")
    backend = Backend(args.address or settings.value("address") or None)
    backend.found.connect(lambda addr: settings.setValue("address", addr))
    win = MainWindow(backend)
    win.resize(760, 640)
    win.show()
    backend.start()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

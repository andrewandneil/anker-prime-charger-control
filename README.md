# anker-prime-charger-control

Monitor and control the **Anker Prime Charger 160W (A2687)** over Bluetooth LE from Linux,
macOS and Windows: live readings per port, port on/off and
auto-off timers, charging mode (AI / Standard / Custom), per-port charging protocols, cable
detection, a live graph and CSV logging. No phone app needed.

Built on [SolixBLE](https://github.com/flip-dots/SolixBLE). The extra commands and status
fields were worked out from Bluetooth captures of the official Anker app.
This project is not affiliated with or endorsed by Anker.

<table align="center">
  <tr>
    <td align="center"><img src="assets/anker-qt.png" alt="The Qt window on Linux (KDE Plasma, dark theme): total power, charging mode selector, three port cards with readings, cable type, auto-off and on/off buttons, and a live power graph" width="290"></td>
    <td align="center"><img src="assets/anker-qt-macos.png" alt="The same window on macOS (dark mode), connected with live readings and graph" width="290"></td>
    <td align="center"><img src="assets/anker-qt-windows.png" alt="The same window on Windows 11 (dark mode), connected with live readings and graph" width="290"></td>
  </tr>
  <tr>
    <td align="center">Linux (KDE Plasma)</td>
    <td align="center">macOS</td>
    <td align="center">Windows 11</td>
  </tr>
</table>

## Features

- **Per port (C1–C3):** voltage, current, power, status, cable type (3A/60W, 5A/100W,
  EPR/240W) and fast-charging type when detected (Apple PD, Samsung)
- **Port control:** on/off (the button that would do nothing is greyed out), auto-off timer
  with live countdown, cancel timer
- **Charging mode:** AI Mode 2.0, Standard (Dual-Laptop), Standard (C1 Priority), Custom
  with per-port watt limits (0 or 15–140 W, 160 W total). Always shows what the charger
  reports, including changes made from the phone
- **Charging protocols:** UFCS, SCP, PD 12V and the three PPS ranges per port, with the
  app's "at most three of PD 12V + PPS" rule
- **Live graph** of power, current or voltage over 1 minute to 1 hour
- **CSV logging**, one file per port per day

## Platforms

| Platform | Status |
|---|---|
| Linux (BlueZ) | Tested on Fedora (KDE Plasma) |
| macOS | Tested: connects, live readings and graph |
| Windows 11 | Tested: connects, live readings and graph |

All three need Python 3.11+ and a Bluetooth LE adapter.

## Install

### Linux

```sh
git clone https://github.com/andrewandneil/anker-prime-charger-control.git
cd anker-prime-charger-control
python3 -m venv --system-site-packages .venv   # reuse the distro's PySide6
.venv/bin/pip install -r requirements.txt
.venv/bin/python anker_qt.py
```

On Fedora, `sudo dnf install python3-pyside6` provides PySide6. Elsewhere,
`pip install PySide6` in the venv works too.

To add it to your app menu, put a launcher script called `anker-qt` on your `PATH` that
runs `.venv/bin/python anker_qt.py`, and copy `anker-qt.desktop` to
`~/.local/share/applications/`.

### macOS

Use Python 3.11+ from [python.org](https://www.python.org/downloads/) or Homebrew
(`brew install python`), then:

```sh
git clone https://github.com/andrewandneil/anker-prime-charger-control.git
cd anker-prime-charger-control
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt PySide6
.venv/bin/python anker_qt.py
```

The first time, macOS asks whether the app running Python (for example Terminal) may use
Bluetooth. Allow it. If you missed the prompt, turn it on in **System Settings → Privacy &
Security → Bluetooth**. Until then, the charger won't be found.

### Windows

Install Python 3.11+ from [python.org](https://www.python.org/downloads/), then in
PowerShell:

```powershell
git clone https://github.com/andrewandneil/anker-prime-charger-control.git
cd anker-prime-charger-control
py -m venv .venv
.venv\Scripts\pip install -r requirements.txt PySide6
.venv\Scripts\python anker_qt.py
```

Bluetooth must be turned on in Windows settings. The charger doesn't need to be paired.

## Usage

```sh
.venv/bin/python anker_qt.py              # finds the charger automatically
.venv/bin/python anker_qt.py --address AA:BB:CC:DD:EE:FF
.venv/bin/python anker_qt.py --rescan     # forget the remembered charger
.venv/bin/python anker_qt.py --debug      # SolixBLE debug logging
```

The first run picks the strongest nearby device advertising Anker Prime's Bluetooth
service and remembers it. On macOS, Bluetooth devices are identified by a per-computer
UUID instead of a MAC address, so `--address` takes that UUID.

CSV logs go to `~/.local/share/anker-qt/logs` on Linux,
`~/Library/Application Support/anker-qt/logs` on macOS and
`%LOCALAPPDATA%\anker-qt\logs` on Windows. **Open log folder** in the app opens it.

Things to know:

- **One connection at a time.** Close the Anker phone app (or turn off the phone's
  Bluetooth) while using this, and vice versa.
- **Protocol settings can't be read back.** The charger never reports them, so the
  Charging protocols window shows what this app last saved. The phone app re-sends its own
  settings whenever it connects, which overwrites changes made here.
- **Connecting doesn't change your settings.** SolixBLE's handshake normally ends with a
  "bind" message that resets the A2687 to AI Mode on every connection. `solix_patch.py`
  removes the field that causes this.

## Protocol notes

On top of SolixBLE's 160W support (port readings, port on/off, timers), this project uses:

| Command | Payload (after `a1=21`) | Meaning |
|---|---|---|
| `0x4206` | `a2 = 01 <0 AI, 1 Standard, 2 Custom>` | Charging mode |
| `0x4206` (Custom) | `a3 = 04 <profile> <auto-exit> <C1 W> <C2 W> <C3 W>` | Custom watt limits |
| `0x4205` | `a2 = 01 <0 C1 Priority, 1 Dual-Laptop>` | Standard-mode allocation |
| `0x421d` | `a2 = 04 <C1 mask> 00 <C2 mask> 00 <C3 mask> 00` | Protocols: 01 SCP, 02 UFCS, 04 PD 12V, 08 PPS 5–11V, 10 PPS 5–16V, 20 PPS 4.5–21V |
| `0x4209` | timer of 0 seconds | Cancels an auto-off timer |

| Status field | Meaning |
|---|---|
| `ac` / `ad` / `ae` | Per port: on/off, timer running, timer set, time remaining (s), cable, charging info |
| `aa` | Charging mode (0 AI, 1 Standard, 2 Custom) |
| `b1` | Allocation (0 C1 Priority, 1 Dual-Laptop) |
| `ab` | Custom settings: profile, auto-exit, watts per port, custom protocol masks |
| `b3` | Selected custom profile (`ff` = none) |
| `a2` | Firmware version (1610 = v1.6.1.0) |
| `a8` | Screen lock: 0 = 30 s, 1 = 1 min, 2 = 5 min, 3 = 30 min, 4 = 12 h |
| `a9` | Screen brightness (%) |
| `af` | Screen rotation: 0 up, 1 left, 2 down, 3 right |
| `b0` | Language: 0 English, 1 Chinese, 2 Japanese, 3 German |
| `b2` | Auto-rotate |
| `e1` | Screensaver (on/off and image ID) |

[`re/README.md`](re/README.md) explains how these were found and has tools for decrypting
an Android Bluetooth HCI snoop log of the Anker app. `field_watch.py` prints which status
fields change between readings, which helps map new settings.

## Credits

- [SolixBLE](https://github.com/flip-dots/SolixBLE) for the connection, encryption and
  basic 160W support
- [Hyper-Beast/Anker_Prime_160W_WebBLE](https://github.com/Hyper-Beast/Anker_Prime_160W_WebBLE)
  for the A2687 app notes (cable codes, protocol bits, setting names)

## License

MIT

# Decoding an Android HCI snoop log of the Anker app

    python3 -I re/snoop.py captures/.../btsnoop_hci.log > att.json   # ATT writes/notifs
    .venv/bin/python -I re/decode.py att.json                          # handshake (static key)
    python3 -I re/timeline.py att.json field_snapshots.json            # decrypt session

The app uses a fresh ECDH key per session, but every message in a session reuses
the same AES-GCM key+nonce, so the keystream is recovered by XORing a captured
0x4300 status frame with its plaintext rebuilt from field_snapshots.json (taken
just before the capture). Port readings (bytes 20-26, 30-36, 40-46) stay unknown.

Findings (2026-11-29): 0x421d protocol masks (u16 per port; 01 SCP, 02 UFCS,
04 PD12V, 08 PPS5-11, 10 PPS5-16, 20 PPS4.5-21); 0x421f screensaver on/off (a2) and
image select (aa=u32 id); 0x4220/0x4221 JPEG upload; 0x4030 firmware versions;
0x421e protobuf stream every 2 s. (aa is the charging mode; see capture 2 below.)

Screensaver image: `.venv/bin/python -I re/jpeg_extract.py att.json field_snapshots.json out.jpg`
re-derives the chunk-window keystream from known JPEG structure (SOF0, standard
Annex K Huffman tables, SOS), which also fixes the status-frame port readings.
Images are 240x240 baseline JPEG, 4:4:4, 156 bytes per 0x4221 chunk.

Capture 2 (sessions 14:03 / 14:06, decrypt with `re/session.py att.json field_snapshots.json <start> [end]`):
- 0x4206 charging mode: a2 = 01 <0 AI | 1 Standard | 2 Custom>; Custom adds
  a3 = 04 <profile> <auto-exit> <C1 W> <C2 W> <C3 W> (0 or 15-140 W each, total <= 160).
- 0x4205 allocation: a2 = 01 <0 C1 Priority | 1 Dual-Laptop> (verified live).
- 0x420c port history: a2 = 01 00 first, then 01 01 per page; reply 0x4a0c holds
  voltage/current sample arrays (mV/mA u16le, ffff = empty).
- Status fields: aa = charging mode (0/1/2), b1 = allocation (same encoding as 0x4205),
  ab = 04 <profile> <auto-exit> <C1 W> <C2 W> <C3 W> <3 custom protocol masks>,
  b3 = selected custom profile (ff none).
- Device identification sends nothing over BLE (app/account setting).

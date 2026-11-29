"""Extract Anker ff09 frames from an Android btsnoop_hci.log (H4 datalink)."""
import struct, sys, json
from datetime import datetime, timedelta

EPOCH_DELTA = 0x00dcddb30f2f8000  # µs between 0000-01-01 and 1970-01-01

def records(path):
    with open(path, "rb") as f:
        hdr = f.read(16)
        assert hdr[:8] == b"btsnoop\0", hdr[:8]
        dlt = struct.unpack(">I", hdr[12:16])[0]
        while True:
            rh = f.read(24)
            if len(rh) < 24: break
            olen, ilen, flags, drops, ts = struct.unpack(">IIIIq", rh)
            data = f.read(ilen)
            yield ts, flags, data, dlt

def main(path):
    frags = {}      # (handle, dir) -> [expected_len, bytes]
    out = []
    for ts, flags, data, dlt in records(path):
        if dlt == 1002:
            if not data or data[0] != 0x02: continue
            data = data[1:]
        sent = (flags & 1) == 0           # 0 = host->controller (phone sent)
        if len(data) < 4: continue
        h, alen = struct.unpack("<HH", data[:4])
        handle, pb = h & 0x0fff, (h >> 12) & 3
        body = data[4:4 + alen]
        key = (handle, sent)
        if pb in (0, 2):                  # start of L2CAP PDU
            if len(body) < 4: continue
            llen, cid = struct.unpack("<HH", body[:4])
            frags[key] = [llen, cid, bytearray(body[4:])]
        elif pb == 1 and key in frags:
            frags[key][2] += body
        else:
            continue
        llen, cid, buf = frags[key]
        if len(buf) < llen: continue
        del frags[key]
        if cid != 0x0004: continue        # ATT only
        op = buf[0]
        if op in (0x12, 0x52, 0x1b, 0x1d) and len(buf) >= 3:
            att_h = struct.unpack("<H", buf[1:3])[0]
            val = bytes(buf[3:])
            t = datetime(1970, 1, 1) + timedelta(microseconds=ts - EPOCH_DELTA)
            out.append({"t": t.isoformat(timespec="milliseconds"), "dir": "phone>chg" if sent else "chg>phone",
                        "op": hex(op), "h": att_h, "v": val.hex()})
    json.dump(out, sys.stdout)

main(sys.argv[1])

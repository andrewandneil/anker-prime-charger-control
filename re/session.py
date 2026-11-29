"""Decrypt one capture session using status (0x4300) frames as known plaintext.

usage: session.py att.json field_snapshots.json <session start ISO time> [end]
Only status fields that are constant within the session and match the snapshot
contribute keystream; positions that disagree are left unknown ('..').
"""
import json, sys
from collections import Counter

att, snaps, start = sys.argv[1:4]
end = sys.argv[4] if len(sys.argv) > 4 else "9999"
frames = [f for f in json.load(open(att)) if start <= f["t"] < end and f["v"].startswith("ff09")]
fields = json.load(open(snaps))[-1]["fields"]
STABLE = ["a1", "a2", "a3", "a4", "a8", "a9", "aa", "ab", "af", "b0", "b1", "b2", "b3", "b5",
          "e0", "e1", "e2", "fe"]
P = []
for k, v in fields.items():
    val = bytes.fromhex(v); P += [int(k, 16), len(val)]
    P += list(val) if k in STABLE else [val[0]] + [None] * (len(val) - 1)
tele = [bytes.fromhex(f["v"])[9:-1][:-16] for f in frames if f["v"][14:18] == "4300"]
K = [None] * max(len(t) for t in tele)
for i, pb in enumerate(P):
    if pb is None: continue
    c = Counter(t[i] ^ pb for t in tele if i < len(t))
    val, cnt = c.most_common(1)[0]
    if cnt == len(tele): K[i] = val          # only fully consistent positions

def tlv(p):
    out, i = [], 0
    while i + 2 <= len(p):
        k, l = p[i], p[i + 1]
        if k is None or l is None:
            out.append("…" + "".join(".." if x is None else f"{x:02x}" for x in p[i:])); break
        out.append(f"{k:02x}=" + "".join(".." if x is None else f"{x:02x}" for x in p[i + 2:i + 2 + l])); i += 2 + l
    return " ".join(out)

print(f"{len(tele)} status frames; keystream known at {sum(k is not None for k in K)}/{len(K)} positions;"
      f" first unknown: {next((i for i, k in enumerate(K) if k is None), None)}")
for f in frames:
    b = bytes.fromhex(f["v"]); pat, cmd = b[4:7].hex(), b[7:9].hex()
    if pat == "030001" or cmd in ("4300", "421e"): continue
    ct = b[9:-1][:-16]
    p = [(c ^ K[i]) if i < len(K) and K[i] is not None else None for i, c in enumerate(ct)]
    print(f["t"][11:23], "PHONE" if f["dir"] == "phone>chg" else "  chg", cmd, f"{len(ct):3d}", tlv(p)[:160])

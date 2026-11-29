"""Rebuild the screensaver JPEG uploaded via 0x4221.

Chunk layout (plaintext): a1 01 21 | a2 03 02 <idx u16le> | a3 9d 04 <156 JPEG bytes>.
The keystream from status frames has gaps/errors in the chunk window, so it is
re-derived from known JPEG structure in chunks 0-3: SOF0 (240x240, 4:2:0), one DHT
segment holding the four standard Annex K tables, and the SOS header.
usage: jpeg_extract.py att.json field_snapshots.json out.jpg
"""
import io, json, sys
from collections import defaultdict
from PIL import Image
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from keystream import load, recover, decrypt

att, snaps, out = sys.argv[1:4]
frames, fields = load(att, snaps)
K = recover(frames, fields)
DATA0, DLEN = 11, 156
chunks = {}
for f in frames:
    b = bytes.fromhex(f["v"])
    if b[7:9].hex() == "4221":
        ct = b[9:-1][:-16]
        p = decrypt(ct, K)
        chunks[p[6] | (p[7] << 8)] = ct
n = max(chunks) + 1

buf = io.BytesIO()
Image.new("RGB", (240, 240)).save(buf, "JPEG", quality=90, subsampling=2, optimize=False)
ref = buf.getvalue()
tables = []
i = 2
while ref[i + 1] != 0xDA:
    L = int.from_bytes(ref[i + 2:i + 4], "big"); seg = ref[i:i + 2 + L]
    if seg[1] == 0xC4:
        j = 4
        while j < len(seg):
            c = sum(seg[j + 1:j + 17]); tables.append(seg[j:j + 17 + c]); j += 17 + c
    i += 2 + L
dc0, ac0, dc1, ac1 = tables
known = {}
def put(at, data):
    for k, x in enumerate(data): known[at + k] = x
put(154, bytes.fromhex("ffc0001108" "00f000f0" "0301"))      # comp 1 sampling byte left to the data
put(166, bytes.fromhex("00" "021101" "031101"))
put(173, b"\xff\xc4" + (2 + 29 + 179 + 29 + 179).to_bytes(2, "big"))
put(177, dc0); put(206, ac0); put(385, dc1); put(414, ac1)
put(593, bytes.fromhex("ffda000c03010002110311003f00"))

votes = defaultdict(set)
for sidx, x in known.items():
    c, o = divmod(sidx, DLEN)
    votes[DATA0 + o].add(chunks[c][DATA0 + o] ^ x)
conf = {k: sorted(v) for k, v in votes.items() if len(v) > 1}
changed = 0
for k, v in votes.items():
    if len(v) == 1:
        nv = next(iter(v)); changed += (K[k] != nv); K[k] = nv
print(f"chunk positions pinned by JPEG structure: {len(votes)}/{DATA0 + DLEN}, corrected {changed}, conflicts {conf}")
unpinned = [k for k in range(DATA0, DATA0 + DLEN) if k not in votes]
print("positions not pinned (rely on status-frame keystream):", unpinned)

jpeg = bytearray()
for i in range(n):
    jpeg += bytes(x if x is not None else 0 for x in decrypt(chunks[i], K)[DATA0:DATA0 + DLEN])
end = jpeg.rfind(b"\xff\xd9")
jpeg = bytes(jpeg[:end + 2])
open(out, "wb").write(jpeg)
img = Image.open(out); img.load()
print("wrote", out, len(jpeg), "bytes", img.size, img.mode)
json.dump(K, open(out + ".keystream.json", "w"))

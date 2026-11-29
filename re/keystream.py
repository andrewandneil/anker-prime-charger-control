"""Recover the full session keystream from a snoop capture (see README)."""
import json, sys
from collections import Counter

def load(att_path, snap_path):
    frames = json.load(open(att_path)); fields = json.load(open(snap_path))[-1]["fields"]
    return frames, fields

def tlv_plain(fields, unknown, overrides=None):
    P = []
    for k, v in fields.items():
        val = bytearray.fromhex((overrides or {}).get(k, v))
        P += [int(k, 16), len(val)]
        P += ([val[0]] + [None] * (len(val) - 1)) if k in unknown else list(val)
    return P

def recover(frames, fields, verbose=False):
    body = lambda f: bytes.fromhex(f["v"])[9:-1][:-16]
    tele = [body(f) for f in frames if f["v"][14:18] == "4300"]
    full = [body(f) for f in frames if f["v"][14:18] == "4a00"]
    UNK = {"a5", "a6", "a7", "ac", "ad", "ae", "b4", "e1", "aa"}
    P = tlv_plain(fields, UNK)
    n = len(tele[0]); K = [None] * n
    for i, pb in enumerate(P):
        if pb is not None:
            ks = Counter(t[i] ^ pb for t in tele)
            K[i] = ks.most_common(1)[0][0]
    # aa value byte: after the app's bind it reads 0 (seen in 0x4a00 at 13:47:17)
    # e1: use first status frame, which predates the screensaver change
    P2 = tlv_plain(fields, set(UNK) - {"e1", "aa"}, {"aa": "0100"})
    for i, pb in enumerate(P2):
        if K[i] is None and pb is not None:
            src = tele[-1] if (P[i] is None and i < 80) else tele[0]
            K[i] = src[i] ^ pb
    # Chain through gaps: 0x4a00 plaintext = 0x00 + status TLVs (shifted one byte)
    changed = True
    while changed:
        changed = False
        for i in range(1, n):
            if K[i] is None:
                cands = Counter()
                for fb in full:
                    # 4a00 byte i holds status byte i-1; find a 4300 frame to read byte i-1 from
                    if K[i - 1] is None: break
                    for t in tele:
                        cands[fb[i] ^ (t[i - 1] ^ K[i - 1])] += 1
                if cands:
                    # require the value to be supported by many (frame, frame) pairs
                    val, cnt = cands.most_common(1)[0]
                    if cnt >= 3:
                        K[i] = val; changed = True
    if verbose:
        print("keystream bytes known:", sum(k is not None for k in K), "/", n)
    return K

def decrypt(ct, K):
    return [(b ^ K[i]) if i < len(K) and K[i] is not None else None for i, b in enumerate(ct)]

if __name__ == "__main__":
    frames, fields = load(sys.argv[1], sys.argv[2])
    K = recover(frames, fields, verbose=True)
    print("missing positions:", [i for i, k in enumerate(K) if k is None])

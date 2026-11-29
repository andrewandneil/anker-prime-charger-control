import json, sys
frames = json.load(open(sys.argv[1])); snaps = json.load(open(sys.argv[2]))
fields = snaps[-1]["fields"]
UNK = {"a5","a6","a7","ac","ad","ae","b4","aa","e1"}
P = []
for k, v in fields.items():
    val = bytes.fromhex(v); P += [int(k,16), len(val)]
    P += ([val[0]] + [None]*(len(val)-1)) if k in UNK else list(val)
tele = [bytes.fromhex(f["v"])[9:-1] for f in frames if f["v"][14:18] == "4300"]
K = [None]*256
for i, pb in enumerate(P):
    if pb is not None: K[i] = tele[0][i] ^ pb

def decrypt(ct):
    body = ct[:-16]
    return [(b ^ K[i]) if i < len(K) and K[i] is not None else None for i, b in enumerate(body)]

def fmt(p):
    # TLV parse while bytes known
    out, i = [], 0
    while i + 2 <= len(p):
        k, l = p[i], p[i+1]
        if k is None or l is None: out.append("??" + "".join("??" if x is None else f"{x:02x}" for x in p[i:])); break
        v = p[i+2:i+2+l]
        out.append(f"{k:02x}=" + "".join("??" if x is None else f"{x:02x}" for x in v)); i += 2 + l
    return " ".join(out)

hs_done = False
for f in frames:
    b = bytes.fromhex(f["v"]); pat, cmd = b[4:7].hex(), b[7:9].hex()
    if pat == "030001": continue
    if cmd == "4300": continue                       # periodic status
    ct = b[9:-1]
    if f["dir"] == "chg>phone" and pat == "030111" and cmd not in ("4a00",):
        pass
    print(f["t"][11:23], "PHONE " if f["dir"] == "phone>chg" else "  chg ", pat, cmd, len(ct)-16, fmt(decrypt(ct))[:150])

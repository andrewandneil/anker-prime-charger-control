import json, sys
from Crypto.Cipher import AES
from cryptography.hazmat.primitives.asymmetric.ec import (SECP256R1, ECDH, derive_private_key,
    EllipticCurvePublicKey)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

KEY = bytes.fromhex("b8ff7422955d4eb6d554a2c470280559")
NONCE = bytes.fromhex("6ba3e3f2f3a60f2971ce5d1f")
AAD = bytes.fromhex("3322110077665544bbaa9988ffeeddcc")
LIB_PRIV = int("754744d72984c378bc4fa77d7fcdf6bbb6d9df119fa9be4948eb8a3b4cd6071f", 16)

def split(v):
    b = bytes.fromhex(v)
    return b[4:7].hex(), b[7:9].hex(), b[9:-1]

def dec(payload, key, nonce):
    c = AES.new(key, AES.MODE_GCM, nonce); c.update(AAD)
    try:
        return c.decrypt_and_verify(payload[:-16], payload[-16:]), True
    except ValueError:
        c = AES.new(key, AES.MODE_GCM, nonce); return c.decrypt(payload[:-16]), False

def tlv(p):
    out, i = [], 0
    while i + 2 <= len(p):
        k, l = p[i], p[i+1]; out.append((f"{k:02x}", p[i+2:i+2+l].hex())); i += 2 + l
    return out

frames = json.load(open(sys.argv[1]))
lib_pub = derive_private_key(LIB_PRIV, SECP256R1()).public_key().public_bytes(
    Encoding.X962, PublicFormat.UncompressedPoint)[1:].hex()
print("library public key:", lib_pub[:32], "...")
for f in frames[:40]:
    pat, cmd, pl = split(f["v"])
    if pat == "030001":
        p, ok = dec(pl, KEY, NONCE)
        print(f["t"][11:], f["dir"], pat, cmd, "static-key ok" if ok else "static-key FAIL", tlv(p) if ok else pl.hex()[:40])
    else:
        print(f["t"][11:], f["dir"], pat, cmd, "len", len(pl))

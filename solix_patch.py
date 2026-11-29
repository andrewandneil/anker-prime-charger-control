"""Patch SolixBLE's Prime handshake so connecting doesn't reset the charger's settings.

SolixBLE finishes negotiation with a canned 0x020A "Bluetooth bind success" message.
Its a5=01 field (request source) makes the A2687 reset its charging mode to
AI Mode 2.0 on every connect. The message is still required (it starts the
telemetry stream), so we send it without a5. Verified on hardware 2026-11-29.
Import this module before connecting.
"""
import SolixBLE.prime_device as _pd

_ORIGINAL = _pd.NEGOTIATION_COMMAND_8_PAYLOAD
_pd.NEGOTIATION_COMMAND_8_PAYLOAD = _ORIGINAL.replace("a5020101", "", 1)
if _pd.NEGOTIATION_COMMAND_8_PAYLOAD == _ORIGINAL:
    raise ImportError("solix_patch: SolixBLE bind payload changed; review the patch")

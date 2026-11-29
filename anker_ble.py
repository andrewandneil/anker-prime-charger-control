"""Finding the Anker Prime charger over Bluetooth LE.

Anker Prime devices advertise the 0xff09 service UUID. The A2687 uses its serial
number as its Bluetooth name, so there is no fixed name to search for.
"""
from bleak import BleakScanner

PRIME_SERVICE_UUID = "0000ff09-0000-1000-8000-00805f9b34fb"


async def find_charger(address=None, timeout=15.0):
    """Return a BLEDevice for the charger, or None.

    With an address, look for that device. Otherwise pick the strongest nearby
    device advertising the Anker Prime service.
    """
    if address:
        return await BleakScanner.find_device_by_address(address, timeout=timeout)
    found = await BleakScanner.discover(timeout=timeout, return_adv=True,
                                        service_uuids=[PRIME_SERVICE_UUID])
    candidates = [(adv.rssi, dev) for dev, adv in found.values()
                  if PRIME_SERVICE_UUID in [u.lower() for u in adv.service_uuids]]
    if not candidates:
        return None
    return max(candidates, key=lambda c: c[0])[1]

"""Quick hardware validation for the StreamDock N4.

Opens the deck, pushes test artwork to one LCD key and one touch-strip key,
then monitors input events for a few seconds. Run it to confirm the device
layer works end to end.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.device import StreamDockDevice
from app.icons import LCD_KEY_SIZE, TOUCH_KEY_SIZE, render_key


def main() -> int:
    dev = StreamDockDevice.find_and_open()
    if dev is None:
        print("No StreamDock found / could not open the device.")
        print("If the Mirabox / Stream Dock vendor app is running, close it "
              "and try again (it holds the USB device exclusively).")
        return 1

    print(f"Opened device: {dev.name} (mock={dev.is_mock})")

    events = []

    def on_event(ev):
        events.append(ev)
        print(f"  EVENT: {ev}", flush=True)

    dev.on_event = on_event
    dev.start()

    try:
        dev.set_key_image(5, render_key("LCD-5", size=LCD_KEY_SIZE, bg="#2255aa"))
        print("  pushed image to LCD key 5")
    except Exception as exc:
        print(f"  LCD key image FAILED: {exc}")
    try:
        dev.set_key_image(1, render_key("Touch-1", size=TOUCH_KEY_SIZE, bg="#aa5522"))
        print("  pushed image to touch key 1")
    except Exception as exc:
        print(f"  touch key image FAILED: {exc}")
    try:
        dev.refresh()
    except Exception as exc:
        print(f"  refresh failed: {exc}")

    print("Test artwork pushed. Press keys / turn knobs for ~6 seconds...")
    end = time.time() + 6
    while time.time() < end:
        time.sleep(0.1)

    print(f"Captured {len(events)} event(s).")
    dev.close()
    print("Done.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
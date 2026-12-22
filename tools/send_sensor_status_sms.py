"""Send one sensor-status SMS with the current readings to a list of numbers."""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import sms
from core.sensor_status import build_status_text

NUMBERS = [
    "09922021643",
    "09029013923",
    "09151254727",
    "09158707165",
    "09152440760",
    "09360186158",
]


def main():
    text = build_status_text()
    print("TEXT:", text)
    ok_count = 0
    for index, number in enumerate(NUMBERS):
        if index:
            time.sleep(sms.SEND_DELAY_SECONDS)
        result = sms.send_sms(number, text)
        sms.record_history([{
            "to": result.get("phone") or number,
            "text": text,
            "at": sms.now_utc(),
            "ok": bool(result.get("ok")),
            "status": result.get("message") or "",
            "rec_id": result.get("rec_id"),
        }])
        if result.get("ok"):
            ok_count += 1
        print("%s -> ok=%s code=%s msg=%s rec=%s" % (
            number, result.get("ok"), result.get("code"),
            result.get("message"), result.get("rec_id")))
    print("SENT %d of %d" % (ok_count, len(NUMBERS)))


if __name__ == "__main__":
    main()

"""Check Melipayamak delivery status for the given recIds."""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import settings
from core import sms

REC_IDS = sys.argv[1:]


def main():
    user = settings.MELIPAYAMAK_USERNAME
    key = settings.MELIPAYAMAK_PASSWORD
    for rec in REC_IDS:
        try:
            data = sms._post(
                "https://rest.payamak-panel.com/api/SendSMS/GetDeliveries2",
                {"username": user, "password": key, "recId": rec},
            )
        except Exception as exc:
            print(rec, "ERROR", exc)
            continue
        print(rec, json.dumps(data, ensure_ascii=False))


if __name__ == "__main__":
    main()

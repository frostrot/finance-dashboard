"""Dev helper: list SMS whose sender id or text matches a pattern (masked). Run via launchd (needs Full Disk Access):
   python -m finboard.sources.smsscan 'EPF|PFOHO'"""
import re
import sqlite3
import sys
import datetime as dt
from pathlib import Path
from .sms import decode_attributed, APPLE_EPOCH
pat = re.compile(sys.argv[1], re.I)
c = sqlite3.connect(f"file:{Path.home()/'Library/Messages/chat.db'}?mode=ro", uri=True)
for text, ab, date, h in c.execute("SELECT m.text, m.attributedBody, m.date, h.id FROM message m JOIN handle h ON h.ROWID=m.handle_id ORDER BY m.date"):
    body = re.sub(r"\s+", " ", text or decode_attributed(ab) or "")
    if pat.search(h or "") or pat.search(body[:200]):
        body = re.sub(r"\b\d{10,12}\b", "<n>", re.sub(r"[A-Z]{5}\d{10,}", "<UAN/MID>", body))
        body = re.sub(r"(NAME|DOB|AADHAAR|PAN)\s*:\s*[^,]+", r"\1:<masked>", body, flags=re.I)
        print(dt.datetime.fromtimestamp(date / 1e9 + APPLE_EPOCH).strftime("%Y-%m-%d"), "|", h, "|", body[:230])

# -*- coding: utf-8 -*-
"""
Nightly deemed-approval job.

Under the Purvanchal Right to Public Services Act, an application not processed
within the statutory SLA stands approved. This job marks such applications
DEEMED_APPROVED and notifies the applicant by SMS.

Scheduled via cron, 02:00 daily. See deploy/crontab.
"""

import os
import sys
import configparser
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import db
import services

config = configparser.ConfigParser()
CONFIG_PATH = os.path.join(BASE_DIR, "config", "app.ini")
if os.path.exists(CONFIG_PATH):
    with open(CONFIG_PATH) as fh:
        config.read_file(fh)

SLA_DAYS = config.getint("pension", "sla_days", fallback=15)
SMS_GATEWAY_URL = config.get("app", "sms_gateway_url", fallback="http://smsgw:8025")


def main():
    conn = db.get_db()
    cur = conn.cursor()
    cutoff = services.now_ist() - timedelta(days=SLA_DAYS)
    p = "%s" if cur.__class__.__module__ != 'sqlite3' else "?"

    if cur.__class__.__module__ != 'sqlite3':
        # Select and lock exact rows for atomic deemed approval
        cur.execute(
            """UPDATE applications
               SET status = 'DEEMED_APPROVED', decided_at = %s, decided_by = 'RTPS-AUTO'
               WHERE status = 'PENDING' AND submitted_at < %s
               RETURNING id, application_no, mobile""",
            (services.now_ist(), cutoff)
        )
        rows = cur.fetchall()
    else:
        cur.execute("SELECT id, application_no, mobile FROM applications WHERE status = 'PENDING' AND submitted_at < ?", (cutoff,))
        pending = cur.fetchall()
        rows = []
        for pid, pno, pmobile in pending:
            cur.execute("UPDATE applications SET status = 'DEEMED_APPROVED', decided_at = ?, decided_by = 'RTPS-AUTO' WHERE id = ? AND status = 'PENDING'", (services.now_ist(), pid))
            if cur.rowcount > 0:
                rows.append((pid, pno, pmobile))

    # Write audit log for the exact rows returned by the deemed-approval update
    for app_id, app_no, mobile in rows:
        services.write_audit(
            cur, app_id, "DEEMED_APPROVED", "system:rtps-cron",
            f"Not processed within statutory SLA ({SLA_DAYS} days)"
        )

    conn.commit()

    # Notify applicants
    import requests
    for app_id, app_no, mobile in rows:
        try:
            requests.post(SMS_GATEWAY_URL + "/api/send", json={
                "to": mobile,
                "text": "Sewa Setu: your pension application %s stands approved under the RTPS Act." % app_no
            }, timeout=5)
        except Exception:
            pass

    print("%s deemed approval: %d applications approved"
          % (services.now_ist().strftime("%Y-%m-%d %H:%M:%S"), len(rows)))
    cur.close()
    conn.close()


if __name__ == "__main__":
    sys.exit(main())

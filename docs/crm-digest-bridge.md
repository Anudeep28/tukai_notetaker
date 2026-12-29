# CRM → notetaker daily digest bridge (Tier 1)

Optional add-on for deployments that also run the **Eneru CRM** on the same
host. `scripts/crm_digest_bridge.cjs` mirrors the CRM's own daily reminders
(overdue/due-today services and service tasks, plus lead follow-ups) into **one
notetaker device reminder per day** at the CRM's configured reminder hour
(default 10:00 IST).

It works with the existing reminder pipeline only — no notetaker app-code
changes and no migrations:

- Creates a synthetic note `Eneru CRM` (`source='crm'`, `kind='task'`) and one
  task per reminder day under it (`type='reminder'`,
  `original_time='crm-digest:<YYYY-MM-DD>'`).
- Title: `Eneru CRM: <N> due[, <M> leads follow-up]` — what the device shows
  and speaks (`Reminder: Eneru CRM: 20 due`).
- Keeps the **next two occurrences** in the database so the ESP32 always has a
  `nextDueUtc` to arm after it acknowledges a reminder (ack with `discard=1`
  deletes the row, as for any notetaker reminder).
- Pre-sets `notified_at` on insert so the notetaker's Telegram dispatcher does
  **not** send a duplicate of the CRM's own Telegram digest. Device delivery
  uses `device_notified_at` and is independent of `notified_at`.
- Updates titles while counts change (only while the task is still in the
  future), deletes the task when a day has nothing due, and clears stale
  past-day rows at local midnight. Today's pending row survives until the
  device acks it or the day ends.
- Mirrors the CRM rules from `server/lib/team-alerts.js` and
  `server/lib/reminders.js`: services `status IN ('open','in_progress') AND
  due_date <= D`; `service_tasks done=false AND due_date <= D`; leads
  `status='lead' AND follow_up_count < reminder_max_nudges AND
  next_follow_up_at <= D at reminder hour`. Respects
  `telegram_alert_due_digest`, `reminders_enabled` and
  `telegram_alert_lead_digest` when set to `false`.

## Requirements

- Node 22 and a `pg` module. On the eneru host the bridge reuses the CRM's
  installed copy at `/opt/eneru-crm/node_modules/pg`; elsewhere run
  `npm install pg` or set `CRM_PG_MODULE=/path/to/node_modules/pg`.
- Read access to two `.env` files containing `DATABASE_URL=`:
  - `NOTETAKER_ENV_FILE` (default `/opt/notetaker/.env`) — notetaker Postgres
  - `CRM_ENV_FILE` (default `/opt/eneru-crm/.env`) — CRM Postgres

## Install (host systemd)

```bash
sudo install -d -o anudeep -g anudeep -m 755 /opt/crm-notetaker-bridge
sudo install -o anudeep -g anudeep -m 755 \
  scripts/crm_digest_bridge.cjs /opt/crm-notetaker-bridge/crm_digest_bridge.cjs
sudo install -m 644 scripts/systemd/crm-notetaker-digest.service /etc/systemd/system/
sudo install -m 644 scripts/systemd/crm-notetaker-digest.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now crm-notetaker-digest.timer
sudo systemctl start crm-notetaker-digest.service    # run once now
```

The timer runs every 15 minutes (`*:0/15`, persistent). The service runs as
`anudeep`; adjust `User=`/`Group=` and the `ExecStart` path in the unit if the
paths differ.

## Verify

```bash
node /opt/crm-notetaker-bridge/crm_digest_bridge.cjs   # prints JSON: slots + actions
systemctl list-timers crm-notetaker-digest.timer
journalctl -u crm-notetaker-digest.service -n 20 --no-pager
```

Expected DB state in the notetaker database:

```sql
SELECT id, title, due_utc AT TIME ZONE 'Asia/Kolkata', original_time,
       type, status, notified_at IS NOT NULL AS notified, device_notified_at
  FROM tasks
 WHERE note_id = (SELECT id FROM notes WHERE source = 'crm' AND title = 'Eneru CRM' LIMIT 1)
 ORDER BY due_utc;
```

And via the device API (requires `DEVICE_TOKEN`):

- `GET /api/reminders/pending` → `nextDueUtc` points at the next reminder slot
  and `nextTitle` is `Eneru CRM: <N> due`.
- `GET /api/device/tasks` → includes the CRM digest task(s) like any other open
  task.

## Limits (Tier 1)

- One combined daily reminder, not one per CRM item.
- Acking the reminder on the device only removes the notetaker task; it never
  completes CRM services or tasks.
- The ESP32 must have synced once after a slot was created to arm its wake
  timer. Keeping two slots ahead covers the normal daily-use pattern; a device
  that never wakes for days will miss days like it would any server-created
  reminder.
- Runs on the host (not in the notetaker container) because it needs the CRM
  database and Node.

#!/usr/bin/env node
'use strict';

/**
 * Eneru CRM -> notetaker device reminder bridge (Tier 1: daily digest).
 *
 * Maintains one "Eneru CRM: N due ..." reminder per day at the CRM's reminder
 * hour (default 10:00 IST) as a task under a synthetic note ("Eneru CRM",
 * source='crm') in the notetaker DB. Keeps the next two occurrences in the DB
 * so the ESP32 always has a nextDueUtc to arm on; updates titles as CRM counts
 * change; deletes reminders for empty days; deletes stale past-day rows; and
 * lets the device ack (discard) each reminder as usual.
 *
 * Runs from a systemd timer every 15 minutes. No notetaker app-code changes:
 * the synthetic note satisfies the INNER JOIN notes in db.all_tasks()/
 * due_tasks(), and notified_at is pre-set so the notetaker's own Telegram
 * dispatcher never duplicates the CRM digest (device delivery is independent
 * of notified_at).
 */

const fs = require('node:fs');

function loadPg() {
  const candidates = [process.env.CRM_PG_MODULE, 'pg', '/opt/eneru-crm/node_modules/pg'].filter(Boolean);
  for (const candidate of candidates) {
    try {
      return require(candidate);
    } catch {
      // try next candidate
    }
  }
  throw new Error('pg module not found — run `npm install pg` or set CRM_PG_MODULE to a pg module path');
}

const { Client } = loadPg();

const NOTETAKER_ENV = process.env.NOTETAKER_ENV_FILE || '/opt/notetaker/.env';
const CRM_ENV = process.env.CRM_ENV_FILE || '/opt/eneru-crm/.env';
const MARKER_PREFIX = 'crm-digest:';
const NOTE_SOURCE = 'crm';
const NOTE_TITLE = 'Eneru CRM';

function readDatabaseUrl(file) {
  const text = fs.readFileSync(file, 'utf8');
  for (const raw of text.split(/\r?\n/)) {
    const line = raw.trim();
    if (line.startsWith('DATABASE_URL=')) {
      return line.slice('DATABASE_URL='.length).trim().replace(/^["']|["']$/g, '');
    }
  }
  throw new Error(`DATABASE_URL not found in ${file}`);
}

function addDays(dateStr, days) {
  const [y, m, d] = dateStr.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
}

function slotUtc(dateStr, hour, utcOffset) {
  const [y, m, d] = dateStr.split('-').map(Number);
  return new Date(Date.UTC(y, m - 1, d, hour, 0, 0) - Math.round(utcOffset * 3_600_000));
}

function offsetLabel(utcOffset) {
  const mins = Math.round(utcOffset * 60);
  const sign = mins >= 0 ? '+' : '-';
  const abs = Math.abs(mins);
  return `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`;
}

function readSettings(rawValue) {
  let s = rawValue;
  if (typeof s === 'string') {
    try { s = JSON.parse(s); } catch { s = {}; }
  }
  if (!s || typeof s !== 'object') s = {};
  const hour = Number(s.reminder_hour);
  const utcOffset = Number(s.reminder_utc_offset);
  const maxNudges = Number(s.reminder_max_nudges);
  return {
    hour: Number.isFinite(hour) && hour >= 0 && hour <= 23 ? Math.floor(hour) : 10,
    utcOffset: Number.isFinite(utcOffset) && Math.abs(utcOffset) <= 14 ? utcOffset : 5.5,
    maxNudges: Number.isFinite(maxNudges) && maxNudges > 0 ? Math.floor(maxNudges) : 5,
    // Mirror the CRM's own digest toggles: a disabled CRM reminder must not
    // keep firing on the device.
    dueEnabled: s.telegram_alert_due_digest !== false,
    leadEnabled: s.reminders_enabled !== false && s.telegram_alert_lead_digest !== false,
  };
}

function buildTitle(counts) {
  const due = counts.services + counts.tasks;
  const parts = [];
  if (due > 0) parts.push(`${due} due`);
  if (counts.leads > 0) parts.push(`${counts.leads} lead${counts.leads === 1 ? '' : 's'} follow-up`);
  return parts.length ? `Eneru CRM: ${parts.join(', ')}` : null;
}

function buildSummary(d) {
  const lines = [];
  lines.push(`Eneru CRM digest — ${d.dateStr} at ${String(d.hour).padStart(2, '0')}:00 ${offsetLabel(d.utcOffset)}`);
  const due = d.counts.services + d.counts.tasks;
  if (due > 0) {
    lines.push(`Due: ${d.counts.services} service${d.counts.services === 1 ? '' : 's'}, ${d.counts.tasks} task${d.counts.tasks === 1 ? '' : 's'}`);
  }
  const upcoming = d.counts.next7Services + d.counts.next7Tasks;
  if (upcoming > 0) {
    lines.push(`Next 7 days: ${d.counts.next7Services} service${d.counts.next7Services === 1 ? '' : 's'}, ${d.counts.next7Tasks} task${d.counts.next7Tasks === 1 ? '' : 's'}`);
  }
  if (d.lists.services.length) {
    lines.push('', `Services (${d.counts.services}):`);
    for (const r of d.lists.services) lines.push(`• ${r.client}${r.business ? ` (${r.business})` : ''} · ${r.service} · due ${r.due}`);
  }
  if (d.lists.tasks.length) {
    lines.push('', `Tasks (${d.counts.tasks}):`);
    for (const r of d.lists.tasks) lines.push(`• ${r.client} · ${r.service} · ${r.title} · due ${r.due}`);
  }
  if (d.lists.leads.length) {
    lines.push('', `Leads to follow up (${d.counts.leads}):`);
    for (const r of d.lists.leads) {
      lines.push(`• ${r.name}${r.business ? ` (${r.business})` : ''} · nudge ${Number(r.follow_up_count) + 1}`);
    }
  }
  if (due === 0 && d.counts.leads === 0) lines.push('Nothing due — no reminder for this day.');
  lines.push('', 'Auto-generated by the CRM→notetaker digest bridge. Do not edit this note.');
  return lines.join('\n');
}

async function digestFor(crm, { dateStr, hour, utcOffset, maxNudges, dueEnabled, leadEnabled }) {
  const dueUtc = slotUtc(dateStr, hour, utcOffset);
  const r = await crm.query(
    `SELECT
       (SELECT count(*)::int FROM client_services
         WHERE status IN ('open','in_progress') AND due_date IS NOT NULL AND due_date <= $1::date) AS services_due,
       (SELECT count(*)::int FROM service_tasks
         WHERE done = false AND due_date IS NOT NULL AND due_date <= $1::date) AS tasks_due,
       (SELECT count(*)::int FROM client_services
         WHERE status IN ('open','in_progress') AND due_date IS NOT NULL
           AND due_date > $1::date AND due_date <= $1::date + 7) AS services_next7,
       (SELECT count(*)::int FROM service_tasks
         WHERE done = false AND due_date IS NOT NULL
           AND due_date > $1::date AND due_date <= $1::date + 7) AS tasks_next7,
       (SELECT count(*)::int FROM clients
         WHERE status = 'lead' AND follow_up_count < $2
           AND next_follow_up_at IS NOT NULL AND next_follow_up_at <= $3::timestamptz) AS leads_due`,
    [dateStr, maxNudges, dueUtc.toISOString()]
  );
  const row = r.rows[0];
  const counts = {
    services: dueEnabled ? row.services_due : 0,
    tasks: dueEnabled ? row.tasks_due : 0,
    next7Services: dueEnabled ? row.services_next7 : 0,
    next7Tasks: dueEnabled ? row.tasks_next7 : 0,
    leads: leadEnabled ? row.leads_due : 0,
  };
  const lists = { services: [], tasks: [], leads: [] };
  if (counts.services > 0) {
    const q = await crm.query(
      `SELECT c.name AS client, c.business_name AS business, cs.service_name AS service,
              to_char(cs.due_date, 'YYYY-MM-DD') AS due
         FROM client_services cs JOIN clients c ON c.id = cs.client_id
        WHERE cs.status IN ('open','in_progress') AND cs.due_date IS NOT NULL AND cs.due_date <= $1::date
        ORDER BY cs.due_date ASC, c.name ASC LIMIT 12`,
      [dateStr]
    );
    lists.services = q.rows;
  }
  if (counts.tasks > 0) {
    const q = await crm.query(
      `SELECT c.name AS client, cs.service_name AS service, t.title AS title,
              to_char(t.due_date, 'YYYY-MM-DD') AS due
         FROM service_tasks t
         JOIN client_services cs ON cs.id = t.client_service_id
         JOIN clients c ON c.id = cs.client_id
        WHERE t.done = false AND t.due_date IS NOT NULL AND t.due_date <= $1::date
        ORDER BY t.due_date ASC, c.name ASC LIMIT 12`,
      [dateStr]
    );
    lists.tasks = q.rows;
  }
  if (counts.leads > 0) {
    const q = await crm.query(
      `SELECT name, business_name AS business, follow_up_count
         FROM clients
        WHERE status = 'lead' AND follow_up_count < $2
          AND next_follow_up_at IS NOT NULL AND next_follow_up_at <= $3::timestamptz
        ORDER BY next_follow_up_at ASC LIMIT 12`,
      [dateStr, maxNudges, dueUtc.toISOString()]
    );
    lists.leads = q.rows;
  }
  const digest = { dateStr, hour, utcOffset, counts, lists, dueUtc, title: buildTitle(counts) };
  digest.summary = buildSummary(digest);
  return digest;
}

async function ensureNote(nt) {
  const found = await nt.query(
    'SELECT id FROM notes WHERE source = $1 AND title = $2 ORDER BY id LIMIT 1',
    [NOTE_SOURCE, NOTE_TITLE]
  );
  if (found.rows[0]) return found.rows[0].id;
  const ins = await nt.query(
    `INSERT INTO notes (source, title, kind, language, transcript, summary)
     VALUES ($1, $2, 'task', 'en', '', $3) RETURNING id`,
    [NOTE_SOURCE, NOTE_TITLE, 'Auto-generated daily CRM digest for the notetaker device. Do not edit.']
  );
  return ins.rows[0].id;
}

async function sync(nt, digests, { today, slotDates, now }) {
  await nt.query('BEGIN');
  try {
    const noteId = await ensureNote(nt);
    const existing = (
      await nt.query(
        `SELECT id, title, due_utc, original_time, status, device_notified_at
           FROM tasks WHERE note_id = $1 AND original_time LIKE $2 ORDER BY id`,
        [noteId, `${MARKER_PREFIX}%`]
      )
    ).rows;

    const actions = [];
    for (const d of digests) {
      const marker = MARKER_PREFIX + d.dateStr;
      const row = existing.find((x) => x.original_time === marker);
      if (row) {
        if (row.status !== 'open') {
          actions.push({ date: d.dateStr, action: 'skip-done' });
          continue;
        }
        if (d.title) {
          const due = new Date(row.due_utc).getTime();
          if (row.title !== d.title && due > now.getTime()) {
            await nt.query('UPDATE tasks SET title = $1 WHERE id = $2', [d.title, row.id]);
            actions.push({ date: d.dateStr, action: 'retitle', title: d.title });
          } else {
            actions.push({ date: d.dateStr, action: 'keep', title: d.title });
          }
        } else if (!row.device_notified_at) {
          await nt.query('DELETE FROM tasks WHERE id = $1', [row.id]);
          actions.push({ date: d.dateStr, action: 'delete-empty' });
        }
      } else if (d.title) {
        await nt.query(
          `INSERT INTO tasks (note_id, title, due_utc, date_precision, original_time,
                              confidence, type, recurrence, notified_at)
           VALUES ($1, $2, $3, 'time', $4, 0, 'reminder', '', now())`,
          [noteId, d.title, d.dueUtc, marker]
        );
        actions.push({ date: d.dateStr, action: 'insert', title: d.title, dueUtc: d.dueUtc.toISOString() });
      } else {
        actions.push({ date: d.dateStr, action: 'noop-empty' });
      }
    }

    // Reconciliation: drop stale past-day rows and any marker date we no
    // longer maintain (today's pending row is kept until midnight/ack).
    const allowed = new Set([today, ...slotDates]);
    let removed = 0;
    for (const row of existing) {
      const d = row.original_time.slice(MARKER_PREFIX.length);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(d) || !allowed.has(d)) {
        await nt.query('DELETE FROM tasks WHERE id = $1', [row.id]);
        removed += 1;
      }
    }

    const primary = digests.find((d) => d.title) || digests[0];
    await nt.query(
      'UPDATE notes SET summary = $1, updated_utc = now() WHERE id = $2 AND summary <> $1',
      [primary.summary, noteId]
    );

    await nt.query('COMMIT');
    return { noteId, actions, removed };
  } catch (err) {
    await nt.query('ROLLBACK');
    throw err;
  }
}

async function main() {
  const crm = new Client({ connectionString: readDatabaseUrl(CRM_ENV) });
  const nt = new Client({ connectionString: readDatabaseUrl(NOTETAKER_ENV) });
  await crm.connect();
  await nt.connect();
  try {
    const st = await crm.query("SELECT value FROM app_settings WHERE key = 'notifications'");
    const settings = readSettings(st.rows[0] ? st.rows[0].value : {});
    const { hour, utcOffset, maxNudges, dueEnabled, leadEnabled } = settings;

    const now = new Date();
    const localNow = new Date(now.getTime() + utcOffset * 3_600_000);
    const today = localNow.toISOString().slice(0, 10);
    const nowMinutes = localNow.getUTCHours() * 60 + localNow.getUTCMinutes();
    const slot0 = nowMinutes < hour * 60 ? today : addDays(today, 1);
    const slot1 = addDays(slot0, 1);
    const slotDates = [slot0, slot1];

    const digests = [];
    for (const dateStr of slotDates) {
      digests.push(
        await digestFor(crm, { dateStr, hour, utcOffset, maxNudges, dueEnabled, leadEnabled })
      );
    }

    const result = await sync(nt, digests, { today, slotDates, now });
    console.log(
      JSON.stringify({
        bridge: 'crm-notetaker-digest',
        at: now.toISOString(),
        settings: { hour, utcOffset, maxNudges, dueEnabled, leadEnabled },
        today,
        slots: digests.map((d) => ({ date: d.dateStr, title: d.title, counts: d.counts })),
        ...result,
      })
    );
  } finally {
    await crm.end().catch(() => {});
    await nt.end().catch(() => {});
  }
}

main().catch((err) => {
  console.error(`[crm-notetaker-digest] FAILED: ${err && err.stack ? err.stack : err}`);
  process.exit(1);
});

/* Notetaker PWA — vanilla JS, no dependencies. CSP-safe (external script, no inline handlers). */
(() => {
  'use strict';

  // ── Constants ──────────────────────────────────────────────
  const TOKEN_KEY = 'nt_token';
  const TOKEN_EXP_KEY = 'nt_token_exp';
  const KINDS = ['thought', 'idea', 'task', 'event', 'decision', 'question', 'reference'];
  const KIND_LABELS = {
    thought: 'Thought',
    idea: 'Idea',
    task: 'Task',
    event: 'Event',
    decision: 'Decision',
    question: 'Question',
    reference: 'Reference',
  };
  const SOURCE_LABELS = { device: 'Device', web: 'Web', text: 'Quick text', telegram: 'Telegram' };
  const IMPORTANCE_LABELS = ['Trivial', 'Normal', 'Important', 'Critical'];
  const TASK_TYPES = ['reminder', 'event', 'todo'];
  const TASK_TYPE_LABELS = { reminder: 'Reminder', event: 'Event', todo: 'To-do' };
  const RECURRENCES = ['daily', 'weekdays', 'weekly', 'monthly'];
  const RECURRENCE_LABELS = { daily: 'Daily', weekdays: 'Weekdays', weekly: 'Weekly', monthly: 'Monthly' };
  const RECURRENCE_OPTIONS = [
    ['', 'None'],
    ['daily', 'Daily'],
    ['weekdays', 'Weekdays'],
    ['weekly', 'Weekly'],
    ['monthly', 'Monthly'],
  ];
  const VIEWS = ['inbox', 'tasks', 'record', 'ask'];
  const REVIEW_CONFIDENCE = 70;
  const OFFLINE_QUEUE_KEY = 'nt_offline_queue_v1';

  const NOTES_PAGE_SIZE = 30;
  const SEARCH_LIMIT = 20;
  const SEARCH_DEBOUNCE_MS = 300;
  const TASKS_LIMIT = 200;
  const DEFAULT_RETRY_AFTER = 30;
  const TOAST_MS = 2800;

  const FALLBACK_MESSAGES = {
    400: 'The request was invalid.',
    401: 'Your session expired. Please unlock again.',
    403: 'You don’t have permission to do that.',
    404: 'That item couldn’t be found.',
    409: 'That request conflicts with something already in progress. Try again.',
    413: 'That upload is too large.',
    422: 'Some of the values are invalid. Check them and try again.',
    429: 'Too many requests. Wait a moment and try again.',
    500: 'The server had a problem. Try again in a moment.',
    502: 'The service is temporarily unavailable. Try again in a moment.',
    503: 'The service is temporarily unavailable. Try again in a moment.',
    504: 'The server took too long to respond. Try again.',
  };

  const ICON_PATHS = {
    bell: '<path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9"/><path d="M10.3 21a2 2 0 0 0 3.4 0"/>',
    calendar: '<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    checkCircle: '<circle cx="12" cy="12" r="9"/><path d="m8.5 12.5 2.5 2.5 4.5-5"/>',
    clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    note: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/>',
    refresh: '<path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 3v6h-6"/>',
    chevronDown: '<path d="m6 9 6 6 6-6"/>',
    chevronRight: '<path d="m9 18 6-6-6-6"/>',
    repeat: '<path d="m17 2 4 4-4 4"/><path d="M3 11v-1a4 4 0 0 1 4-4h14"/><path d="m7 22-4-4 4-4"/><path d="M21 13v1a4 4 0 0 1-4 4H3"/>',
    wifiOff: '<path d="M2 2l20 20"/><path d="M8.5 16.5a5 5 0 0 1 7 0"/><path d="M5 12.9a10 10 0 0 1 4.2-2.4"/><path d="M15 10.6a10 10 0 0 1 4 2.3"/><path d="M2 8.8a15 15 0 0 1 4.2-2.6"/><path d="M10.7 6.1A15 15 0 0 1 22 8.8"/><circle cx="12" cy="20" r=".8" fill="currentColor" stroke="none"/>',
    sparkles: '<path d="m12 3 1.9 4.6L18.5 9.5l-4.6 1.9L12 16l-1.9-4.6L5.5 9.5l4.6-1.9z"/><path d="M19 15l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>',
    cloudOff: '<path d="M3 3l18 18"/><path d="M8.5 8.5A5 5 0 0 0 7 18h9"/><path d="M17.5 17.5A5 5 0 0 0 18 7.5h-1.3"/>',
  };

  const MONTH_DAY = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short' });
  const MONTH_DAY_YEAR = new Intl.DateTimeFormat(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  const WEEKDAY_MONTH_DAY = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short' });
  const WEEKDAY_MONTH_DAY_YEAR = new Intl.DateTimeFormat(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
  const TIME_ONLY = new Intl.DateTimeFormat(undefined, { hour: 'numeric', minute: '2-digit' });

  // ── Tiny DOM helpers ───────────────────────────────────────
  const $id = (id) => document.getElementById(id);
  const ESC_MAP = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => ESC_MAP[ch]);
  }

  function asText(value) {
    if (typeof value === 'string') return value;
    if (value == null) return '';
    return String(value);
  }

  function asId(value) {
    return value == null ? '' : String(value);
  }

  function idsEqual(a, b) {
    return asId(a) === asId(b);
  }

  function asStringList(value) {
    if (!Array.isArray(value)) return [];
    return value.map((v) => asText(v).trim()).filter(Boolean);
  }

  function svgIcon(name, className = '') {
    const path = ICON_PATHS[name] || '';
    return `<svg class="ico${className ? ' ' + className : ''}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">${path}</svg>`;
  }

  function closestFromEvent(event, selector) {
    const target = event && event.target;
    if (!target || typeof target.closest !== 'function') return null;
    return target.closest(selector);
  }

  // ── Formatting ─────────────────────────────────────────────
  function parseDate(value) {
    if (!value) return null;
    const date = value instanceof Date ? value : new Date(value);
    return Number.isNaN(date.getTime()) ? null : date;
  }

  function startOfDay(date) {
    return new Date(date.getFullYear(), date.getMonth(), date.getDate());
  }

  function dayDiff(a, b) {
    // Whole local calendar days between two dates (DST-safe after rounding).
    const ms = startOfDay(a).getTime() - startOfDay(b).getTime();
    return Math.round(ms / 86400000);
  }

  function sameDay(a, b) {
    return dayDiff(a, b) === 0;
  }

  function relativeDayLabel(date, now) {
    const diff = dayDiff(date, now);
    if (diff === 0) return 'Today';
    if (diff === 1) return 'Tomorrow';
    if (diff === -1) return 'Yesterday';
    return '';
  }

  // Task due labels: preserve date-only precision (never invent a time).
  function fmtDateOnly(value, now = new Date()) {
    const date = parseDate(value);
    if (!date) return '';
    const rel = relativeDayLabel(date, now);
    if (rel) return rel;
    const fmt = date.getFullYear() === now.getFullYear() ? WEEKDAY_MONTH_DAY : WEEKDAY_MONTH_DAY_YEAR;
    return fmt.format(date);
  }

  function fmtDueDateTime(value, now = new Date()) {
    const date = parseDate(value);
    if (!date) return '';
    const rel = relativeDayLabel(date, now);
    const time = TIME_ONLY.format(date);
    if (rel) return `${rel}, ${time}`;
    const fmt = date.getFullYear() === now.getFullYear() ? WEEKDAY_MONTH_DAY : WEEKDAY_MONTH_DAY_YEAR;
    return `${fmt.format(date)}, ${time}`;
  }

  // Note timestamps: compact, no weekday.
  function fmtDateTimeShort(value, now = new Date()) {
    const date = parseDate(value);
    if (!date) return '';
    const rel = relativeDayLabel(date, now);
    const time = TIME_ONLY.format(date);
    if (rel) return `${rel}, ${time}`;
    const fmt = date.getFullYear() === now.getFullYear() ? MONTH_DAY : MONTH_DAY_YEAR;
    return `${fmt.format(date)}, ${time}`;
  }

  function formatDuration(ms) {
    const total = Math.max(0, Math.floor(ms / 1000));
    const mins = Math.floor(total / 60);
    const secs = total % 60;
    return `${mins}:${String(secs).padStart(2, '0')}`;
  }

  function formatWait(seconds) {
    const total = Math.max(1, Math.ceil(seconds));
    if (total < 60) return `${total}s`;
    return `${Math.floor(total / 60)}m ${String(total % 60).padStart(2, '0')}s`;
  }

  function wordCount(text) {
    const trimmed = asText(text).trim();
    return trimmed ? trimmed.split(/\s+/).length : 0;
  }

  // ── Data normalisation ─────────────────────────────────────
  function kindLabel(kind) {
    const key = asText(kind).toLowerCase();
    return KIND_LABELS[key] || 'Thought';
  }

  function kindClass(kind) {
    const key = asText(kind).toLowerCase();
    return KINDS.includes(key) ? `b-${key}` : 'b-thought';
  }

  function sourceLabel(source) {
    const key = asText(source).trim().toLowerCase();
    if (!key) return 'Unknown source';
    return SOURCE_LABELS[key] || key.charAt(0).toUpperCase() + key.slice(1);
  }

  function normTask(raw) {
    const t = raw && typeof raw === 'object' ? raw : {};
    const type = asText(t.type).toLowerCase();
    const precision = asText(t.date_precision || 'none').toLowerCase();
    let confidence = Number(t.confidence);
    if (!Number.isFinite(confidence)) confidence = 0;
    confidence = Math.max(0, Math.min(100, Math.round(confidence)));
    const recRaw = asText(t.recurrence).trim().toLowerCase();
    const recurrence = recRaw === 'none' ? '' : (RECURRENCES.includes(recRaw) ? recRaw : '');
    return {
      id: t.id,
      note_id: t.note_id,
      note_title: asText(t.note_title),
      note_summary: asText(t.note_summary),
      title: asText(t.title).trim() || 'Untitled task',
      due_utc: t.due_utc || null,
      date_precision: ['none', 'day', 'time'].includes(precision) ? precision : 'none',
      original_time: asText(t.original_time),
      type: TASK_TYPES.includes(type) ? type : 'todo',
      status: asText(t.status).toLowerCase() === 'done' ? 'done' : 'open',
      confidence,
      recurrence,
      created_utc: t.created_utc || null,
    };
  }

  function normNote(raw) {
    const n = raw && typeof raw === 'object' ? raw : {};
    const kind = asText(n.kind).toLowerCase();
    let importance = Number(n.importance);
    if (!Number.isFinite(importance)) importance = 1;
    importance = Math.max(0, Math.min(3, Math.round(importance)));
    return {
      id: n.id,
      created_utc: n.created_utc || null,
      updated_utc: n.updated_utc || null,
      source: asText(n.source),
      transcript: asText(n.transcript),
      title: asText(n.title),
      summary: asText(n.summary),
      kind: KINDS.includes(kind) ? kind : 'thought',
      language: asText(n.language),
      importance,
      topics: asStringList(n.topics),
      people: asStringList(n.people),
      projects: asStringList(n.projects),
      decisions: asStringList(n.decisions),
      facts: asStringList(n.facts),
      questions: asStringList(n.questions),
      tasks: Array.isArray(n.tasks) ? n.tasks.map(normTask) : [],
      _rank: n.rank,
      _similarity: n.similarity,
    };
  }

  function normalizeNotes(list) {
    return Array.isArray(list) ? list.map(normNote) : [];
  }

  function normalizeTasks(list) {
    return Array.isArray(list) ? list.map(normTask) : [];
  }

  // ── Task timing (done tasks are never overdue; day-precision has no time) ──
  function taskDueInfo(task, now = new Date()) {
    const done = task.status === 'done';
    const precision = task.date_precision;
    const due = parseDate(task.due_utc);
    const original = asText(task.original_time).trim();
    let bucket = 'later';
    let dueLabel = '';
    let overdue = false;

    if (due) {
      if (precision === 'day') {
        dueLabel = fmtDateOnly(due, now);
        const diff = dayDiff(due, now);
        if (diff < 0) { overdue = true; bucket = 'overdue'; }
        else if (diff === 0) bucket = 'today';
        else bucket = 'later';
      } else {
        dueLabel = fmtDueDateTime(due, now);
        if (due.getTime() < now.getTime()) { overdue = true; bucket = 'overdue'; }
        else if (sameDay(due, now)) bucket = 'today';
        else bucket = 'later';
      }
    } else {
      dueLabel = original || 'No date';
      bucket = 'later';
    }

    return {
      done,
      overdue: done ? false : overdue,
      bucket: done ? 'done' : bucket,
      dueLabel,
      due,
      original,
      precision,
      type: task.type,
    };
  }

  function taskBadge(task, now = new Date()) {
    const info = taskDueInfo(task, now);
    if (info.done) {
      const dueText = info.due ? info.dueLabel : info.original;
      return { text: dueText ? `Done · ${dueText}` : 'Done', state: 'done', info };
    }
    if (info.overdue) return { text: `Overdue · ${info.dueLabel}`, state: 'overdue', info };
    return { text: info.dueLabel, state: info.due ? info.bucket : 'none', info };
  }

  function groupOpenTasks(tasks, now = new Date()) {
    const groups = { overdue: [], today: [], later: [] };
    for (const task of tasks) {
      if (!task || task.status === 'done') continue;
      const info = taskDueInfo(task, now);
      if (info.bucket === 'overdue') groups.overdue.push(task);
      else if (info.bucket === 'today') groups.today.push(task);
      else groups.later.push(task);
    }
    return groups;
  }

  function taskTypeIconName(task, done = false) {
    if (done) return 'checkCircle';
    if (task.type === 'reminder') return 'bell';
    if (task.type === 'event') return 'calendar';
    return 'check';
  }

  function recurrenceLabel(value) {
    return RECURRENCE_LABELS[value] || '';
  }

  function repeatBadgeHtml(recurrence) {
    const label = recurrenceLabel(recurrence);
    if (!label) return '';
    return `<span class="repeat-badge" title="${esc(`Repeats ${label.toLowerCase()}`)}">${svgIcon('repeat', 'ico-xs')}<span>${esc(label)}</span></span>`;
  }

  function confidencePillHtml(confidence) {
    const value = Math.max(0, Math.min(100, Math.round(Number.isFinite(Number(confidence)) ? Number(confidence) : 0)));
    const low = value < REVIEW_CONFIDENCE;
    return `<span class="conf-pill${low ? ' is-low' : ''}" title="Task confidence: ${value}%">Confidence ${value}%</span>`;
  }

  function isNeedsReview(task) {
    if (!task || task.status === 'done') return false;
    if (!parseDate(task.due_utc)) return false;
    return Number(task.confidence) < REVIEW_CONFIDENCE;
  }

  function snoozePayload(preset) {
    if (preset === '10m') return { minutes: 10 };
    if (preset === '1h') return { minutes: 60 };
    if (preset === 'tomorrow9') {
      const until = new Date();
      until.setDate(until.getDate() + 1);
      until.setHours(9, 0, 0, 0);
      return { until: until.toISOString() };
    }
    return null;
  }

  function snoozeToastMessage(preset) {
    if (preset === '10m') return 'Snoozed for 10 minutes';
    if (preset === '1h') return 'Snoozed for 1 hour';
    if (preset === 'tomorrow9') return 'Snoozed until tomorrow at 9:00 AM';
    return 'Snoozed';
  }

  function snoozeMenuHtml(task, opts = {}) {
    if (!task || task.status === 'done') return '';
    const id = asId(task.id);
    const busy = Boolean(opts.busy);
    return `<details class="snooze${opts.inline ? ' snooze-inline' : ''}">
      <summary class="snooze-toggle" title="Snooze this task" aria-label="${esc(`Snooze: ${task.title || 'task'}`)}">${svgIcon('clock', 'ico-xs')}<span>Snooze</span></summary>
      <div class="snooze-menu">
        <button type="button" class="snooze-option" data-action="snooze-task" data-task-id="${esc(id)}" data-preset="10m"${busy ? ' disabled' : ''}>In 10 minutes</button>
        <button type="button" class="snooze-option" data-action="snooze-task" data-task-id="${esc(id)}" data-preset="1h"${busy ? ' disabled' : ''}>In 1 hour</button>
        <button type="button" class="snooze-option" data-action="snooze-task" data-task-id="${esc(id)}" data-preset="tomorrow9"${busy ? ' disabled' : ''}>Tomorrow at 9:00 AM</button>
      </div>
    </details>`;
  }

  function mergeTaskFields(base, updated) {
    return Object.assign({}, base, updated, {
      note_id: updated.note_id == null ? base.note_id : updated.note_id,
      note_title: updated.note_title || base.note_title,
      note_summary: updated.note_summary || base.note_summary,
    });
  }

  // ── API layer ──────────────────────────────────────────────
  class ApiError extends Error {
    constructor(message, status = 0, data = null, extra = {}) {
      super(message);
      this.name = 'ApiError';
      this.status = status;
      this.data = data;
      this.retryAfter = extra.retryAfter == null ? null : extra.retryAfter;
      this.isAuth = status === 401;
    }
  }

  function extractServerMessage(data, depth = 0) {
    if (!data || depth > 4) return '';
    if (typeof data === 'string') return data.trim().slice(0, 400);
    if (typeof data !== 'object') return '';

    const detail = data.detail;
    if (typeof detail === 'string') return detail.trim().slice(0, 400);
    if (Array.isArray(detail) && detail.length) {
      // FastAPI / Pydantic validation errors: {"detail":[{"msg": "...", "loc": [...]}]}
      const first = detail[0];
      if (first && typeof first === 'object') {
        const msg = asText(first.msg).replace(/^Value error,\s*/i, '').trim();
        const loc = Array.isArray(first.loc)
          ? first.loc.filter((part) => part !== 'body' && part !== 'query' && part !== 'path').join('.')
          : '';
        if (msg) return (loc ? `${loc}: ${msg}` : msg).slice(0, 400);
      } else if (typeof first === 'string') {
        return first.trim().slice(0, 400);
      }
    }
    if (detail && typeof detail === 'object') {
      const nested = extractServerMessage(detail, depth + 1);
      if (nested) return nested;
    }

    if (typeof data.error === 'string') return data.error.trim().slice(0, 400);
    if (data.error && typeof data.error === 'object') {
      const msg = asText(data.error.message).trim();
      if (msg) return msg.slice(0, 400);
    }
    if (typeof data.message === 'string' && data.message.trim()) return data.message.trim().slice(0, 400);
    return '';
  }

  function errorMessageFromResponse(status, data) {
    const fromServer = extractServerMessage(data);
    if (fromServer) return fromServer;
    if (FALLBACK_MESSAGES[status]) return FALLBACK_MESSAGES[status];
    if (status >= 500) return 'The server had a problem. Try again in a moment.';
    if (status >= 400) return `Request failed (HTTP ${status}). Try again.`;
    return 'Something went wrong. Try again.';
  }

  function parseRetryAfter(value) {
    if (value == null) return null;
    const trimmed = String(value).trim();
    if (!trimmed) return null;
    if (/^\d+$/.test(trimmed)) return Math.max(0, parseInt(trimmed, 10));
    const date = Date.parse(trimmed);
    if (!Number.isNaN(date)) return Math.max(0, Math.ceil((date - Date.now()) / 1000));
    return null;
  }

  function readSession() {
    try {
      const token = window.localStorage.getItem(TOKEN_KEY) || '';
      if (!token) return { token: '', expired: false };
      const expRaw = window.localStorage.getItem(TOKEN_EXP_KEY);
      const exp = expRaw ? Number(expRaw) : 0;
      if (exp && Number.isFinite(exp) && Date.now() >= exp) {
        clearStoredSession();
        return { token: '', expired: true };
      }
      return { token, expired: false };
    } catch (err) {
      return { token: '', expired: false };
    }
  }

  function storeSession(token, expiresIn) {
    state.token = token;
    try {
      window.localStorage.setItem(TOKEN_KEY, token);
      if (typeof expiresIn === 'number' && Number.isFinite(expiresIn) && expiresIn > 0) {
        window.localStorage.setItem(TOKEN_EXP_KEY, String(Date.now() + expiresIn * 1000));
      } else {
        // Fixed WEB_TOKEN deployments may return expires_in: null.
        window.localStorage.removeItem(TOKEN_EXP_KEY);
      }
    } catch (err) {
      // Storage blocked (private mode): keep the token in memory for this tab.
    }
  }

  function clearStoredSession() {
    try {
      window.localStorage.removeItem(TOKEN_KEY);
      window.localStorage.removeItem(TOKEN_EXP_KEY);
    } catch (err) {
      // ignore
    }
  }

  function newIdempotencyKey() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === 'function') return window.crypto.randomUUID();
    } catch (err) {
      // fall through
    }
    return `nt-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;
  }

  // ── Element references ─────────────────────────────────────
  const els = {
    gate: $id('gate'),
    loginForm: $id('loginForm'),
    password: $id('password'),
    loginBtn: $id('loginBtn'),
    loginError: $id('loginError'),
    app: $id('app'),
    lockBtn: $id('lockBtn'),
    main: $id('main'),
    searchForm: $id('searchForm'),
    searchInput: $id('searchInput'),
    searchClear: $id('searchClear'),
    searchSubmit: $id('searchSubmit'),
    searchResults: $id('searchResults'),
    notesRegion: $id('notesRegion'),
    tasksRegion: $id('tasksRegion'),
    deviceRegion: $id('deviceRegion'),
    offlineBanner: $id('offlineBanner'),
    askForm: $id('askForm'),
    askInput: $id('askInput'),
    askBtn: $id('askBtn'),
    askCount: $id('askCount'),
    askResult: $id('askResult'),
    recordBtn: $id('recordBtn'),
    recordTimer: $id('recordTimer'),
    recordStatus: $id('recordStatus'),
    recordActions: $id('recordActions'),
    quickTextForm: $id('quickTextForm'),
    quickText: $id('quickText'),
    quickTextBtn: $id('quickTextBtn'),
    quickTextStatus: $id('quickTextStatus'),
    quickTextResult: $id('quickTextResult'),
    noteModal: $id('noteModal'),
    noteModalTitle: $id('noteModalTitle'),
    noteCloseBtn: $id('noteCloseBtn'),
    noteBanner: $id('noteBanner'),
    noteBody: $id('noteBody'),
    noteActions: $id('noteActions'),
    noteDirty: $id('noteDirty'),
    noteSaveBtn: $id('noteSaveBtn'),
    noteReclassifyBtn: $id('noteReclassifyBtn'),
    noteDeleteBtn: $id('noteDeleteBtn'),
    toast: $id('toast'),
  };

  const navButtons = Array.from(document.querySelectorAll('.nav-btn'));
  const viewSections = Array.from(document.querySelectorAll('.view'));

  // ── State ──────────────────────────────────────────────────
  function emptyNotes() {
    return { items: [], loaded: false, loading: false, loadingMore: false, hasMore: false, error: null, seq: 0 };
  }
  function emptySearch() {
    return { active: false, query: '', results: [], mode: 'keyword', loading: false, error: null, seq: 0 };
  }
  function emptyTasks() {
    return { items: [], loaded: false, loading: false, error: null, actionError: null, busyIds: new Set(), seq: 0 };
  }
  function emptyDevice() {
    return { health: null, loaded: false, loading: false, error: null, seq: 0 };
  }
  function emptyModal(seq = 0) {
    return {
      open: false,
      noteId: null,
      note: null,
      loading: false,
      error: null,
      seq,
      busy: null,
      taskBusy: new Set(),
      banner: null,
      dirty: false,
      lastFocused: null,
    };
  }
  function emptyRecord() {
    return {
      phase: 'idle',
      error: null,
      saved: null,
      pending: null,
      canRetry: false,
      mediaRecorder: null,
      stream: null,
      chunks: [],
      mime: '',
      startedAt: 0,
      timerId: null,
      discardStop: false,
    };
  }
  function emptyText() {
    return { busy: false, pending: null, saved: null, error: null };
  }
  function emptyAsk() {
    return { question: '', result: null, loading: false, error: null, seq: 0 };
  }
  function emptyOffline() {
    return { online: true, queue: [], flushing: false, error: null, seq: 0 };
  }

  const state = {
    token: '',
    epoch: 0,
    view: 'inbox',
    gateOpen: true,
    notes: emptyNotes(),
    search: emptySearch(),
    tasks: emptyTasks(),
    device: emptyDevice(),
    modal: emptyModal(),
    record: emptyRecord(),
    text: emptyText(),
    ask: emptyAsk(),
    offline: emptyOffline(),
    shareDraftPending: false,
    login: { busy: false, cooldownUntil: 0, cooldownTimer: null },
    toastTimer: null,
  };

  let searchTimer = null;

  // ── Gate / auth ────────────────────────────────────────────
  function setGateMessage(text, tone = 'error') {
    const node = els.loginError;
    if (!text) {
      node.hidden = true;
      node.textContent = '';
      node.className = 'gate-msg';
      return;
    }
    node.textContent = text;
    node.className = `gate-msg is-${tone === 'expired' ? 'expired' : tone === 'info' ? 'info' : 'error'}`;
    node.hidden = false;
  }

  function updateLoginButton() {
    if (state.login.busy) {
      els.loginBtn.disabled = true;
      els.loginBtn.textContent = 'Unlocking…';
      return;
    }
    const remaining = Math.ceil((state.login.cooldownUntil - Date.now()) / 1000);
    if (remaining > 0) {
      els.loginBtn.disabled = true;
      els.loginBtn.textContent = `Try again in ${formatWait(remaining)}`;
      return;
    }
    els.loginBtn.disabled = false;
    els.loginBtn.textContent = 'Unlock';
  }

  function stopLoginCooldown() {
    if (state.login.cooldownTimer) {
      window.clearInterval(state.login.cooldownTimer);
      state.login.cooldownTimer = null;
    }
  }

  function tickLoginCooldown() {
    const remaining = Math.ceil((state.login.cooldownUntil - Date.now()) / 1000);
    if (remaining <= 0) {
      stopLoginCooldown();
      state.login.cooldownUntil = 0;
      updateLoginButton();
      if (state.gateOpen && !state.login.busy) setGateMessage('', 'info');
      return;
    }
    updateLoginButton();
    if (state.gateOpen) setGateMessage(`Too many attempts. Try again in ${formatWait(remaining)}.`, 'error');
  }

  function startLoginCooldown(seconds) {
    stopLoginCooldown();
    state.login.cooldownUntil = Date.now() + Math.max(1, Math.ceil(seconds)) * 1000;
    state.login.cooldownTimer = window.setInterval(tickLoginCooldown, 250);
    tickLoginCooldown();
  }

  function updateInert() {
    const hidden = state.gateOpen || (state.modal && state.modal.open);
    if (hidden) {
      els.app.setAttribute('inert', '');
      els.app.setAttribute('aria-hidden', 'true');
    } else {
      els.app.removeAttribute('inert');
      els.app.removeAttribute('aria-hidden');
    }
  }

  function focusPasswordSoon() {
    window.requestAnimationFrame(() => {
      try {
        els.password.focus({ preventScroll: true });
      } catch (err) {
        try { els.password.focus(); } catch (err2) { /* ignore */ }
      }
    });
  }

  function showGate({ message = '', tone = 'error' } = {}) {
    state.gateOpen = true;
    els.gate.hidden = false;
    stopLoginCooldown();
    state.login.cooldownUntil = 0;
    state.login.busy = false;
    updateLoginButton();
    setGateMessage(message, tone);
    updateInert();
    focusPasswordSoon();
  }

  function hideGate() {
    state.gateOpen = false;
    els.gate.hidden = true;
    stopLoginCooldown();
    state.login.cooldownUntil = 0;
    state.login.busy = false;
    updateLoginButton();
    setGateMessage('', 'error');
    updateInert();
  }

  async function requestLogin(password) {
    let response;
    try {
      response = await fetch('/api/login', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify({ password }),
      });
    } catch (err) {
      throw new ApiError('Can’t reach the server. Check your connection and try again.', 0, null);
    }
    let raw = '';
    try { raw = await response.text(); } catch (err) { raw = ''; }
    let data = null;
    if (raw) {
      try { data = JSON.parse(raw); } catch (err) { data = null; }
    }
    if (!response.ok) {
      throw new ApiError(errorMessageFromResponse(response.status, data), response.status, data, {
        retryAfter: parseRetryAfter(response.headers.get('Retry-After')),
      });
    }
    if (!data || typeof data.token !== 'string' || !data.token) {
      throw new ApiError('The server sent an unexpected response. Try again.', response.status, data);
    }
    return data;
  }

  async function handleLoginSubmit(event) {
    if (event) event.preventDefault();
    if (state.login.busy) return;
    if (Date.now() < state.login.cooldownUntil) {
      updateLoginButton();
      return;
    }
    const password = els.password.value;
    if (!password) {
      setGateMessage('Enter your password to unlock.', 'error');
      els.password.focus();
      return;
    }
    state.login.busy = true;
    setGateMessage('', 'error');
    updateLoginButton();
    try {
      const data = await requestLogin(password);
      state.login.busy = false;
      stopLoginCooldown();
      state.login.cooldownUntil = 0;
      els.password.value = '';
      storeSession(data.token, data.expires_in);
      state.epoch += 1;
      hideGate();
      refreshCurrentView();
      renderOfflineBanner();
      flushOfflineQueue();
      if (state.shareDraftPending) {
        revealSharedDraft();
      } else {
        window.requestAnimationFrame(() => {
          try { els.main.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
        });
      }
    } catch (err) {
      state.login.busy = false;
      if (err.status === 429) {
        const seconds = err.retryAfter != null && err.retryAfter > 0 ? err.retryAfter : DEFAULT_RETRY_AFTER;
        startLoginCooldown(seconds);
      } else if (err.status === 401) {
        updateLoginButton();
        setGateMessage('Wrong password. Try again.', 'error');
      } else {
        updateLoginButton();
        setGateMessage(err.message || 'Couldn’t unlock. Try again.', 'error');
      }
      if (err.status !== 429) focusPasswordSoon();
    }
  }

  function handleUnauthorized() {
    if (state.gateOpen) return;
    lockApp({ expired: true });
  }

  async function apiJson(path, options = {}) {
    const method = options.method || 'GET';
    const tokenUsed = state.token;
    const epochUsed = state.epoch;
    const headers = { Accept: 'application/json' };
    if (tokenUsed) headers.Authorization = `Bearer ${tokenUsed}`;
    let payload;
    if (options.body !== undefined && options.body !== null) {
      if (options.body instanceof FormData) {
        payload = options.body;
      } else {
        headers['Content-Type'] = 'application/json';
        payload = JSON.stringify(options.body);
      }
    }
    if (options.idempotencyKey) headers['Idempotency-Key'] = options.idempotencyKey;

    let response;
    try {
      response = await fetch(path, { method, headers, body: payload });
    } catch (err) {
      throw new ApiError('Can’t reach the server. Check your connection and try again.', 0, null);
    }

    let raw = '';
    try { raw = await response.text(); } catch (err) { raw = ''; }
    let data = null;
    if (raw) {
      try { data = JSON.parse(raw); } catch (err) { data = null; }
    }

    if (response.status === 401) {
      // Only expire the session this request belonged to; a late 401 must not
      // lock a newer login that already replaced the token.
      if (epochUsed === state.epoch && state.token === tokenUsed) handleUnauthorized();
      throw new ApiError('Your session expired. Please unlock again.', 401, data);
    }
    if (!response.ok) {
      throw new ApiError(errorMessageFromResponse(response.status, data), response.status, data, {
        retryAfter: parseRetryAfter(response.headers.get('Retry-After')),
      });
    }
    return data === null ? {} : data;
  }

  function lockApp({ expired = false } = {}) {
    state.epoch += 1;
    state.token = '';
    clearStoredSession();
    // Cancel any in-flight queue flush, but keep the offline queue itself.
    state.offline.seq += 1;
    state.offline.flushing = false;
    state.offline.error = null;
    closeModal({ force: true, restoreFocus: false });
    abortActiveRecording();
    resetDataState();
    hideToast();
    stopLoginCooldown();
    state.login.busy = false;
    state.login.cooldownUntil = 0;
    els.password.value = '';
    showGate({
      message: expired ? 'Your session expired. Enter your password to continue.' : '',
      tone: expired ? 'expired' : 'error',
    });
  }

  function resetDataState() {
    if (searchTimer) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    state.notes = emptyNotes();
    state.search = emptySearch();
    state.tasks = emptyTasks();
    state.ask = emptyAsk();
    els.searchInput.value = '';
    updateSearchClear();
    els.searchInput.blur();
    els.searchResults.hidden = true;
    els.notesRegion.hidden = false;
    els.searchResults.innerHTML = '';
    els.notesRegion.innerHTML = '';
    els.tasksRegion.innerHTML = '';
    els.deviceRegion.innerHTML = '';
    state.device = emptyDevice();
    els.askInput.value = '';
    renderAsk();
    updateAskControls();
  }

  // ── Views / navigation ─────────────────────────────────────
  function viewFromHash() {
    const raw = asText(window.location.hash).replace(/^#/, '').toLowerCase();
    return VIEWS.includes(raw) ? raw : 'inbox';
  }

  function applyViewUI(view) {
    for (const btn of navButtons) {
      const active = btn.dataset.view === view;
      btn.classList.toggle('is-active', active);
      if (active) btn.setAttribute('aria-current', 'page');
      else btn.removeAttribute('aria-current');
    }
    for (const section of viewSections) section.hidden = section.id !== `view-${view}`;
  }

  function refreshCurrentView() {
    if (!state.token) return;
    if (state.view === 'inbox') {
      const query = els.searchInput.value.trim();
      if (query) {
        runSearch(query);
      } else {
        if (state.search.active || state.search.loading || state.search.error) {
          state.search.seq += 1;
          state.search = emptySearch();
          els.searchResults.hidden = true;
          els.searchResults.innerHTML = '';
          els.notesRegion.hidden = false;
        }
        loadNotes({ reset: true });
      }
    } else if (state.view === 'tasks') {
      loadTasks();
      loadDeviceHealth();
    }
  }

  function setView(view, { refresh = true, scroll = true } = {}) {
    if (!VIEWS.includes(view)) view = 'inbox';
    state.view = view;
    applyViewUI(view);
    try {
      window.history.replaceState(null, '', `#${view}`);
    } catch (err) {
      // ignore (file:// or restricted history)
    }
    if (scroll) {
      try { window.scrollTo(0, 0); } catch (err) { /* ignore */ }
    }
    if (refresh) refreshCurrentView();
  }

  function focusRecordSoon() {
    window.requestAnimationFrame(() => {
      try { els.recordBtn.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
    });
  }

  // ── Toast / small render helpers ───────────────────────────
  function showToast(message, type = 'success') {
    if (state.gateOpen) return;
    window.clearTimeout(state.toastTimer);
    els.toast.textContent = message;
    els.toast.className = `toast toast-${type === 'error' ? 'error' : 'success'}`;
    els.toast.hidden = false;
    state.toastTimer = window.setTimeout(() => {
      els.toast.hidden = true;
    }, TOAST_MS);
  }

  function hideToast() {
    window.clearTimeout(state.toastTimer);
    state.toastTimer = null;
    els.toast.hidden = true;
  }

  function loadingBlockHtml(text, skeletons = 0) {
    let html = `<div class="loading-block" role="status"><span class="spinner" aria-hidden="true"></span><span>${esc(text)}</span></div>`;
    for (let i = 0; i < skeletons; i += 1) html += '<div class="skeleton-card" aria-hidden="true"></div>';
    return html;
  }

  function emptyBlockHtml({ icon = '📝', title, text = '', action, label = '' }) {
    return `<div class="state-block">
      <div class="state-icon" aria-hidden="true">${esc(icon)}</div>
      <h3 class="state-title">${esc(title)}</h3>
      ${text ? `<p class="state-text">${esc(text)}</p>` : ''}
      ${action ? `<div class="state-actions"><button type="button" class="btn ghost" data-action="${esc(action)}">${esc(label)}</button></div>` : ''}
    </div>`;
  }

  function errorBlockHtml({ title, message, retryAction, retryLabel = 'Try again', secondaryAction, secondaryLabel = 'Close' }) {
    return `<div class="state-block is-error" role="alert">
      <div class="state-icon" aria-hidden="true">⚠️</div>
      <h3 class="state-title">${esc(title)}</h3>
      ${message ? `<p class="state-text">${esc(message)}</p>` : ''}
      <div class="state-actions">
        ${retryAction ? `<button type="button" class="btn" data-action="${esc(retryAction)}">${esc(retryLabel)}</button>` : ''}
        ${secondaryAction ? `<button type="button" class="btn ghost" data-action="${esc(secondaryAction)}">${esc(secondaryLabel)}</button>` : ''}
      </div>
    </div>`;
  }

  function inlineBannerHtml(type, message, opts = {}) {
    const safeType = type === 'success' ? 'success' : 'error';
    return `<div class="banner banner-${safeType}" role="${safeType === 'error' ? 'alert' : 'status'}">
      <span class="banner-text">${esc(message)}</span>
      ${opts.action ? `<button type="button" class="btn btn-xs ghost" data-action="${esc(opts.action)}">${esc(opts.label || 'Retry')}</button>` : ''}
    </div>`;
  }

  // ── Note cards (used in Inbox + Search) ────────────────────
  function tagChipsHtml(note) {
    const tags = [];
    for (const topic of note.topics) tags.push({ label: `#${topic}`, title: `Topic: ${topic}`, cls: 'tag-topic' });
    for (const person of note.people) tags.push({ label: `@${person}`, title: `Person: ${person}`, cls: 'tag-person' });
    for (const project of note.projects) tags.push({ label: project, title: `Project: ${project}`, cls: 'tag-project' });
    const shown = tags.slice(0, 5);
    let html = shown.map((t) => `<span class="tag ${t.cls}" title="${esc(t.title)}">${esc(t.label)}</span>`).join('');
    if (tags.length > shown.length) {
      const rest = tags.slice(shown.length).map((t) => t.label).join(', ');
      html += `<span class="tag tag-more" title="${esc(rest)}">+${tags.length - shown.length}</span>`;
    }
    return html;
  }

  function taskMiniHtml(task, now) {
    const badge = taskBadge(task, now);
    const done = badge.state === 'done';
    const icon = taskTypeIconName(task, done);
    const repeat = repeatBadgeHtml(task.recurrence);
    return `<div class="task-mini${done ? ' is-done' : ''}">
      <span class="task-mini-ico" aria-hidden="true">${svgIcon(icon)}</span>
      <span class="task-mini-title">${esc(task.title)}</span>
      ${repeat}
      <span class="task-mini-due is-${badge.state}"${task.original_time ? ` title="${esc(`Said: ${task.original_time}`)}"` : ''}>${esc(badge.text)}</span>
    </div>`;
  }

  function noteCardHtml(note, now = new Date()) {
    const id = asId(note.id);
    const title = note.title || 'Untitled';
    const preview = note.summary || note.transcript || '';
    const created = fmtDateTimeShort(note.created_utc, now);
    const tasks = note.tasks || [];
    const tags = tagChipsHtml(note);
    return `<article class="card note-card" role="button" tabindex="0" data-action="open-note" data-note-id="${esc(id)}" aria-label="Open note: ${esc(title)}">
      <div class="note-head">
        <h3 class="note-title">${esc(title)}</h3>
        ${created ? `<time class="note-time" datetime="${esc(note.created_utc || '')}">${esc(created)}</time>` : ''}
      </div>
      ${preview ? `<p class="note-summary">${esc(preview)}</p>` : ''}
      ${tasks.length ? `<div class="card-tasks">${tasks.map((t) => taskMiniHtml(t, now)).join('')}</div>` : ''}
      <div class="meta">
        <span class="badge ${kindClass(note.kind)}">${esc(kindLabel(note.kind))}</span>
        <span class="badge badge-source">${esc(sourceLabel(note.source))}</span>
        ${tags}
      </div>
    </article>`;
  }

  // ── Inbox: notes list ──────────────────────────────────────
  async function loadNotes({ reset = false } = {}) {
    if (!state.token) return;
    if (!reset && (state.notes.loading || state.notes.loadingMore)) return;
    const epoch = state.epoch;
    const seq = ++state.notes.seq;
    if (reset) {
      state.notes.loading = true;
      state.notes.loadingMore = false;
      state.notes.error = null;
    } else {
      state.notes.loadingMore = true;
      state.notes.error = null;
    }
    renderNotes();
    const offset = reset ? 0 : state.notes.items.length;
    try {
      const data = await apiJson(`/api/notes?limit=${NOTES_PAGE_SIZE}&offset=${offset}`);
      if (epoch !== state.epoch || seq !== state.notes.seq) return;
      const page = normalizeNotes(data.notes);
      state.notes.items = reset ? page : state.notes.items.concat(page);
      state.notes.hasMore = Boolean(data.has_more);
      state.notes.loaded = true;
      state.notes.error = null;
    } catch (err) {
      if (epoch !== state.epoch || seq !== state.notes.seq) return;
      if (!err.isAuth) state.notes.error = err.message || 'Couldn’t load notes.';
    } finally {
      if (epoch === state.epoch && seq === state.notes.seq) {
        state.notes.loading = false;
        state.notes.loadingMore = false;
        renderNotes();
      }
    }
  }

  function renderNotes() {
    const st = state.notes;
    const now = new Date();
    const refreshing = st.loading && st.loaded;
    let html = `<div class="list-head">
      <span class="list-title">Recent notes</span>
      <div class="list-head-right">
        ${refreshing ? '<span class="refreshing"><span class="spinner spinner-sm" aria-hidden="true"></span>Refreshing…</span>' : ''}
        <button type="button" class="icon-btn" data-action="refresh-notes" aria-label="Refresh notes" title="Refresh notes"${st.loading ? ' disabled' : ''}>${svgIcon('refresh')}</button>
      </div>
    </div>`;

    if (st.loading && st.items.length === 0) {
      html += loadingBlockHtml('Loading notes…', 3);
    } else if (st.error && st.items.length === 0) {
      html += errorBlockHtml({ title: 'Couldn’t load notes', message: st.error, retryAction: 'refresh-notes', retryLabel: 'Try again' });
    } else if (!st.loaded && !st.loading) {
      html += loadingBlockHtml('Loading notes…', 3);
    } else {
      if (st.error) html += inlineBannerHtml('error', st.error, { action: 'refresh-notes', label: 'Retry' });
      if (!st.items.length) {
        html += emptyBlockHtml({
          icon: '📝',
          title: 'No notes yet',
          text: 'Record a voice memo or type a quick note and it will show up here.',
          action: 'go-record',
          label: 'Record a note',
        });
      } else {
        html += st.items.map((note) => noteCardHtml(note, now)).join('');
        if (st.hasMore) {
          html += `<div class="load-more"><button type="button" class="btn ghost load-more-btn" data-action="load-more-notes"${st.loadingMore ? ' disabled' : ''}>${st.loadingMore ? '<span class="spinner spinner-sm" aria-hidden="true"></span>Loading…' : 'Load more'}</button></div>`;
        } else {
          html += '<p class="list-end">You’re all caught up.</p>';
        }
      }
    }
    els.notesRegion.innerHTML = html;
  }

  // ── Inbox: search ──────────────────────────────────────────
  function updateSearchClear() {
    els.searchClear.hidden = els.searchInput.value.length === 0;
  }

  function renderInboxRegions() {
    const searching = state.search.active;
    els.searchResults.hidden = !searching;
    els.notesRegion.hidden = searching;
    if (searching) renderSearch();
    else renderNotes();
  }

  function resetSearchState() {
    if (searchTimer) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    state.search.seq += 1;
    state.search = emptySearch();
    renderInboxRegions();
  }

  function clearSearch() {
    els.searchInput.value = '';
    updateSearchClear();
    resetSearchState();
    if (state.token && !state.notes.loaded && !state.notes.loading) loadNotes({ reset: true });
    window.requestAnimationFrame(() => {
      try { els.searchInput.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
    });
  }

  function handleSearchInput() {
    updateSearchClear();
    const query = els.searchInput.value.trim();
    if (searchTimer) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    if (!query) {
      if (state.search.active || state.search.loading || state.search.error || state.search.query) {
        resetSearchState();
      }
      if (state.token && !state.notes.loaded && !state.notes.loading) loadNotes({ reset: true });
      return;
    }
    if (state.search.active && state.search.query === query && !state.search.loading && !state.search.error) {
      return; // already showing these exact results
    }
    // Invalidate any in-flight response for an older query immediately.
    state.search.seq += 1;
    state.search.active = true;
    state.search.query = query;
    state.search.loading = true;
    state.search.error = null;
    state.search.results = [];
    state.search.mode = 'keyword';
    renderInboxRegions();
    searchTimer = window.setTimeout(() => {
      searchTimer = null;
      runSearch(query);
    }, SEARCH_DEBOUNCE_MS);
  }

  function handleSearchSubmit(event) {
    if (event) event.preventDefault();
    if (searchTimer) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    const query = els.searchInput.value.trim();
    if (!query) {
      if (state.search.active || state.search.loading || state.search.error) resetSearchState();
      els.searchInput.focus();
      return;
    }
    runSearch(query);
  }

  async function runSearch(rawQuery) {
    const query = asText(rawQuery == null ? els.searchInput.value : rawQuery).trim();
    if (!query) {
      resetSearchState();
      return;
    }
    if (!state.token) return;
    if (searchTimer) {
      window.clearTimeout(searchTimer);
      searchTimer = null;
    }
    const epoch = state.epoch;
    const seq = ++state.search.seq;
    state.search.active = true;
    state.search.query = query;
    state.search.loading = true;
    state.search.error = null;
    state.search.results = [];
    state.search.mode = 'keyword';
    renderInboxRegions();
    try {
      const data = await apiJson(`/api/search?q=${encodeURIComponent(query)}&limit=${SEARCH_LIMIT}`);
      if (epoch !== state.epoch || seq !== state.search.seq) return;
      state.search.results = normalizeNotes(data.notes);
      state.search.mode = data.mode === 'hybrid' ? 'hybrid' : 'keyword';
      state.search.loading = false;
      state.search.error = null;
    } catch (err) {
      if (epoch !== state.epoch || seq !== state.search.seq) return;
      if (!err.isAuth) {
        state.search.error = err.message || 'Search failed.';
        state.search.loading = false;
      }
    } finally {
      if (epoch === state.epoch && seq === state.search.seq) {
        state.search.loading = false;
        renderSearch();
      }
    }
  }

  function renderSearch() {
    const s = state.search;
    const now = new Date();
    let html = '';

    if (s.loading) {
      html += `<div class="list-head">
        <span class="list-title">Search</span>
        <div class="list-head-right"><span class="refreshing"><span class="spinner spinner-sm" aria-hidden="true"></span>Searching…</span></div>
      </div>`;
      html += loadingBlockHtml('Searching notes…', 2);
    } else if (s.error) {
      html += '<div class="list-head"><span class="list-title">Search</span></div>';
      html += errorBlockHtml({
        title: 'Search failed',
        message: s.error,
        retryAction: 'refresh-search',
        retryLabel: 'Try again',
        secondaryAction: 'clear-search',
        secondaryLabel: 'Clear search',
      });
    } else {
      const count = s.results.length;
      const countLabel = count === 1 ? '1 match' : `${count} matches`;
      const hybrid = s.mode === 'hybrid';
      html += `<div class="list-head">
        <span class="list-title">${esc(countLabel)}
          <span class="mode-hint ${hybrid ? 'is-hybrid' : 'is-keyword'}" title="${hybrid ? 'Hybrid search blends meaningful (semantic) matches with keyword matches' : 'Keyword-only search: the semantic index was unavailable'}">${hybrid ? 'semantic + keyword' : 'keyword only'}</span>
        </span>
        <div class="list-head-right">
          <button type="button" class="icon-btn" data-action="refresh-search" aria-label="Refresh search results" title="Refresh search results">${svgIcon('refresh')}</button>
        </div>
      </div>`;
      html += `<p class="mode-note">Results for “${esc(s.query)}” — ${hybrid ? 'ranked by meaning and keywords.' : 'matched by keywords.'}</p>`;
      if (!count) {
        html += emptyBlockHtml({
          icon: '🔍',
          title: 'No matches',
          text: `Nothing matched “${s.query}”. Try a shorter word, a different spelling, or clear the search to browse recent notes.`,
          action: 'clear-search',
          label: 'Clear search',
        });
      } else {
        html += s.results.map((note) => noteCardHtml(note, now)).join('');
      }
    }
    els.searchResults.innerHTML = html;
  }

  // ── Reminders ──────────────────────────────────────────────
  async function loadTasks({ keepError = false } = {}) {
    if (!state.token) return;
    const epoch = state.epoch;
    const seq = ++state.tasks.seq;
    state.tasks.loading = true;
    state.tasks.error = null;
    if (!keepError) state.tasks.actionError = null;
    renderTasks();
    try {
      const data = await apiJson(`/api/tasks?status=open&limit=${TASKS_LIMIT}`);
      if (epoch !== state.epoch || seq !== state.tasks.seq) return;
      state.tasks.items = normalizeTasks(data.tasks);
      state.tasks.loaded = true;
      state.tasks.error = null;
    } catch (err) {
      if (epoch !== state.epoch || seq !== state.tasks.seq) return;
      if (!err.isAuth) state.tasks.error = err.message || 'Couldn’t load reminders.';
    } finally {
      if (epoch === state.epoch && seq === state.tasks.seq) {
        state.tasks.loading = false;
        renderTasks();
      }
    }
  }

  function taskCardHtml(task, bucket, now, busyIds) {
    const id = asId(task.id);
    const noteId = asId(task.note_id);
    const busy = busyIds && busyIds.has(id);
    const badge = taskBadge(task, now);
    const noteTitle = task.note_title || 'Untitled note';
    const noteSummary = task.note_summary || '';
    const review = bucket === 'review';
    const original = asText(task.original_time).trim();
    const repeat = repeatBadgeHtml(task.recurrence);
    const showConfidence = review || Number(task.confidence) < REVIEW_CONFIDENCE;
    const confidenceHtml = showConfidence ? confidencePillHtml(task.confidence) : '';
    const reviewOriginal = review
      ? `<span class="task-original">${original ? `Heard: “${esc(original)}”` : 'No original wording recorded'}</span>`
      : '';
    const openAttrs = noteId
      ? `data-action="open-note" data-note-id="${esc(noteId)}" aria-label="Open note: ${esc(noteTitle)}"`
      : `aria-label="${esc(noteTitle)}" disabled`;
    return `<div class="card task-card bucket-${bucket}${review ? ' is-review' : ''}">
      <button type="button" class="task-open" ${openAttrs}>
        <span class="task-card-top">
          <span class="task-type type-${esc(task.type)}" aria-hidden="true">${svgIcon(taskTypeIconName(task, false))}</span>
          <span class="task-card-title">${esc(task.title)}</span>
        </span>
        <span class="task-card-meta">
          <span class="due-pill due-${badge.state}">${svgIcon(badge.state === 'done' ? 'checkCircle' : 'clock', 'ico-xs')} ${esc(badge.text)}</span>
          ${repeat}
          ${confidenceHtml}
          <span class="task-note-ref">${svgIcon('note', 'ico-xs')}<span>${esc(noteTitle)}</span></span>
        </span>
        ${reviewOriginal}
        ${noteSummary ? `<span class="task-note-summary">${esc(noteSummary)}</span>` : ''}
      </button>
      <div class="task-side">
        ${review
          ? `<button type="button" class="btn-looks-right" data-action="confirm-task" data-task-id="${esc(id)}" data-note-id="${esc(noteId)}" aria-label="Looks right: confirm the date for “${esc(task.title)}”" title="Looks right — keep this date"${busy ? ' disabled' : ''}>${busy ? '<span class="spinner spinner-sm" aria-hidden="true"></span>' : svgIcon('check', 'ico-xs')}<span>Looks right</span></button>`
          : ''}
        ${snoozeMenuHtml(task, { busy })}
        ${review
          ? ''
          : `<button type="button" class="btn-done" data-action="done-task" data-task-id="${esc(id)}" data-note-id="${esc(noteId)}" aria-label="Mark “${esc(task.title)}” as done" title="Mark as done"${busy ? ' disabled' : ''}>${busy ? '<span class="spinner spinner-sm" aria-hidden="true"></span>' : svgIcon('check', 'ico-xs')}<span>${busy ? 'Saving…' : 'Done'}</span></button>`}
      </div>
    </div>`;
  }

  function renderTasks() {
    const st = state.tasks;
    const now = new Date();
    const refreshBtn = document.querySelector('[data-action="refresh-tasks"]');
    if (refreshBtn) refreshBtn.disabled = st.loading;

    let html = '';
    if (st.actionError) html += inlineBannerHtml('error', st.actionError, { action: 'dismiss-tasks-error', label: 'Dismiss' });

    if (st.loading && st.items.length === 0) {
      html += loadingBlockHtml('Loading reminders…', 3);
    } else if (st.error && st.items.length === 0) {
      html += errorBlockHtml({ title: 'Couldn’t load reminders', message: st.error, retryAction: 'refresh-tasks', retryLabel: 'Try again' });
    } else if (!st.loaded && !st.loading) {
      html += loadingBlockHtml('Loading reminders…', 3);
    } else {
      if (st.error) html += inlineBannerHtml('error', st.error, { action: 'refresh-tasks', label: 'Retry' });
      if (st.loading && st.items.length > 0) {
        html += '<p class="refreshing refreshing-top"><span class="spinner spinner-sm" aria-hidden="true"></span>Refreshing…</p>';
      }
      // Low-confidence dated tasks go to "Needs review" and are excluded from
      // the regular Overdue/Today/Later buckets to avoid duplicates.
      const reviewTasks = [];
      const regularTasks = [];
      for (const task of st.items) {
        if (!task || task.status === 'done') continue;
        if (isNeedsReview(task)) reviewTasks.push(task);
        else regularTasks.push(task);
      }
      const groups = groupOpenTasks(regularTasks, now);
      const sections = [
        { key: 'review', title: 'Needs review', tasks: reviewTasks, hint: 'Check the original wording and date, then confirm the ones that look right.' },
        { key: 'overdue', title: 'Overdue', tasks: groups.overdue },
        { key: 'today', title: 'Today', tasks: groups.today },
        { key: 'later', title: 'Later', tasks: groups.later },
      ];
      let any = false;
      for (const section of sections) {
        if (!section.tasks.length) continue;
        any = true;
        html += `<h3 class="sect sect-${section.key}"><span class="sect-dot" aria-hidden="true"></span>${section.title}<span class="count">${section.tasks.length}</span></h3>`;
        if (section.hint) html += `<p class="review-hint">${esc(section.hint)}</p>`;
        html += section.tasks.map((task) => taskCardHtml(task, section.key, now, st.busyIds)).join('');
      }
      if (!any) {
        html += emptyBlockHtml({
          icon: '✓',
          title: 'Nothing pending',
          text: 'Open tasks and reminders will appear here, grouped by when they are due.',
          action: 'go-record',
          label: 'Record a note',
        });
      }
    }
    els.tasksRegion.innerHTML = html;
  }

  // ── Device status card (telemetry the device pushes on each wake) ──
  function relativeSeenLabel(date, now) {
    const diffMs = now.getTime() - date.getTime();
    if (!(diffMs >= 0)) return 'just now';
    const mins = Math.floor(diffMs / 60000);
    if (mins < 1) return 'just now';
    if (mins < 60) return `${mins} min ago`;
    const hours = Math.floor(mins / 60);
    if (hours < 24) return `${hours} h ago`;
    const days = Math.floor(hours / 24);
    if (days < 7) return `${days} d ago`;
    return MONTH_DAY_YEAR.format(date);
  }

  const WAKE_CAUSE_LABELS = {
    timer: 'timer wake',
    button: 'button wake',
    power_on: 'power-on',
    other: 'other',
  };

  function deviceCardHtml(health) {
    if (!health) return '';
    const seen = parseDate(health.received_utc);
    const seenLabel = seen ? relativeSeenLabel(seen, new Date()) : 'unknown';
    const bits = [];
    if (health.battery_pct != null) bits.push(`Battery ${esc(health.battery_pct)}%`);
    if (health.rssi != null) bits.push(`Wi-Fi ${esc(health.rssi)} dBm`);
    if (health.firmware) bits.push(`Firmware ${esc(health.firmware)}`);
    const wake = health.wake_cause ? (WAKE_CAUSE_LABELS[health.wake_cause] || health.wake_cause) : '';
    return `<div class="card device-card">
      <div class="device-card-head">
        <span class="device-dot" aria-hidden="true"></span>
        <span class="device-card-title">Device</span>
        <span class="device-seen">seen ${esc(seenLabel)}</span>
      </div>
      ${bits.length ? `<div class="device-stats">${bits.map((part) => `<span class="device-stat">${part}</span>`).join('')}</div>` : ''}
      ${wake ? `<div class="device-wake">Last wake: ${esc(wake)}</div>` : ''}
    </div>`;
  }

  function renderDevice() {
    const health = state.device.health;
    els.deviceRegion.innerHTML = health ? deviceCardHtml(health) : '';
  }

  async function loadDeviceHealth() {
    if (!state.token) return;
    const epoch = state.epoch;
    const seq = ++state.device.seq;
    state.device.loading = true;
    try {
      const data = await apiJson('/api/device/health');
      if (epoch !== state.epoch || seq !== state.device.seq) return;
      state.device.health = data && data.health ? data.health : null;
      state.device.loaded = true;
      state.device.error = null;
    } catch (err) {
      if (epoch !== state.epoch || seq !== state.device.seq) return;
      if (!err.isAuth) state.device.error = err.message || 'Couldn’t load device status.';
    } finally {
      if (epoch === state.epoch && seq === state.device.seq) {
        state.device.loading = false;
        renderDevice();
      }
    }
  }

  function focusFirstTaskSoon() {
    window.requestAnimationFrame(() => {
      const target = els.tasksRegion.querySelector('.task-open') || document.querySelector('[data-action="refresh-tasks"]');
      if (target) {
        try { target.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
      }
    });
  }

  async function markTaskDone(task) {
    const id = asId(task.id);
    if (!id || state.tasks.busyIds.has(id)) return;
    const epoch = state.epoch;
    state.tasks.actionError = null;
    state.tasks.busyIds.add(id);
    renderTasks();
    try {
      const result = await setTaskStatus(task.id, 'done');
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      state.tasks.items = state.tasks.items.filter((t) => asId(t.id) !== id);
      let nextTask = result && result.nextTask ? result.nextTask : null;
      if (nextTask) {
        // The next occurrence is a new open task; keep parent note metadata for the card.
        nextTask = Object.assign({}, nextTask, {
          note_id: nextTask.note_id == null ? task.note_id : nextTask.note_id,
          note_title: nextTask.note_title || task.note_title,
          note_summary: nextTask.note_summary || task.note_summary,
        });
        if (!state.tasks.items.some((t) => asId(t.id) === asId(nextTask.id))) state.tasks.items.push(nextTask);
      }
      if (state.modal.open && state.modal.note) {
        const modalTask = state.modal.note.tasks.find((t) => asId(t.id) === id);
        if (modalTask) modalTask.status = 'done';
      }
      renderTasks();
      showToast(nextTask ? 'Reminder done — next occurrence scheduled' : 'Reminder done', 'success');
      focusFirstTaskSoon();
      refreshInboxAfterMutation();
      if (nextTask) loadTasks();
    } catch (err) {
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      if (err.isAuth) {
        renderTasks();
        return;
      }
      if (err.status === 404) {
        state.tasks.items = state.tasks.items.filter((t) => asId(t.id) !== id);
        state.tasks.actionError = 'That reminder no longer exists — the list was refreshed.';
        renderTasks();
        refreshInboxAfterMutation();
        loadTasks({ keepError: true });
        return;
      }
      state.tasks.actionError = `Couldn’t mark the reminder done: ${err.message}`;
      renderTasks();
    }
  }

  async function snoozeReminderTask(task, preset) {
    const id = asId(task.id);
    const payload = snoozePayload(preset);
    if (!id || !payload || task.status === 'done' || state.tasks.busyIds.has(id)) return;
    const epoch = state.epoch;
    state.tasks.actionError = null;
    state.tasks.busyIds.add(id);
    renderTasks();
    try {
      const data = await apiJson(`/api/tasks/${encodeURIComponent(id)}/snooze`, { method: 'POST', body: payload });
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      const updated = data && data.task ? normTask(data.task) : null;
      if (updated) {
        state.tasks.items = state.tasks.items.map((t) => (asId(t.id) === id ? mergeTaskFields(t, updated) : t));
      }
      renderTasks();
      showToast(snoozeToastMessage(preset), 'success');
      focusFirstTaskSoon();
      refreshInboxAfterMutation();
      loadTasks();
    } catch (err) {
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      if (err.isAuth) {
        renderTasks();
        return;
      }
      if (err.status === 404 || err.status === 409) {
        state.tasks.actionError = err.status === 409
          ? 'That task was already completed — the list was refreshed.'
          : 'That task no longer exists — the list was refreshed.';
        renderTasks();
        refreshInboxAfterMutation();
        loadTasks({ keepError: true });
        return;
      }
      state.tasks.actionError = `Couldn’t snooze the reminder: ${err.message}`;
      renderTasks();
    }
  }

  async function confirmTask(task) {
    const id = asId(task.id);
    if (!id || state.tasks.busyIds.has(id)) return;
    const epoch = state.epoch;
    state.tasks.actionError = null;
    state.tasks.busyIds.add(id);
    renderTasks();
    try {
      const data = await apiJson(`/api/tasks/${encodeURIComponent(id)}`, { method: 'PATCH', body: { confidence: 100 } });
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      const updated = data && data.task ? normTask(data.task) : null;
      if (updated) {
        state.tasks.items = state.tasks.items.map((t) => (asId(t.id) === id ? mergeTaskFields(t, updated) : t));
      } else {
        state.tasks.items = state.tasks.items.map((t) => (asId(t.id) === id ? Object.assign({}, t, { confidence: 100 }) : t));
      }
      renderTasks();
      showToast('Marked as right', 'success');
      focusFirstTaskSoon();
      refreshInboxAfterMutation();
    } catch (err) {
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      if (err.isAuth) {
        renderTasks();
        return;
      }
      if (err.status === 404) {
        state.tasks.items = state.tasks.items.filter((t) => asId(t.id) !== id);
        state.tasks.actionError = 'That task no longer exists — the list was refreshed.';
        renderTasks();
        refreshInboxAfterMutation();
        loadTasks({ keepError: true });
        return;
      }
      state.tasks.actionError = `Couldn’t confirm the task: ${err.message}`;
      renderTasks();
    }
  }

  // ── Task status API (PATCH; legacy /done fallback on 405) ──
  async function setTaskStatus(taskId, status) {
    const id = encodeURIComponent(asId(taskId));
    try {
      const data = await apiJson(`/api/tasks/${id}`, { method: 'PATCH', body: { status } });
      return {
        task: data && data.task ? normTask(data.task) : null,
        nextTask: data && data.nextTask ? normTask(data.nextTask) : null,
      };
    } catch (err) {
      if (err.status === 405 && status === 'done') {
        // Older backend without PATCH /api/tasks/{id}: done still works via the legacy route.
        const data = await apiJson(`/api/tasks/${id}/done`, { method: 'POST' });
        return { task: null, nextTask: data && data.nextTask ? normTask(data.nextTask) : null };
      }
      throw err;
    }
  }

  // ── Refresh helpers after mutations ────────────────────────
  function refreshInboxAfterMutation() {
    if (!state.token) return;
    if (state.search.active) {
      runSearch(state.search.query);
      return;
    }
    if (state.notes.loaded || state.view === 'inbox') loadNotes({ reset: true });
  }

  function refreshTasksAfterMutation() {
    if (!state.token) return;
    if (state.tasks.loaded || state.view === 'tasks') loadTasks();
  }

  function refreshAfterMutation() {
    if (!state.token) return;
    refreshInboxAfterMutation();
    refreshTasksAfterMutation();
  }

  // ── Note workspace: open/close/render ──────────────────────
  function restoreFocusAfterModal(modal) {
    const stored = modal.lastFocused;
    const noteId = modal.noteId;
    window.requestAnimationFrame(() => {
      if (state.gateOpen || (state.modal && state.modal.open)) return;
      const candidates = [];
      if (stored && stored.isConnected && stored !== document.body) candidates.push(stored);
      if (noteId != null) {
        const cards = document.querySelectorAll('[data-action="open-note"]');
        for (const card of cards) {
          if (card.dataset.noteId === asId(noteId) && card !== stored) {
            candidates.push(card);
            break;
          }
        }
      }
      for (const candidate of candidates) {
        if (candidate && candidate.isConnected) {
          try { candidate.focus({ preventScroll: true }); return; } catch (err) { /* try next */ }
        }
      }
      try { els.main.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
    });
  }

  function closeModal({ force = false, restoreFocus = true } = {}) {
    const modal = state.modal;
    if (!modal.open) return;
    if (modal.busy && !force) return;
    state.modal = emptyModal(modal.seq + 1);
    document.body.classList.remove('modal-open');
    els.noteModal.hidden = true;
    els.noteBody.innerHTML = '';
    els.noteBanner.hidden = true;
    els.noteBanner.textContent = '';
    els.noteActions.hidden = true;
    els.noteModalTitle.textContent = 'Note';
    updateInert();
    if (restoreFocus && !state.gateOpen) restoreFocusAfterModal(modal);
  }

  async function openNote(noteId, trigger) {
    const id = asId(noteId);
    if (!state.token) return;
    if (!id) {
      showToast('That item has no linked note.', 'error');
      return;
    }
    const epoch = state.epoch;
    const prevSeq = state.modal && state.modal.seq ? state.modal.seq : 0;
    const prevLastFocused = state.modal ? state.modal.lastFocused : null;
    const triggerEl = trigger && typeof trigger.focus === 'function' ? trigger : null;
    const lastFocused = triggerEl || prevLastFocused || document.activeElement || null;
    const modal = {
      open: true,
      noteId: id,
      note: null,
      loading: true,
      error: null,
      seq: prevSeq + 1,
      busy: null,
      taskBusy: new Set(),
      banner: null,
      dirty: false,
      lastFocused,
    };
    state.modal = modal;

    document.body.classList.add('modal-open');
    els.noteModal.hidden = false;
    els.noteModalTitle.textContent = 'Note';
    els.noteBanner.hidden = true;
    els.noteBanner.textContent = '';
    els.noteBanner.className = 'banner note-banner';
    els.noteActions.hidden = true;
    els.noteBody.innerHTML = loadingBlockHtml('Loading note…');
    els.noteBody.scrollTop = 0;
    updateInert();
    window.requestAnimationFrame(() => {
      try { els.noteCloseBtn.focus({ preventScroll: true }); } catch (err) {
        try { els.noteCloseBtn.focus(); } catch (err2) { /* ignore */ }
      }
    });

    const seq = modal.seq;
    try {
      const data = await apiJson(`/api/notes/${encodeURIComponent(id)}`);
      if (epoch !== state.epoch || seq !== state.modal.seq || !state.modal.open || state.modal !== modal) return;
      modal.note = normNote(data.note);
      modal.loading = false;
      modal.error = null;
      modal.dirty = false;
      renderNoteModal();
    } catch (err) {
      if (epoch !== state.epoch || seq !== state.modal.seq || !state.modal.open || state.modal !== modal) return;
      modal.loading = false;
      if (err.isAuth) return;
      modal.error = err.status === 404
        ? 'This note was not found. It may have been deleted.'
        : (err.message || 'Couldn’t load this note.');
      renderNoteModal();
      if (err.status === 404) refreshAfterMutation();
    }
  }

  function retryOpenNote() {
    const modal = state.modal;
    if (!modal.open || modal.noteId == null) return;
    const last = modal.lastFocused;
    openNote(modal.noteId, last);
  }

  function renderNoteBanner() {
    const banner = state.modal.banner;
    if (!banner || !banner.text) {
      els.noteBanner.hidden = true;
      els.noteBanner.textContent = '';
      els.noteBanner.className = 'banner note-banner';
      return;
    }
    const type = banner.type === 'success' ? 'success' : 'error';
    els.noteBanner.className = `banner note-banner banner-${type}`;
    els.noteBanner.setAttribute('role', type === 'error' ? 'alert' : 'status');
    els.noteBanner.textContent = banner.text;
    els.noteBanner.hidden = false;
  }

  function setNoteBanner(type, text) {
    state.modal.banner = type && text ? { type, text } : null;
    renderNoteBanner();
  }

  function renderNoteModal() {
    const modal = state.modal;
    if (!modal.open) return;
    els.noteModalTitle.textContent = modal.note ? (modal.note.title || 'Untitled note') : 'Note';

    if (modal.loading) {
      els.noteBody.innerHTML = loadingBlockHtml('Loading note…');
      els.noteActions.hidden = true;
      renderNoteBanner();
      return;
    }
    if (modal.error) {
      els.noteBody.innerHTML = errorBlockHtml({
        title: 'Couldn’t open this note',
        message: modal.error,
        retryAction: 'retry-open-note',
        retryLabel: 'Try again',
        secondaryAction: 'close-note',
        secondaryLabel: 'Close',
      });
      els.noteActions.hidden = true;
      renderNoteBanner();
      return;
    }
    renderNoteBody();
  }

  function renderExtraDetails(note) {
    const blocks = [];
    const add = (title, items) => {
      if (!items.length) return;
      blocks.push(`<div class="extra-block"><h4 class="extra-title">${esc(title)}</h4><ul class="extra-list">${items.map((item) => `<li>${esc(item)}</li>`).join('')}</ul></div>`);
    };
    add('Decisions', note.decisions);
    add('Facts', note.facts);
    add('Questions', note.questions);
    if (!blocks.length) return '';
    return `<section class="note-section" aria-label="Extracted details">
      <h3 class="note-section-title">Extracted details</h3>
      <div class="extra-lists">${blocks.join('')}</div>
    </section>`;
  }

  function noteWorkspaceHtml(note) {
    const created = fmtDateTimeShort(note.created_utc);
    const updated = fmtDateTimeShort(note.updated_utc);
    const wc = wordCount(note.transcript);
    const kindOptions = KINDS.map((k) => `<option value="${k}">${esc(KIND_LABELS[k])}</option>`).join('');
    const impOptions = IMPORTANCE_LABELS.map((label, i) => `<option value="${i}">${i} · ${esc(label)}</option>`).join('');
    return `<div class="note-meta">
        <span class="badge ${kindClass(note.kind)}">${esc(kindLabel(note.kind))}</span>
        <span class="badge badge-source">${esc(sourceLabel(note.source))}</span>
        <span class="meta-item meta-id" title="Note ID">Note #${esc(asId(note.id))}</span>
        ${created ? `<span class="meta-item" title="Created ${esc(note.created_utc || '')}">${svgIcon('clock', 'ico-xs')}Created ${esc(created)}</span>` : ''}
        ${updated ? `<span class="meta-item" title="Last updated ${esc(note.updated_utc || '')}">${svgIcon('refresh', 'ico-xs')}Updated ${esc(updated)}</span>` : ''}
        ${note.language ? `<span class="meta-item meta-lang" title="Language">${esc(note.language.toUpperCase())}</span>` : ''}
      </div>
      <form id="noteForm" class="note-form" novalidate autocomplete="off">
        <div class="form-grid">
          <label class="field field-full">
            <span class="field-label">Title</span>
            <input id="noteTitle" name="title" class="input" type="text" maxlength="200" autocomplete="off">
          </label>
          <label class="field field-full">
            <span class="field-label">Summary</span>
            <textarea id="noteSummary" name="summary" class="textarea" rows="3" maxlength="2000" autocomplete="off"></textarea>
          </label>
          <label class="field">
            <span class="field-label">Kind</span>
            <span class="select-wrap">
              <select id="noteKind" name="kind" class="select">${kindOptions}</select>
              ${svgIcon('chevronDown', 'select-chevron')}
            </span>
          </label>
          <label class="field">
            <span class="field-label">Importance</span>
            <span class="select-wrap">
              <select id="noteImportance" name="importance" class="select">${impOptions}</select>
              ${svgIcon('chevronDown', 'select-chevron')}
            </span>
          </label>
          <label class="field field-full">
            <span class="field-label">Topics <span class="field-hint">comma-separated</span></span>
            <input id="noteTopics" name="topics" class="input" type="text" placeholder="e.g. dentist, health" autocomplete="off">
          </label>
          <label class="field field-full">
            <span class="field-label">People <span class="field-hint">comma-separated</span></span>
            <input id="notePeople" name="people" class="input" type="text" placeholder="e.g. Dr. Rao, Priya" autocomplete="off">
          </label>
          <label class="field field-full">
            <span class="field-label">Projects <span class="field-hint">comma-separated</span></span>
            <input id="noteProjects" name="projects" class="input" type="text" placeholder="e.g. website, sprint 1" autocomplete="off">
          </label>
        </div>
      </form>
      <section class="note-section" id="noteTasksSection" aria-label="Tasks"></section>
      <section class="note-section" aria-labelledby="noteTranscriptTitle">
        <h3 class="note-section-title" id="noteTranscriptTitle">Transcript${wc ? ` <span class="count">${wc} ${wc === 1 ? 'word' : 'words'}</span>` : ''}</h3>
        <div class="transcript">${note.transcript.trim() ? esc(note.transcript) : '<span class="muted">No transcript was stored for this note.</span>'}</div>
      </section>
      ${renderExtraDetails(note)}`;
  }

  function setFieldValue(id, value) {
    const node = $id(id);
    if (node) node.value = value == null ? '' : String(value);
  }

  function hydrateNoteForm(note) {
    setFieldValue('noteTitle', note.title);
    setFieldValue('noteSummary', note.summary);
    setFieldValue('noteKind', note.kind);
    setFieldValue('noteImportance', String(note.importance));
    setFieldValue('noteTopics', note.topics.join(', '));
    setFieldValue('notePeople', note.people.join(', '));
    setFieldValue('noteProjects', note.projects.join(', '));
  }

  function renderNoteBody() {
    const modal = state.modal;
    const note = modal.note;
    if (!note) return;
    els.noteModalTitle.textContent = note.title || 'Untitled note';
    const prevScroll = els.noteBody.scrollTop;
    els.noteBody.innerHTML = noteWorkspaceHtml(note);
    hydrateNoteForm(note);
    renderNoteTasks();
    modal.dirty = false;
    els.noteBody.scrollTop = prevScroll;
    updateNoteActions();
    renderNoteBanner();
  }

  function noteTaskHtml(task, now) {
    const modal = state.modal;
    const id = asId(task.id);
    const done = task.status === 'done';
    const busy = modal.taskBusy.has(id);
    const badge = taskBadge(task, now);
    const checkboxId = `nt-task-${id}`;
    const recSelectId = `nt-rec-${id}`;
    const label = done ? `Reopen task: ${task.title}` : `Mark task done: ${task.title}`;
    const disabled = busy || Boolean(modal.busy);
    const hasDue = Boolean(parseDate(task.due_utc));
    const recurrence = task.recurrence || '';
    const recDisabled = disabled || !hasDue;
    const recOptions = RECURRENCE_OPTIONS.map(([value, text]) => `<option value="${value}"${value === recurrence ? ' selected' : ''}>${esc(text)}</option>`).join('');
    const repeat = repeatBadgeHtml(recurrence);
    return `<li class="note-task${done ? ' is-done' : ''}">
      <input type="checkbox" class="task-check" id="${esc(checkboxId)}" data-toggle-task="${esc(id)}"${done ? ' checked' : ''}${disabled ? ' disabled' : ''} aria-label="${esc(label)}">
      <div class="note-task-body">
        <label class="note-task-title" for="${esc(checkboxId)}">${esc(task.title)}</label>
        <div class="note-task-meta">
          <span class="due-pill due-${badge.state}">${svgIcon(badge.state === 'done' ? 'checkCircle' : 'clock', 'ico-xs')} ${esc(badge.text)}</span>
          ${repeat}
          ${confidencePillHtml(task.confidence)}
          <span class="task-type-label">${esc(TASK_TYPE_LABELS[task.type] || 'To-do')}</span>
          ${task.original_time ? `<span class="task-said" title="Original wording">“${esc(task.original_time)}”</span>` : ''}
        </div>
        <div class="note-task-controls">
          <label class="rec-label" for="${esc(recSelectId)}" title="${hasDue ? 'Repeat this task' : 'Add a due date to repeat this task'}">Repeat</label>
          <span class="select-wrap select-wrap-sm">
            <select id="${esc(recSelectId)}" class="select select-sm" data-recurrence-task="${esc(id)}" aria-label="${esc(`Repeat for: ${task.title}`)}"${recDisabled ? ' disabled' : ''}>${recOptions}</select>
            ${svgIcon('chevronDown', 'select-chevron')}
          </span>
          ${!hasDue ? '<span class="rec-hint">Needs a due date</span>' : ''}
          ${!done ? snoozeMenuHtml(task, { busy: disabled, inline: true }) : ''}
        </div>
      </div>
    </li>`;
  }

  function renderNoteTasks() {
    const section = $id('noteTasksSection');
    const note = state.modal.note;
    if (!section || !note) return;
    const tasks = note.tasks || [];
    const now = new Date();
    let html = `<h3 class="note-section-title">Tasks <span class="count">${tasks.length}</span></h3>`;
    if (!tasks.length) {
      html += '<p class="muted-note">No tasks were extracted from this note.</p>';
    } else {
      html += `<ul class="note-tasks">${tasks.map((task) => noteTaskHtml(task, now)).join('')}</ul>`;
    }
    section.innerHTML = html;
  }

  function updateNoteActions() {
    const modal = state.modal;
    const hasNote = Boolean(modal.note) && modal.open && !modal.loading && !modal.error;
    els.noteActions.hidden = !hasNote;
    const busy = Boolean(modal.busy);
    els.noteSaveBtn.disabled = !hasNote || busy;
    els.noteReclassifyBtn.disabled = !hasNote || busy;
    els.noteDeleteBtn.disabled = !hasNote || busy;
    els.noteSaveBtn.textContent = modal.busy === 'save' ? 'Saving…' : 'Save changes';
    els.noteReclassifyBtn.textContent = modal.busy === 'reclassify' ? 'Reclassifying…' : 'Reclassify';
    els.noteDeleteBtn.textContent = modal.busy === 'delete' ? 'Deleting…' : 'Delete';
    els.noteDirty.hidden = !(hasNote && modal.dirty && !busy);
  }

  function markModalDirty() {
    const modal = state.modal;
    if (!modal.open || !modal.note || modal.loading || modal.error || modal.busy) return;
    if (modal.dirty) return;
    modal.dirty = true;
    updateNoteActions();
  }

  function splitList(value) {
    const out = [];
    for (const part of asText(value).split(/[,\n]+/)) {
      const item = part.trim();
      if (item && !out.includes(item)) out.push(item);
    }
    return out;
  }

  function fieldValue(id) {
    const node = $id(id);
    return node ? asText(node.value) : '';
  }

  function readNoteForm() {
    if (!$id('noteForm')) return null;
    const title = fieldValue('noteTitle').trim();
    const summary = fieldValue('noteSummary').trim();
    const kindRaw = fieldValue('noteKind').toLowerCase();
    const kind = KINDS.includes(kindRaw) ? kindRaw : 'thought';
    const rawImportance = Number(fieldValue('noteImportance'));
    const importance = Number.isFinite(rawImportance) ? Math.max(0, Math.min(3, Math.round(rawImportance))) : 1;
    return {
      title,
      summary,
      kind,
      importance,
      topics: splitList(fieldValue('noteTopics')),
      people: splitList(fieldValue('notePeople')),
      projects: splitList(fieldValue('noteProjects')),
    };
  }

  async function saveNote() {
    const modal = state.modal;
    if (!modal.open || !modal.note || modal.busy) return;
    const payload = readNoteForm();
    if (!payload) return;
    if (!payload.title) {
      setNoteBanner('error', 'Title can’t be empty.');
      const titleEl = $id('noteTitle');
      if (titleEl) titleEl.focus();
      return;
    }
    if (!payload.summary) {
      setNoteBanner('error', 'Summary can’t be empty.');
      const summaryEl = $id('noteSummary');
      if (summaryEl) summaryEl.focus();
      return;
    }
    const noteId = modal.noteId;
    modal.busy = 'save';
    setNoteBanner(null, '');
    updateNoteActions();
    try {
      const data = await apiJson(`/api/notes/${encodeURIComponent(noteId)}`, { method: 'PATCH', body: payload });
      if (!(state.modal.open && state.modal === modal && idsEqual(state.modal.noteId, noteId))) {
        refreshAfterMutation();
        return;
      }
      modal.note = normNote(data.note);
      modal.busy = null;
      modal.dirty = false;
      modal.taskBusy = new Set();
      modal.banner = { type: 'success', text: 'Changes saved.' };
      renderNoteBody();
      refreshAfterMutation();
    } catch (err) {
      if (!(state.modal.open && state.modal === modal && idsEqual(state.modal.noteId, noteId))) return;
      modal.busy = null;
      updateNoteActions();
      if (err.isAuth) return;
      modal.banner = { type: 'error', text: `Couldn’t save changes: ${err.message}` };
      renderNoteBanner();
    }
  }

  async function reclassifyNote() {
    const modal = state.modal;
    if (!modal.open || !modal.note || modal.busy) return;
    const confirmed = window.confirm(
      'Reclassify this note?\n\n' +
      'The classifier re-reads the saved transcript and regenerates the title, summary, tags and tasks. ' +
      'Open tasks will be replaced; completed tasks are kept. Any unsaved edits in this form will be lost.'
    );
    if (!confirmed) return;
    const noteId = modal.noteId;
    modal.busy = 'reclassify';
    setNoteBanner(null, '');
    updateNoteActions();
    try {
      const data = await apiJson(`/api/notes/${encodeURIComponent(noteId)}/reclassify`, { method: 'POST' });
      if (!(state.modal.open && state.modal === modal && idsEqual(state.modal.noteId, noteId))) {
        refreshAfterMutation();
        return;
      }
      modal.note = normNote(data.note);
      modal.busy = null;
      modal.dirty = false;
      modal.taskBusy = new Set();
      modal.banner = { type: 'success', text: 'Note reclassified. Open tasks were replaced; completed tasks were kept.' };
      renderNoteBody();
      refreshAfterMutation();
    } catch (err) {
      if (!(state.modal.open && state.modal === modal && idsEqual(state.modal.noteId, noteId))) return;
      modal.busy = null;
      updateNoteActions();
      if (err.isAuth) return;
      modal.banner = { type: 'error', text: `Couldn’t reclassify this note: ${err.message}` };
      renderNoteBanner();
    }
  }

  async function deleteNote() {
    const modal = state.modal;
    if (!modal.open || !modal.note || modal.busy) return;
    const noteId = modal.noteId;
    const title = modal.note.title || 'this note';
    const confirmed = window.confirm(
      `Delete “${title}”?\n\nThe note and all of its tasks will be permanently removed. This can’t be undone.`
    );
    if (!confirmed) return;
    modal.busy = 'delete';
    setNoteBanner(null, '');
    updateNoteActions();
    try {
      await apiJson(`/api/notes/${encodeURIComponent(noteId)}`, { method: 'DELETE' });
      if (state.gateOpen) return;
      if (state.modal === modal && state.modal.open) closeModal({ force: true, restoreFocus: false });
      showToast('Note deleted', 'success');
      refreshAfterMutation();
      window.requestAnimationFrame(() => {
        try { els.main.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
      });
    } catch (err) {
      if (err.status === 404) {
        if (state.modal === modal && state.modal.open) closeModal({ force: true, restoreFocus: false });
        showToast('That note was already deleted.', 'error');
        refreshAfterMutation();
        window.requestAnimationFrame(() => {
          try { els.main.focus({ preventScroll: true }); } catch (err2) { /* ignore */ }
        });
        return;
      }
      if (!(state.modal.open && state.modal === modal && idsEqual(state.modal.noteId, noteId))) return;
      modal.busy = null;
      updateNoteActions();
      if (err.isAuth) return;
      modal.banner = { type: 'error', text: `Couldn’t delete the note: ${err.message}` };
      renderNoteBanner();
    }
  }

  async function toggleModalTask(taskId, checkbox) {
    const modal = state.modal;
    const task = modal.note ? modal.note.tasks.find((t) => idsEqual(t.id, taskId)) : null;
    if (!modal.open || !modal.note || modal.busy || !task || modal.taskBusy.size > 0) {
      if (checkbox && task) checkbox.checked = task.status === 'done';
      else if (checkbox) checkbox.checked = false;
      return;
    }
    const id = asId(task.id);
    const targetStatus = task.status === 'done' ? 'open' : 'done';
    modal.taskBusy.add(id);
    if (checkbox) checkbox.disabled = true;
    setNoteBanner(null, '');
    try {
      const result = await setTaskStatus(task.id, targetStatus);
      if (!(state.modal.open && state.modal === modal)) return;
      const updated = result ? result.task : null;
      const nextTask = result ? result.nextTask : null;
      const current = modal.note.tasks.find((t) => idsEqual(t.id, taskId));
      if (current) {
        if (updated) {
          Object.assign(current, updated, {
            note_id: updated.note_id == null ? current.note_id : updated.note_id,
            note_title: updated.note_title || current.note_title,
            note_summary: updated.note_summary || current.note_summary,
          });
        } else {
          current.status = targetStatus;
        }
      }
      let addedNext = false;
      if (targetStatus === 'done' && nextTask) {
        const next = mergeTaskFields(current || {}, nextTask);
        if (!modal.note.tasks.some((t) => idsEqual(t.id, next.id))) {
          modal.note.tasks.push(next);
          addedNext = true;
        }
      }
      modal.taskBusy.delete(id);
      renderNoteTasks();
      const doneMessage = addedNext ? 'Task done — next occurrence scheduled' : 'Task marked done';
      showToast(targetStatus === 'done' ? doneMessage : 'Task reopened', 'success');
      refreshAfterMutation();
    } catch (err) {
      if (!(state.modal.open && state.modal === modal)) return;
      modal.taskBusy.delete(id);
      if (!err.isAuth) {
        modal.banner = { type: 'error', text: `Couldn’t update the task: ${err.message}` };
        renderNoteBanner();
      }
      renderNoteTasks();
    }
  }

  async function snoozeModalTask(taskId, preset) {
    const modal = state.modal;
    if (!modal.open || !modal.note || modal.busy || modal.taskBusy.size > 0) return;
    const task = modal.note.tasks.find((t) => idsEqual(t.id, taskId));
    const payload = snoozePayload(preset);
    if (!task || task.status === 'done' || !payload) return;
    const id = asId(task.id);
    modal.taskBusy.add(id);
    setNoteBanner(null, '');
    renderNoteTasks();
    try {
      const data = await apiJson(`/api/tasks/${encodeURIComponent(id)}/snooze`, { method: 'POST', body: payload });
      if (!(state.modal.open && state.modal === modal)) return;
      const updated = data && data.task ? normTask(data.task) : null;
      const current = modal.note.tasks.find((t) => idsEqual(t.id, taskId));
      if (current && updated) Object.assign(current, mergeTaskFields(current, updated));
      modal.taskBusy.delete(id);
      renderNoteTasks();
      showToast(snoozeToastMessage(preset), 'success');
      refreshAfterMutation();
    } catch (err) {
      if (!(state.modal.open && state.modal === modal)) return;
      modal.taskBusy.delete(id);
      if (!err.isAuth) {
        modal.banner = {
          type: 'error',
          text: err.status === 409
            ? 'That task was already completed — reopen the note to see the latest.'
            : `Couldn’t snooze the task: ${err.message}`,
        };
        renderNoteBanner();
      }
      renderNoteTasks();
    }
  }

  async function updateModalTaskRecurrence(taskId, value) {
    const modal = state.modal;
    if (!modal.open || !modal.note || modal.busy || modal.taskBusy.size > 0) {
      renderNoteTasks();
      return;
    }
    const task = modal.note.tasks.find((t) => idsEqual(t.id, taskId));
    if (!task) {
      renderNoteTasks();
      return;
    }
    const next = value === 'none' ? '' : asText(value).toLowerCase();
    if (next !== '' && !RECURRENCES.includes(next)) {
      renderNoteTasks();
      return;
    }
    if (next === (task.recurrence || '')) {
      renderNoteTasks();
      return;
    }
    if (next && !parseDate(task.due_utc)) {
      // The select is disabled in this case; never PATCH an invalid combination.
      renderNoteTasks();
      return;
    }
    const id = asId(task.id);
    modal.taskBusy.add(id);
    setNoteBanner(null, '');
    renderNoteTasks();
    try {
      const data = await apiJson(`/api/tasks/${encodeURIComponent(id)}`, { method: 'PATCH', body: { recurrence: next } });
      if (!(state.modal.open && state.modal === modal)) return;
      const updated = data && data.task ? normTask(data.task) : null;
      const current = modal.note.tasks.find((t) => idsEqual(t.id, taskId));
      if (current && updated) Object.assign(current, mergeTaskFields(current, updated));
      else if (current) current.recurrence = next;
      modal.taskBusy.delete(id);
      renderNoteTasks();
      showToast(next ? `Repeats ${recurrenceLabel(next).toLowerCase()}` : 'Recurrence cleared', 'success');
      refreshAfterMutation();
    } catch (err) {
      if (!(state.modal.open && state.modal === modal)) return;
      modal.taskBusy.delete(id);
      if (!err.isAuth) {
        modal.banner = { type: 'error', text: `Couldn’t update recurrence: ${err.message}` };
        renderNoteBanner();
      }
      renderNoteTasks();
    }
  }

  function trapModalFocus(event) {
    const sheet = els.noteModal.querySelector('.note-sheet');
    if (!sheet) return;
    const selector = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
    const focusables = Array.from(sheet.querySelectorAll(selector)).filter((node) => {
      if (node === sheet) return true;
      const rects = node.getClientRects();
      return rects.length > 0;
    });
    if (!focusables.length) {
      event.preventDefault();
      sheet.focus();
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (!sheet.contains(active)) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
      return;
    }
    if (event.shiftKey && active === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && active === last) {
      event.preventDefault();
      first.focus();
    }
  }

  // ── Recording ──────────────────────────────────────────────
  function stopStream(stream) {
    if (!stream || typeof stream.getTracks !== 'function') return;
    try {
      stream.getTracks().forEach((track) => {
        try { track.stop(); } catch (err) { /* ignore */ }
      });
    } catch (err) {
      // ignore
    }
  }

  function pickAudioMime() {
    if (typeof window.MediaRecorder === 'undefined' || typeof window.MediaRecorder.isTypeSupported !== 'function') return '';
    const candidates = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/mp4;codecs=mp4a.40.2', 'audio/ogg;codecs=opus', 'audio/ogg'];
    for (const mime of candidates) {
      try {
        if (window.MediaRecorder.isTypeSupported(mime)) return mime;
      } catch (err) {
        // try next
      }
    }
    return '';
  }

  function audioExtensionForMime(mime) {
    const value = asText(mime).toLowerCase();
    if (value.includes('webm')) return 'webm';
    if (value.includes('mp4') || value.includes('m4a') || value.includes('aac')) return 'm4a';
    if (value.includes('ogg') || value.includes('opus')) return 'ogg';
    if (value.includes('wav')) return 'wav';
    if (value.includes('mpeg') || value.includes('mp3')) return 'mp3';
    return 'webm';
  }

  function micErrorMessage(err) {
    const name = err && err.name ? err.name : '';
    if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
      return 'Microphone access was blocked. Allow microphone permission for this site, or use Quick text below.';
    }
    if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
      return 'No microphone was found. Use Quick text below instead.';
    }
    if (name === 'NotReadableError' || name === 'TrackStartError' || name === 'AbortError') {
      return 'The microphone is busy or unavailable. Close other apps using it and try again, or use Quick text.';
    }
    return `Couldn’t start recording: ${err && err.message ? err.message : 'unknown error'}. Use Quick text below instead.`;
  }

  function uploadErrorMessage(err) {
    if (err.status === 0) return 'Can’t reach the server. Your recording is kept — retry when you’re back online.';
    if (err.status === 401) return 'Your session expired. Unlock, then tap Retry upload.';
    if (err.status === 413) return `That recording is too large to upload${err.message ? `: ${err.message}` : ''}. Try a shorter note.`;
    if (err.status === 422) return `The recording couldn’t be processed: ${err.message || 'no speech detected'}. Try recording again.`;
    if (err.status === 502 || err.status === 503) return 'The transcription service is unavailable right now. Your recording is kept — retry shortly.';
    return `Upload failed: ${err.message || 'unknown error'}. Your recording is kept — retry below.`;
  }

  function startRecTimer() {
    const rec = state.record;
    stopRecTimer();
    els.recordTimer.textContent = '0:00';
    rec.timerId = window.setInterval(() => {
      if (rec.phase !== 'recording') {
        stopRecTimer();
        return;
      }
      els.recordTimer.textContent = formatDuration(Date.now() - rec.startedAt);
    }, 250);
  }

  function stopRecTimer() {
    const rec = state.record;
    if (rec.timerId) {
      window.clearInterval(rec.timerId);
      rec.timerId = null;
    }
  }

  function abortActiveRecording() {
    const rec = state.record;
    if (rec.phase !== 'starting' && rec.phase !== 'recording' && rec.phase !== 'processing') return;
    rec.discardStop = true;
    stopRecTimer();
    const recorder = rec.mediaRecorder;
    if (recorder) {
      try {
        if (recorder.state !== 'inactive') recorder.stop();
      } catch (err) {
        // ignore
      }
    }
    stopStream(rec.stream);
    rec.mediaRecorder = null;
    rec.stream = null;
    rec.chunks = [];
    rec.pending = null;
    rec.saved = null;
    rec.error = null;
    rec.canRetry = false;
    rec.phase = 'idle';
    renderRecord();
  }

  async function startRecording() {
    const rec = state.record;
    if (['starting', 'recording', 'processing', 'uploading'].includes(rec.phase)) return;
    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function' || typeof window.MediaRecorder === 'undefined') {
      rec.pending = null;
      rec.saved = null;
      rec.canRetry = false;
      rec.phase = 'error';
      rec.error = 'Recording isn’t supported in this browser or needs HTTPS. Use Quick text below instead.';
      renderRecord();
      return;
    }
    const epoch = state.epoch;
    rec.pending = null;
    rec.saved = null;
    rec.error = null;
    rec.canRetry = false;
    rec.discardStop = false;
    rec.phase = 'starting';
    renderRecord();

    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    } catch (err) {
      if (epoch !== state.epoch) return;
      rec.phase = 'error';
      rec.error = micErrorMessage(err);
      renderRecord();
      return;
    }
    if (epoch !== state.epoch || !state.token) {
      stopStream(stream);
      if (rec.phase === 'starting') {
        rec.phase = 'idle';
        renderRecord();
      }
      return;
    }
    try {
      const preferred = pickAudioMime();
      let recorder;
      try {
        recorder = preferred ? new window.MediaRecorder(stream, { mimeType: preferred }) : new window.MediaRecorder(stream);
      } catch (err) {
        recorder = new window.MediaRecorder(stream);
      }
      rec.mediaRecorder = recorder;
      rec.stream = stream;
      rec.chunks = [];
      rec.mime = recorder.mimeType || preferred || 'audio/webm';
      rec.startedAt = Date.now();
      rec.discardStop = false;
      recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) rec.chunks.push(event.data);
      };
      recorder.onerror = (event) => onRecorderError(event);
      recorder.onstop = () => onRecorderStop();
      recorder.start(250);
      rec.phase = 'recording';
      startRecTimer();
      renderRecord();
    } catch (err) {
      stopStream(stream);
      rec.mediaRecorder = null;
      rec.stream = null;
      rec.chunks = [];
      rec.phase = 'error';
      rec.error = `Couldn’t start recording: ${err && err.message ? err.message : 'unknown error'}. Use Quick text below instead.`;
      renderRecord();
    }
  }

  function stopRecording() {
    const rec = state.record;
    if (rec.phase !== 'recording' || !rec.mediaRecorder) return;
    stopRecTimer();
    rec.phase = 'processing';
    renderRecord();
    const recorder = rec.mediaRecorder;
    try {
      recorder.stop();
    } catch (err) {
      onRecorderError({ error: err });
      return;
    }
    stopStream(rec.stream);
  }

  function onRecorderError(event) {
    const rec = state.record;
    if (rec.discardStop) return;
    if (rec.phase !== 'recording' && rec.phase !== 'processing') return;
    stopRecTimer();
    stopStream(rec.stream);
    rec.mediaRecorder = null;
    rec.stream = null;
    rec.chunks = [];
    rec.pending = null;
    rec.saved = null;
    rec.canRetry = false;
    rec.phase = 'error';
    const message = event && event.error && event.error.message ? event.error.message : 'unknown error';
    rec.error = `Recording failed: ${message}. Please try again or use Quick text.`;
    renderRecord();
  }

  function onRecorderStop() {
    const rec = state.record;
    stopRecTimer();
    if (rec.discardStop) {
      rec.discardStop = false;
      stopStream(rec.stream);
      rec.mediaRecorder = null;
      rec.stream = null;
      rec.chunks = [];
      return;
    }
    if (rec.phase !== 'processing') {
      stopStream(rec.stream);
      return;
    }
    stopStream(rec.stream);
    const mime = rec.mime || (rec.chunks[0] && rec.chunks[0].type) || 'audio/webm';
    let blob = null;
    try {
      blob = new Blob(rec.chunks, { type: mime });
    } catch (err) {
      blob = null;
    }
    rec.mediaRecorder = null;
    rec.stream = null;
    rec.chunks = [];
    if (!blob || blob.size === 0) {
      rec.phase = 'error';
      rec.error = 'No audio was captured. Tap the mic and record a little longer.';
      rec.pending = null;
      rec.canRetry = false;
      rec.saved = null;
      renderRecord();
      return;
    }
    const ext = audioExtensionForMime(mime);
    rec.pending = {
      blob,
      mime,
      ext,
      filename: `note-${Date.now()}.${ext}`,
      key: newIdempotencyKey(),
    };
    uploadPendingRecording();
  }

  async function uploadPendingRecording() {
    const rec = state.record;
    if (!rec.pending) return;
    // Called from onRecorderStop (phase "processing") and from the Retry button
    // (phase "error"). Only guard against overlapping/live capture states.
    if (rec.phase === 'uploading' || rec.phase === 'starting' || rec.phase === 'recording') return;
    const pending = rec.pending;
    rec.phase = 'uploading';
    rec.error = null;
    rec.canRetry = false;
    rec.saved = null;
    renderRecord();
    try {
      const form = new FormData();
      form.append('file', pending.blob, pending.filename);
      form.append('source', 'web');
      const data = await apiJson('/api/ingest', { method: 'POST', body: form, idempotencyKey: pending.key });
      const memory = (data && data.memory) || {};
      rec.pending = null;
      rec.phase = 'success';
      rec.error = null;
      rec.canRetry = false;
      rec.saved = {
        id: data && data.id != null ? data.id : null,
        kind: asText(memory.kind) || 'thought',
        title: asText(memory.title) || asText(data && data.transcript).slice(0, 80) || 'Untitled',
        embedded: !data || data.embedded !== false,
      };
      renderRecord();
      refreshAfterMutation();
    } catch (err) {
      rec.phase = 'error';
      rec.error = uploadErrorMessage(err);
      rec.canRetry = !(err.status === 413 || err.status === 422);
      rec.saved = null;
      renderRecord();
    }
  }

  function discardPendingRecording() {
    const rec = state.record;
    rec.pending = null;
    rec.saved = null;
    rec.error = null;
    rec.canRetry = false;
    rec.phase = 'idle';
    renderRecord();
  }

  function handleRecordButton() {
    const rec = state.record;
    if (rec.phase === 'recording') {
      stopRecording();
      return;
    }
    if (rec.phase === 'starting' || rec.phase === 'processing' || rec.phase === 'uploading') return;
    startRecording();
  }

  function renderRecord() {
    const rec = state.record;
    const busy = ['starting', 'processing', 'uploading'].includes(rec.phase);
    const recording = rec.phase === 'recording';
    els.recordBtn.disabled = busy;
    els.recordBtn.classList.toggle('is-recording', recording);
    els.recordBtn.setAttribute('aria-pressed', recording ? 'true' : 'false');
    els.recordBtn.setAttribute('aria-label', recording ? 'Stop recording' : 'Start recording');
    els.recordTimer.hidden = !recording;

    let text = 'Tap to record a note';
    let cls = '';
    if (rec.phase === 'starting') { text = 'Waiting for microphone…'; cls = 'is-busy'; }
    else if (rec.phase === 'recording') { text = 'Recording… tap to stop'; cls = 'is-recording'; }
    else if (rec.phase === 'processing' || rec.phase === 'uploading') { text = 'Uploading…'; cls = 'is-busy'; }
    else if (rec.phase === 'success' && rec.saved) { text = `Saved as ${kindLabel(rec.saved.kind)}: ${rec.saved.title}`; cls = 'is-ok'; }
    else if (rec.phase === 'error' && rec.error) { text = rec.error; cls = 'is-error'; }
    els.recordStatus.textContent = text;
    els.recordStatus.className = `rec-status${cls ? ' ' + cls : ''}`;

    let actions = '';
    if (rec.phase === 'error' && rec.pending) {
      if (rec.canRetry) actions += '<button type="button" class="btn btn-sm" data-action="retry-upload">Retry upload</button>';
      actions += '<button type="button" class="btn ghost btn-sm" data-action="discard-recording">Discard recording</button>';
    } else if (rec.phase === 'success' && rec.saved && rec.saved.id != null) {
      actions += `<button type="button" class="btn ghost btn-sm" data-action="view-saved-note" data-note-id="${esc(asId(rec.saved.id))}">View note</button>`;
    }
    els.recordActions.innerHTML = actions;
    els.recordActions.hidden = !actions;
  }

  // ── Quick text ─────────────────────────────────────────────
  function renderQuickText() {
    const t = state.text;
    els.quickTextBtn.disabled = t.busy || !els.quickText.value.trim();
    els.quickTextBtn.textContent = t.busy ? 'Saving…' : 'Save note';
    if (t.error) {
      els.quickTextStatus.textContent = t.error;
      els.quickTextStatus.className = 'inline-status is-error';
      els.quickTextStatus.hidden = false;
    } else {
      els.quickTextStatus.textContent = '';
      els.quickTextStatus.className = 'inline-status';
      els.quickTextStatus.hidden = true;
    }
    if (t.saved && t.saved.offline) {
      els.quickTextResult.className = 'quick-result is-offline';
      els.quickTextResult.innerHTML = `<span class="result-line">${svgIcon('cloudOff', 'ico-sm')}Saved offline — it will sync automatically when you’re back online.</span>`;
      els.quickTextResult.hidden = false;
    } else if (t.saved) {
      const kind = kindLabel(t.saved.kind);
      const title = t.saved.title || 'Untitled';
      let html = `<span class="result-line">${svgIcon('checkCircle', 'ico-sm')}Saved as ${esc(kind)}: ${esc(title)}</span>`;
      if (t.saved.id != null) {
        html += `<button type="button" class="btn ghost btn-sm" data-action="view-text-note" data-note-id="${esc(asId(t.saved.id))}">View note</button>`;
      }
      els.quickTextResult.className = 'quick-result';
      els.quickTextResult.innerHTML = html;
      els.quickTextResult.hidden = false;
    } else {
      els.quickTextResult.className = 'quick-result';
      els.quickTextResult.innerHTML = '';
      els.quickTextResult.hidden = true;
    }
  }

  function handleQuickTextInput() {
    const t = state.text;
    if (t.saved) t.saved = null;
    if (t.error) t.error = null;
    renderQuickText();
  }

  async function handleQuickTextSubmit(event) {
    if (event) event.preventDefault();
    const t = state.text;
    if (t.busy) return;
    const text = els.quickText.value.trim();
    if (!text) {
      t.error = 'Type a note first.';
      t.saved = null;
      renderQuickText();
      els.quickText.focus();
      return;
    }
    // Reuse the key for a retry of the same text (prevents duplicates on lost responses);
    // a changed draft is a new attempt with a fresh key.
    if (!t.pending || t.pending.text !== text) t.pending = { text, key: newIdempotencyKey() };
    const key = t.pending.key;

    // Explicitly offline: queue the note locally without attempting a request.
    if (navigator.onLine === false) {
      state.offline.online = false;
      queueOfflineQuickText(text, key);
      return;
    }

    t.busy = true;
    t.error = null;
    t.saved = null;
    renderQuickText();
    try {
      const data = await apiJson('/api/notes/text', { method: 'POST', body: { text }, idempotencyKey: key });
      const memory = (data && data.memory) || {};
      t.busy = false;
      t.pending = null;
      t.saved = {
        id: data && data.id != null ? data.id : null,
        kind: asText(memory.kind) || 'thought',
        title: asText(memory.title) || text.slice(0, 80),
      };
      els.quickText.value = '';
      renderQuickText();
      refreshAfterMutation();
    } catch (err) {
      t.busy = false;
      // Network failure (status 0): keep the note with the same idempotency key,
      // clear the draft, and let the offline queue sync it when connectivity returns.
      if (err.status === 0) {
        queueOfflineQuickText(text, key);
        return;
      }
      t.error = err.isAuth
        ? 'Your session expired. Unlock, then save your note again.'
        : `Couldn’t save the note: ${err.message}`;
      renderQuickText();
    }
  }

  // ── Ask ────────────────────────────────────────────────────
  function normalizeAskResult(raw) {
    const data = raw && typeof raw === 'object' ? raw : {};
    const seen = new Set();
    const sources = [];
    if (Array.isArray(data.sources)) {
      for (const item of data.sources) {
        if (!item || typeof item !== 'object') continue;
        const id = asId(item.id);
        if (!id || seen.has(id)) continue;
        seen.add(id);
        sources.push({
          id: item.id,
          title: asText(item.title) || 'Untitled note',
          kind: asText(item.kind).toLowerCase(),
          summary: asText(item.summary),
        });
      }
    }
    const sourceNoteIds = Array.isArray(data.sourceNoteIds)
      ? data.sourceNoteIds.map(asId).filter((id) => id !== '')
      : [];
    const taskIds = Array.isArray(data.taskIds) ? data.taskIds.map(asId).filter((id) => id !== '') : [];
    const answers = asText(data.answer);
    return {
      answer: answers.trim() ? answers : 'I couldn’t find anything about that in your notes.',
      action: asText(data.action) || 'none',
      taskIds,
      found: Boolean(data.found),
      sourceNoteIds,
      sources,
    };
  }

  function askErrorMessage(err) {
    if (err.status === 0) return 'Can’t reach the server. Check your connection and try again.';
    if (err.status === 429) {
      const wait = err.retryAfter != null && err.retryAfter > 0
        ? ` Try again in ${formatWait(err.retryAfter)}.`
        : ' Try again shortly.';
      return `Too many questions right now.${wait}`;
    }
    if (err.status === 422) return `That question couldn’t be sent: ${err.message}`;
    if (err.status === 502 || err.status === 503) return `The assistant is unavailable right now: ${err.message}`;
    return `Couldn’t get an answer: ${err.message}`;
  }

  function askActionNote(result) {
    if (!result || !result.taskIds.length) return '';
    const labels = {
      complete_task: 'complete a task',
      complete_today: 'complete today’s tasks',
      complete_all: 'complete the matching tasks',
    };
    const label = labels[result.action];
    if (!label) return '';
    const count = result.taskIds.length;
    return `<p class="answer-action-note">${svgIcon('sparkles', 'ico-xs')}The assistant suggested to ${esc(label)} (${count} task${count === 1 ? '' : 's'}), but nothing was changed automatically. Open the note to mark ${count === 1 ? 'it' : 'them'} done.</p>`;
  }

  function askSourcesHtml(result) {
    const seen = new Set();
    const items = [];
    for (const source of result.sources) {
      const id = asId(source.id);
      if (!id || seen.has(id)) continue;
      seen.add(id);
      items.push({ id, title: source.title || 'Untitled note', kind: source.kind, summary: source.summary });
    }
    for (const rawId of result.sourceNoteIds) {
      const id = asId(rawId);
      if (!id || seen.has(id)) continue;
      seen.add(id);
      items.push({ id, title: `Note #${id}`, kind: '', summary: '' });
    }
    if (!items.length) return '';
    const cards = items.map((item, index) => `<button type="button" class="source-card" data-action="open-note" data-note-id="${esc(item.id)}" aria-label="Open source note: ${esc(item.title)}">
        <span class="source-num" aria-hidden="true">${index + 1}</span>
        <span class="source-body">
          <span class="source-head">
            ${item.kind ? `<span class="badge ${kindClass(item.kind)}">${esc(kindLabel(item.kind))}</span>` : ''}
            <span class="source-title">${esc(item.title)}</span>
          </span>
          ${item.summary ? `<span class="source-summary">${esc(item.summary)}</span>` : ''}
        </span>
        ${svgIcon('chevronRight', 'source-arrow')}
      </button>`).join('');
    return `<div class="answer-sources">
      <h3 class="note-section-title">Sources <span class="count">${items.length}</span></h3>
      <div class="source-list">${cards}</div>
    </div>`;
  }

  function askEmptyHtml() {
    const examples = [
      'What reminders do I have this week?',
      'What did I decide about the project?',
      'Who did I mention in my notes?',
    ];
    return `<div class="state-block ask-empty">
      <div class="state-icon" aria-hidden="true">${svgIcon('sparkles', 'ico-lg')}</div>
      <h3 class="state-title">Ask your notes</h3>
      <p class="state-text">Ask a question in plain language. Answers are grounded in your notes and tasks, with citations you can open.</p>
      <div class="ask-examples">
        ${examples.map((question) => `<button type="button" class="ask-example" data-action="ask-example" data-question="${esc(question)}">${esc(question)}</button>`).join('')}
      </div>
    </div>`;
  }

  function renderAsk() {
    if (!els.askResult) return;
    const ask = state.ask;
    let html = '';
    if (ask.loading) {
      html = loadingBlockHtml('Looking through your notes…');
    } else if (ask.error) {
      html = errorBlockHtml({
        title: 'Couldn’t get an answer',
        message: ask.error,
        retryAction: 'ask-retry',
        retryLabel: 'Try again',
        secondaryAction: 'ask-clear',
        secondaryLabel: 'Clear question',
      });
    } else if (ask.result) {
      const result = ask.result;
      const sourcesHtml = askSourcesHtml(result);
      const actionNote = askActionNote(result);
      html = `<div class="card answer-card">
        <div class="answer-head">
          <span class="answer-badge ${result.found ? 'is-found' : 'is-none'}">${result.found ? 'Found in your notes' : 'Not found in your notes'}</span>
          ${result.sources.length ? `<span class="answer-count">${result.sources.length} source${result.sources.length === 1 ? '' : 's'}</span>` : ''}
        </div>
        <div class="answer-text">${esc(result.answer)}</div>
        <p class="answer-asked">You asked: <span>“${esc(ask.question)}”</span></p>
        ${actionNote}
        ${sourcesHtml}
        ${!sourcesHtml && !result.found ? '<p class="answer-hint">Nothing in your notes matched this question. Try a different wording or a broader question.</p>' : ''}
        ${!sourcesHtml && result.found ? '<p class="answer-hint">No source notes were cited for this answer.</p>' : ''}
      </div>`;
    } else {
      html = askEmptyHtml();
    }
    els.askResult.innerHTML = html;
  }

  function updateAskControls() {
    if (!els.askBtn || !els.askInput) return;
    const length = els.askInput.value.length;
    els.askCount.textContent = `${length} / 1000`;
    els.askBtn.disabled = state.ask.loading || !els.askInput.value.trim();
    els.askBtn.textContent = state.ask.loading ? 'Asking…' : 'Ask';
  }

  function handleAskInput() {
    updateAskControls();
  }

  async function handleAskSubmit(event) {
    if (event) event.preventDefault();
    const ask = state.ask;
    if (ask.loading) return;
    const question = els.askInput.value.trim();
    if (!question) {
      ask.error = 'Type a question first.';
      ask.result = null;
      ask.question = '';
      renderAsk();
      updateAskControls();
      els.askInput.focus();
      return;
    }
    if (question.length > 1000) {
      ask.error = 'That question is too long. Keep it under 1,000 characters.';
      ask.result = null;
      renderAsk();
      updateAskControls();
      return;
    }
    if (!state.token) return;
    const epoch = state.epoch;
    const seq = ++ask.seq;
    ask.loading = true;
    ask.error = null;
    ask.result = null;
    ask.question = question;
    renderAsk();
    updateAskControls();
    try {
      const data = await apiJson('/api/ask', { method: 'POST', body: { question } });
      if (epoch !== state.epoch || seq !== state.ask.seq) return;
      state.ask.result = normalizeAskResult(data);
      state.ask.question = question;
      state.ask.loading = false;
      state.ask.error = null;
    } catch (err) {
      if (epoch !== state.epoch || seq !== state.ask.seq) return;
      state.ask.loading = false;
      if (!err.isAuth) {
        state.ask.error = askErrorMessage(err);
        state.ask.result = null;
      }
    } finally {
      if (epoch === state.epoch && seq === state.ask.seq) {
        state.ask.loading = false;
        renderAsk();
        updateAskControls();
      }
    }
  }

  function retryAsk() {
    if (state.ask.loading) return;
    if (!els.askInput.value.trim() && state.ask.question) els.askInput.value = state.ask.question;
    handleAskSubmit();
  }

  function clearAsk() {
    state.ask = emptyAsk();
    els.askInput.value = '';
    updateAskControls();
    renderAsk();
    try { els.askInput.focus(); } catch (err) { /* ignore */ }
  }

  // ── Offline quick-text queue ───────────────────────────────
  function readOfflineQueue() {
    try {
      const raw = window.localStorage.getItem(OFFLINE_QUEUE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      const out = [];
      for (const item of parsed) {
        if (!item || typeof item !== 'object') continue;
        const key = asText(item.key).trim();
        const text = asText(item.text);
        if (!key || !text.trim()) continue;
        if (out.some((existing) => existing.key === key)) continue;
        out.push({ key, text, created_at: asText(item.created_at) || new Date().toISOString() });
      }
      return out;
    } catch (err) {
      return [];
    }
  }

  function writeOfflineQueue(queue) {
    try {
      window.localStorage.setItem(OFFLINE_QUEUE_KEY, JSON.stringify(queue));
    } catch (err) {
      // Storage blocked/full: keep the in-memory queue for this tab.
    }
  }

  function enqueueOfflineText(text, key) {
    const queue = readOfflineQueue().filter((item) => item.key !== key);
    queue.push({ key, text, created_at: new Date().toISOString() });
    writeOfflineQueue(queue);
    state.offline.queue = queue;
    state.offline.error = null;
    renderOfflineBanner();
  }

  function queueOfflineQuickText(text, key) {
    const t = state.text;
    enqueueOfflineText(text, key);
    t.busy = false;
    t.pending = null;
    t.error = null;
    t.saved = { offline: true, text };
    els.quickText.value = '';
    renderQuickText();
    renderOfflineBanner();
  }

  function renderOfflineBanner() {
    const banner = els.offlineBanner;
    if (!banner) return;
    const off = state.offline;
    const count = off.queue.length;
    if (off.online && count === 0) {
      banner.hidden = true;
      banner.innerHTML = '';
      banner.className = 'offline-banner';
      return;
    }
    let cls = 'offline-banner';
    let text = '';
    let action = '';
    if (!off.online) {
      cls += ' is-offline';
      text = count > 0
        ? `You’re offline. ${count} queued note${count === 1 ? '' : 's'} will sync automatically when you’re back online.`
        : 'You’re offline. New quick notes will be saved on this device and synced when you’re back online.';
    } else if (off.flushing) {
      cls += ' is-syncing';
      text = `Syncing ${count} queued note${count === 1 ? '' : 's'}…`;
    } else {
      cls += ' is-pending';
      text = `${count} queued note${count === 1 ? '' : 's'} waiting to sync.`;
      if (off.error) text += ` Last attempt failed: ${off.error}.`;
      if (state.token) action = '<button type="button" class="btn btn-xs ghost" data-action="sync-offline">Sync now</button>';
    }
    const icon = off.online && off.flushing
      ? '<span class="spinner spinner-sm" aria-hidden="true"></span>'
      : svgIcon(off.online ? 'refresh' : 'wifiOff');
    banner.className = cls;
    banner.innerHTML = `<span class="offline-banner-ico" aria-hidden="true">${icon}</span><span class="offline-banner-text">${esc(text)}</span>${action}`;
    banner.hidden = false;
  }

  async function flushOfflineQueue() {
    const off = state.offline;
    if (off.flushing) return;
    if (!state.token) return;
    if (navigator.onLine === false) {
      off.online = false;
      renderOfflineBanner();
      return;
    }
    off.online = true;
    let queue = readOfflineQueue();
    off.queue = queue.slice();
    if (!queue.length) {
      off.error = null;
      renderOfflineBanner();
      return;
    }
    const epoch = state.epoch;
    const seq = ++off.seq;
    off.flushing = true;
    off.error = null;
    renderOfflineBanner();
    let synced = 0;
    let dropped = 0;
    let stopped = false;
    while (queue.length) {
      if (epoch !== state.epoch || seq !== off.seq) { stopped = true; break; }
      const item = queue[0];
      try {
        await apiJson('/api/notes/text', { method: 'POST', body: { text: item.text }, idempotencyKey: item.key });
        synced += 1;
        queue.shift();
        writeOfflineQueue(queue);
        state.offline.queue = queue.slice();
        renderOfflineBanner();
      } catch (err) {
        if (epoch !== state.epoch || seq !== off.seq || err.isAuth) { stopped = true; break; }
        if (err.status === 0) {
          off.error = 'No connection';
          stopped = true;
          break;
        }
        if (err.status === 429) {
          off.error = err.retryAfter ? `Rate limited — try again in ${formatWait(err.retryAfter)}` : 'Rate limited';
          stopped = true;
          break;
        }
        if (err.status >= 400 && err.status < 500) {
          // Permanent client error: drop this item so it cannot block the queue forever.
          dropped += 1;
          queue.shift();
          writeOfflineQueue(queue);
          state.offline.queue = queue.slice();
          renderOfflineBanner();
        } else {
          off.error = err.message || 'Server unavailable';
          stopped = true;
          break;
        }
      }
    }
    if (seq === off.seq) off.flushing = false;
    renderOfflineBanner();
    if (synced > 0) {
      if (state.text.saved && state.text.saved.offline) {
        state.text.saved = null;
        renderQuickText();
      }
      showToast(synced === 1 ? 'Synced 1 queued note' : `Synced ${synced} queued notes`, 'success');
      refreshAfterMutation();
    }
    if (dropped > 0) {
      showToast(dropped === 1 ? 'Dropped 1 queued note the server rejected' : `Dropped ${dropped} queued notes the server rejected`, 'error');
    }
    if (stopped && off.error) renderOfflineBanner();
  }

  function handleOnline() {
    state.offline.online = true;
    state.offline.error = null;
    renderOfflineBanner();
    if (state.token) flushOfflineQueue();
  }

  function handleOffline() {
    state.offline.online = false;
    state.offline.error = null;
    renderOfflineBanner();
  }

  // ── Share target + service worker ──────────────────────────
  function composeShareText(title, text, url) {
    const t = asText(title).trim();
    const x = asText(text).trim();
    const u = asText(url).trim();
    const parts = [];
    if (t && !(x && x.includes(t))) parts.push(t);
    if (x) parts.push(x);
    if (u && !parts.some((part) => part.includes(u))) parts.push(u);
    return parts.join('\n').trim().slice(0, 20000);
  }

  function readShareIntent() {
    const path = asText(window.location.pathname);
    if (path !== '/share' && path !== '/share/') return null;
    let params = null;
    try { params = new URLSearchParams(window.location.search || ''); } catch (err) { params = null; }
    const title = params ? asText(params.get('title')) : '';
    const text = params ? asText(params.get('text')) : '';
    const url = params ? asText(params.get('url')) : '';
    // Strip the share path + query immediately so a refresh doesn't re-prefill.
    try { window.history.replaceState({}, '', '/'); } catch (err) { /* ignore */ }
    return { text: composeShareText(title, text, url) };
  }

  function prefillSharedText(text) {
    if (!text) return;
    state.shareDraftPending = true;
    els.quickText.value = text.slice(0, 20000);
    state.text.busy = false;
    state.text.pending = null;
    state.text.error = null;
    state.text.saved = null;
    renderQuickText();
  }

  function revealSharedDraft() {
    if (!state.shareDraftPending) return;
    state.shareDraftPending = false;
    window.requestAnimationFrame(() => {
      if (state.gateOpen || state.view !== 'record') return;
      try {
        const card = els.quickText.closest('.card');
        if (card && typeof card.scrollIntoView === 'function') card.scrollIntoView({ block: 'center' });
      } catch (err) { /* ignore */ }
      try { els.quickText.focus({ preventScroll: true }); } catch (err) {
        try { els.quickText.focus(); } catch (err2) { /* ignore */ }
      }
    });
  }

  function registerServiceWorker() {
    try {
      if (!('serviceWorker' in navigator)) return;
      const register = () => {
        try {
          const pending = navigator.serviceWorker.register('/sw.js');
          if (pending && typeof pending.catch === 'function') pending.catch(() => {});
        } catch (err) {
          // Registration unsupported / blocked: the app still works online.
        }
      };
      if (document.readyState === 'complete') register();
      else window.addEventListener('load', register, { once: true });
    } catch (err) {
      // ignore
    }
  }

  // ── Event handlers ─────────────────────────────────────────
  function handleDocumentClick(event) {
    // Close any open snooze menus when clicking elsewhere (the clicked menu stays
    // open long enough for its option's data-action to fire).
    const snoozeEl = closestFromEvent(event, '.snooze');
    document.querySelectorAll('details.snooze[open]').forEach((node) => {
      if (node !== snoozeEl) node.open = false;
    });
    const target = closestFromEvent(event, '[data-action]');
    if (!target) return;
    const action = target.dataset.action;

    switch (action) {
      case 'nav':
        setView(target.dataset.view || 'inbox', { refresh: true, scroll: true });
        break;
      case 'lock':
        lockApp();
        break;
      case 'clear-search':
        clearSearch();
        break;
      case 'refresh-notes':
        loadNotes({ reset: true });
        break;
      case 'load-more-notes':
        loadNotes();
        break;
      case 'refresh-search': {
        const query = els.searchInput.value.trim();
        if (query) runSearch(query);
        else clearSearch();
        break;
      }
      case 'refresh-tasks':
        loadTasks();
        loadDeviceHealth();
        break;
      case 'dismiss-tasks-error':
        state.tasks.actionError = null;
        renderTasks();
        break;
      case 'open-note':
        openNote(target.dataset.noteId, target);
        break;
      case 'done-task': {
        const task = state.tasks.items.find((t) => idsEqual(t.id, target.dataset.taskId));
        if (task) markTaskDone(task);
        else if (state.token) loadTasks();
        break;
      }
      case 'confirm-task': {
        const task = state.tasks.items.find((t) => idsEqual(t.id, target.dataset.taskId));
        if (task) confirmTask(task);
        else if (state.token) loadTasks();
        break;
      }
      case 'snooze-task': {
        const taskId = target.dataset.taskId;
        const preset = target.dataset.preset;
        if (state.modal.open) {
          snoozeModalTask(taskId, preset);
        } else {
          const task = state.tasks.items.find((t) => idsEqual(t.id, taskId));
          if (task) snoozeReminderTask(task, preset);
          else if (state.token) loadTasks();
        }
        break;
      }
      case 'sync-offline':
        flushOfflineQueue();
        break;
      case 'ask-retry':
        retryAsk();
        break;
      case 'ask-clear':
        clearAsk();
        break;
      case 'ask-example':
        els.askInput.value = target.dataset.question || '';
        updateAskControls();
        try { els.askInput.focus(); } catch (err) { /* ignore */ }
        break;
      case 'go-record':
        setView('record', { refresh: false, scroll: true });
        focusRecordSoon();
        break;
      case 'close-note':
        closeModal();
        break;
      case 'retry-open-note':
        retryOpenNote();
        break;
      case 'reclassify-note':
        reclassifyNote();
        break;
      case 'delete-note':
        deleteNote();
        break;
      case 'retry-upload':
        uploadPendingRecording();
        break;
      case 'discard-recording':
        discardPendingRecording();
        break;
      case 'view-saved-note':
      case 'view-text-note':
        openNote(target.dataset.noteId, target);
        break;
      default:
        break;
    }
  }

  function handleDocumentKeydown(event) {
    const modal = state.modal;

    if (event.key === 'Escape') {
      const openSnooze = document.querySelector('details.snooze[open]');
      if (openSnooze) {
        event.preventDefault();
        openSnooze.open = false;
        return;
      }
      if (modal.open) {
        if (!modal.busy) {
          event.preventDefault();
          closeModal();
        }
        return;
      }
      if (state.gateOpen) return;
      if (event.target === els.searchInput && els.searchInput.value) {
        event.preventDefault();
        clearSearch();
      }
      return;
    }

    if (event.key === 'Tab' && modal.open) {
      trapModalFocus(event);
      return;
    }

    if (!modal.open && !state.gateOpen && (event.key === 'Enter' || event.key === ' ')) {
      const card = event.target && typeof event.target.closest === 'function'
        ? event.target.closest('[role="button"][data-action="open-note"]')
        : null;
      if (card) {
        event.preventDefault();
        openNote(card.dataset.noteId, card);
        return;
      }
    }

    if (event.key === '/' && !modal.open && !state.gateOpen && state.view === 'inbox') {
      const target = event.target;
      const typing = target && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA' || target.tagName === 'SELECT' || target.isContentEditable);
      if (!typing && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault();
        els.searchInput.focus();
      }
    }
  }

  function bindEvents() {
    els.loginForm.addEventListener('submit', handleLoginSubmit);
    els.searchForm.addEventListener('submit', handleSearchSubmit);
    els.searchInput.addEventListener('input', handleSearchInput);
    els.searchInput.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && els.searchInput.value) {
        event.preventDefault();
        event.stopPropagation();
        clearSearch();
      }
    });
    els.recordBtn.addEventListener('click', handleRecordButton);
    els.quickTextForm.addEventListener('submit', handleQuickTextSubmit);
    els.quickText.addEventListener('input', handleQuickTextInput);
    els.quickText.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        handleQuickTextSubmit();
      }
    });

    els.askForm.addEventListener('submit', handleAskSubmit);
    els.askInput.addEventListener('input', handleAskInput);
    els.askInput.addEventListener('keydown', (event) => {
      if (event.isComposing) return;
      if (event.key === 'Enter' && !event.shiftKey) {
        event.preventDefault();
        handleAskSubmit();
      }
    });
    window.addEventListener('online', handleOnline);
    window.addEventListener('offline', handleOffline);

    document.addEventListener('click', handleDocumentClick);
    document.addEventListener('keydown', handleDocumentKeydown);

    els.noteModal.addEventListener('submit', (event) => {
      if (event.target && event.target.id === 'noteForm') {
        event.preventDefault();
        saveNote();
      }
    });
    els.noteModal.addEventListener('input', (event) => {
      if (closestFromEvent(event, '#noteForm')) markModalDirty();
    });
    els.noteModal.addEventListener('change', (event) => {
      const toggle = closestFromEvent(event, 'input[data-toggle-task]');
      if (toggle) {
        toggleModalTask(toggle.dataset.toggleTask, toggle);
        return;
      }
      const recSelect = closestFromEvent(event, 'select[data-recurrence-task]');
      if (recSelect) {
        updateModalTaskRecurrence(recSelect.dataset.recurrenceTask, recSelect.value);
        return;
      }
      if (closestFromEvent(event, '#noteForm')) markModalDirty();
    });
  }

  // ── Boot ───────────────────────────────────────────────────
  function boot() {
    bindEvents();
    updateSearchClear();
    renderRecord();
    renderQuickText();

    // Restore offline state/queue before the first paint.
    state.offline.online = navigator.onLine !== false;
    state.offline.queue = readOfflineQueue();
    state.offline.error = null;
    renderOfflineBanner();

    renderAsk();
    updateAskControls();
    registerServiceWorker();

    // Share target: /share?title=...&text=...&url=... → Record quick text.
    const share = readShareIntent();
    const initialView = share && share.text ? 'record' : viewFromHash();
    if (share && share.text) prefillSharedText(share.text);
    state.view = initialView;
    applyViewUI(initialView);

    const session = readSession();
    if (session.token) {
      state.token = session.token;
      state.gateOpen = false;
      els.gate.hidden = true;
      updateInert();
      refreshCurrentView();
      flushOfflineQueue();
      if (state.shareDraftPending) revealSharedDraft();
    } else {
      showGate({
        message: session.expired ? 'Your session expired. Enter your password to continue.' : '',
        tone: session.expired ? 'expired' : 'error',
      });
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();

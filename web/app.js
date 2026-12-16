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
  const VIEWS = ['inbox', 'tasks', 'record'];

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
      confidence: Number.isFinite(Number(t.confidence)) ? Number(t.confidence) : 0,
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

  const state = {
    token: '',
    epoch: 0,
    view: 'inbox',
    gateOpen: true,
    notes: emptyNotes(),
    search: emptySearch(),
    tasks: emptyTasks(),
    modal: emptyModal(),
    record: emptyRecord(),
    text: emptyText(),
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
      window.requestAnimationFrame(() => {
        try { els.main.focus({ preventScroll: true }); } catch (err) { /* ignore */ }
      });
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
    els.searchInput.value = '';
    updateSearchClear();
    els.searchInput.blur();
    els.searchResults.hidden = true;
    els.notesRegion.hidden = false;
    els.searchResults.innerHTML = '';
    els.notesRegion.innerHTML = '';
    els.tasksRegion.innerHTML = '';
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
    return `<div class="task-mini${done ? ' is-done' : ''}">
      <span class="task-mini-ico" aria-hidden="true">${svgIcon(icon)}</span>
      <span class="task-mini-title">${esc(task.title)}</span>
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
  async function loadTasks() {
    if (!state.token) return;
    const epoch = state.epoch;
    const seq = ++state.tasks.seq;
    state.tasks.loading = true;
    state.tasks.error = null;
    state.tasks.actionError = null;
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
    const openAttrs = noteId
      ? `data-action="open-note" data-note-id="${esc(noteId)}" aria-label="Open note: ${esc(noteTitle)}"`
      : `aria-label="${esc(noteTitle)}" disabled`;
    return `<div class="card task-card bucket-${bucket}">
      <button type="button" class="task-open" ${openAttrs}>
        <span class="task-card-top">
          <span class="task-type type-${esc(task.type)}" aria-hidden="true">${svgIcon(taskTypeIconName(task, false))}</span>
          <span class="task-card-title">${esc(task.title)}</span>
        </span>
        <span class="task-card-meta">
          <span class="due-pill due-${badge.state}">${svgIcon(badge.state === 'done' ? 'checkCircle' : 'clock', 'ico-xs')} ${esc(badge.text)}</span>
          <span class="task-note-ref">${svgIcon('note', 'ico-xs')}<span>${esc(noteTitle)}</span></span>
        </span>
        ${noteSummary ? `<span class="task-note-summary">${esc(noteSummary)}</span>` : ''}
      </button>
      <button type="button" class="btn-done" data-action="done-task" data-task-id="${esc(id)}" data-note-id="${esc(noteId)}" aria-label="Mark “${esc(task.title)}” as done" title="Mark as done"${busy ? ' disabled' : ''}>
        ${busy ? '<span class="spinner spinner-sm" aria-hidden="true"></span>' : svgIcon('check', 'ico-xs')}
        <span>${busy ? 'Saving…' : 'Done'}</span>
      </button>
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
      const groups = groupOpenTasks(st.items, now);
      const sections = [
        { key: 'overdue', title: 'Overdue', tasks: groups.overdue },
        { key: 'today', title: 'Today', tasks: groups.today },
        { key: 'later', title: 'Later', tasks: groups.later },
      ];
      let any = false;
      for (const section of sections) {
        if (!section.tasks.length) continue;
        any = true;
        html += `<h3 class="sect sect-${section.key}"><span class="sect-dot" aria-hidden="true"></span>${section.title}<span class="count">${section.tasks.length}</span></h3>`;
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
      await setTaskStatus(task.id, 'done');
      if (epoch !== state.epoch) return;
      state.tasks.busyIds.delete(id);
      state.tasks.items = state.tasks.items.filter((t) => asId(t.id) !== id);
      if (state.modal.open && state.modal.note) {
        const modalTask = state.modal.note.tasks.find((t) => asId(t.id) === id);
        if (modalTask) modalTask.status = 'done';
      }
      renderTasks();
      showToast('Reminder done', 'success');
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
        state.tasks.actionError = 'That reminder no longer exists — the list was refreshed.';
        renderTasks();
        refreshInboxAfterMutation();
        loadTasks();
        return;
      }
      state.tasks.actionError = `Couldn’t mark the reminder done: ${err.message}`;
      renderTasks();
    }
  }

  // ── Task status API (PATCH, with legacy /done fallback) ────
  async function setTaskStatus(taskId, status) {
    const id = encodeURIComponent(asId(taskId));
    try {
      const data = await apiJson(`/api/tasks/${id}`, { method: 'PATCH', body: { status } });
      return data && data.task ? normTask(data.task) : null;
    } catch (err) {
      if (err.status === 405 && status === 'done') {
        // Older backend without PATCH /api/tasks/{id}: done still works via the legacy route.
        await apiJson(`/api/tasks/${id}/done`, { method: 'POST' });
        return null;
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
    const label = done ? `Reopen task: ${task.title}` : `Mark task done: ${task.title}`;
    const disabled = busy || Boolean(modal.busy);
    return `<li class="note-task${done ? ' is-done' : ''}">
      <input type="checkbox" class="task-check" id="${esc(checkboxId)}" data-toggle-task="${esc(id)}"${done ? ' checked' : ''}${disabled ? ' disabled' : ''} aria-label="${esc(label)}">
      <div class="note-task-body">
        <label class="note-task-title" for="${esc(checkboxId)}">${esc(task.title)}</label>
        <div class="note-task-meta">
          <span class="due-pill due-${badge.state}">${svgIcon(badge.state === 'done' ? 'checkCircle' : 'clock', 'ico-xs')} ${esc(badge.text)}</span>
          <span class="task-type-label">${esc(TASK_TYPE_LABELS[task.type] || 'To-do')}</span>
          ${task.original_time ? `<span class="task-said" title="Original wording">“${esc(task.original_time)}”</span>` : ''}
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
      const updated = await setTaskStatus(task.id, targetStatus);
      if (!(state.modal.open && state.modal === modal)) return;
      const current = modal.note.tasks.find((t) => idsEqual(t.id, taskId));
      if (current) {
        if (updated) Object.assign(current, updated, { note_id: updated.note_id == null ? current.note_id : updated.note_id });
        else current.status = targetStatus;
      }
      modal.taskBusy.delete(id);
      renderNoteTasks();
      showToast(targetStatus === 'done' ? 'Task marked done' : 'Task reopened', 'success');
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
    if (t.saved) {
      const kind = kindLabel(t.saved.kind);
      const title = t.saved.title || 'Untitled';
      let html = `<span class="result-line">${svgIcon('checkCircle', 'ico-sm')}Saved as ${esc(kind)}: ${esc(title)}</span>`;
      if (t.saved.id != null) {
        html += `<button type="button" class="btn ghost btn-sm" data-action="view-text-note" data-note-id="${esc(asId(t.saved.id))}">View note</button>`;
      }
      els.quickTextResult.innerHTML = html;
      els.quickTextResult.hidden = false;
    } else {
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
      t.error = err.isAuth
        ? 'Your session expired. Unlock, then save your note again.'
        : `Couldn’t save the note: ${err.message}`;
      renderQuickText();
    }
  }

  // ── Event handlers ─────────────────────────────────────────
  function handleDocumentClick(event) {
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
      if (closestFromEvent(event, '#noteForm')) markModalDirty();
    });
  }

  // ── Boot ───────────────────────────────────────────────────
  function boot() {
    bindEvents();
    updateSearchClear();
    renderRecord();
    renderQuickText();

    const initialView = viewFromHash();
    state.view = initialView;
    applyViewUI(initialView);

    const session = readSession();
    if (session.token) {
      state.token = session.token;
      state.gateOpen = false;
      els.gate.hidden = true;
      updateInert();
      refreshCurrentView();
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

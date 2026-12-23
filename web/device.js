/* Device status card + wake history — split out of app.js (Tier 2 code health).
 *
 * Pure rendering: no fetching, no global state. Exposes window.NTDevice:
 *   NTDevice.cardHtml(health)        -> latest-wake card
 *   NTDevice.historyHtml(items)      -> recent-wakes table
 *   NTDevice.wakeLabel(cause)        -> human wake-cause label
 * Loaded before app.js in index.html and precached by sw.js. */
(() => {
  'use strict';

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  const WAKE_CAUSE_LABELS = {
    timer: 'timer wake',
    button: 'button wake',
    rtc_alarm: 'RTC alarm wake',
    power_on: 'power-on',
    other: 'other',
  };

  function wakeLabel(cause) {
    if (!cause) return '';
    return WAKE_CAUSE_LABELS[cause] || String(cause);
  }

  function parseDate(value) {
    if (!value) return null;
    const d = new Date(value);
    return Number.isNaN(d.getTime()) ? null : d;
  }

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
    return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  }

  function shortStamp(value) {
    const d = parseDate(value);
    if (!d) return '—';
    return d.toLocaleString(undefined, {
      month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit',
    });
  }

  function cardHtml(health) {
    if (!health) return '';
    const seen = parseDate(health.received_utc);
    const seenLabel = seen ? relativeSeenLabel(seen, new Date()) : 'unknown';
    const bits = [];
    if (health.battery_pct != null) bits.push(`Battery ${escapeHtml(health.battery_pct)}%`);
    if (health.rssi != null) bits.push(`Wi-Fi ${escapeHtml(health.rssi)} dBm`);
    if (health.firmware) bits.push(`Firmware ${escapeHtml(health.firmware)}`);
    const wake = wakeLabel(health.wake_cause);
    return `<div class="card device-card">
      <div class="device-card-head">
        <span class="device-dot" aria-hidden="true"></span>
        <span class="device-card-title">Device</span>
        <span class="device-seen">seen ${escapeHtml(seenLabel)}</span>
      </div>
      ${bits.length ? `<div class="device-stats">${bits.map((part) => `<span class="device-stat">${part}</span>`).join('')}</div>` : ''}
      ${wake ? `<div class="device-wake">Last wake: ${escapeHtml(wake)}</div>` : ''}
    </div>`;
  }

  function historyHtml(items) {
    if (!Array.isArray(items) || !items.length) return '';
    const rows = items.map((h) => {
      const wait = h.sleep_wait_sec == null ? '—' : `${escapeHtml(h.sleep_wait_sec)} s`;
      const arm = h.sleep_arm ? escapeHtml(h.sleep_arm) : '—';
      const batt = h.battery_pct == null ? '—' : `${escapeHtml(h.battery_pct)}%`;
      return `<tr>
        <td>${escapeHtml(shortStamp(h.received_utc))}</td>
        <td>${escapeHtml(wakeLabel(h.wake_cause) || '—')}</td>
        <td>${batt}</td>
        <td>${wait}</td>
        <td>${arm}</td>
        <td>${h.firmware ? escapeHtml(h.firmware) : '—'}</td>
      </tr>`;
    }).join('');
    return `<div class="card device-history">
      <div class="device-card-head">
        <span class="device-card-title">Recent wakes</span>
      </div>
      <div class="device-history-wrap">
        <table class="device-history-table">
          <thead><tr><th>When</th><th>Wake</th><th>Battery</th><th>Wait</th><th>Arm</th><th>Firmware</th></tr></thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    </div>`;
  }

  window.NTDevice = { WAKE_CAUSE_LABELS, wakeLabel, relativeSeenLabel, cardHtml, historyHtml };
})();

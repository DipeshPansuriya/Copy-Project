(() => {
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

  let adminToken = sessionStorage.getItem('admin_token');
  let overviewTimer = null;

  // ---------------- utilities ----------------
  function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g, (c) => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
  }

  function formatBytes(bytes) {
    if (!bytes && bytes !== 0) return '—';
    if (bytes < 1024) return bytes + ' B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return Number((bytes / Math.pow(k, i)).toFixed(2)) + ' ' + sizes[i];
  }

  function formatTime(ts) {
    if (!ts) return '—';
    return new Date(ts * 1000).toLocaleString();
  }

  function formatUptime(seconds) {
    if (!seconds) return '—';
    const d = Math.floor(seconds / 86400);
    const h = Math.floor((seconds % 86400) / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    if (d > 0) return `${d}d ${h}h ${m}m`;
    if (h > 0) return `${h}h ${m}m`;
    return `${m}m`;
  }

  // ---------------- API helper ----------------
  async function api(url, opts = {}) {
    const headers = { ...opts.headers };
    if (adminToken) headers['Authorization'] = `Bearer ${adminToken}`;
    const res = await fetch(url, { ...opts, headers });
    if (res.status === 401 && adminToken) {
      logout();
      throw new Error('Session expired');
    }
    return res;
  }

  // ---------------- login ----------------
  $('#login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const username = $('#login-username').value;
    const password = $('#login-password').value;
    const errEl = $('#login-error');
    errEl.hidden = true;

    try {
      const form = new FormData();
      form.append('username', username);
      form.append('password', password);
      const res = await fetch('/admin/login', { method: 'POST', body: form });
      if (!res.ok) {
        const err = await res.json().catch(() => ({}));
        throw new Error(err.detail || `Login failed (${res.status})`);
      }
      const data = await res.json();
      adminToken = data.token;
      sessionStorage.setItem('admin_token', adminToken);
      showDashboard();
    } catch (err) {
      errEl.textContent = err.message;
      errEl.hidden = false;
    }
  });

  // ---------------- logout ----------------
  function logout() {
    if (adminToken) {
      fetch('/admin/logout', { method: 'POST', headers: { 'Authorization': `Bearer ${adminToken}` } }).catch(() => {});
    }
    adminToken = null;
    sessionStorage.removeItem('admin_token');
    if (overviewTimer) clearInterval(overviewTimer);
    $('#login-view').classList.add('is-active');
    $('#dashboard-view').classList.remove('is-active');
  }
  $('#logout-btn').addEventListener('click', logout);

  // ---------------- tabs ----------------
  $$('.tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const target = tab.dataset.tab;
      $$('.tab').forEach((t) => t.classList.toggle('is-active', t === tab));
      $$('[data-section]').forEach((s) => s.classList.toggle('is-active', s.dataset.section === target));
    });
  });

  // ---------------- overview ----------------
  async function loadOverview() {
    try {
      const [healthRes, usageRes] = await Promise.all([
        api('/admin/health'),
        api('/admin/usage')
      ]);
      if (!healthRes.ok || !usageRes.ok) throw new Error('Failed to load stats');
      const health = await healthRes.json();
      const usage = await usageRes.json();

      const html = `
        <div class="stat-card">
          <div class="stat-card__label">Status</div>
          <div class="stat-card__value ${health.status === 'ok' ? 'ok' : 'err'}">${escapeHtml(health.status.toUpperCase())}</div>
        </div>
        <div class="stat-card">
          <div class="stat-card__label">Active Items</div>
          <div class="stat-card__value">${escapeHtml(usage.active_items)}</div>
        </div>
        <div class="stat-card">
          <div class="stat-card__label">Total Bytes</div>
          <div class="stat-card__value">${formatBytes(usage.total_bytes)}</div>
        </div>
        <div class="stat-card">
          <div class="stat-card__label">Storage</div>
          <div class="stat-card__value">${escapeHtml(usage.storage_backend)}</div>
        </div>
        <div class="stat-card">
          <div class="stat-card__label">Database</div>
          <div class="stat-card__value">${escapeHtml(usage.database_backend)}</div>
        </div>
        <div class="stat-card">
          <div class="stat-card__label">Uptime</div>
          <div class="stat-card__value">${formatUptime(health.uptime_seconds)}</div>
        </div>
        <div class="stat-card">
          <div class="stat-card__label">Rate Limits</div>
          <div class="stat-card__value" style="font-size:0.9rem">Send: ${usage.rate_limits.send}<br>Retrieve: ${usage.rate_limits.retrieve}</div>
        </div>
      `;
      $('#overview-stats').innerHTML = html;
    } catch (err) {
      $('#overview-stats').innerHTML = `<div class="empty">Error: ${escapeHtml(err.message)}</div>`;
    }
  }
  $('#refresh-overview').addEventListener('click', loadOverview);

  // ---------------- entries ----------------
  async function loadEntries() {
    try {
      const res = await api('/admin/entries?limit=50');
      if (!res.ok) throw new Error('Failed to load entries');
      const data = await res.json();
      if (!data.entries || data.entries.length === 0) {
        $('#entries-table-container').innerHTML = '<div class="empty">No entries</div>';
        return;
      }
      const rows = data.entries.map((e) => {
        const locked = e.locked_until && e.locked_until > Date.now() / 1000;
        return `
          <tr>
            <td>${escapeHtml(e.code)}</td>
            <td><span class="badge badge--ok">${escapeHtml(e.kind)}</span></td>
            <td>${escapeHtml(e.filename || '—')}</td>
            <td>${formatBytes(e.size)}</td>
            <td>${formatTime(e.created_at)}</td>
            <td>${formatTime(e.expires_at)}</td>
            <td>${e.one_shot ? '<span class="badge badge--warn">1-shot</span>' : '—'}</td>
            <td>${e.downloads || 0}</td>
            <td>${locked ? '<span class="badge badge--err">Locked</span>' : '—'}</td>
            <td><button class="btn btn--danger btn--sm" data-code="${escapeHtml(e.code)}">Delete</button></td>
          </tr>
        `;
      }).join('');
      $('#entries-table-container').innerHTML = `
        <table>
          <thead>
            <tr>
              <th>Code</th><th>Kind</th><th>Filename</th><th>Size</th>
              <th>Created</th><th>Expires</th><th>One-shot</th><th>Downloads</th><th>Locked</th><th>Actions</th>
            </tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      `;
      $$('#entries-table-container button[data-code]').forEach((btn) => {
        btn.addEventListener('click', () => deleteEntry(btn.dataset.code));
      });
    } catch (err) {
      $('#entries-table-container').innerHTML = `<div class="empty">Error: ${escapeHtml(err.message)}</div>`;
    }
  }
  $('#refresh-entries').addEventListener('click', loadEntries);

  async function deleteEntry(code) {
    if (!confirm(`Delete entry ${code}?`)) return;
    try {
      const res = await api(`/admin/entries/${encodeURIComponent(code)}`, { method: 'DELETE' });
      if (!res.ok && res.status !== 404) throw new Error('Delete failed');
      loadEntries();
    } catch (err) {
      alert(err.message);
    }
  }

  // ---------------- audit ----------------
  async function loadAudit() {
    try {
      const res = await api('/admin/audit?limit=100');
      if (!res.ok) throw new Error('Failed to load audit log');
      const data = await res.json();
      if (!data.audit || data.audit.length === 0) {
        $('#audit-table-container').innerHTML = '<div class="empty">No audit entries</div>';
        return;
      }
      const rows = data.audit.map((a) => `
        <tr>
          <td><span class="badge badge--ok">${escapeHtml(a.action)}</span></td>
          <td>${escapeHtml(a.code || '—')}</td>
          <td>${escapeHtml(a.ip_address || '—')}</td>
          <td>${formatTime(a.timestamp)}</td>
          <td>${escapeHtml(a.user_agent || '—')}</td>
        </tr>
      `).join('');
      $('#audit-table-container').innerHTML = `
        <table>
          <thead>
            <tr><th>Action</th><th>Code</th><th>IP</th><th>Timestamp</th><th>User Agent</th></tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      `;
    } catch (err) {
      $('#audit-table-container').innerHTML = `<div class="empty">Error: ${escapeHtml(err.message)}</div>`;
    }
  }
  $('#refresh-audit').addEventListener('click', loadAudit);

  // ---------------- dashboard init ----------------
  function showDashboard() {
    $('#login-view').classList.remove('is-active');
    $('#dashboard-view').classList.add('is-active');
    loadOverview();
    loadEntries();
    loadAudit();
    overviewTimer = setInterval(loadOverview, 30000);
  }

  // ---------------- auto-login if token exists ----------------
  if (adminToken) {
    showDashboard();
  }
})();
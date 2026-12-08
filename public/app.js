const $ = (id) => document.getElementById(id);
const state = { token: localStorage.getItem('nordikre.token') || '', profile: null, keys: [], counts: {}, selected: { days: 7, lifetime: false, trial: false, custom: false } };

function toast(msg) {
  const t = $('toast'); t.textContent = msg; t.classList.add('show');
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove('show'), 2200);
}
async function api(path, { method = 'GET', body = null } = {}) {
  const res = await fetch(path, {
    method,
    headers: { 'content-type': 'application/json', ...(state.token ? { authorization: `Bearer ${state.token}` } : {}) },
    body: body ? JSON.stringify(body) : undefined
  });
  let data = null; try { data = await res.json(); } catch {}
  if (!res.ok) throw Object.assign(new Error(data?.error || res.status), { data, status: res.status });
  return data;
}
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmtDate = (ms) => ms ? new Date(ms).toLocaleString('id-ID', { dateStyle: 'medium', timeStyle: 'short' }) : '—';
const errMsg = {
  'invalid-credentials': 'Username atau password salah.',
  'username-taken': 'Username sudah dipakai.',
  'username-invalid': 'Username 3-24 karakter (a-z, 0-9, . _ -).',
  'password-too-short': 'Password minimal 6 karakter.',
  'current-password-wrong': 'Password saat ini salah.',
  'duration-invalid': 'Durasi tidak valid.',
  'key-invalid': 'Format key tidak valid.',
  'key-not-found': 'Key tidak ditemukan.',
  'unauthorized': 'Sesi berakhir, masuk ulang.'
};
const msg = (e) => errMsg[e?.data?.error] || e?.data?.error || 'Terjadi kesalahan.';

/* ---------- auth ---------- */
let mode = 'login';
$('tabLogin').onclick = () => setMode('login');
$('tabRegister').onclick = () => setMode('register');
function setMode(m) {
  mode = m;
  $('tabLogin').classList.toggle('active', m === 'login');
  $('tabRegister').classList.toggle('active', m === 'register');
  $('confirmWrap').classList.toggle('hidden', m === 'login');
  $('authSubmit').textContent = m === 'login' ? 'Masuk' : 'Daftar';
  $('authMsg').textContent = '';
}
$('authForm').onsubmit = async (e) => {
  e.preventDefault();
  const username = $('username').value.trim(), password = $('password').value;
  if (mode === 'register' && password !== $('confirm').value) { $('authMsg').textContent = 'Konfirmasi password tidak sama.'; return; }
  try {
    const out = await api(`/api/${mode}`, { method: 'POST', body: { username, password } });
    state.token = out.token; localStorage.setItem('nordikre.token', out.token); state.profile = out.profile;
    enterApp();
  } catch (err) { $('authMsg').textContent = msg(err); }
};
$('logout').onclick = () => { state.token = ''; localStorage.removeItem('nordikre.token'); location.reload(); };

function enterApp() {
  $('auth').classList.add('hidden'); $('app').classList.remove('hidden');
  $('userName').textContent = state.profile.username;
  $('userRole').textContent = state.profile.role;
  $('userInitial').textContent = state.profile.username[0].toUpperCase();
  $('pUsername').value = state.profile.username;
  loadAll();
}
document.querySelectorAll('.nav').forEach((b) => b.onclick = () => showView(b.dataset.view));
function showView(view) {
  document.querySelectorAll('.nav').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  ['dashboard', 'keys', 'profile'].forEach((v) => $(`view-${v}`).classList.toggle('hidden', v !== view));
  $('viewTitle').textContent = { dashboard: 'Dashboard', keys: 'Keys', profile: 'Profil' }[view];
  if (view === 'keys') loadKeys();
}
$('quickCreate').onclick = () => showView('keys');

/* ---------- data ---------- */
async function loadAll() { await Promise.all([loadStats(), loadKeys()]); }
async function loadStats() {
  const out = await api('/api/stats');
  const c = out.counts || {};
  state.counts = c;
  $('mTotal').textContent = c.total ?? 0;
  $('mActive').textContent = c.active ?? 0;
  $('mTrial').textContent = c.trial ?? 0;
  $('mLifetime').textContent = c.lifetime ?? 0;
  $('mUnlimited').textContent = c.unlimited ?? 0;
  const total = Math.max(c.total || 0, 1);
  const rows = [['Aktif', c.active || 0, 'var(--ok)'], ['Kedaluwarsa', c.expired || 0, 'var(--warn)'], ['Dicabut', c.revoked || 0, 'var(--bad)'], ['Unlimited', c.unlimited || 0, 'var(--acc)']];
  $('statusBars').innerHTML = rows.map(([label, n, color]) =>
    `<div class="bar"><span>${label}<b>${n}</b></span><i><b style="width:${(n / total * 100).toFixed(1)}%;background:${color}"></b></i></div>`).join('');
}
async function loadKeys() {
  const q = $('search').value.trim(), status = $('statusFilter').value;
  const out = await api(`/api/keys?q=${encodeURIComponent(q)}&status=${status}&limit=300`);
  state.keys = out.keys || []; state.counts = out.counts || state.counts;
  const rows = state.keys.map((k) => {
    const tag = k.lifetime ? '<span class="tag lifetime">LIFETIME</span>' : `<span class="tag ${k.state}">${k.state.toUpperCase()}</span>`;
    const left = k.lifetime ? '∞' : (k.daysLeft === null ? '—' : `${k.daysLeft} hari`);
    return `<tr>
      <td class="keycell">${esc(k.key)}${k.trial ? ' <span class="tag expired">TRIAL</span>' : ''}${k.unlimited ? ' <span class="tag unlimited">UNLIMITED</span>' : ''}</td>
      <td>${esc(k.plan)}</td>
      <td>${tag}</td>
      <td>${left}</td>
      <td class="keycell">${k.unlimited ? 'semua device' : (k.hwid ? esc(k.hwid) : '—')}</td>
      <td>${fmtDate(k.createdAt)}</td>
      <td><div class="rowactions">
        <button class="iconbtn" data-act="copy" data-key="${esc(k.key)}">Salin</button>
        ${k.state === 'revoked'
          ? `<button class="iconbtn" data-act="restore" data-key="${esc(k.key)}">Pulihkan</button>`
          : `<button class="iconbtn" data-act="revoke" data-key="${esc(k.key)}">Cabut</button>`}
        ${k.hwid ? `<button class="iconbtn" data-act="reset-device" data-key="${esc(k.key)}">Reset device</button>` : ''}
        ${k.unlimited
          ? `<button class="iconbtn" data-act="limited" data-key="${esc(k.key)}">Batasi device</button>`
          : `<button class="iconbtn" data-act="unlimited" data-key="${esc(k.key)}">Unlimited</button>`}
        <button class="iconbtn" data-act="delete" data-key="${esc(k.key)}">Hapus</button>
      </div></td></tr>`;
  }).join('');
  $('keyRows').innerHTML = rows || '<tr><td colspan="7" class="subtle">Belum ada key.</td></tr>';
  $('recentKeys').innerHTML = state.keys.slice(0, 5).map((k) =>
    `<tr><td class="keycell">${esc(k.key)}</td><td style="text-align:right">${k.lifetime ? '∞' : (k.daysLeft ?? '—')}</td></tr>`).join('') || '<tr><td class="subtle">Belum ada key.</td></tr>';
}
$('search').oninput = debounce(loadKeys, 250);
$('statusFilter').onchange = loadKeys;
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

$('keyRows').onclick = async (e) => {
  const btn = e.target.closest('button[data-act]'); if (!btn) return;
  const { act, key } = btn.dataset;
  if (act === 'copy') { navigator.clipboard.writeText(key); return toast('Key disalin'); }
  if (act === 'delete' && !confirm(`Hapus permanen ${key}?`)) return;
  try {
    await api(`/api/keys/${act}`, { method: 'POST', body: { key } });
    toast({ revoke: 'Key dicabut', restore: 'Key dipulihkan', 'reset-device': 'HWID direset', delete: 'Key dihapus',
            unlimited: 'Sekarang unlimited device', limited: 'Kembali terikat satu device' }[act]);
    await Promise.all([loadKeys(), loadStats()]);
  } catch (err) { toast(msg(err)); }
};

/* ---------- create ---------- */
document.querySelectorAll('#presets .chip').forEach((chip) => chip.onclick = () => {
  document.querySelectorAll('#presets .chip').forEach((c) => c.classList.remove('active'));
  chip.classList.add('active');
  state.selected = { days: chip.dataset.days ? Number(chip.dataset.days) : null, lifetime: !!chip.dataset.lifetime, trial: !!chip.dataset.trial, custom: !!chip.dataset.custom };
  $('daysWrap').classList.toggle('hidden', !state.selected.custom);
});
$('createKeys').onclick = async () => {
  const body = {
    count: Number($('count').value || 1),
    note: $('note').value.trim(),
    bind: $('bind').value.trim() || null,
    lifetime: state.selected.lifetime,
    trial: state.selected.trial,
    unlimited: $('unlimited').checked,
    days: state.selected.custom ? Number($('days').value || 1) : state.selected.days
  };
  if (!body.lifetime && !body.days) { toast('Pilih durasi dulu'); return; }
  try {
    const out = await api('/api/keys', { method: 'POST', body });
    $('createdBox').classList.remove('hidden');
    $('createdKeys').innerHTML = out.keys.map((k) => `<code>${esc(k.key)}</code>`).join('');
    $('copyAll').onclick = () => { navigator.clipboard.writeText(out.keys.map((k) => k.key).join('\n')); toast('Semua key disalin'); };
    $('note').value = ''; $('bind').value = ''; $('unlimited').checked = false;
    await Promise.all([loadKeys(), loadStats()]);
  } catch (err) { toast(msg(err)); }
};

/* ---------- hapus massal ---------- */
async function purge(scope, q, label) {
  const answer = prompt(`Hapus ${label}.\nKetik HAPUS untuk melanjutkan:`);
  if (!answer) return;
  try {
    const out = await api('/api/keys/purge', { method: 'POST', body: { scope, q, confirm: answer.trim().toUpperCase() } });
    toast(`${out.deleted} key dihapus`);
    await Promise.all([loadKeys(), loadStats()]);
  } catch (err) { toast(msg(err)); }
}
$('purgeAll').onclick = () => purge('all', '', 'SEMUA key (seluruh daftar)');
$('purgeFiltered').onclick = () => purge('filtered', $('search').value.trim(), 'key yang tampil sekarang');

/* ---------- profile ---------- */
$('profileForm').onsubmit = async (e) => {
  e.preventDefault();
  try {
    const out = await api('/api/profile', {
      method: 'POST',
      body: { username: $('pUsername').value.trim(), currentPassword: $('pCurrent').value, newPassword: $('pNew').value || undefined }
    });
    state.token = out.token; localStorage.setItem('nordikre.token', out.token); state.profile = out.profile;
    $('userName').textContent = out.profile.username;
    $('userInitial').textContent = out.profile.username[0].toUpperCase();
    $('pCurrent').value = ''; $('pNew').value = '';
    $('profileMsg').style.color = 'var(--ok)'; $('profileMsg').textContent = 'Profil disimpan.';
    setTimeout(() => { $('profileMsg').textContent = ''; }, 2500);
  } catch (err) { $('profileMsg').style.color = 'var(--bad)'; $('profileMsg').textContent = msg(err); }
};

/* ---------- boot ---------- */
(async () => {
  if (!state.token) return;
  try { const me = await api('/api/me'); state.profile = me.profile; enterApp(); }
  catch { state.token = ''; localStorage.removeItem('nordikre.token'); }
})();

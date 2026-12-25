'use strict';

const $ = (sel, el = document) => el.querySelector(sel);

async function api(path, opts = {}) {
  const res = await fetch(path, {
    ...opts,
    headers: { 'Content-Type': 'application/json', 'X-Capsule': '1', ...(opts.headers || {}) },
  });
  const type = res.headers.get('Content-Type') || '';
  const data = type.includes('application/json') ? await res.json() : await res.text();
  if (!res.ok) throw new Error((data && data.error) || res.statusText);
  return data;
}
const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body || {}) });

const state = { path: null, cells: [], metadata: {}, dirty: false };
let saveTimer = null;
const uid = () => Math.random().toString(36).slice(2, 10);
const newCell = (source = '') => ({ id: uid(), type: 'code', title: '', meta: {}, source, outputs: [], count: null, running: false });

/* ---------------- Notebooks ---------------- */

async function loadList(select) {
  const { notebooks } = await api('/api/notebooks');
  state.notebooks = notebooks;
  const remembered = localStorage.getItem('capsule.notebook');
  const want = select || (notebooks.includes(remembered) ? remembered : notebooks[0]);
  if (want) await openNotebook(want);
  renderNotebookMenu();
}

/* ---------------- Custom dropdown (notebook picker) ---------------- */

function renderNotebookMenu() {
  $('#nb-current').textContent = state.path ? state.path.replace(/\.ipynb$/, '') : 'Notebook';
  const menu = $('#nb-menu');
  menu.innerHTML = '';
  for (const p of state.notebooks || []) {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = 'dd-item' + (p === state.path ? ' selected' : '');
    item.setAttribute('role', 'option');
    item.innerHTML = icon('notebook') + '<span></span>' + (p === state.path ? icon('check', 'dd-check') : '');
    $('span', item).textContent = p.replace(/\.ipynb$/, '');
    item.addEventListener('click', async () => { closeMenu(); if (p !== state.path) { await openNotebook(p); renderNotebookMenu(); } });
    menu.appendChild(item);
  }
  const sep = document.createElement('div');
  sep.className = 'dd-sep';
  menu.appendChild(sep);
  const add = document.createElement('button');
  add.type = 'button';
  add.className = 'dd-item dd-new';
  add.innerHTML = icon('plus') + '<span>New notebook</span>';
  add.addEventListener('click', () => { closeMenu(); createNotebook(); });
  menu.appendChild(add);
}

function openMenu() {
  $('#nb-menu').hidden = false;
  $('#nb-toggle').setAttribute('aria-expanded', 'true');
  $('#nb-dropdown').classList.add('open');
  const first = $('#nb-menu .dd-item.selected') || $('#nb-menu .dd-item');
  if (first) first.focus();
}

function closeMenu() {
  $('#nb-menu').hidden = true;
  $('#nb-toggle').setAttribute('aria-expanded', 'false');
  $('#nb-dropdown').classList.remove('open');
}

/* ---------------- Custom dialogs (instead of prompt/confirm) ---------------- */

function dialog({ title, message = '', input = null, okText = 'OK', danger = false }) {
  return new Promise((resolve) => {
    const modal = $('#modal');
    const field = $('#modal-input');
    const ok = $('#modal-ok');
    $('#modal-title').textContent = title;
    $('#modal-message').textContent = message;
    $('#modal-message').hidden = !message;
    field.hidden = input === null;
    field.value = input || '';
    ok.textContent = okText;
    ok.classList.toggle('danger', danger);
    modal.hidden = false;
    requestAnimationFrame(() => (input === null ? ok : field).focus());
    if (input !== null) field.select();
    const finish = (value) => {
      modal.hidden = true;
      ok.onclick = $('#modal-cancel').onclick = modal.onmousedown = field.onkeydown = document.onkeydown = null;
      resolve(value);
    };
    ok.onclick = () => finish(input === null ? true : field.value);
    $('#modal-cancel').onclick = () => finish(input === null ? false : null);
    modal.onmousedown = (e) => { if (e.target === modal) finish(input === null ? false : null); };
    field.onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); ok.click(); } };
    document.onkeydown = (e) => { if (e.key === 'Escape') finish(input === null ? false : null); };
  });
}

async function createNotebook() {
  const name = await dialog({ title: 'New notebook', message: 'Give the notebook a name.', input: 'untitled', okText: 'Create' });
  if (name === null) return;
  if (state.dirty) await save();
  const { path } = await post('/api/notebook/new', { name });
  await loadList(path);
}

async function openNotebook(path) {
  if (state.dirty) await save();
  const nb = await api('/api/notebook?path=' + encodeURIComponent(path));
  state.path = path;
  state.metadata = nb.metadata || {};
  state.cells = (nb.cells || []).map((c) => ({
    id: c.id || uid(),
    type: c.cell_type || 'code',
    title: (c.metadata && c.metadata.title) || '',
    ...lastRun(c.metadata),
    meta: c.metadata || {},
    source: Array.isArray(c.source) ? c.source.join('') : c.source || '',
    outputs: (c.outputs || []).map(normalizeOutput),
    count: c.execution_count ?? null,
    running: false,
  }));
  if (!state.cells.length) state.cells.push(newCell());
  localStorage.setItem('capsule.notebook', path);
  state.dirty = false;
  renderAll();
  setSaveState('');
}

function lastRun(meta) {
  const r = meta && meta.capsule_run;
  if (!r || !r.started) return {};
  return { startedAt: r.started, finishedAt: r.finished || null, runStatus: r.status || 'ok' };
}

function normalizeOutput(o) {
  if (o.output_type === 'stream' && Array.isArray(o.text)) return { ...o, text: o.text.join('') };
  return o;
}

function cellMetadata(c) {
  const m = { ...(c.meta || {}) };
  if (c.title.trim()) m.title = c.title.trim(); else delete m.title;
  if (c.startedAt && c.finishedAt) m.capsule_run = { started: c.startedAt, finished: c.finishedAt, status: c.runStatus };
  return m;
}

function toIpynb() {
  return {
    cells: state.cells.map((c) => (c.type === 'code'
      ? { id: c.id, cell_type: 'code', metadata: cellMetadata(c), execution_count: c.count, source: c.source, outputs: c.outputs }
      : { id: c.id, cell_type: c.type, metadata: cellMetadata(c), source: c.source })),
    metadata: state.metadata,
    nbformat: 4,
    nbformat_minor: 5,
  };
}

function setSaveState(text) { $('#save-state').textContent = text; }

function markDirty() {
  state.dirty = true;
  setSaveState('Unsaved');
  clearTimeout(saveTimer);
  saveTimer = setTimeout(save, 1200);
}

async function save() {
  if (!state.path) return;
  clearTimeout(saveTimer);
  state.dirty = false;
  setSaveState('Saving…');
  try {
    await post('/api/notebook?path=' + encodeURIComponent(state.path), toIpynb());
    setSaveState('Saved');
  } catch (e) {
    state.dirty = true;
    setSaveState('Save failed: ' + e.message);
  }
}

/* ---------------- Cells ---------------- */

function renderAll() {
  const box = $('#cells');
  box.innerHTML = '';
  for (const c of state.cells) box.appendChild(cellElement(c));
  renderBlocks();
}

function cellElement(c) {
  const el = document.createElement('div');
  el.className = 'cell' + (c.type === 'code' ? '' : ' text');
  el.dataset.id = c.id;
  el.innerHTML = `
    <div class="gutter">${c.type === 'code' ? `<button class="run" type="button" title="Run (Shift+Enter)">${icon('play')}</button>` : ''}<span class="count"></span></div>
    <div class="body"><input class="cell-title" type="text" placeholder="Add a title for this block…" spellcheck="false" autocomplete="off"><textarea spellcheck="false" autocapitalize="off" autocomplete="off" autocorrect="off"></textarea><div class="outputs"></div></div>
    <div class="tools">
      <button type="button" data-a="up" title="Move up">${icon('up')}</button>
      <button type="button" data-a="down" title="Move down">${icon('down')}</button>
      <button type="button" data-a="add" title="Add cell below">${icon('plus')}</button>
      <button type="button" data-a="del" class="danger" title="Delete cell">${icon('trash')}</button>
    </div>`;
  const ta = $('textarea', el);
  const title = $('.cell-title', el);
  title.value = c.title;
  title.addEventListener('input', () => { c.title = title.value; markDirty(); scheduleBlocks(); });
  title.addEventListener('focus', () => setActive(c.id));
  title.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === 'ArrowDown') { e.preventDefault(); ta.focus(); ta.setSelectionRange(0, 0); }
  });
  ta.value = c.source;
  // Pasted code that starts with "# Title" fills an empty block title.
  ta.addEventListener('paste', () => setTimeout(() => {
    if (c.title.trim()) return;
    const first = ta.value.split('\n').map((l) => l.trim()).find(Boolean) || '';
    const m = first.match(/^#(?![!%])\s*(.+)$/);
    if (m) { c.title = title.value = m[1].trim(); markDirty(); scheduleBlocks(); }
  }, 0));
  ta.placeholder = c.type === 'code' ? 'Python code…' : 'Text';
  ta.addEventListener('input', () => { c.source = ta.value; autosize(ta); markDirty(); scheduleBlocks(); });
  ta.addEventListener('focus', () => setActive(c.id));
  ta.addEventListener('keydown', (e) => onKey(e, c, ta));
  const runBtn = $('.run', el);
  if (runBtn) runBtn.addEventListener('click', () => (c.running ? post('/api/interrupt') : run(c)));
  $('.outputs', el).addEventListener('click', (e) => { if (e.target.closest('.stop-btn') && c.running) post('/api/interrupt'); });
  $('.tools', el).addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-a]');
    if (btn) cellAction(btn.dataset.a, c);
  });
  requestAnimationFrame(() => autosize(ta));
  updateCell(c, el);
  return el;
}

const elementOf = (c) => document.querySelector(`.cell[data-id="${c.id}"]`);

function updateCell(c, el = elementOf(c)) {
  if (!el) return;
  $('.count', el).textContent = c.type !== 'code' ? '' : c.running ? '[*]' : `[${c.count ?? ' '}]`;
  el.classList.toggle('running', c.running);
  const btn = $('.run', el);
  if (btn) {
    const mode = c.running ? 'running' : 'idle';
    if (btn.dataset.mode !== mode) {
      btn.dataset.mode = mode;
      btn.innerHTML = c.running ? '<span class="ring"></span>' + icon('stop') : icon('play');
      btn.title = c.running ? 'Running… click to stop' : 'Run (Shift+Enter)';
    }
  }
  renderOutputs(c, $('.outputs', el));
  scheduleBlocks();
}

function autosize(ta) {
  ta.style.height = 'auto';
  ta.style.height = ta.scrollHeight + 2 + 'px';
}

function insertText(ta, text) {
  ta.focus();
  if (!document.execCommand('insertText', false, text)) {
    ta.setRangeText(text, ta.selectionStart, ta.selectionEnd, 'end');
  }
}

function indent(ta, outdent) {
  const v = ta.value;
  const start = ta.selectionStart;
  const end = ta.selectionEnd;
  if (!outdent && start === end) { insertText(ta, '    '); return; }
  const lineStart = v.lastIndexOf('\n', start - 1) + 1;
  const block = v.slice(lineStart, end);
  const changed = block.split('\n').map((l) => (outdent ? l.replace(/^ {1,4}/, '') : '    ' + l)).join('\n');
  ta.setSelectionRange(lineStart, end);
  insertText(ta, changed);
  ta.setSelectionRange(lineStart, lineStart + changed.length);
}

function onKey(e, c, ta) {
  if (e.key === 'Enter' && e.shiftKey) { e.preventDefault(); run(c); focusNext(c); return; }
  if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(c); return; }
  if (e.key === 'Tab' && c.type === 'code') {
    e.preventDefault();
    indent(ta, e.shiftKey);
    c.source = ta.value; autosize(ta); markDirty();
    return;
  }
  if (e.key === 'Enter' && c.type === 'code' && !e.altKey) {
    const line = ta.value.slice(0, ta.selectionStart).split('\n').pop();
    let ind = line.match(/^\s*/)[0];
    if (/:\s*(#.*)?$/.test(line)) ind += '    ';
    e.preventDefault();
    insertText(ta, '\n' + ind);
    c.source = ta.value; autosize(ta); markDirty();
  }
}

function focusCell(c) {
  const el = elementOf(c);
  if (!el) return;
  const ta = $('textarea', el);
  ta.focus();
  el.scrollIntoView({ block: 'nearest' });
}

function focusNext(c) {
  const i = state.cells.indexOf(c);
  if (i === state.cells.length - 1) {
    const n = newCell();
    state.cells.push(n);
    $('#cells').appendChild(cellElement(n));
    markDirty();
  }
  focusCell(state.cells[i + 1]);
}

function cellAction(action, c) {
  const i = state.cells.indexOf(c);
  if (action === 'up' && i > 0) [state.cells[i - 1], state.cells[i]] = [state.cells[i], state.cells[i - 1]];
  else if (action === 'down' && i < state.cells.length - 1) [state.cells[i + 1], state.cells[i]] = [state.cells[i], state.cells[i + 1]];
  else if (action === 'add') state.cells.splice(i + 1, 0, newCell());
  else if (action === 'del') {
    state.cells.splice(i, 1);
    if (!state.cells.length) state.cells.push(newCell());
  } else return;
  renderAll();
  markDirty();
  if (action === 'add') focusCell(state.cells[i + 1]);
  else if (action !== 'del') focusCell(c);
}

/* ---------------- Code blocks list (right panel) ---------------- */

let activeId = null;
let blocksQueued = false;

function scheduleBlocks() {
  if (blocksQueued) return;
  blocksQueued = true;
  requestAnimationFrame(() => { blocksQueued = false; renderBlocks(); });
}

function blockSnippet(c) {
  const lines = c.source.split('\n').map((l) => l.trim()).filter(Boolean);
  if (!lines.length) return 'Empty cell';
  const comment = lines.find((l) => l.startsWith('#'));
  const first = comment && lines.indexOf(comment) === 0 ? comment.replace(/^#+\s*/, '') : lines[0];
  return first.length > 60 ? first.slice(0, 60) + '…' : first;
}

function blockStatus(c) {
  if (c.type !== 'code') return ['text', 'notebook', 'Text'];
  if (c.running) return ['running', 'dot', 'Running'];
  if (c.outputs.some((o) => o.output_type === 'error')) return ['error', 'alert', 'Error'];
  if (c.count != null) return ['done', 'check', 'Ran'];
  return ['idle', 'code', 'Not run'];
}

function renderBlocks() {
  const list = $('#blocks');
  list.innerHTML = '';
  state.cells.forEach((c, i) => {
    const [cls, ic, label] = blockStatus(c);
    const li = document.createElement('li');
    li.className = `block ${cls}` + (c.id === activeId ? ' active' : '');
    li.title = label;
    li.innerHTML = `<span class="block-icon">${icon(ic)}</span>`
      + `<span class="block-num">${i + 1}</span>`
      + `<span class="block-text"><b></b><span></span></span>`
      + `<span class="block-count">${c.running ? elapsedText(Date.now() - c.startedAt) : c.type === 'code' && c.count != null ? '[' + c.count + ']' : ''}</span>`;
    $('.block-text b', li).textContent = c.title.trim() || `Block ${i + 1}`;
    $('.block-text span', li).textContent = blockSnippet(c);
    li.classList.toggle('untitled', !c.title.trim());
    li.addEventListener('click', () => openBlock(c));
    list.appendChild(li);
  });
  $('#block-count').textContent = state.cells.length;
}

function setActive(id) {
  activeId = id;
  document.querySelectorAll('.cell.active').forEach((e) => e.classList.remove('active'));
  const el = document.querySelector(`.cell[data-id="${id}"]`);
  if (el) el.classList.add('active');
  scheduleBlocks();
}

function openBlock(c) {
  const el = elementOf(c);
  if (!el) return;
  el.scrollIntoView({ behavior: 'smooth', block: 'center' });
  el.classList.remove('flash');
  void el.offsetWidth;  // restart the highlight animation
  el.classList.add('flash');
  $('textarea', el).focus({ preventScroll: true });
  setActive(c.id);
}

/* ---------------- Running code ---------------- */

async function run(c) {
  if (c.type !== 'code') return;
  if (!c.source.trim()) return;
  c.outputs = [];
  c.clearPending = false;
  c.running = true;
  c.startedAt = Date.now();
  c.finishedAt = null;
  c.runStatus = 'running';
  updateCell(c);
  try {
    await post('/api/execute', { cell: c.id, code: c.source });
  } catch (e) {
    c.running = false;
    c.finishedAt = Date.now();
    c.runStatus = 'error';
    c.outputs = [{ output_type: 'error', ename: 'Capsule', evalue: e.message, traceback: [] }];
    updateCell(c);
  }
}

async function runAll() {
  for (const c of state.cells) {
    if (c.type === 'code' && c.source.trim()) await run(c);
  }
}

// Keep only the last version of each line rewritten with "\r" (progress bars).
function collapseCR(text) {
  return text.split('\n').map((line) => {
    if (!line.includes('\r')) return line;
    const parts = line.split('\r').filter((p) => p.length);
    return parts.length ? parts[parts.length - 1] : '';
  }).join('\n');
}

function addOutput(c, o) {
  if (c.clearPending) { c.outputs = []; c.clearPending = false; }
  const last = c.outputs[c.outputs.length - 1];
  if (o.output_type === 'stream' && last && last.output_type === 'stream' && last.name === o.name) {
    last.text = collapseCR(last.text + o.text);
  } else {
    if (o.output_type === 'stream') o.text = collapseCR(o.text);
    c.outputs.push(o);
  }
}

function handleEvent(m) {
  if (m.type === 'status') {
    setKernel(m.state);
    if (m.state === 'restarting') {
      for (const c of state.cells) if (c.running) { c.running = false; c.finishedAt = Date.now(); c.runStatus = 'stopped'; updateCell(c); }
    }
    return;
  }
  const c = state.cells.find((x) => x.id === m.cell);
  if (!c) return;
  if (m.type === 'count') c.count = m.count;
  else if (m.type === 'output') addOutput(c, m.output);
  else if (m.type === 'clear') { if (m.wait) c.clearPending = true; else c.outputs = []; }
  else if (m.type === 'done') {
    c.running = false;
    c.finishedAt = Date.now();
    const err = c.outputs.find((o) => o.output_type === 'error');
    c.runStatus = m.status === 'aborted' ? 'skipped' : err ? (err.ename === 'KeyboardInterrupt' ? 'stopped' : 'error') : 'ok';
    markDirty();
  }
  updateCell(c);
}

function connectEvents() {
  const es = new EventSource('/api/events');
  es.onmessage = (ev) => handleEvent(JSON.parse(ev.data));
  es.onerror = () => setKernel('disconnected');
}

function setKernel(s) {
  const k = $('#kernel');
  k.dataset.state = s;
  $('b', k).textContent = s;
}

/* ---------------- Outputs ---------------- */

const ANSI = /\x1b\[[0-9;?]*[ -/]*[@-~]/g;
const joinText = (v) => (Array.isArray(v) ? v.join('') : v || '');

function preEl(text, cls) {
  const p = document.createElement('pre');
  p.className = cls;
  p.textContent = text;
  return p;
}

function imgEl(src) {
  const i = document.createElement('img');
  i.src = src;
  return i;
}

function richEl(d) {
  if (d['image/png']) return imgEl('data:image/png;base64,' + joinText(d['image/png']).trim());
  if (d['image/jpeg']) return imgEl('data:image/jpeg;base64,' + joinText(d['image/jpeg']).trim());
  if (d['image/svg+xml']) return imgEl('data:image/svg+xml;charset=utf-8,' + encodeURIComponent(joinText(d['image/svg+xml'])));
  if (d['text/html']) {
    const div = document.createElement('div');
    div.className = 'html';
    div.innerHTML = joinText(d['text/html']);
    return div;
  }
  return preEl(joinText(d['text/plain'] || d['text/markdown']), 'result');
}

const pad = (n) => String(n).padStart(2, '0');
const clock = (t) => { const d = new Date(t); return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`; };
function elapsedText(ms) {
  const s = Math.floor(ms / 1000);
  return s >= 3600 ? `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}` : `${pad(Math.floor(s / 60))}:${pad(s % 60)}`;
}
function durationText(ms) {
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(1)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${pad(Math.floor(s % 60))}s`;
  return `${Math.floor(s / 3600)}h ${pad(Math.floor(s / 60) % 60)}m`;
}

function statusStrip(c) {
  const div = document.createElement('div');
  div.className = `run-status ${c.runStatus || 'ok'}`;
  const took = c.finishedAt ? durationText(c.finishedAt - c.startedAt) : '';
  const states = {
    running: [`<span class="spinner"></span>`, 'Running', `started ${clock(c.startedAt)}`],
    ok: [icon('check'), `Done in ${took}`, `finished ${clock(c.finishedAt || c.startedAt)}`],
    error: [icon('alert'), `Failed after ${took}`, `at ${clock(c.finishedAt || c.startedAt)}`],
    stopped: [icon('stop'), `Stopped after ${took}`, `at ${clock(c.finishedAt || c.startedAt)}`],
    skipped: [icon('alert'), 'Skipped', 'an earlier cell failed'],
  };
  const [ic, label, when] = states[c.runStatus] || states.ok;
  div.innerHTML = `${ic}<b>${label}</b><span class="when">${when}</span>`
    + (c.running ? `<span class="elapsed">${elapsedText(Date.now() - c.startedAt)}</span>`
      + `<button type="button" class="stop-btn" title="Stop this block">${icon('stop')}Stop</button><span class="loading-line"></span>` : '');
  return div;
}

function renderOutputs(c, box) {
  box.innerHTML = '';
  if (c.startedAt) box.appendChild(statusStrip(c));
  for (const o of c.outputs) {
    if (o.output_type === 'stream') {
      box.appendChild(preEl(joinText(o.text).replace(ANSI, ''), o.name === 'stderr' ? 'stderr' : 'stdout'));
    } else if (o.output_type === 'error') {
      const tb = o.traceback && o.traceback.length ? o.traceback.join('\n') : `${o.ename}: ${o.evalue}`;
      box.appendChild(preEl(tb.replace(ANSI, ''), 'error'));
    } else if (o.data) {
      box.appendChild(richEl(o.data));
    }
  }
  box.hidden = !c.outputs.length && !c.startedAt;
  box.scrollTop = box.scrollHeight;
}

/* ---------------- Machine panel ---------------- */

const fmtGB = (b) => (b == null ? '–' : (b / 1024 ** 3).toFixed(1) + ' GB');
const level = (p) => (p >= 90 ? ' high' : p >= 70 ? ' warn' : '');

function meter(label, pct, detail, ic) {
  const p = Math.max(0, Math.min(100, pct || 0));
  return `<div class="meter"><div class="label"><span>${ic ? icon(ic) : ''}${label}</span><span>${detail}</span></div>`
    + `<div class="track"><div class="fill${level(p)}" style="width:${p}%"></div></div></div>`;
}

function renderUsage(u) {
  let html = meter('CPU', u.cpu_total, `${u.cpu_total.toFixed(0)}% · ${u.cpu.length} threads`, 'cpu');
  html += '<div class="cores">' + u.cpu.map((p) => `<div class="core" title="${p.toFixed(0)}%"><div style="height:${p}%"></div></div>`).join('') + '</div>';
  html += meter('Memory', (u.mem_used / u.mem_total) * 100, `${fmtGB(u.mem_used)} / ${fmtGB(u.mem_total)}`, 'memory');
  for (const g of u.gpus) {
    const memText = g.mem_total ? ` · ${fmtGB(g.mem_used)} / ${fmtGB(g.mem_total)}` : g.mem_used ? ` · ${fmtGB(g.mem_used)} in use` : '';
    html += g.util == null
      ? `<div class="kv"><span>${icon('gpu')}GPU · ${g.name}</span><span>usage not available</span></div>`
      : meter(`GPU · ${g.name}`, g.util, `${g.util.toFixed(0)}%${memText}`, 'gpu');
  }
  html += meter('Disk', (u.disk_used / u.disk_total) * 100, `${fmtGB(u.disk_total - u.disk_used)} free`, 'disk');
  html += `<div class="kv"><span>${icon('python')}Python process memory</span><span>${fmtGB(u.kernel_mem)}</span></div>`;
  const s = u.sizes || {};
  html += `<div class="kv"><span>${icon('folder')}Capsule folder</span><span>${fmtGB((s.runtime || 0) + (s.workspace || 0))}</span></div>`;
  $('#usage').innerHTML = html;
}

async function pollUsage() {
  try { renderUsage(await api('/api/system/live')); } catch (e) { /* server busy or stopped */ }
  setTimeout(pollUsage, 2000);
}

async function loadSpec(refresh) {
  $('#spec').textContent = 'Detecting…';
  try {
    const s = await api('/api/system/spec' + (refresh ? '?refresh=1' : ''));
    const dl = $('#machine');
    dl.innerHTML = '';
    const rowIcons = { OS: 'monitor', CPU: 'cpu', Memory: 'memory', GPU: 'gpu', 'Free disk': 'disk', Python: 'python', PyTorch: 'sparkles', 'Best device': 'activity', Packages: 'list' };
    for (const [k, v] of s.rows) {
      const dt = document.createElement('dt'); dt.innerHTML = icon(rowIcons[k] || 'dot'); dt.append(k);
      const dd = document.createElement('dd'); dd.textContent = v;
      dl.append(dt, dd);
    }
    $('#spec').textContent = s.text;
  } catch (e) {
    $('#spec').textContent = 'Could not read the machine details: ' + e.message;
  }
}

async function copySpec() {
  const text = $('#spec').textContent;
  try {
    await navigator.clipboard.writeText(text);
  } catch (e) {
    const r = document.createRange();
    r.selectNodeContents($('#spec'));
    const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
    document.execCommand('copy');
    sel.removeAllRanges();
  }
  const btn = $('#copy-spec');
  btn.innerHTML = icon('check') + 'Copied';
  setTimeout(() => { btn.innerHTML = icon('copy') + 'Copy'; }, 1500);
}

/* ---------------- Wiring ---------------- */

$('#nb-toggle').addEventListener('click', () => ($('#nb-menu').hidden ? openMenu() : closeMenu()));
document.addEventListener('mousedown', (e) => { if (!e.target.closest('#nb-dropdown')) closeMenu(); });
$('#nb-dropdown').addEventListener('keydown', (e) => {
  const items = [...document.querySelectorAll('#nb-menu .dd-item')];
  const i = items.indexOf(document.activeElement);
  if (e.key === 'Escape') { closeMenu(); $('#nb-toggle').focus(); }
  else if (e.key === 'ArrowDown') { e.preventDefault(); if ($('#nb-menu').hidden) openMenu(); else (items[i + 1] || items[0]).focus(); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); (items[i - 1] || items[items.length - 1]).focus(); }
});
$('#nb-new').addEventListener('click', createNotebook);
$('#run-all').addEventListener('click', runAll);
$('#interrupt').addEventListener('click', () => post('/api/interrupt'));
$('#restart').addEventListener('click', async () => {
  const yes = await dialog({ title: 'Restart Python?', message: 'All variables in memory will be cleared. Your code and saved outputs stay.', okText: 'Restart', danger: true });
  if (yes) post('/api/restart');
});
$('#add-cell').addEventListener('click', () => {
  const n = newCell();
  state.cells.push(n);
  $('#cells').appendChild(cellElement(n));
  focusCell(n);
  markDirty();
});
$('#copy-spec').addEventListener('click', copySpec);
$('#refresh-spec').addEventListener('click', () => loadSpec(true));

document.addEventListener('keydown', (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 's') { e.preventDefault(); save(); }
});
window.addEventListener('beforeunload', () => {
  if (!state.dirty || !state.path) return;
  fetch('/api/notebook?path=' + encodeURIComponent(state.path), {
    method: 'POST', keepalive: true, body: JSON.stringify(toIpynb()),
    headers: { 'Content-Type': 'application/json', 'X-Capsule': '1' },
  });
});

// Tick the running timers once a second without re-drawing the outputs.
setInterval(() => {
  let any = false;
  for (const c of state.cells) {
    if (!c.running || !c.startedAt) continue;
    any = true;
    const el = elementOf(c);
    const t = el && $('.run-status .elapsed', el);
    if (t) t.textContent = elapsedText(Date.now() - c.startedAt);
  }
  if (any) scheduleBlocks();
}, 1000);

applyIcons();
connectEvents();
loadList();
loadSpec(false);
pollUsage();

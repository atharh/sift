const state = {
  view: 'candidates',
  filter: '',
  candidates: null,
  docs: {},
  archiveQuery: '',
  archiveRepo: '',
  archiveAgent: '',
  archiveData: null,
  archiveSyncing: false,
  selectedTranscript: null,
  pendingAction: null,
};

const app = document.getElementById('app');
const statusRegion = document.getElementById('status-region');
const tickDialog = document.getElementById('tick-dialog');
const rejectDialog = document.getElementById('reject-dialog');

// Fallback light-dismiss for browsers without native `closedby` (e.g. Safari)
if (!('closedBy' in HTMLDialogElement.prototype)) {
  const outside = (e, dialog) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dialog.addEventListener('pointerdown', (e) => { pressedOutside = outside(e, dialog); });
    dialog.addEventListener('pointerup', (e) => {
      if (pressedOutside && outside(e, dialog)) dialog.close('');
    });
  }
}

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'class') node.className = v;
    else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, String(v));
  }
  for (const child of children) {
    if (child === null || child === undefined) continue;
    node.append(typeof child === 'string' ? document.createTextNode(child) : child);
  }
  return node;
}

let toastTimer = null;
function announce(message, isError = false) {
  statusRegion.replaceChildren(el('div', { class: 'toast' + (isError ? ' is-error' : '') }, message));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => statusRegion.replaceChildren(), 5000);
}

async function api(path, options = {}) {
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok) throw new Error(data.message || data.error || `HTTP ${res.status}`);
  return data;
}

async function refreshOverview() {
  const data = await api('/api/overview');
  document.getElementById('badge-candidates').textContent = String(data.counts.open_candidates);
  document.getElementById('badge-archive').textContent = String(data.counts.transcripts);
  document.getElementById('brand-meta').textContent = data.state_dir;
  const host = document.getElementById('health-banner');
  const items = [...(data.digest_warnings || [])];
  if (data.digest_stale) items.push('digest.md is older than 24 hours');
  if (items.length) {
    host.replaceChildren(
      el('div', { class: 'warn-banner' }, el('strong', {}, 'Run warning: '), items.join(' · ')),
    );
  } else {
    host.replaceChildren();
  }
}

async function performCandidateAction(key, action, note = '') {
  try {
    const res = await api('/api/candidates/action', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key, action, note }),
    });
    announce(res.message || 'Updated');
    await Promise.all([loadCandidates(), refreshOverview()]);
  } catch (err) {
    announce(err.message, true);
  }
}

tickDialog.addEventListener('close', () => {
  const choice = tickDialog.returnValue;
  tickDialog.returnValue = '';
  const pending = state.pendingAction;
  state.pendingAction = null;
  if (choice === 'confirm' && pending) {
    const note = document.getElementById('tick-note').value;
    performCandidateAction(pending.key, 'tick', note);
  }
});

rejectDialog.addEventListener('close', () => {
  const choice = rejectDialog.returnValue;
  rejectDialog.returnValue = '';
  const pending = state.pendingAction;
  state.pendingAction = null;
  if (choice === 'confirm' && pending) {
    performCandidateAction(pending.key, 'reject');
  }
});

function openTickDialog(item) {
  state.pendingAction = item;
  document.getElementById('tick-dialog-title').textContent = item.is_declined
    ? 'Bring back declined candidate'
    : 'Mark candidate as implemented';
  document.getElementById('tick-dialog-desc').textContent = item.title;
  const input = document.getElementById('tick-note');
  input.value = '';
  input.closest('.field').hidden = item.is_declined;
  tickDialog.showModal();
}

function openRejectDialog(item) {
  state.pendingAction = item;
  document.getElementById('reject-dialog-desc').textContent =
    `Delete "${item.title}" from skill-candidates.md? sift will not propose it again.`;
  rejectDialog.showModal();
}

function renderInlineMarkdown(text) {
  const frag = document.createDocumentFragment();
  const parts = text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g);
  for (const part of parts) {
    if (part.startsWith('`') && part.endsWith('`') && part.length >= 2) {
      frag.append(el('code', {}, part.slice(1, -1)));
    } else if (part.startsWith('**') && part.endsWith('**') && part.length >= 4) {
      frag.append(el('strong', {}, part.slice(2, -2)));
    } else if (part) {
      frag.append(document.createTextNode(part));
    }
  }
  return frag;
}

function renderMarkdownBox(markdown) {
  const box = el('div', { class: 'doc-box' });
  let ul = null;
  const flushList = () => { if (ul) { box.append(ul); ul = null; } };
  for (const line of markdown.split('\n')) {
    if (line.startsWith('# ')) {
      flushList();
      box.append(el('p', { class: 'subtitle' }, line.slice(2)));
    } else if (line.startsWith('## ')) {
      flushList();
      box.append(el('h2', {}, line.slice(3)));
    } else if (line.startsWith('### ')) {
      flushList();
      box.append(el('h3', {}, line.slice(4)));
    } else if (/^\s*- /.test(line)) {
      if (!ul) ul = el('ul');
      const content = line.replace(/^\s*- /, '');
      const li = el('li', { style: line.startsWith('  ') ? 'margin-left: 1.25rem; list-style: circle;' : null });
      li.append(renderInlineMarkdown(content));
      ul.append(li);
    } else if (line.trim()) {
      flushList();
      const p = el('p');
      p.append(renderInlineMarkdown(line));
      box.append(p);
    } else {
      flushList();
    }
  }
  flushList();
  return box;
}

function renderCandidateSections(container) {
  const data = state.candidates;
  container.replaceChildren();
  const q = state.filter.trim().toLowerCase();
  let shownSections = 0;

  for (const sec of data.sections) {
    const items = q
      ? sec.items.filter((it) => `${it.title} ${it.details.join(' ')} ${sec.name}`.toLowerCase().includes(q))
      : sec.items;
    if (!items.length) continue;
    shownSections += 1;

    container.append(el('h2', {}, sec.name, el('span', { class: 'badge' }, String(items.length))));
    const list = el('ul', { class: 'card-list', role: 'list' });

    for (const item of items) {
      const actions = el('div', { class: 'actions' });
      if (item.is_declined) {
        actions.append(
          el('button', {
            type: 'button',
            class: 'btn btn-ok',
            'aria-label': `Bring back: ${item.title}`,
            onclick: () => openTickDialog(item),
          }, 'Bring back'),
          el('button', {
            type: 'button',
            class: 'btn btn-danger',
            'aria-label': `Delete declined: ${item.title}`,
            onclick: () => openRejectDialog(item),
          }, 'Delete'),
        );
      } else {
        if (item.suggested_skill) {
          actions.append(
            el('button', {
              type: 'button',
              class: 'btn btn-ok',
              'aria-label': `Confirm covered by ${item.suggested_skill}: ${item.title}`,
              onclick: () => performCandidateAction(item.key, 'tick'),
            }, `Confirm (${item.suggested_skill})`),
            el('button', {
              type: 'button',
              class: 'btn',
              'aria-label': `Dismiss suggestion ${item.suggested_skill}: ${item.title}`,
              onclick: () => performCandidateAction(item.key, 'dismiss_suggestion'),
            }, 'Dismiss'),
          );
        } else if (!item.ticked) {
          actions.append(
            el('button', {
              type: 'button',
              class: 'btn btn-ok',
              'aria-label': `Mark done: ${item.title}`,
              onclick: () => openTickDialog(item),
            }, 'Mark done'),
          );
        }
        actions.append(
          el('button', {
            type: 'button',
            class: 'btn btn-danger',
            'aria-label': `Reject: ${item.title}`,
            onclick: () => openRejectDialog(item),
          }, 'Reject'),
        );
      }

      const pills = el('div', { class: 'pill-row' });
      if (item.date) pills.append(el('span', { class: 'pill' }, item.date));
      if (item.is_divergence) pills.append(el('span', { class: 'pill pill-warn' }, 'divergence'));
      if (item.ticked) pills.append(el('span', { class: 'pill pill-ok' }, 'ticked (removes next run)'));
      if (item.suggested_skill) pills.append(el('span', { class: 'pill pill-warn' }, `suggested: ${item.suggested_skill}`));
      if (item.note) pills.append(el('span', { class: 'pill' }, item.note));

      const meta = el('div', { class: 'card-meta' },
        ...item.details.map((d) => el('div', {}, renderInlineMarkdown(d))),
      );

      list.append(el('li', { class: 'card' + (item.ticked ? ' is-ticked' : '') },
        el('div', { class: 'card-top' },
          el('p', { class: 'card-title' }, item.title),
          actions,
        ),
        pills,
        item.details.length ? meta : null,
      ));
    }
    container.append(list);
  }

  if (!shownSections) {
    container.append(el('div', { class: 'empty' }, q ? 'No candidates match that filter.' : 'No open skill candidates.'));
  }
}

function renderCandidates() {
  const data = state.candidates;
  app.replaceChildren();
  app.append(el('h1', { id: 'main-heading', tabindex: '-1' }, 'Skill candidates'));
  app.append(el('p', { class: 'subtitle' }, data.path));

  const sectionsHost = el('div', { id: 'cand-sections' });
  const toolbar = el('div', { class: 'toolbar' },
    el('div', { class: 'field' },
      el('label', { for: 'cand-filter' }, 'Filter candidates'),
      el('input', {
        id: 'cand-filter',
        type: 'search',
        value: state.filter,
        oninput: (e) => { state.filter = e.target.value; renderCandidateSections(sectionsHost); },
      }),
    ),
    el('button', { type: 'button', class: 'btn', onclick: () => loadCandidates() }, 'Refresh'),
  );
  app.append(toolbar, sectionsHost);
  renderCandidateSections(sectionsHost);
}

async function loadCandidates() {
  state.candidates = await api('/api/candidates');
  if (state.view === 'candidates') renderCandidates();
}

async function loadDoc(name, title, hintCmd) {
  const data = await api(`/api/doc/${name}`);
  state.docs[name] = data;
  if (state.view !== name) return;
  app.replaceChildren();
  app.append(el('h1', { id: 'main-heading', tabindex: '-1' }, title));
  app.append(el('p', { class: 'subtitle' }, data.exists ? `${data.path} · updated ${data.updated}` : data.path));
  if (!data.exists) {
    const empty = el('div', { class: 'empty' }, 'No report generated yet. Run ');
    empty.append(el('code', {}, hintCmd));
    app.append(empty);
    return;
  }
  app.append(renderMarkdownBox(data.content));
}

function renderArchive() {
  const data = state.archiveData;
  app.replaceChildren();
  app.append(el('h1', { id: 'main-heading', tabindex: '-1' }, 'Transcript archive'));
  app.append(el('p', { class: 'subtitle' }, `${data.total} matching sessions`));

  const repoSelect = el('select', {
    id: 'arch-repo',
    onchange: (e) => { state.archiveRepo = e.target.value; loadArchive(); },
  }, el('option', { value: '' }, 'All repos'), ...data.repos.map((r) => el('option', { value: r, selected: r === state.archiveRepo }, r)));

  const agentSelect = el('select', {
    id: 'arch-agent',
    onchange: (e) => { state.archiveAgent = e.target.value; loadArchive(); },
  }, el('option', { value: '' }, 'All agents'), ...data.agents.map((a) => el('option', { value: a, selected: a === state.archiveAgent }, a)));

  const form = el('form', {
    class: 'toolbar',
    onsubmit: (e) => { e.preventDefault(); state.archiveQuery = document.getElementById('arch-q').value; loadArchive(); },
  },
    el('div', { class: 'field' },
      el('label', { for: 'arch-q' }, 'Search text'),
      el('input', { id: 'arch-q', type: 'search', value: state.archiveQuery }),
    ),
    el('div', { class: 'field' }, el('label', { for: 'arch-repo' }, 'Repo'), repoSelect),
    el('div', { class: 'field' }, el('label', { for: 'arch-agent' }, 'Agent'), agentSelect),
    el('button', { type: 'submit', class: 'btn btn-primary' }, 'Search'),
    el('button', {
      type: 'button',
      class: 'btn',
      id: 'sync-archive-btn',
      disabled: state.archiveSyncing,
      onclick: () => syncArchive(),
    }, state.archiveSyncing ? 'Syncing…' : 'Sync archive'),
  );
  app.append(form);

  const list = el('ul', { class: 'card-list', role: 'list' });
  for (const item of data.results) {
    const isSelected = state.selectedTranscript && state.selectedTranscript.filename === item.filename;
    const btn = el('button', {
      type: 'button',
      class: 'session-btn',
      'data-filename': item.filename,
      'aria-pressed': isSelected ? 'true' : 'false',
      onclick: () => openTranscript(item.filename),
    },
      el('div', { style: 'font-weight: 600;' }, `${item.date} · ${item.repo}`),
      el('div', { class: 'pill-row' },
        el('span', { class: 'pill' }, item.agent),
        el('span', { class: 'pill' }, item.machine),
      ),
      ...item.snippets.map((s) => el('div', { class: 'snippet' }, s)),
    );
    list.append(el('li', {}, btn));
  }

  const reader = el('div', { class: 'reader', id: 'transcript-reader' });
  renderTranscriptReader(reader);

  app.append(el('div', { class: 'split' }, list.childElementCount ? list : el('div', { class: 'empty' }, 'No transcripts found.'), reader));
}

function renderTranscriptReader(reader) {
  reader.replaceChildren();
  if (state.selectedTranscript) {
    const t = state.selectedTranscript;
    const h = t.header;
    reader.append(
      el('h2', { style: 'margin-top: 0;' }, `${h.repo} (${h.started ? h.started.slice(0, 10) : ''})`),
      el('div', { class: 'pill-row', style: 'margin-bottom: 0.85rem;' },
        el('span', { class: 'pill' }, h.agent),
        el('span', { class: 'pill' }, h.repo_id),
        el('span', { class: 'pill' }, h.machine),
        el('span', { class: 'pill' }, h.session),
      ),
    );
    for (const line of t.body.split('\n')) {
      if (!line) continue;
      let cls = 't-line t-a';
      if (line.startsWith('U:')) cls = 't-line t-u';
      else if (line.startsWith('T:')) cls = 't-line t-t';
      else if (line.startsWith('E:')) cls = 't-line t-e';
      reader.append(el('div', { class: cls }, line));
    }
  } else {
    reader.append(el('p', { class: 'subtitle', style: 'margin: 0;' }, 'Select a session to read its archived transcript.'));
  }
}

async function syncArchive() {
  if (state.archiveSyncing) return;
  state.archiveSyncing = true;
  if (state.view === 'archive') renderArchive();
  try {
    const res = await api('/api/archive/sync', { method: 'POST' });
    announce(res.message || 'Synced archive');
  } catch (err) {
    announce(err.message, true);
  } finally {
    state.archiveSyncing = false;
    await Promise.all([loadArchive(), refreshOverview()]).catch(() => {});
  }
}

async function loadArchive() {
  const qs = new URLSearchParams();
  if (state.archiveQuery) qs.set('q', state.archiveQuery);
  if (state.archiveRepo) qs.set('repo', state.archiveRepo);
  if (state.archiveAgent) qs.set('agent', state.archiveAgent);
  state.archiveData = await api(`/api/transcripts?${qs.toString()}`);
  if (state.view === 'archive') renderArchive();
}

async function openTranscript(filename) {
  state.selectedTranscript = await api(`/api/transcripts/${encodeURIComponent(filename)}`);
  if (state.view !== 'archive') return;
  for (const btn of document.querySelectorAll('.session-btn[data-filename]')) {
    btn.setAttribute('aria-pressed', btn.dataset.filename === filename ? 'true' : 'false');
  }
  const reader = document.getElementById('transcript-reader');
  if (reader) renderTranscriptReader(reader);
  else renderArchive();
}

const TITLES = {
  candidates: 'Candidates | sift',
  corrections: 'Corrections | sift',
  drift: 'Skill drift | sift',
  'unused-skills': 'Unused skills | sift',
  digest: 'Digest | sift',
  archive: 'Archive | sift',
};

async function switchView(view) {
  state.view = view;
  document.title = TITLES[view] || 'sift';
  for (const btn of document.querySelectorAll('#main-nav button')) {
    if (btn.dataset.view === view) btn.setAttribute('aria-current', 'page');
    else btn.removeAttribute('aria-current');
  }
  if (view === 'candidates') await loadCandidates();
  else if (view === 'corrections') await loadDoc('corrections', 'Corrections report', 'uv run sift run --no-archive --consumer corrections --since YYYY-MM-DD');
  else if (view === 'drift') await loadDoc('drift', 'Skill drift report', 'uv run sift run --no-archive --consumer drift --since YYYY-MM-DD');
  else if (view === 'unused-skills') await loadDoc('unused-skills', 'Unused skills', 'uv run sift run --no-archive --consumer unused-skills');
  else if (view === 'digest') await loadDoc('digest', 'Last run digest', 'uv run sift run --no-write');
  else if (view === 'archive') await loadArchive();
}

document.getElementById('main-nav').addEventListener('click', (e) => {
  const btn = e.target.closest('button[data-view]');
  if (btn) switchView(btn.dataset.view);
});

refreshOverview().catch(() => {});
switchView('candidates');

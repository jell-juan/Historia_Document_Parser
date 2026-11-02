/* Historia — front end. Talks only to the local backend, which talks only to Sarvam. */

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

const state = { result: null, filter: 'all', running: false };

/* ── health / status ─────────────────────────────────────── */

async function checkHealth() {
  const pill = $('#status');
  const text = $('#status-text');
  try {
    const r = await fetch('/api/health', { headers: keyHeaders() });
    const d = await r.json();
    if (d.key_configured) {
      pill.className = 'status status--live';
      text.textContent = 'Sarvam connected';
      $('#empty-note').textContent =
        `${d.corpus_size} public-domain sources in the corpus. Every step is a Sarvam call.`;
    } else {
      pill.className = 'status status--demo';
      text.textContent = 'demo mode — no key';
      $('#empty-note').textContent =
        'No API key configured, so the desk runs a canned demonstration. Set SARVAM_API_KEY on the server, or paste a key under "API key" in the form.';
      $('#key-box').open = true;
    }
  } catch {
    pill.className = 'status status--demo';
    text.textContent = 'offline — demo';
    $('#empty-note').textContent =
      'Backend not reachable, so this page is showing its canned demonstration. Start the server with: uvicorn app:app --reload';
  }
}

function keyHeaders() {
  const k = sessionStorage.getItem('sarvam_key') || '';
  return k ? { 'x-sarvam-key': k } : {};
}

/* ── pipeline stage rail ─────────────────────────────────── */

function resetStages() {
  $$('#stages li').forEach((li) => {
    li.className = '';
    li.querySelector('.stages__detail').textContent = '';
  });
}

function markStage(stage, status, detail) {
  const li = document.querySelector(`#stages li[data-stage="${stage}"]`);
  if (!li) return;
  li.className = status === 'start' ? 'is-running'
    : status === 'done' ? 'is-done'
    : status === 'error' ? 'is-error' : '';
  if (detail) li.querySelector('.stages__detail').textContent = detail;
}

/* ── run ─────────────────────────────────────────────────── */

async function run(event) {
  event.preventDefault();
  if (state.running) return;

  const keyInput = $('#api_key');
  if (keyInput && keyInput.value.trim()) {
    sessionStorage.setItem('sarvam_key', keyInput.value.trim());
  }

  const payload = {
    query: $('#query').value.trim(),
    user_text: $('#user_text').value,
    user_lang: $('#user_lang').value,
    output_lang: $('#output_lang').value,
  };
  if (!payload.query) return;

  state.running = true;
  $('#submit').disabled = true;
  $('#submit').textContent = 'Working…';
  resetStages();
  $('#empty').hidden = true;
  $('#output').hidden = true;

  try {
    const resp = await fetch('/api/research', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...keyHeaders() },
      body: JSON.stringify(payload),
    });
    if (!resp.ok || !resp.body) throw new Error(`server returned ${resp.status}`);

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const blocks = buffer.split('\n\n');
      buffer = blocks.pop() || '';
      for (const block of blocks) {
        const line = block.split('\n').find((l) => l.startsWith('data: '));
        if (!line) continue;
        try { handleEvent(JSON.parse(line.slice(6))); } catch { /* skip bad frame */ }
      }
    }
  } catch (err) {
    showError(`Could not reach the backend (${err.message}). Is uvicorn running?`);
    markStage('brief', 'error', 'aborted');
  } finally {
    state.running = false;
    $('#submit').disabled = false;
    $('#submit').textContent = 'Run the desk';
  }
}

function handleEvent(ev) {
  if (ev.type === 'stage') {
    markStage(ev.stage, ev.status, ev.detail || '');
  } else if (ev.type === 'log') {
    const li = document.querySelector('#stages li[data-stage="translate"]');
    if (li) li.querySelector('.stages__detail').textContent = ev.text;
  } else if (ev.type === 'error') {
    showError(ev.text);
  } else if (ev.type === 'final') {
    render(ev.result);
  }
}

function showError(message) {
  $('#empty').hidden = true;
  $('#output').hidden = false;
  const box = document.createElement('div');
  box.className = 'err';
  box.innerHTML = '<b>Run failed</b>';
  box.appendChild(document.createTextNode(message));
  const results = $('#results');
  const prior = results.querySelector('.err');
  if (prior) prior.remove();
  results.insertBefore(box, $('#output'));
}

/* ── render ──────────────────────────────────────────────── */

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

function render(result) {
  state.result = result;
  const prior = $('#results .err');
  if (prior) prior.remove();

  $('#output').hidden = false;
  $('#demo-badge').hidden = !result.demo;

  // answer
  $('#answer-text').textContent = result.answer || 'No answer was produced.';
  const tw = $('#answer-translated-wrap');
  if (result.answer_translated) {
    tw.hidden = false;
    $('#answer-translated').textContent = result.answer_translated;
    $('#translated-label').textContent = `Translated — ${result.output_lang}`;
  } else {
    tw.hidden = true;
  }

  const claims = result.claims || [];
  const quarantined = claims.filter((c) => c.quarantined).length;
  const contested = claims.filter((c) => c.tier === 'contested').length;
  const flagged = (result.findings || []).filter((f) => f.severity === 'flag').length;
  $('#answer-meta').innerHTML = [
    `${claims.length} claims`,
    `${contested} contested`,
    `${quarantined} quarantined`,
    `${flagged} translation flag${flagged === 1 ? '' : 's'}`,
    `${(result.translations || []).length} sources`,
  ].map((t) => `<span>${esc(t)}</span>`).join('');

  renderBrief(result.brief);
  renderLedger(claims);
  renderFindings(result.findings || [], result.overrule_audit);
  renderTranslations(result.translations || [], result.coverage_gap);

  $('#output').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderBrief(brief) {
  const card = $('#brief-card');
  if (!brief) { card.hidden = true; return; }
  card.hidden = false;
  const rows = [
    ['Topic', brief.topic],
    ['Period', brief.period],
    ['Source types', (brief.source_types || []).join(', ')],
    ['Key questions', (brief.key_questions || []).join(' · ')],
  ];
  $('#brief-grid').innerHTML = rows.map(([dt, dd]) => `
    <div class="brief-item">
      <dt>${esc(dt)}</dt>
      <dd>${esc(dd || '—')}</dd>
    </div>`).join('');

  const trap = $('#trap');
  if (brief.trap) {
    trap.hidden = false;
    trap.innerHTML = '<b>Distortion risk named at intake</b>';
    trap.appendChild(document.createTextNode(brief.trap));
  } else {
    trap.hidden = true;
  }
}

const TIER_LABEL = {
  attested: 'Attested', contested: 'Contested',
  scarce: 'Scarce', unsupported: 'Unsupported',
};

function renderLedger(claims) {
  const host = $('#ledger');
  if (!claims.length) {
    host.innerHTML = '<p class="claim__basis">The Administrator returned no claims.</p>';
    return;
  }
  host.innerHTML = claims.map((c) => {
    const tier = (c.tier || 'unsupported').toLowerCase();
    return `
      <div class="claim ${c.quarantined ? 'is-quarantined' : ''}" data-tier="${esc(tier)}">
        <div>
          <p class="claim__text">${esc(c.claim)}</p>
          <p class="claim__basis">${esc(c.basis)}</p>
        </div>
        <span class="chip chip--${esc(tier)}">${esc(TIER_LABEL[tier] || tier)}</span>
      </div>`;
  }).join('');
  applyFilter();
}

function renderFindings(findings, audit) {
  const host = $('#findings');
  if (!findings.length) {
    host.innerHTML = '<p class="claim__basis">No translation findings were returned.</p>';
  } else {
    host.innerHTML = findings.map((f, i) => {
      const flagged = f.severity === 'flag';
      return `
        <div class="finding ${flagged ? 'finding--flag' : ''}">
          <div class="finding__head">
            <span class="finding__id">Finding ${String(i + 1).padStart(2, '0')} · ${esc(f.source_id || 'source')}</span>
            <span class="chip chip--${flagged ? 'scarce' : 'attested'}">${flagged ? 'flagged' : 'pass'}</span>
          </div>
          <h4 class="finding__title">${flagged ? 'Translation flagged' : 'Approved without change'}</h4>
          <p>${esc(f.issue || 'none')}</p>
          ${f.corrected_reading ? `<div class="corrected"><b>Corrected reading</b>${esc(f.corrected_reading)}</div>` : ''}
        </div>`;
    }).join('');
  }

  const box = $('#audit');
  if (audit && (audit.note || typeof audit.consensus_used_to_dismiss === 'boolean')) {
    box.hidden = false;
    const verdict = audit.consensus_used_to_dismiss
      ? 'Consensus was used to dismiss a claim — review this run.'
      : 'Rule 1 held: no claim was dismissed on consensus alone.';
    box.innerHTML = `<b>Overrule audit</b>${esc(verdict)}${audit.note ? ' ' + esc(audit.note) : ''}`;
  } else {
    box.hidden = true;
  }
}

function renderTranslations(items, gap) {
  const host = $('#translations');
  if (!items.length) {
    host.innerHTML = '<p class="claim__basis">No fragments were translated.</p>';
  } else {
    host.innerHTML = items.map((t, i) => `
      <div class="src ${i === 0 ? 'is-open' : ''}">
        <div class="src__head">
          <p class="src__title">${esc(t.title)}</p>
          <span class="chip chip--${t.transmission === 'transmitted-by-opponents' ? 'scarce' : 'attested'}">${esc(t.transmission || 'source')}</span>
        </div>
        <p class="src__meta">${esc(t.language)} · ${esc(t.date || 'date unstated')} · ${esc(t.tradition || '')}</p>
        <div class="src__body">
          <p class="src__orig">${esc(t.original)}</p>
          <div class="src__tr">
            <span class="src__label">sarvam-translate:v1 · ${esc(t.language)} → ${esc(t.target || 'en-IN')}</span>
            ${esc(t.translation)}
          </div>
          ${t.second_translation ? `
            <div class="src__tr src__tr--alt">
              <span class="src__label">cross-check · ${esc(t.language)} → ${esc(t.second_target)}</span>
              ${esc(t.second_translation)}
            </div>` : ''}
          ${t.notes ? `<p class="src__note">${esc(t.notes)}</p>` : ''}
        </div>
      </div>`).join('');

    $$('.src__head').forEach((head) => {
      head.addEventListener('click', () => head.parentElement.classList.toggle('is-open'));
    });
  }

  const g = $('#gap');
  if (gap) {
    g.hidden = false;
    g.innerHTML = '<b>Coverage gap, stated by the selector</b>';
    g.appendChild(document.createTextNode(gap));
  } else {
    g.hidden = true;
  }
}

/* ── filters ─────────────────────────────────────────────── */

function applyFilter() {
  $$('#ledger .claim').forEach((row) => {
    row.classList.toggle('is-hidden',
      state.filter !== 'all' && row.dataset.tier !== state.filter);
  });
}

$$('#filters button').forEach((btn) => {
  btn.addEventListener('click', () => {
    $$('#filters button').forEach((b) => b.setAttribute('aria-pressed', 'false'));
    btn.setAttribute('aria-pressed', 'true');
    state.filter = btn.dataset.filter;
    applyFilter();
  });
});

/* ── misc wiring ─────────────────────────────────────────── */

$('#form').addEventListener('submit', run);

$$('.example').forEach((btn) => {
  btn.addEventListener('click', () => {
    $('#query').value = btn.dataset.q;
    $('#query').focus();
  });
});

$('#method-btn').addEventListener('click', () => { $('#drawer').hidden = false; });
$('#drawer-close').addEventListener('click', () => { $('#drawer').hidden = true; });
$('#drawer').addEventListener('click', (e) => {
  if (e.target.id === 'drawer') $('#drawer').hidden = true;
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') $('#drawer').hidden = true;
});

const savedKey = sessionStorage.getItem('sarvam_key');
if (savedKey) $('#api_key').value = savedKey;

checkHealth();

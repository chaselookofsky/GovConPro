/* GovConPro single-page app: list, map and company detail. No build step. */
(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const BANDS = ['Under $1M', '$1-10M', '$10-50M', '$50-250M', '$250M-2B', '$2B+'];
  const TARGET_BANDS = BANDS.slice(0, 5);
  const FLAGS = {small: 'Small business', c8a: '8(a)', woman: 'Woman-owned', sdvosb: 'SDVOSB', veteran: 'Veteran-owned', hubzone: 'HUBZone', minority: 'Minority-owned'};
  const SHORT = {small: 'Small', c8a: '8(a)', woman: 'WOSB', sdvosb: 'SDVOSB', veteran: 'Veteran', hubzone: 'HUBZone', minority: 'Minority'};
  // One clearly different color per revenue range, light-to-strong as companies get bigger.
  const BAND_COLORS = {'Under $1M': '#9aa5b4', '$1-10M': '#2a9d8f', '$10-50M': '#2f6fdb', '$50-250M': '#7b4fc9', '$250M-2B': '#e08a1e', '$2B+': '#c0392b'};
  const BAND_SIZE = {'Under $1M': 10, '$1-10M': 12, '$10-50M': 14, '$50-250M': 16, '$250M-2B': 18, '$2B+': 20};
  const hiddenBands = new Set();
  const STATUS_COLORS = {uqp: '#7d6bb3', prospect: '#2a7de1', client: '#1f8a5b', former: '#c26a1b', archive: '#80868f'};
  const RADII = [5, 10, 25, 50, 100];
  const store = {
    get: (k, d = null) => { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
    set: (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
  };

  const saved = store.get('gcp_filters');
  const F = Object.assign({q: '', states: [], bands: [...TARGET_BANDS], flags: [], active: false, naics: '', sort: 'rev_latest', bbox: '',
    status: [], owner: '', radius: 0, city: '', zip: '', min: '', max: ''}, saved || {});
  F.status = (F.status || []).filter((x) => x !== 'none');  // "Not designated" is now just UQP
  F.bbox = '';
  let meta = null, rows = [], total = 0, offset = 0, map = null, cluster = null, lastListHash = '#/list';
  // What the list view is showing: every company, the banker's own book, or one custom list.
  let mode = {kind: 'all'};
  let mineStatus = '';           // status chip on the "Mine" page
  let bankers = [];              // active bankers
  let me = store.get('gcp_banker'); // {id, name} of the banker using this device
  let here = store.get('gcp_here'); // {lat, lon, acc, at} last known location of this device
  let hereLayer = null, radiusLayer = null;
  const STATUS = () => Object.fromEntries((meta?.statuses || []).map((x) => [x.key, x]));
  const statusLabel = (k) => STATUS()[k]?.label || '';

  const money = (v) => {
    const a = Math.abs(v || 0), sign = v < 0 ? '−' : '';
    if (a >= 1e9) return `${sign}$${(a / 1e9).toFixed(a >= 1e10 ? 1 : 2)}B`;
    if (a >= 1e6) return `${sign}$${(a / 1e6).toFixed(a >= 1e8 ? 0 : 1)}M`;
    if (a >= 1e3) return `${sign}$${Math.round(a / 1e3)}K`;
    return `${sign}$${Math.round(a)}`;
  };
  const title = (s) => String(s || '').toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase())
    .replace(/\b(Llc|Inc|Lp|Llp|Pllc|Usa|Us|Jv|Ii|Iii|Iv|Dba|Pc|Ltd|Co)\b/g, (m) => m.toUpperCase().replace('LTD', 'Ltd').replace('CO', 'Co'));
  const saveF = () => store.set('gcp_filters', {...F, bbox: ''});
  // "5M", "1.5b", "250k", "$5,000,000" → number; '' or junk → null.
  function parseMoney(v) {
    const m = String(v ?? '').trim().toLowerCase().replace(/[$,\s]/g, '').match(/^(\d+(?:\.\d+)?)([kmb])?$/);
    return m ? Math.round(parseFloat(m[1]) * ({k: 1e3, m: 1e6, b: 1e9}[m[2]] || 1)) : null;
  }
  const miles = (m) => m == null ? '' : m < 10 ? `${m.toFixed(1)} mi` : `${Math.round(m)} mi`;
  // Straight-line miles between two points (haversine).
  const distance = (a, b, c, d) => {
    const r = Math.PI / 180, x = Math.sin(((c - a) * r) / 2) ** 2 + Math.cos(a * r) * Math.cos(c * r) * Math.sin(((d - b) * r) / 2) ** 2;
    return 3958.8 * 2 * Math.asin(Math.sqrt(x));
  };
  const statusTag = (k, owner) => k ? `<span class="tag st" style="--c:${STATUS_COLORS[k]}">${esc(statusLabel(k))}${owner ? ` · ${esc(owner)}` : ''}</span>` : '';
  function toast(msg) {
    const t = document.createElement('div'); t.className = 'toast'; t.textContent = msg; document.body.appendChild(t);
    setTimeout(() => t.classList.add('out'), 2200); setTimeout(() => t.remove(), 2700);
  }

  async function api(path, opts = {}) {
    opts.headers = Object.assign({}, opts.headers || {}, me ? {'X-Banker': String(me.id)} : {});
    if (opts.json !== undefined) { opts.body = JSON.stringify(opts.json); opts.headers['Content-Type'] = 'application/json'; delete opts.json; }
    const r = await fetch(path, opts);
    if (r.status === 401) { location.href = '/'; throw new Error('auth'); }
    if (!r.ok) { const e = await r.json().catch(() => ({})); throw new Error(e.detail || e.error || r.statusText); }
    return r.json();
  }
  const params = (extra = {}) => {
    const p = new URLSearchParams();
    if (F.q) p.set('q', F.q);
    if (F.states.length) p.set('states', F.states.join(','));
    if (F.bands.length && F.bands.length < BANDS.length) p.set('bands', F.bands.join('|'));
    if (F.flags.length) p.set('flags', F.flags.join(','));
    if (F.active) p.set('active', '1');
    if (F.naics) p.set('naics', F.naics);
    if (F.city) p.set('city', F.city);
    if (F.zip) p.set('zip', F.zip);
    if (parseMoney(F.min) != null) p.set('min', parseMoney(F.min));
    if (parseMoney(F.max) != null) p.set('max', parseMoney(F.max));
    if (F.bbox) p.set('bbox', F.bbox);
    if (F.status.length) p.set('status', F.status.join(','));
    if (F.owner) p.set('owner', F.owner);
    if (here) p.set('near', `${here.lat.toFixed(5)},${here.lon.toFixed(5)}`);
    if (here && F.radius) p.set('radius', F.radius);
    p.set('sort', F.sort === 'distance' && !here ? 'rev_latest' : F.sort);
    for (const [k, v] of Object.entries(extra)) p.set(k, v);
    return p.toString();
  };
  // The list view's query: in "Mine" and custom-list views only search, sort and location apply,
  // so a banker always sees their whole book or the whole list.
  const listParams = (extra = {}) => {
    if (mode.kind === 'all') return params(extra);
    const p = new URLSearchParams();
    if (F.q) p.set('q', F.q);
    if (here) p.set('near', `${here.lat.toFixed(5)},${here.lon.toFixed(5)}`);
    p.set('sort', F.sort === 'distance' && !here ? 'rev_latest' : F.sort);
    if (mode.kind === 'mine') { p.set('owner', 'me'); p.set('status', mineStatus || 'uqp,prospect,client,former'); }
    if (mode.kind === 'list') p.set('list', mode.id);
    for (const [k, v] of Object.entries(extra)) p.set(k, v);
    return p.toString();
  };

  /* ---------- filters ---------- */
  function chipRow(el, items, selected, labelFn = (x) => x) {
    el.innerHTML = items.map((x) => `<button type="button" class="chip ${selected.includes(x) ? 'on' : ''}" data-v="${esc(x)}">${esc(labelFn(x))}</button>`).join('');
    el.onclick = (e) => { const b = e.target.closest('.chip'); if (b) b.classList.toggle('on'); };
  }
  // States grouped by region, each with a button that selects or clears the whole region.
  const REGIONS = [['Capital region', ['DC', 'MD', 'VA']], ['Northeast', ['ME', 'NH', 'VT', 'MA', 'RI', 'CT', 'NY', 'NJ', 'PA', 'DE']],
    ['Southeast', ['WV', 'NC', 'SC', 'GA', 'FL']], ['Gulf South', ['AL', 'MS', 'LA', 'TX']]];
  function stateChipsHTML(selected) {
    const have = meta?.states || [];
    const groups = REGIONS.map(([n, sts]) => [n, sts.filter((x) => have.includes(x))]).filter(([, sts]) => sts.length);
    const extra = have.filter((x) => !REGIONS.some(([, sts]) => sts.includes(x)));
    if (extra.length) groups.push(['Other', extra]);
    if (groups.length === 1) return groups[0][1].map((x) => `<button type="button" class="chip ${selected.includes(x) ? 'on' : ''}" data-v="${x}">${x}</button>`).join('');
    return groups.map(([n, sts]) => `<div class="region"><button type="button" class="region-btn" data-states="${sts.join(',')}">${esc(n)}</button>
      ${sts.map((x) => `<button type="button" class="chip ${selected.includes(x) ? 'on' : ''}" data-v="${x}">${x}</button>`).join('')}</div>`).join('');
  }
  function bindStateChips(el, after) {
    el.onclick = (e) => {
      const r = e.target.closest('.region-btn');
      if (r) {
        const chips = r.dataset.states.split(',').map((x) => el.querySelector(`.chip[data-v="${x}"]`));
        const allOn = chips.every((c) => c.classList.contains('on'));
        chips.forEach((c) => c.classList.toggle('on', !allOn));
      } else {
        const b = e.target.closest('.chip'); if (!b) return;
        b.classList.toggle('on');
      }
      if (after) after();
    };
  }
  const picked = (el) => [...el.querySelectorAll('.chip.on')].map((b) => b.dataset.v);
  function ownerOptions(selected, {any = true} = {}) {
    return (any ? `<option value="">Anyone</option><option value="me">${me ? `Me (${esc(me.name)})` : 'Me'}</option><option value="none">No owner</option>` : '') +
      bankers.map((b) => `<option value="${b.id}">${esc(b.name)}</option>`).join('');
  }
  function openFilters() {
    chipRow($('#statusChips'), (meta?.statuses || []).map((x) => x.key), F.status, statusLabel);
    $('#cityIn').value = F.city; $('#zipIn').value = F.zip; $('#minIn').value = F.min; $('#maxIn').value = F.max;
    $('#ownerSel').innerHTML = ownerOptions(F.owner);
    $('#ownerSel').value = F.owner;
    const rc = $('#radiusChips');
    rc.innerHTML = [0, ...RADII].map((r) => `<button type="button" class="chip ${F.radius === r ? 'on' : ''}" data-v="${r}">${r ? `${r} mi` : 'Any'}</button>`).join('');
    rc.onclick = async (e) => {
      const b = e.target.closest('.chip'); if (!b) return;
      if (+b.dataset.v && !here && !(await locate())) return;
      rc.querySelectorAll('.chip').forEach((x) => x.classList.toggle('on', x === b));
      radiusHint();
    };
    radiusHint();
    $('#stateChips').innerHTML = stateChipsHTML(F.states);
    bindStateChips($('#stateChips'));
    chipRow($('#bandChips'), BANDS, F.bands);
    chipRow($('#flagChips'), Object.keys(FLAGS), F.flags, (k) => FLAGS[k]);
    $('#active').checked = F.active;
    $('#naics').value = F.naics;
    $('#filters').hidden = false;
  }
  function radiusHint() {
    $('#radiusHint').textContent = here ? `From your location (updated ${new Date(here.at).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'})}).`
      : 'Picking a distance asks your browser for your location.';
  }
  function filterCount() {
    const n = F.states.length + F.flags.length + (F.active ? 1 : 0) + (F.naics ? 1 : 0) +
      (F.bands.join() === TARGET_BANDS.join() ? 0 : 1) + (F.status.length ? 1 : 0) + (F.city ? 1 : 0) + (F.zip ? 1 : 0) +
      (parseMoney(F.min) != null || parseMoney(F.max) != null ? 1 : 0) + (F.owner ? 1 : 0) + (F.radius && here ? 1 : 0);
    $('#filterCount').textContent = n || '';
  }
  $('#filterBtn').onclick = openFilters;
  $('#closeFilters').onclick = () => { $('#filters').hidden = true; };
  $('#filters').onclick = (e) => { if (e.target.id === 'filters') $('#filters').hidden = true; };
  $('#resetFilters').onclick = () => { Object.assign(F, {states: [], bands: [...TARGET_BANDS], flags: [], active: false, naics: '', status: [], owner: '', radius: 0, city: '', zip: '', min: '', max: ''}); openFilters(); };
  $('#applyFilters').onclick = () => {
    F.states = picked($('#stateChips')); F.bands = picked($('#bandChips')); F.flags = picked($('#flagChips'));
    F.status = picked($('#statusChips')); F.owner = $('#ownerSel').value;
    F.radius = +(picked($('#radiusChips'))[0] || 0);
    if (F.owner === 'me' && !me) { $('#filters').hidden = true; return chooseBanker().then(() => refresh()); }
    F.active = $('#active').checked; F.naics = $('#naics').value.trim();
    F.city = $('#cityIn').value.trim(); F.zip = $('#zipIn').value.trim(); F.min = $('#minIn').value.trim(); F.max = $('#maxIn').value.trim();
    $('#filters').hidden = true; refresh();
  };
  let qTimer;
  $('#q').value = F.q;
  $('#q').oninput = () => { clearTimeout(qTimer); qTimer = setTimeout(() => { F.q = $('#q').value.trim(); refresh(); }, 300); };
  $('#sort').value = F.sort;
  $('#sort').onchange = async () => {
    F.sort = $('#sort').value;
    if (F.sort === 'distance' && !here && !(await locate())) { F.sort = 'rev_latest'; $('#sort').value = F.sort; }
    refresh();
  };

  function refresh() {
    if (!$('#coverage').hidden) coverage();
    saveF(); filterCount();
    if (location.hash.startsWith('#/map')) loadMap(); else if (!$('#listView').hidden) loadList(true);
  }

  /* ---------- where am I ---------- */
  function locate({quiet = false} = {}) {
    return new Promise((resolve) => {
      if (!navigator.geolocation) { if (!quiet) toast('This browser can’t share its location.'); return resolve(false); }
      $('#nearLabel').textContent = 'Locating…';
      navigator.geolocation.getCurrentPosition((p) => {
        here = {lat: p.coords.latitude, lon: p.coords.longitude, acc: p.coords.accuracy, at: Date.now()};
        store.set('gcp_here', here); nearLabel(); drawHere(); resolve(true);
      }, (err) => {
        nearLabel();
        if (!quiet) toast(err.code === 1 ? 'Location is blocked. Allow it for this site in your browser settings.' : 'Couldn’t get your location. Try again.');
        resolve(false);
      }, {enableHighAccuracy: true, timeout: 15000, maximumAge: 60000});
    });
  }
  function nearLabel() {
    $('#nearLabel').textContent = here ? (F.sort === 'distance' ? 'Nearest first' : 'Near me') : 'Near me';
    $('#nearBtn').classList.toggle('on', !!here && F.sort === 'distance');
  }
  // "Near me": get a fresh location, then sort nearest-first (list) or zoom to it (map).
  $('#nearBtn').onclick = async () => {
    if (!(await locate())) return;
    if (location.hash.startsWith('#/map')) {
      map.setView([here.lat, here.lon], F.radius ? zoomFor(F.radius) : 11);
      return loadMap();
    }
    F.sort = 'distance'; $('#sort').value = 'distance'; nearLabel(); refresh();
  };
  const zoomFor = (r) => r <= 5 ? 12 : r <= 10 ? 11 : r <= 25 ? 10 : r <= 50 ? 9 : 8;

  /* ---------- list ---------- */
  function card(r) {
    const fy = meta?.latest_fy;
    const rev = r.rev_latest || 0, prior = r.rev_prior || 0;
    let delta = '';
    if (prior > 0 && rev !== prior) {
      const pct = ((rev - prior) / prior) * 100;
      delta = `<div class="delta ${pct >= 0 ? 'up' : 'down'}">${pct >= 0 ? '▲' : '▼'} ${Math.abs(pct) >= 1000 ? '999+' : Math.abs(pct).toFixed(0)}% vs FY${fy - 1}</div>`;
    } else if (!prior && rev > 0) delta = `<div class="delta up">New in FY${fy}</div>`;
    const p = Math.max(r.prime_latest, 0), s = Math.max(r.sub_latest, 0), t = p + s;
    const tags = Object.keys(SHORT).filter((k) => r[k]).map((k) => `<span class="tag">${SHORT[k]}</span>`).join('');
    const inactive = r.last_fy && fy && r.last_fy < fy - 1 ? `<span class="tag">Last active FY${r.last_fy}</span>` : '';
    const away = r.miles != null ? `<span class="away">${miles(r.miles)} away</span> · ` : '';
    const remove = mode.kind === 'list' ? `<button class="x" data-remove="${esc(r.id)}" title="Remove from this list" aria-label="Remove from this list">×</button>` : '';
    return `<a class="card" href="#/company/${encodeURIComponent(r.id)}">${remove}
      <div><div class="name">${esc(title(r.name))}</div>
        <div class="where">${away}${esc(title(r.city))}${r.city ? ', ' : ''}${esc(r.state || '')}${r.n_locations > 1 ? ` · ${r.n_locations} locations` : ''}</div></div>
      <div class="money"><div class="rev">${money(rev)}</div><div class="fy">FY${fy} federal $</div>${delta}</div>
      ${t > 0 ? `<div class="split" title="Prime ${money(p)} · Sub ${money(s)}"><i class="p" style="width:${(p / t) * 100}%"></i><i class="s" style="width:${(s / t) * 100}%"></i></div>` : ''}
      <div class="meta">${statusTag(r.status, mode.kind === 'mine' ? '' : r.owner_name)}<span class="tag gold">${esc(r.size_band)}</span>${tags}${inactive}<span class="naics">${esc(title(r.top_naics))}</span></div>
    </a>`;
  }

  /* ---------- coverage metrics on the Search tab ---------- */
  const STATE_NAMES = {ME: 'Maine', NH: 'New Hampshire', VT: 'Vermont', MA: 'Massachusetts', RI: 'Rhode Island', CT: 'Connecticut',
    NY: 'New York', NJ: 'New Jersey', PA: 'Pennsylvania', DE: 'Delaware', MD: 'Maryland', DC: 'District of Columbia', VA: 'Virginia',
    WV: 'West Virginia', NC: 'North Carolina', SC: 'South Carolina', GA: 'Georgia', FL: 'Florida', AL: 'Alabama', MS: 'Mississippi', LA: 'Louisiana', TX: 'Texas'};
  let coverageOpen = false;
  function coverage() {
    const el = $('#coverage');
    if (!meta) { el.innerHTML = ''; return; }
    const states = meta.states || [], need = meta.files_per_state || 1, by = meta.by_state || {};
    const pct = (st) => Math.min(100, Math.round(((meta.loaded?.[st]?.files || 0) / need) * 100));
    const done = states.filter((st) => pct(st) >= 100).length;
    const outside = Object.entries(by).filter(([st]) => !states.includes(st)).reduce((a, [, n]) => a + n, 0);
    const status = done === states.length ? `FY${meta.first_fy}–FY${meta.current_fy} loaded`
      : `${done} of ${states.length} states fully loaded · ${Math.round(states.reduce((a, st) => a + pct(st), 0) / states.length)}% overall`;
    const tiles = REGIONS.map(([name, sts]) => [name, sts.filter((x) => states.includes(x))]).filter(([, sts]) => sts.length).map(([name, sts]) =>
      `<div class="cv-region"><h4>${esc(name)}</h4><div class="cv-tiles">${sts.map((st) => {
        const p = pct(st), l = meta.loaded?.[st];
        const sub = p >= 100 ? `FY${l.first_fy}–${l.last_fy}` : p > 0 ? `Loading · ${p}%` : 'Waiting to load';
        return `<button type="button" class="cv-tile ${p >= 100 ? '' : 'partial'} ${F.states.length === 1 && F.states[0] === st ? 'on' : ''}" data-st="${st}" title="${esc(STATE_NAMES[st] || st)}: show only companies headquartered here">
          <b>${st}</b><span class="n">${(by[st] || 0).toLocaleString()}</span><span class="s">${sub}</span>
          ${p < 100 ? `<i class="bar"><i style="width:${p}%"></i></i>` : ''}</button>`;
      }).join('')}</div></div>`).join('');
    el.innerHTML = `<button type="button" class="cv-head" id="cvToggle" aria-expanded="${coverageOpen}">
        <span class="cv-stat"><b>${(meta.companies || 0).toLocaleString()}</b> organizations tracked</span>
        <span class="cv-stat"><b>${states.length}</b> states${states.length <= 4 ? ` (${states.join(', ')})` : ''}</span>
        <span class="cv-status">${esc(status)}</span><span class="cv-caret">${coverageOpen ? 'Hide states ▴' : 'States ▾'}</span></button>
      <div class="cv-body" ${coverageOpen ? '' : 'hidden'}>${tiles}
        <p class="note">Counts are organizations headquartered in each state, after rolling subsidiaries up to their parent company.
        They leave out ${(meta.archived || 0).toLocaleString()} archived companies${meta.archived_auto ? `, ${meta.archived_auto.toLocaleString()} of them archived automatically for having no federal contract dollars in FY${meta.active_since_fy} or later` : ''}; pick Archive under Filters to see them.
        ${outside ? `${outside.toLocaleString()} more have their HQ outside these states but work here. ` : ''}Tap a state to search only its companies; tap it again to clear.</p></div>`;
    $('#cvToggle').onclick = () => { coverageOpen = !coverageOpen; coverage(); if (!$('#mapView').hidden) sizeMap(); };
    el.querySelector('.cv-body').onclick = (e) => {
      const t = e.target.closest('.cv-tile'); if (!t) return;
      const st = t.dataset.st;
      F.states = F.states.length === 1 && F.states[0] === st ? [] : [st];
      coverage(); refresh();
    };
  }

  function pageHead() {
    const h = $('#pageHead');
    $('#filterBtn').hidden = mode.kind !== 'all';
    if (mode.kind === 'mine') {
      h.hidden = false;
      const st = (meta?.statuses || []);
      h.innerHTML = `<h1>${me ? `${esc(me.name)}’s companies` : 'My companies'}</h1>
        <p class="sub">Companies where you’re the account owner.</p>
        <div class="chips" id="mineChips">${[{key: '', label: 'All active'}, ...st].map((x) =>
          `<button type="button" class="chip ${mineStatus === x.key ? 'on' : ''}" data-v="${x.key}">${esc(x.label)}</button>`).join('')}</div>`;
      $('#mineChips').onclick = (e) => { const b = e.target.closest('.chip'); if (!b) return; mineStatus = b.dataset.v; pageHead(); loadList(true); };
    } else if (mode.kind === 'list') {
      h.hidden = false;
      h.innerHTML = `<a class="back" href="#/lists">← All lists</a><h1>${esc(mode.name || 'List')}</h1>
        <div class="head-actions"><button class="btn small primary" id="bulkHere">+ Add by criteria</button><button class="btn small" id="renameList">Rename</button>
        <a class="btn small" id="exportList" href="/api/export.csv?${listParams()}">Download CSV</a>
        <button class="btn small danger" id="deleteList">Delete list</button></div>`;
      $('#bulkHere').onclick = () => bulkAdd({listId: mode.id});
      $('#renameList').onclick = async () => {
        const name = await ask({title: 'Rename list', label: 'List name', value: mode.name, ok: 'Rename'});
        if (!name) return;
        try { const l = await api(`/api/lists/${mode.id}`, {method: 'PATCH', json: {name}}); mode.name = l.name; pageHead(); } catch (e) { toast(e.message); }
      };
      $('#deleteList').onclick = async () => {
        if (!(await confirmDlg(`Delete “${mode.name}”? The companies stay in GovConPro; only the list goes away.`, 'Delete list'))) return;
        await api(`/api/lists/${mode.id}`, {method: 'DELETE'}); location.hash = '#/lists';
      };
    } else h.hidden = true;
  }

  async function loadList(reset) {
    if (reset) { offset = 0; rows = []; }
    if (mode.kind === 'mine' && !me) {
      $('#summary').innerHTML = '';
      $('#results').innerHTML = `<div class="empty">Choose who you are to see the companies assigned to you.<br><br><button class="btn primary" id="pickMe">Choose banker</button></div>`;
      $('#pickMe').onclick = () => chooseBanker().then(() => route());
      $('#moreBtn').hidden = true; return;
    }
    const d = await api(`/api/companies?${listParams({limit: 50, offset})}`);
    total = d.total; rows = rows.concat(d.rows); offset = rows.length;
    const fy = meta?.latest_fy;
    const area = F.bbox && mode.kind === 'all' ? ' in the map area' : '';
    const near = F.radius && here && mode.kind === 'all' ? ` within ${F.radius} mi of you` : '';
    $('#summary').innerHTML = `<b>${total.toLocaleString()}</b> compan${total === 1 ? 'y' : 'ies'}${area}${near}` +
      (fy && mode.kind === 'all' ? ` · FY${fy} prime contract $ to these companies: <b>${money(d.area_prime_latest)}</b> <span title="Subcontract dollars are already inside the primes' totals, so area totals count prime dollars only.">ⓘ</span>` : '') +
      (area ? ` · <a href="#" id="clearArea">Clear map area</a>` : '') +
      (mode.kind === 'all' && total ? ` · <a href="#" id="saveAsList">Add these to a list</a>` : '');
    const ca = $('#clearArea'); if (ca) ca.onclick = (e) => { e.preventDefault(); F.bbox = ''; loadList(true); };
    const sl = $('#saveAsList'); if (sl) sl.onclick = (e) => { e.preventDefault(); bulkAdd({fromSearch: true}); };
    const empty = mode.kind === 'mine' ? 'No companies are assigned to you yet. Open a company and set its relationship to assign it.'
      : mode.kind === 'list' ? 'This list is empty. Use “+ Add by criteria” above, or open any company and tick this list.'
      : meta && !meta.companies ? 'Data is still loading for the first time. Check back in a little while.' : 'No companies match these filters.';
    $('#results').innerHTML = rows.length ? rows.map(card).join('') : `<div class="empty">${empty}</div>`;
    $('#moreBtn').hidden = rows.length >= total;
  }
  $('#results').onclick = async (e) => {
    const x = e.target.closest('[data-remove]'); if (!x) return;
    e.preventDefault(); e.stopPropagation();
    await api(`/api/lists/${mode.id}/companies/${encodeURIComponent(x.dataset.remove)}`, {method: 'DELETE'});
    x.closest('.card').remove(); total--; toast('Removed from list');
  };
  $('#moreBtn').onclick = () => loadList(false);

  /* ---------- map ---------- */
  // Basemap from the server's settings (OpenStreetMap by default). If a custom provider keeps failing,
  // fall back to OpenStreetMap's own tiles.
  const OSM = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
  const OSM_ATTR = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
  function baseLayer(m) {
    const t = meta?.tiles || {url: OSM, attribution: OSM_ATTR};
    let errors = 0;
    const layer = L.tileLayer(t.url, {maxZoom: 19, attribution: t.attribution}).addTo(m);
    if (t.url !== OSM) layer.on('tileerror', () => {
      if (++errors === 4) { m.removeLayer(layer); L.tileLayer(OSM, {maxZoom: 19, attribution: OSM_ATTR}).addTo(m); }
    });
  }
  // Blue "you are here" dot, plus a ring for the distance filter.
  function drawHere() {
    if (!map) return;
    if (hereLayer) map.removeLayer(hereLayer);
    if (radiusLayer) { map.removeLayer(radiusLayer); radiusLayer = null; }
    if (!here) return;
    hereLayer = L.layerGroup([
      L.circle([here.lat, here.lon], {radius: Math.min(here.acc || 0, 2000), stroke: false, fillColor: '#2a7de1', fillOpacity: 0.12, interactive: false}),
      L.circleMarker([here.lat, here.lon], {radius: 8, color: '#fff', weight: 3, fillColor: '#2a7de1', fillOpacity: 1}).bindTooltip('You are here'),
    ]).addTo(map);
    if (F.radius) radiusLayer = L.circle([here.lat, here.lon], {radius: F.radius * 1609.34, color: '#2a7de1', weight: 1.5, dashArray: '6 6', fill: false, interactive: false}).addTo(map);
  }
  function ensureMap() {
    if (map) return;
    if (!window.L) { $('#map').innerHTML = '<p class="empty">The map library didn’t load. Check your connection and reload.</p>'; throw new Error('Leaflet missing'); }
    map = L.map('map', {zoomControl: true, preferCanvas: true}).setView([38.6, -77.3], 8);
    baseLayer(map);
    const Locate = L.Control.extend({options: {position: 'topleft'}, onAdd() {
      const b = L.DomUtil.create('button', 'locate-btn');
      b.type = 'button'; b.title = 'Show where I am'; b.setAttribute('aria-label', 'Show where I am'); b.innerHTML = '<span></span>';
      L.DomEvent.disableClickPropagation(b);
      b.onclick = async () => { if (await locate()) { map.setView([here.lat, here.lon], F.radius ? zoomFor(F.radius) : 12); loadMap(); } };
      return b;
    }});
    new Locate().addTo(map);
    // Clusters take the color of the biggest revenue range inside them.
    cluster = L.markerClusterGroup({chunkedLoading: true, showCoverageOnHover: false, maxClusterRadius: 45, disableClusteringAtZoom: 14,
      iconCreateFunction(c) {
        const kids = c.getAllChildMarkers();
        const top = kids.reduce((b, m) => Math.max(b, BANDS.indexOf(m.options.band)), 0);
        const n = kids.length, d = n < 10 ? 30 : n < 100 ? 36 : 42;
        return L.divIcon({className: 'band-cluster', iconSize: [d, d],
          html: `<div style="width:${d}px;height:${d}px;background:${BAND_COLORS[BANDS[top]]}">${n}</div>`});
      }});
    map.addLayer(cluster);
    const Legend = L.Control.extend({options: {position: 'topright'}, onAdd() {
      const el = L.DomUtil.create('div', 'map-legend');
      L.DomEvent.disableClickPropagation(el);
      L.DomEvent.disableScrollPropagation(el);
      el.onclick = (e) => {
        const b = e.target.closest('[data-band]');
        if (b) { const v = b.dataset.band; hiddenBands.has(v) ? hiddenBands.delete(v) : hiddenBands.add(v); drawMarkers(); }
        else if (e.target.closest('.lg-head')) el.classList.toggle('closed');
      };
      return el;
    }});
    new Legend().addTo(map);
    map.on('moveend', onMapMoved);
  }
  function sizeMap() {
    const el = $('#map');
    el.style.height = Math.max(320, window.innerHeight - el.getBoundingClientRect().top) + 'px';
    if (map) map.invalidateSize();
  }
  window.addEventListener('resize', () => { if (!$('#mapView').hidden) sizeMap(); });
  // The map loads only the companies in (a little beyond) the area on screen, and reloads as you pan
  // or zoom. That keeps it fast with all 20 states loaded.
  let mapReq = 0, mapTotal = 0, mapTimer;
  function viewParam() {
    const b = map.getBounds().pad(0.25);
    return [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()].map((x) => x.toFixed(4)).join(',');
  }
  async function fetchPoints(view) {
    const id = ++mapReq;
    const base = params({bbox: ''}).replace(/&?bbox=[^&]*/, '');
    const d = await api(`/api/map?${base}${view ? `&view=${view}` : ''}`);
    if (id !== mapReq) return false; // a newer request has replaced this one
    mapPts = d.points; mapTotal = d.total;
    drawMarkers();
    drawHere();
    const within = here && F.radius ? ` within ${F.radius} mi` : '';
    $('#mapCount').textContent = mapTotal > mapPts.length
      ? `Largest ${mapPts.length.toLocaleString()} of ${mapTotal.toLocaleString()} HQs here · zoom in for all`
      : `${mapTotal.toLocaleString()} HQs${within}`;
    return true;
  }
  async function loadMap() {
    ensureMap();
    sizeMap();
    if (here && F.radius && !map._fitted) { map.setView([here.lat, here.lon], zoomFor(F.radius)); map._fitted = true; }
    if (!map._fitted) {
      // First visit: load the largest companies anywhere, then fit to the middle 96% of them so a few
      // far-away addresses don't zoom the map out to the whole country.
      if (!(await fetchPoints(''))) return;
      const pts = mapPts;
      if (pts.length) {
        const q = (arr, f) => arr[Math.min(arr.length - 1, Math.max(0, Math.floor(f * (arr.length - 1))))];
        const la = pts.map((p) => p[2]).sort((a, b) => a - b), lo = pts.map((p) => p[3]).sort((a, b) => a - b);
        map._fitted = true;
        map.fitBounds([[q(la, 0.02), q(lo, 0.02)], [q(la, 0.98), q(lo, 0.98)]], {padding: [10, 10], maxZoom: 11});
      }
      return; // fitting moves the map, which loads that view
    }
    await fetchPoints(viewParam());
  }
  function onMapMoved() {
    clearTimeout(mapTimer);
    mapTimer = setTimeout(() => { if (!$('#mapView').hidden && map._fitted) fetchPoints(viewParam()); }, 250);
  }
  let mapPts = [];
  function drawLegend() {
    const el = document.querySelector('.map-legend');
    if (!el) return;
    const counts = {};
    mapPts.forEach((p) => { counts[p[5]] = (counts[p[5]] || 0) + 1; });
    el.innerHTML = `<div class="lg-head">Revenue range <span class="lg-caret"></span></div>` +
      BANDS.slice().reverse().filter((b) => counts[b]).map((b) => `<button type="button" data-band="${esc(b)}" class="${hiddenBands.has(b) ? 'off' : ''}">
        <i style="background:${BAND_COLORS[b]};width:${BAND_SIZE[b]}px;height:${BAND_SIZE[b]}px"></i><span>${esc(b)}</span><em>${counts[b].toLocaleString()}</em></button>`).join('') +
      `<div class="lg-note">Best of last 3 FYs · tap a range to hide it.<br>Groups take the color of their biggest company.</div>`;
  }
  function drawMarkers() {
    cluster.clearLayers();
    drawLegend();
    const fy = meta?.latest_fy;
    const markers = mapPts.filter((p) => !hiddenBands.has(p[5])).map(([id, name, lat, lon, rev, band, status]) => {
      const ring = status ? `box-shadow:0 0 0 3px ${STATUS_COLORS[status]},0 1px 3px rgba(0,0,0,.4)` : '';
      const sz = BAND_SIZE[band] || 14;
      const m = L.marker([lat, lon], {band, icon: L.divIcon({className: '', iconSize: [sz, sz],
        html: `<div class="pin" style="width:${sz}px;height:${sz}px;background:${BAND_COLORS[band] || '#16335c'};${ring}"></div>`})});
      m.bindPopup(() => {
        const away = here ? `<div class="pop-away">${miles(distance(here.lat, here.lon, lat, lon))} from you · <a href="https://www.google.com/maps/dir/?api=1&origin=${here.lat},${here.lon}&destination=${lat},${lon}" target="_blank" rel="noopener">Directions</a></div>` : '';
        return `<b>${esc(title(name))}</b><br>FY${fy}: ${money(rev)} · ${esc(band)}${status ? `<br>${statusTag(status)}` : ''}${away}<a href="#/company/${encodeURIComponent(id)}">Open company →</a>`;
      });
      return m;
    });
    cluster.addLayers(markers);
  }
  $('#areaBtn').onclick = () => {
    const b = map.getBounds();
    F.bbox = [b.getSouth(), b.getWest(), b.getNorth(), b.getEast()].map((x) => x.toFixed(4)).join(',');
    location.hash = '#/list';
  };

  /* ---------- company detail ---------- */
  function chart(years) {
    if (!years.length) return '<p class="note">No dollars recorded.</p>';
    const first = years[0].fy, last = Math.max(years[years.length - 1].fy, meta?.latest_fy || 0);
    const byFy = Object.fromEntries(years.map((y) => [y.fy, y]));
    const n = last - first + 1, W = 640, H = 200, pad = 28, bw = (W - pad) / n;
    const max = Math.max(...years.map((y) => Math.max(y.prime, 0) + Math.max(y.sub, 0)), 1);
    let bars = '', labels = '';
    const step = n > 16 ? 5 : n > 8 ? 2 : 1;
    for (let i = 0; i < n; i++) {
      const fy = first + i, y = byFy[fy] || {prime: 0, sub: 0};
      const p = Math.max(y.prime, 0), s = Math.max(y.sub, 0);
      const hp = (p / max) * (H - 30), hs = (s / max) * (H - 30), x = pad + i * bw + bw * 0.12, w = bw * 0.76;
      bars += `<g><title>FY${fy}: ${money(p + s)} (prime ${money(p)}, sub ${money(s)})</title>` +
        `<rect class="bar-p" x="${x}" y="${H - 18 - hp}" width="${w}" height="${hp}"/>` +
        `<rect class="bar-s" x="${x}" y="${H - 18 - hp - hs}" width="${w}" height="${hs}"/></g>`;
      if (fy % step === 0 || n <= 8) labels += `<text x="${x + w / 2}" y="${H - 4}" text-anchor="middle">${n > 12 ? "'" + String(fy).slice(2) : fy}</text>`;
    }
    const axis = `<text x="0" y="12">${money(max)}</text><line x1="${pad}" x2="${W}" y1="${H - 18}" y2="${H - 18}" stroke="#e1e6ef"/>`;
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Federal dollars by fiscal year">${axis}${bars}${labels}</svg>`;
  }

  function samPanel(d) {
    const s = d.sam;
    const btn = d.sam_available ? `<button class="btn primary small" id="samBtn">Look up on SAM.gov</button>` : '';
    if (!s) {
      const why = meta?.sam?.configured ? (d.sam_available ? '' : ' Today’s SAM.gov lookups are used up; they reset tomorrow.') : ' Add a SAM_API_KEY on the server to turn this on.';
      return `<div class="panel" id="samPanel"><h2>SAM.gov registration &amp; contacts</h2><p class="note">Not looked up yet.${why}</p>${btn}</div>`;
    }
    if (!s.found) return `<div class="panel" id="samPanel"><h2>SAM.gov registration &amp; contacts</h2><p class="note">No active SAM.gov registration found for UEI ${esc(d.hq_uei)} (checked ${esc((s.fetched_at || '').slice(0, 10))}).</p></div>`;
    const pocs = (s.points_of_contact || []).map((p) => `<div class="person"><b>${esc(p.name)}</b>${p.title ? `<div>${esc(p.title)}</div>` : ''}<div class="r">${esc(p.role)} POC</div>${p.address ? `<div class="r">${esc(p.address)}</div>` : ''}</div>`).join('');
    const site = s.website ? `<a href="${esc(/^https?:/i.test(s.website) ? s.website : 'https://' + s.website)}" target="_blank" rel="noopener">${esc(s.website)}</a>` : '—';
    return `<div class="panel" id="samPanel"><h2>SAM.gov registration &amp; contacts</h2>
      <table class="rows">
        <tr><td>Legal name</td><td class="n">${esc(s.legal_name || '')}${s.dba ? `<div class="sub">DBA ${esc(s.dba)}</div>` : ''}</td></tr>
        <tr><td>Website</td><td class="n">${site}</td></tr>
        <tr><td>Registration</td><td class="n">${esc(s.status || '')}${s.expires ? ` · expires ${esc(s.expires)}` : ''}</td></tr>
        <tr><td>CAGE code</td><td class="n">${esc(s.cage || '—')}</td></tr>
        <tr><td>Founded</td><td class="n">${esc(s.start_date || '—')}${s.incorporated ? ` · inc. ${esc(s.incorporated)}` : ''}</td></tr>
        ${s.structure ? `<tr><td>Structure</td><td class="n">${esc(s.structure)}</td></tr>` : ''}
        ${s.parent ? `<tr><td>Ultimate parent</td><td class="n">${esc(s.parent)}</td></tr>` : ''}
        <tr><td>Physical address</td><td class="n">${esc(s.physical_address || '—')}</td></tr>
      </table>
      ${pocs ? `<h2 style="margin-top:14px">Points of contact</h2><div class="people">${pocs}</div>` : ''}
      ${(s.sba_types || []).length ? `<p class="note">SBA certifications: ${esc(s.sba_types.join(', '))}</p>` : ''}
      <p class="note">SAM.gov shares contact names and addresses publicly; emails and phone numbers are restricted. Checked ${esc((s.fetched_at || '').slice(0, 10))}.</p></div>`;
  }

  /* ---------- relationship designation ---------- */
  function relPanel(d) {
    const r = d.relationship, el = $('#relPanel');
    const when = (t) => t ? new Date(t).toLocaleDateString([], {month: 'short', day: 'numeric', year: 'numeric'}) : '';
    const hist = (d.history || []).map((h) => `<li><b>${h.status ? esc(statusLabel(h.status)) : 'Reset to default'}</b>${h.owner_name ? ` · ${esc(h.owner_name)}` : ''}
      <span class="sub">${esc(when(h.changed_at))}${h.changed_by_name ? ` by ${esc(h.changed_by_name)}` : ''}</span>${h.note ? `<div class="hnote">${esc(h.note)}</div>` : ''}</li>`).join('');
    el.innerHTML = `<h2>Relationship</h2>
      ${r ? `<div class="rel-now">${statusTag(r.status)}${r.owner_name ? `<span class="owner">Account owner: <b>${esc(r.owner_name)}</b></span>` : '<span class="owner sub">No account owner</span>'}</div>
        ${r.note ? `<p class="rel-note">${esc(r.note)}</p>` : ''}
        <p class="note">Set ${esc(when(r.updated_at))}${r.updated_by_name ? ` by ${esc(r.updated_by_name)}` : ''}.</p>`
        : d.active3 === 0
          ? `<div class="rel-now">${statusTag('archive')}<span class="owner sub">Archived automatically · no account owner</span></div>
             <p class="rel-note">No federal contract dollars in FY${(meta?.active_since_fy || (d.latest_fy - 2))} or later. This company goes back to UQP by itself if it wins new federal work, or set a designation to keep working it.</p>`
          : `<div class="rel-now">${statusTag('uqp')}<span class="owner sub">Default · no account owner</span></div>`}
      <button class="btn primary small" id="relEdit">${r ? 'Change' : 'Set relationship'}</button>
      ${hist ? `<details class="hist"><summary>History (${d.history.length})</summary><ul>${hist}</ul></details>` : ''}`;
    $('#relEdit').onclick = () => editRelationship(d);
  }

  async function editRelationship(d) {
    if (!me && !(await chooseBanker())) return;
    if (!bankers.length) await loadBankers();
    const r = d.relationship || {}, st = meta?.statuses || [];
    const dlg = $('#dlg');
    dlg.innerHTML = `<form method="dialog" class="form" id="relForm" novalidate>
      <h2>Relationship</h2>
      <p class="sub">${esc(title(d.name))}</p>
      <label class="lbl">Designation</label>
      <div class="chips" id="relStatus">${st.map((x) => `<button type="button" class="chip st-chip ${(r.status || 'uqp') === x.key ? 'on' : ''}" data-v="${x.key}" style="--c:${STATUS_COLORS[x.key]}">${esc(x.label)}</button>`).join('')}</div>
      <label class="lbl" for="relOwner">Account owner <span class="req" id="ownerReq" hidden>required for prospects</span></label>
      <div class="row"><select id="relOwner" class="full"><option value="">No owner</option>${ownerOptions('', {any: false})}</select>
        <button type="button" class="btn small" id="addBanker">+ Banker</button></div>
      <label class="lbl" for="relNote">Note <span class="req" id="noteReq" hidden></span></label>
      <textarea id="relNote" rows="3" placeholder="Optional"></textarea>
      <p class="err" id="relErr"></p>
      <div class="sheet-foot">${r.status ? '<button type="button" class="btn ghost" id="relClear">Reset to default</button>' : '<span></span>'}
        <button type="button" class="btn ghost" id="relCancel">Cancel</button><button type="submit" class="btn primary" id="relSave">Save</button></div>
    </form>`;
    const sel = $('#relOwner'), note = $('#relNote'), err = $('#relErr');
    sel.value = r.owner_id || '';
    note.value = r.note || '';
    let status = r.status || 'uqp';
    const sync = () => {
      const x = STATUS()[status] || {};
      $('#ownerReq').hidden = !x.owner_required;
      $('#noteReq').hidden = !x.note_required;
      $('#noteReq').textContent = status === 'former' ? 'required: why did they leave?' : 'required: why is it archived?';
      note.placeholder = x.note_required ? (status === 'former' ? 'Why did they leave?' : 'Why is this company being archived?') : 'Optional';
      if (x.owner_required && !sel.value && me) sel.value = me.id;  // default a new prospect to the banker setting it
      err.textContent = '';
    };
    $('#relStatus').onclick = (e) => {
      const b = e.target.closest('.chip'); if (!b) return;
      status = b.dataset.v;
      $('#relStatus').querySelectorAll('.chip').forEach((c) => c.classList.toggle('on', c === b));
      sync();
    };
    $('#addBanker').onclick = async () => {
      const b = await newBanker(); if (!b) return dlg.showModal();
      sel.insertAdjacentHTML('beforeend', `<option value="${b.id}">${esc(b.name)}</option>`); sel.value = b.id; dlg.showModal();
    };
    $('#relCancel').onclick = () => dlg.close();
    const save = async (payload) => {
      try {
        const res = await api(`/api/companies/${encodeURIComponent(d.id)}/relationship`, {method: 'PUT', json: payload});
        d.relationship = res.relationship; d.history = res.history; dlg.close(); relPanel(d);
        toast(payload.status ? `Marked as ${statusLabel(payload.status)}` : 'Reset to default');
      } catch (e) { err.textContent = e.message; }
    };
    if ($('#relClear')) $('#relClear').onclick = () => save({status: null});
    $('#relForm').onsubmit = (e) => {
      e.preventDefault();
      const x = STATUS()[status];
      if (!x) { err.textContent = 'Pick a designation.'; return; }
      if (x.owner_required && !sel.value) { err.textContent = 'A prospect must be assigned to an account owner.'; sel.focus(); return; }
      if (x.note_required && !note.value.trim()) { err.textContent = status === 'former' ? 'Add a note saying why they left.' : 'Add a note saying why this company is being archived.'; note.focus(); return; }
      save({status, owner_id: sel.value ? +sel.value : null, note: note.value.trim()});
    };
    sync();
    dlg.showModal();
  }

  /* ---------- custom lists on the company page ---------- */
  function listPanel(d) {
    const el = $('#listPanel');
    el.innerHTML = `<h2>Lists</h2>
      ${d.lists.length ? `<div class="list-checks">${d.lists.map((l) => `<label class="check"><input type="checkbox" data-list="${l.id}" ${l.has ? 'checked' : ''}> ${esc(l.name)} <span class="sub">(${l.n})</span></label>`).join('')}</div>`
        : '<p class="note" style="margin-top:0">No lists yet.</p>'}
      <form class="row" id="newListForm"><input id="newListName" placeholder="New list name" autocomplete="off"><button class="btn small">Add to new list</button></form>`;
    el.onchange = async (e) => {
      const cb = e.target.closest('[data-list]'); if (!cb) return;
      const lid = cb.dataset.list, l = d.lists.find((x) => String(x.id) === lid);
      try {
        if (cb.checked) await api(`/api/lists/${lid}/companies`, {method: 'POST', json: {company_ids: [d.id]}});
        else await api(`/api/lists/${lid}/companies/${encodeURIComponent(d.id)}`, {method: 'DELETE'});
        l.has = cb.checked; l.n += cb.checked ? 1 : -1; listPanel(d);
        toast(cb.checked ? `Added to “${l.name}”` : `Removed from “${l.name}”`);
      } catch (err) { cb.checked = !cb.checked; toast(err.message); }
    };
    $('#newListForm').onsubmit = async (e) => {
      e.preventDefault();
      const name = $('#newListName').value.trim(); if (!name) return;
      try {
        const l = await api('/api/lists', {method: 'POST', json: {name, company_ids: [d.id]}});
        d.lists.push({...l, n: 1, has: true}); d.lists.sort((a, b) => a.name.localeCompare(b.name)); listPanel(d);
        toast(`Added to new list “${l.name}”`);
      } catch (err) { toast(err.message); }
    };
  }

  async function showCompany(id) {
    const v = $('#detailView');
    v.innerHTML = '<p class="empty">Loading…</p>';
    let d;
    try { d = await api(`/api/companies/${encodeURIComponent(id)}`); } catch (e) { v.innerHTML = `<p class="empty">${esc(e.message)}</p>`; return; }
    const fy = meta?.latest_fy;
    const tags = Object.keys(FLAGS).filter((k) => d[k]).map((k) => `<span class="tag">${FLAGS[k]}</span>`).join('');
    const hq = d.locations.find((l) => l.is_hq) || d.locations[0];
    const others = d.locations.filter((l) => l !== hq);
    const allPrime = d.total_prime, allSub = d.total_sub, allT = Math.max(allPrime, 0) + Math.max(allSub, 0);
    const addr = [d.address, title(d.city), [d.state, d.zip].filter(Boolean).join(' ')].filter(Boolean).join(', ');
    const loc = (l) => `<tr><td>${esc(title(l.name))}<div class="sub">${esc([l.address, title(l.city), l.state].filter(Boolean).join(', '))} · UEI ${esc(l.uei)}</div></td><td class="n">${money(l.prime + l.sub)}</td></tr>`;
    v.innerHTML = `
      <a class="back" href="${esc(lastListHash)}">← Back</a>
      <div class="d-head">
        <h1>${esc(title(d.name))}</h1>
        <div class="addr">${esc(addr)}${d.hq_inferred ? ' <span class="tag" title="The parent company has no contracts in the loaded states, so this is its largest location here.">HQ inferred</span>' : ''}
          · <a href="https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(addr)}" target="_blank" rel="noopener">Map</a></div>
        ${here && d.lat != null ? `<div class="away-line"><b>${miles(distance(here.lat, here.lon, d.lat, d.lon))}</b> from you (straight line) ·
          <a href="https://www.google.com/maps/dir/?api=1&origin=${here.lat},${here.lon}&destination=${encodeURIComponent(addr)}" target="_blank" rel="noopener">Directions</a></div>`
          : d.lat != null ? `<div class="away-line"><a href="#" id="howFar">How far is this from me?</a></div>` : ''}
        <div class="tags"><span class="tag gold">${esc(d.size_band)}</span>${tags}</div>
      </div>
      <div class="cols rel">
        <div class="panel" id="relPanel"></div>
        <div class="panel" id="listPanel"></div>
      </div>
      <div class="stats">
        <div class="stat"><div class="k">FY${fy} federal $</div><div class="v">${money(d.rev_latest)}</div></div>
        <div class="stat"><div class="k">FY${fy} prime / sub</div><div class="v">${money(d.prime_latest)} <small>/ ${money(d.sub_latest)}</small></div></div>
        <div class="stat"><div class="k">FY${fy - 1} federal $</div><div class="v">${money(d.rev_prior)}</div></div>
        <div class="stat"><div class="k">All years (FY${d.first_fy}–${d.last_fy})</div><div class="v">${money(allPrime + allSub)}</div></div>
        <div class="stat"><div class="k">Prime vs sub, all years</div><div class="v">${allT ? Math.round((Math.max(allPrime, 0) / allT) * 100) : 0}% <small>prime</small></div></div>
      </div>
      <div class="panel chart"><h2>Federal dollars by fiscal year</h2>
        <div class="legend"><span><i style="background:var(--navy-2)"></i>Prime contracts</span><span><i style="background:var(--gold)"></i>Subcontracts</span></div>
        ${chart(d.years)}
        <p class="note">FY${(meta?.latest_fy || 0) + 1} is year to date. Prime = contract obligations paid directly by agencies. Sub = subcontracts reported by prime contractors (from FY2010 on); these are self-reported and less reliable.</p>
      </div>
      ${samPanel(d)}
      ${companyAlertsPanel(d)}
      <div class="cols">
        <div class="panel"><h2>Headquarters</h2><div id="miniMap" class="minimap"></div><table class="rows">${hq ? loc(hq) : ''}</table>
          ${others.length ? `<h2 style="margin-top:14px">Other locations (${others.length})</h2><table class="rows">${others.slice(0, 50).map(loc).join('')}</table>` : ''}</div>
        <div class="panel"><h2>Top agencies (prime, all years)</h2><table class="rows">${d.agencies.map((a) => `<tr><td>${esc(title(a.agency))}</td><td class="n">${money(a.amount)}</td></tr>`).join('') || '<tr><td class="sub">None</td></tr>'}</table></div>
        <div class="panel"><h2>Top NAICS (prime, all years)</h2><table class="rows">${d.naics.map((a) => `<tr><td>${esc(a.naics)} <span class="sub">${esc(title(a.descr))}</span></td><td class="n">${money(a.amount)}</td></tr>`).join('') || '<tr><td class="sub">None</td></tr>'}</table></div>
        ${d.primes.length ? `<div class="panel"><h2>Primes it subcontracts to</h2><table class="rows">${d.primes.map((a) => `<tr><td>${esc(title(a.prime_name))}</td><td class="n">${money(a.amount)}</td></tr>`).join('')}</table></div>` : ''}
        ${d.officers.length ? `<div class="panel"><h2>Executives reported to USAspending</h2><table class="rows">${d.officers.map((o) => `<tr><td>${esc(o.name)}</td><td class="n sub">as of ${esc((o.last_date || '').slice(0, 7))}</td></tr>`).join('')}</table><p class="note">Highly compensated officers that the company reported with its contracts.</p></div>` : ''}
      </div>
      <p class="note" style="margin-top:16px">Parent UEI ${esc(d.id)} · <a href="https://sam.gov/entity/${encodeURIComponent(d.hq_uei)}/coreData" target="_blank" rel="noopener">SAM.gov entity</a></p>`;
    relPanel(d); listPanel(d);
    const hf = $('#howFar'); if (hf) hf.onclick = async (e) => { e.preventDefault(); if (await locate()) showCompany(id); };
    const sb = $('#samBtn');
    if (sb) sb.onclick = async () => {
      sb.disabled = true; sb.textContent = 'Looking up…';
      try { const r = await api(`/api/companies/${encodeURIComponent(id)}/sam`, {method: 'POST'}); d.sam = r.sam; $('#samPanel').outerHTML = samPanel(d); }
      catch (e) { sb.textContent = e.message; }
    };
    const pts = d.locations.filter((l) => l.lat);
    if (pts.length && window.L) {
      const mm = L.map('miniMap', {zoomControl: false, attributionControl: false, dragging: !L.Browser.mobile, scrollWheelZoom: false});
      baseLayer(mm);
      pts.forEach((l) => L.circleMarker([l.lat, l.lon], {radius: l.is_hq ? 8 : 5, color: '#fff', weight: 2, fillColor: l.is_hq ? '#d4a944' : '#16335c', fillOpacity: 1}).addTo(mm));
      if (pts.length > 1) mm.fitBounds(L.latLngBounds(pts.map((l) => [l.lat, l.lon])), {padding: [20, 20], maxZoom: 12}); else mm.setView([pts[0].lat, pts[0].lon], 12);
    } else $('#miniMap').remove();
    window.scrollTo(0, 0);
  }

  /* ---------- custom lists page ---------- */
  async function showLists() {
    const v = $('#listsView');
    v.innerHTML = '<p class="empty">Loading…</p>';
    const ls = await api('/api/lists');
    v.innerHTML = `<div class="page-head"><h1>Lists</h1><p class="sub">Your team’s custom lists of companies. Add companies one at a time from a company page, or in bulk by criteria.</p>
      <div class="head-actions"><button class="btn primary" id="bulkBtn">+ Add companies by criteria</button></div>
      <form class="row" id="createList"><input id="createListName" placeholder="New empty list name" autocomplete="off"><button class="btn">Create list</button></form></div>
      <div class="results">${ls.length ? ls.map((l) => `<a class="card list-card" href="#/lists/${l.id}">
        <div><div class="name">${esc(l.name)}</div><div class="where">${l.created_by_name ? `Made by ${esc(l.created_by_name)} · ` : ''}${new Date(l.created_at).toLocaleDateString()}</div></div>
        <div class="money"><div class="rev">${l.n.toLocaleString()}</div><div class="fy">compan${l.n === 1 ? 'y' : 'ies'}</div></div></a>`).join('')
        : '<div class="empty">No lists yet. Create one above.</div>'}</div>`;
    $('#createList').onsubmit = async (e) => {
      e.preventDefault();
      const name = $('#createListName').value.trim(); if (!name) return;
      try { const l = await api('/api/lists', {method: 'POST', json: {name}}); location.hash = `#/lists/${l.id}`; } catch (err) { toast(err.message); }
    };
    $('#bulkBtn').onclick = () => bulkAdd({});
  }

  /* ---------- bulk add to a list by criteria ---------- */
  // From a list page it adds to that list; from Search it starts from the current search.
  async function bulkAdd({listId = null, fromSearch = false}) {
    const ls = await api('/api/lists');
    const st = meta?.statuses || [];
    const start = fromSearch
      ? {status: F.status.length ? [...F.status] : st.filter((x) => x.key !== 'archive').map((x) => x.key), states: [...F.states], city: F.city, zip: F.zip, min: F.min, max: F.max}
      : {status: ['uqp'], states: [], city: '', zip: '', min: '', max: ''};
    // Criteria from Search that this form doesn't show (size, certifications, NAICS, distance...) ride along.
    const extra = {};
    if (fromSearch) for (const [k, v] of new URLSearchParams(params())) if (!['status', 'states', 'city', 'zip', 'min', 'max', 'sort', 'near'].includes(k)) extra[k] = v;
    if (fromSearch && extra.radius && here) extra.near = `${here.lat.toFixed(5)},${here.lon.toFixed(5)}`;
    const dlg = $('#dlg');
    dlg.innerHTML = `<form method="dialog" class="form" id="bulkForm" novalidate>
      <h2>Add companies to a list</h2>
      <p class="sub">Every company matching all of these is added. Companies already on the list are skipped.</p>
      <label class="lbl">Relationship</label>
      <div class="chips" id="bStatus">${st.map((x) => `<button type="button" class="chip st-chip ${start.status.includes(x.key) ? 'on' : ''}" data-v="${x.key}" style="--c:${STATUS_COLORS[x.key]}">${esc(x.label)}</button>`).join('')}</div>
      <label class="lbl">HQ state</label>
      <div class="chips" id="bStates">${stateChipsHTML(start.states)}</div>
      <label class="lbl" for="bCity">HQ city</label>
      <input id="bCity" class="full" placeholder="Any city, or e.g. Reston, Herndon" value="${esc(start.city)}" autocomplete="off">
      <label class="lbl" for="bZip">HQ ZIP code</label>
      <input id="bZip" class="full" inputmode="numeric" placeholder="Any ZIP, or e.g. 20190, 20191 (201 = all 201xx)" value="${esc(start.zip)}" autocomplete="off">
      <label class="lbl">Latest FY federal $ (FY${meta?.latest_fy || ''})</label>
      <div class="range"><input id="bMin" placeholder="At least, e.g. 5M" value="${esc(start.min)}" inputmode="decimal" autocomplete="off"><span>to</span>
        <input id="bMax" placeholder="At most, e.g. 250M" value="${esc(start.max)}" inputmode="decimal" autocomplete="off"></div>
      ${Object.keys(extra).length ? '<p class="note">Also uses your other search filters (size, certifications, NAICS, distance and so on).</p>' : ''}
      <div class="match" id="bCount">Counting…</div>
      <label class="lbl" for="bList">Add to</label>
      <select id="bList" class="full">${listId ? '' : '<option value="new">A new list…</option>'}${ls.map((l) => `<option value="${l.id}" ${l.id === listId ? 'selected' : ''}>${esc(l.name)} (${l.n.toLocaleString()})</option>`).join('')}</select>
      <input id="bNew" class="full" placeholder="New list name" autocomplete="off" style="margin-top:8px">
      <p class="err" id="bErr"></p>
      <div class="sheet-foot"><span></span><button type="button" class="btn ghost" id="bCancel">Cancel</button><button class="btn primary" id="bGo" disabled>Add</button></div>
    </form>`;
    const chipsOf = (id) => [...$(id).querySelectorAll('.chip.on')].map((b) => b.dataset.v);
    const criteria = () => {
      const c = {...extra, status: chipsOf('#bStatus').join(','), states: chipsOf('#bStates').join(','),
        city: $('#bCity').value.trim(), zip: $('#bZip').value.trim(), min: parseMoney($('#bMin').value), max: parseMoney($('#bMax').value)};
      for (const k of Object.keys(c)) if (c[k] === '' || c[k] == null) delete c[k];
      return c;
    };
    let n = 0, timer, seq = 0;
    const recount = () => {
      clearTimeout(timer);
      timer = setTimeout(async () => {
        const my = ++seq, c = criteria();
        const bad = ['bMin', 'bMax'].find((id) => $('#' + id).value.trim() && parseMoney($('#' + id).value) == null);
        if (bad) { $('#bCount').textContent = 'Enter dollar amounts like 500K, 5M or 1.2B.'; $('#bGo').disabled = true; return; }
        if (!c.status) { $('#bCount').textContent = 'Pick at least one relationship.'; $('#bGo').disabled = true; return; }
        const d = await api(`/api/companies?${new URLSearchParams({...c, limit: 0})}`);
        if (my !== seq) return;
        n = d.total;
        $('#bCount').innerHTML = `<b>${n.toLocaleString()}</b> compan${n === 1 ? 'y matches' : 'ies match'}`;
        $('#bGo').disabled = !n; $('#bGo').textContent = n ? `Add ${n.toLocaleString()} compan${n === 1 ? 'y' : 'ies'}` : 'Add';
      }, 250);
    };
    const syncNew = () => { $('#bNew').hidden = $('#bList').value !== 'new'; };
    $('#bStatus').onclick = (e) => { const b = e.target.closest('.chip'); if (b) { b.classList.toggle('on'); recount(); } };
    bindStateChips($('#bStates'), recount);
    ['#bCity', '#bZip', '#bMin', '#bMax'].forEach((id) => { $(id).oninput = recount; });
    $('#bList').onchange = syncNew;
    $('#bCancel').onclick = () => dlg.close();
    $('#bulkForm').onsubmit = async (e) => {
      e.preventDefault();
      $('#bErr').textContent = '';
      try {
        let lid = $('#bList').value, name;
        if (lid === 'new') {
          name = $('#bNew').value.trim();
          if (!name) { $('#bErr').textContent = 'Name the new list.'; return $('#bNew').focus(); }
          const l = await api('/api/lists', {method: 'POST', json: {name}}); lid = l.id;
        } else name = ls.find((l) => String(l.id) === String(lid))?.name;
        $('#bGo').disabled = true; $('#bGo').textContent = 'Adding…';
        const r = await api(`/api/lists/${lid}/bulk`, {method: 'POST', json: {criteria: criteria()}});
        dlg.close();
        toast(`Added ${r.added.toLocaleString()} to “${name}”${r.added < n ? ` (${(n - r.added).toLocaleString()} were already on it)` : ''}`);
        if (String(mode.id) === String(lid) && location.hash.startsWith('#/lists/')) loadList(true); else location.hash = `#/lists/${lid}`;
      } catch (err) { $('#bErr').textContent = err.message; $('#bGo').disabled = false; $('#bGo').textContent = `Add ${n.toLocaleString()}`; }
    };
    syncNew(); recount(); dlg.showModal();
  }

  /* ---------- contract-update notifications ---------- */
  // Each banker sees updates for the companies assigned to them. "Show" (all, $25K+, ...) is kept per device.
  const ALERT_MINS = [[0, 'All updates'], [25000, '$25K+'], [100000, '$100K+'], [1000000, '$1M+']];
  const KIND_LABEL = {'new award': 'New award', modification: 'Modification', deobligation: 'De-obligation', subcontract: 'Subcontract'};
  const alertMin = () => +store.get('gcp_alert_min', 25000);
  async function refreshBell() {
    const badge = $('#bellCount');
    if (!me) { badge.hidden = true; return; }
    try {
      const d = await api(`/api/alerts/count?min=${alertMin()}`);
      badge.textContent = d.unread > 99 ? '99+' : d.unread; badge.hidden = !d.unread;
    } catch { badge.hidden = true; }
  }
  setInterval(refreshBell, 5 * 60 * 1000);
  const shortDate = (s) => { if (!s) return ''; const d = new Date(s.length <= 10 ? s + 'T12:00:00' : s); return d.toLocaleDateString(undefined, {month: 'short', day: 'numeric', year: 'numeric'}); };
  function alertRow(a, withCompany) {
    const amt = a.amount == null ? '' : money(a.amount);
    const what = a.kind === 'subcontract'
      ? `Subcontract from ${esc(title(a.prime_name || 'a prime contractor'))}`
      : `${esc(KIND_LABEL[a.kind] || a.kind)}${a.mod && a.kind !== 'new award' ? ` <span class="sub">(${esc(a.mod)})</span>` : ''}`;
    const link = a.award_key ? `https://www.usaspending.gov/award/${encodeURIComponent(a.award_key)}` : '';
    return `<div class="alert ${a.is_read === 0 ? 'unread' : ''}" data-id="${a.id}">
      <div class="a-top">${withCompany ? `<a class="a-co" href="#/company/${encodeURIComponent(a.company_id)}">${esc(title(a.company_name || a.company_id))}</a>` : ''}
        <span class="a-amt ${a.amount < 0 ? 'neg' : ''}">${amt}</span></div>
      <div class="a-what"><span class="kind k-${esc((a.kind || '').replace(/\s/g, '-'))}">${what}</span> · ${esc(title(a.agency || ''))}</div>
      ${a.description ? `<div class="a-desc">${esc(a.description.length > 180 ? a.description.slice(0, 180) + '…' : a.description)}</div>` : ''}
      <div class="a-meta">Action date ${esc(shortDate(a.action_date))} · found ${esc(shortDate(a.found_at))}${a.award_id ? ` · award ${esc(a.award_id)}` : ''}${link ? ` · <a href="${link}" target="_blank" rel="noopener">USAspending</a>` : ''}</div>
    </div>`;
  }
  async function showAlerts() {
    const v = $('#alertsView');
    if (!me) {
      v.innerHTML = `<div class="page-head"><h1>Contract updates</h1></div><p class="empty">Choose who you are to see updates for your companies.<br><br><button class="btn primary" id="alertsWho">Choose banker</button></p>`;
      $('#alertsWho').onclick = () => chooseBanker().then(() => route());
      return;
    }
    v.innerHTML = '<p class="empty">Loading…</p>';
    let d;
    try { d = await api(`/api/alerts?min=${alertMin()}`); } catch (e) { v.innerHTML = `<p class="empty">${esc(e.message)}</p>`; return; }
    const lc = d.last_check;
    const checked = d.checking ? 'Checking USAspending now…' : lc ? `Last checked ${new Date(lc.at).toLocaleString()}` : 'Not checked yet';
    v.innerHTML = `<div class="page-head"><h1>Contract updates</h1>
        <p class="sub">New awards, modifications and subcontracts for the ${d.watching.toLocaleString()} compan${d.watching === 1 ? 'y' : 'ies'} assigned to ${esc(me.name)}. ${checked}. Checked daily.</p>
        <div class="head-actions">
          <select id="alertMin" aria-label="Which updates to show">${ALERT_MINS.map(([v, l]) => `<option value="${v}" ${v === alertMin() ? 'selected' : ''}>${l}</option>`).join('')}</select>
          <button class="btn small" id="alertsRead" ${d.unread ? '' : 'disabled'}>Mark all read</button>
          <button class="btn small" id="alertsCheck" ${d.checking ? 'disabled' : ''}>Check now</button>
        </div></div>
      <div class="alerts">${d.alerts.map((a) => alertRow(a, true)).join('') ||
        `<p class="empty">${d.watching ? 'No updates yet at this size. New ones show up here after the daily check.' : 'No companies are assigned to you yet. Assign yourself as account owner on a company page to get updates for it.'}</p>`}</div>
      <p class="note pad">Defense Department contract actions reach USAspending about 90 days after they’re signed, so for defense work the action date is usually a few months before the date it was found. Subcontracts are reported by the prime contractor.</p>`;
    $('#alertMin').onchange = () => { store.set('gcp_alert_min', +$('#alertMin').value); refreshBell(); showAlerts(); };
    $('#alertsRead').onclick = async () => { await api('/api/alerts/read', {method: 'POST', json: {all: true, min: alertMin()}}); refreshBell(); showAlerts(); };
    $('#alertsCheck').onclick = async () => {
      $('#alertsCheck').disabled = true;
      await api('/api/alerts/check', {method: 'POST', json: {}});
      toast('Checking USAspending for updates. This takes a minute or two.');
      setTimeout(() => { if (location.hash === '#/alerts') showAlerts(); refreshBell(); }, 60000);
    };
    // Opening an update marks it read.
    v.querySelector('.alerts').onclick = (e) => {
      const row = e.target.closest('.alert.unread'); if (!row) return;
      row.classList.remove('unread');
      api('/api/alerts/read', {method: 'POST', json: {ids: [+row.dataset.id]}}).then(refreshBell).catch(() => {});
    };
  }
  function companyAlertsPanel(d) {
    const list = d.alerts || [];
    if (!list.length) return '';
    return `<div class="panel"><h2>Recent contract updates</h2><div class="alerts compact">${list.slice(0, 10).map((a) => alertRow(a, false)).join('')}</div>
      <p class="note">Checked daily while this company has an account owner.</p></div>`;
  }

  /* ---------- who is using the app ---------- */
  async function loadBankers() { try { bankers = await api('/api/bankers'); } catch { bankers = []; } }
  function meButton() {
    const b = $('#meBtn');
    b.textContent = me ? me.name.split(/\s+/).map((x) => x[0]).join('').slice(0, 2).toUpperCase() : '?';
    b.title = me ? `Using GovConPro as ${me.name}` : 'Choose who you are';
  }
  function setMe(b) {
    me = b ? {id: b.id, name: b.name} : null;
    store.set('gcp_banker', me); meButton(); refreshBell();
  }
  function newBanker() {
    return ask({title: 'Add a banker', label: 'Name', ok: 'Add banker'}).then(async (name) => {
      if (!name) return null;
      try { const b = await api('/api/bankers', {method: 'POST', json: {name}}); await loadBankers(); return b; }
      catch (e) { toast(e.message); return null; }
    });
  }
  // Resolves with the chosen banker, or null if the dialog was closed.
  function chooseBanker() {
    return new Promise(async (resolve) => {
      await loadBankers();
      const dlg = $('#dlg');
      dlg.innerHTML = `<form method="dialog" class="form" id="meForm"><h2>Who’s using GovConPro?</h2>
        <p class="sub">Pick your name. It’s saved on this device, used as the default account owner, and shown on the changes you make.</p>
        <div class="pick">${bankers.map((b) => `<button type="button" class="pick-row ${me && me.id === b.id ? 'on' : ''}" data-id="${b.id}">${esc(b.name)}</button>`).join('') || '<p class="note">No bankers yet. Add yourself below.</p>'}</div>
        <div class="row"><input id="meNew" placeholder="Add a banker: full name" autocomplete="off"><button type="button" class="btn small" id="meAdd">Add</button></div>
        <p class="err" id="meErr"></p>
        <div class="sheet-foot">${me ? '<button type="button" class="btn ghost" id="meOut">Not me</button>' : '<span></span>'}<button type="button" class="btn ghost" id="meClose">Close</button></div></form>`;
      let done = false;
      const finish = (b) => { if (done) return; done = true; dlg.close(); resolve(b); };
      dlg.onclose = () => finish(me);
      $('#meForm').onclick = (e) => {
        const row = e.target.closest('.pick-row'); if (!row) return;
        const b = bankers.find((x) => String(x.id) === row.dataset.id); setMe(b); finish(b);
      };
      $('#meAdd').onclick = async () => {
        const name = $('#meNew').value.trim(); if (!name) return;
        try { const b = await api('/api/bankers', {method: 'POST', json: {name}}); await loadBankers(); setMe(b); finish(b); }
        catch (e) { $('#meErr').textContent = e.message; }
      };
      $('#meNew').onkeydown = (e) => { if (e.key === 'Enter') { e.preventDefault(); $('#meAdd').click(); } };
      if ($('#meOut')) $('#meOut').onclick = () => { setMe(null); finish(null); };
      $('#meClose').onclick = () => finish(me);
      dlg.showModal();
    });
  }
  $('#meBtn').onclick = () => chooseBanker().then(() => route());

  // Small text prompt and confirm dialogs (browser prompt()/confirm() block the page).
  function ask({title: t, label, value = '', ok = 'OK', hint = ''}) {
    return new Promise((resolve) => {
      const dlg = $('#dlg');
      dlg.innerHTML = `<form method="dialog" class="form" id="askForm"><h2>${esc(t)}</h2><label class="lbl" for="askIn">${esc(label)}</label>
        <input id="askIn" class="full" autocomplete="off" value="${esc(value)}">${hint ? `<p class="note">${esc(hint)}</p>` : ''}
        <div class="sheet-foot"><button type="button" class="btn ghost" id="askNo">Cancel</button><button class="btn primary">${esc(ok)}</button></div></form>`;
      let done = false;
      const finish = (v) => { if (done) return; done = true; dlg.close(); resolve(v); };
      dlg.onclose = () => finish(null);
      $('#askForm').onsubmit = (e) => { e.preventDefault(); finish($('#askIn').value.trim() || null); };
      $('#askNo').onclick = () => finish(null);
      dlg.showModal(); $('#askIn').focus();
    });
  }
  function confirmDlg(msg, ok) {
    return new Promise((resolve) => {
      const dlg = $('#dlg');
      dlg.innerHTML = `<form method="dialog" class="form"><p>${esc(msg)}</p><div class="sheet-foot"><button type="button" class="btn ghost" id="cNo">Cancel</button><button type="button" class="btn danger" id="cYes">${esc(ok)}</button></div></form>`;
      let done = false;
      const finish = (v) => { if (done) return; done = true; dlg.close(); resolve(v); };
      dlg.onclose = () => finish(false);
      $('#cNo').onclick = () => finish(false); $('#cYes').onclick = () => finish(true);
      dlg.showModal();
    });
  }

  /* ---------- info + status ---------- */
  $('#infoBtn').onclick = () => {
    const m = meta || {};
    const loaded = Object.entries(m.loaded || {}).map(([s, x]) => `${s} FY${x.first_fy}–${x.last_fy}`).join(', ') || 'none yet';
    $('#infoDlg').innerHTML = `<h2>About the data</h2>
      <p><b>Source:</b> USAspending.gov prime contract transactions (FY2001 on) and subcontracts (FY2010 on), for companies located in ${esc((m.states || []).join(', '))}. Contact details come from SAM.gov.</p>
      <p><b>Loaded so far:</b> ${esc(loaded)}. ${m.companies ? m.companies.toLocaleString() + ' companies.' : ''}</p>
      <p><b>“Federal $”</b> is prime contract obligations plus reported subcontract dollars in a fiscal year (Oct–Sep). It is federal revenue only, not total company revenue. Area totals use prime dollars only, so subcontracts aren’t counted twice.</p>
      <p><b>Companies</b> are rolled up to their parent using USAspending’s parent UEI. The HQ is the parent’s registered address; every other UEI is listed under “Other locations”.</p>
      <p><b>Size bands</b> use the best of the last three complete fiscal years. The default view hides companies with $2B+ in a year.</p>
      <p><b>Last refresh:</b> ${esc(m.last_refresh ? new Date(m.last_refresh).toLocaleString() : 'in progress')}. Data refreshes weekly. SAM.gov lookups left today: ${m.sam?.configured ? m.sam.requests_left_today : 'not set up'}.</p>
      <p><a href="/api/export.csv?${params()}">Download current list as CSV</a></p>
      <form method="dialog"><button class="btn primary">Close</button></form>`;
    $('#infoDlg').showModal();
  };
  function showStatus() {
    const r = meta?.refresh;
    const bar = $('#statusBar');
    if (r?.running) {
      bar.hidden = false;
      bar.textContent = `Updating data: ${r.stage}${r.files_total ? ` (${r.files_done}/${r.files_total} files)` : ''}. Results fill in as files arrive.`;
    } else bar.hidden = true;
  }
  async function loadMeta() {
    try { meta = await api('/api/meta'); showStatus(); } catch {}
  }
  setInterval(async () => { const was = meta?.refresh?.running; await loadMeta(); if (!$('#coverage').hidden) coverage(); if (was && !meta?.refresh?.running) refresh(); }, 30000);

  /* ---------- routing ---------- */
  async function route() {
    const h = location.hash || '#/list';
    let [, view, arg] = h.split('/');
    view = view || 'list';
    const listLike = ['list', 'mine'].includes(view) || (view === 'lists' && arg);
    if (view !== 'alerts') $('#alertsView').hidden = true;
    // List and Map are two ways of showing the same search, under one "Search" tab.
    const tab = view === 'list' || view === 'map' ? 'search' : view;
    document.querySelectorAll('.views a').forEach((a) => a.classList.toggle('on', a.dataset.view === tab));
    $('#searchMode').hidden = tab !== 'search';
    document.querySelectorAll('#searchMode a').forEach((a) => a.classList.toggle('on', a.dataset.mode === view));
    if (tab === 'search') { store.set('gcp_search_view', view); $('#searchTab').href = `#/${view}`; }
    $('#listView').hidden = !listLike;
    $('#mapView').hidden = view !== 'map';
    $('#listsView').hidden = !(view === 'lists' && !arg);
    $('#detailView').hidden = view !== 'company';
    $('#alertsView').hidden = view !== 'alerts';
    $('#coverage').hidden = !(view === 'list' || view === 'map');
    if (!$('#coverage').hidden) coverage();
    $('#bellBtn').classList.toggle('on', view === 'alerts');
    $('#toolbar').hidden = view === 'company' || view === 'alerts' || (view === 'lists' && !arg);
    $('#nearBtn').hidden = false;
    if (view === 'company') return showCompany(decodeURIComponent(arg || ''));
    if (view === 'alerts') return showAlerts();
    if (view === 'lists' && !arg) return showLists();
    lastListHash = h;
    if (view === 'map') { mode = {kind: 'all'}; $('#filterBtn').hidden = false; return loadMap(); }
    if (view === 'mine') mode = {kind: 'mine'};
    else if (view === 'lists') {
      mode = {kind: 'list', id: +arg, name: ''};
      try { mode.name = (await api('/api/lists')).find((l) => l.id === +arg)?.name || 'List'; } catch {}
    } else mode = {kind: 'all'};
    pageHead();
    return loadList(true);
  }
  window.addEventListener('hashchange', route);
  $('#searchTab').href = `#/${store.get('gcp_search_view', 'list')}`;  // Search reopens List or Map, whichever was last used
  (async () => { meButton(); nearLabel(); refreshBell(); await Promise.all([loadMeta(), loadBankers()]);
    if (me && !bankers.some((b) => b.id === me.id)) setMe(null);  // banker was removed
    filterCount(); route(); })();
})();

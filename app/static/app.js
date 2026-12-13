/* GovConPro single-page app: list, map and company detail. No build step. */
(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const BANDS = ['Under $1M', '$1-10M', '$10-50M', '$50-250M', '$250M-2B', '$2B+'];
  const TARGET_BANDS = BANDS.slice(0, 5);
  const FLAGS = {small: 'Small business', c8a: '8(a)', woman: 'Woman-owned', sdvosb: 'SDVOSB', veteran: 'Veteran-owned', hubzone: 'HUBZone', minority: 'Minority-owned'};
  const SHORT = {small: 'Small', c8a: '8(a)', woman: 'WOSB', sdvosb: 'SDVOSB', veteran: 'Veteran', hubzone: 'HUBZone', minority: 'Minority'};
  const BAND_COLORS = {'Under $1M': '#9fb3cf', '$1-10M': '#5b84b8', '$10-50M': '#2c5d99', '$50-250M': '#16335c', '$250M-2B': '#d4a944', '$2B+': '#b0412e'};

  const saved = (() => { try { return JSON.parse(localStorage.getItem('gcp_filters') || 'null'); } catch { return null; } })();
  const F = Object.assign({q: '', states: [], bands: [...TARGET_BANDS], flags: [], active: false, naics: '', sort: 'rev_latest', bbox: ''}, saved || {});
  F.bbox = '';
  let meta = null, rows = [], total = 0, offset = 0, map = null, cluster = null, lastListHash = '#/list';

  const money = (v) => {
    const a = Math.abs(v || 0), sign = v < 0 ? '−' : '';
    if (a >= 1e9) return `${sign}$${(a / 1e9).toFixed(a >= 1e10 ? 1 : 2)}B`;
    if (a >= 1e6) return `${sign}$${(a / 1e6).toFixed(a >= 1e8 ? 0 : 1)}M`;
    if (a >= 1e3) return `${sign}$${Math.round(a / 1e3)}K`;
    return `${sign}$${Math.round(a)}`;
  };
  const title = (s) => String(s || '').toLowerCase().replace(/\b([a-z])/g, (m) => m.toUpperCase())
    .replace(/\b(Llc|Inc|Lp|Llp|Pllc|Usa|Us|Jv|Ii|Iii|Iv|Dba|Pc|Ltd|Co)\b/g, (m) => m.toUpperCase().replace('LTD', 'Ltd').replace('CO', 'Co'));
  const saveF = () => { try { localStorage.setItem('gcp_filters', JSON.stringify({...F, bbox: ''})); } catch {} };

  async function api(path, opts) {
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
    if (F.bbox) p.set('bbox', F.bbox);
    p.set('sort', F.sort);
    for (const [k, v] of Object.entries(extra)) p.set(k, v);
    return p.toString();
  };

  /* ---------- filters ---------- */
  function chipRow(el, items, selected, labelFn = (x) => x) {
    el.innerHTML = items.map((x) => `<button type="button" class="chip ${selected.includes(x) ? 'on' : ''}" data-v="${esc(x)}">${esc(labelFn(x))}</button>`).join('');
    el.onclick = (e) => { const b = e.target.closest('.chip'); if (b) b.classList.toggle('on'); };
  }
  const picked = (el) => [...el.querySelectorAll('.chip.on')].map((b) => b.dataset.v);
  function openFilters() {
    chipRow($('#stateChips'), meta?.states || [], F.states);
    chipRow($('#bandChips'), BANDS, F.bands);
    chipRow($('#flagChips'), Object.keys(FLAGS), F.flags, (k) => FLAGS[k]);
    $('#active').checked = F.active;
    $('#naics').value = F.naics;
    $('#filters').hidden = false;
  }
  function filterCount() {
    const n = F.states.length + F.flags.length + (F.active ? 1 : 0) + (F.naics ? 1 : 0) +
      (F.bands.join() === TARGET_BANDS.join() ? 0 : 1);
    $('#filterCount').textContent = n || '';
  }
  $('#filterBtn').onclick = openFilters;
  $('#closeFilters').onclick = () => { $('#filters').hidden = true; };
  $('#filters').onclick = (e) => { if (e.target.id === 'filters') $('#filters').hidden = true; };
  $('#resetFilters').onclick = () => { Object.assign(F, {states: [], bands: [...TARGET_BANDS], flags: [], active: false, naics: ''}); openFilters(); };
  $('#applyFilters').onclick = () => {
    F.states = picked($('#stateChips')); F.bands = picked($('#bandChips')); F.flags = picked($('#flagChips'));
    F.active = $('#active').checked; F.naics = $('#naics').value.trim();
    $('#filters').hidden = true; refresh();
  };
  let qTimer;
  $('#q').value = F.q;
  $('#q').oninput = () => { clearTimeout(qTimer); qTimer = setTimeout(() => { F.q = $('#q').value.trim(); refresh(); }, 300); };
  $('#sort').value = F.sort;
  $('#sort').onchange = () => { F.sort = $('#sort').value; refresh(); };

  function refresh() {
    saveF(); filterCount();
    if (location.hash.startsWith('#/map')) loadMap(); else loadList(true);
  }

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
    return `<a class="card" href="#/company/${encodeURIComponent(r.id)}">
      <div><div class="name">${esc(title(r.name))}</div>
        <div class="where">${esc(title(r.city))}${r.city ? ', ' : ''}${esc(r.state || '')}${r.n_locations > 1 ? ` · ${r.n_locations} locations` : ''}</div></div>
      <div class="money"><div class="rev">${money(rev)}</div><div class="fy">FY${fy} federal $</div>${delta}</div>
      ${t > 0 ? `<div class="split" title="Prime ${money(p)} · Sub ${money(s)}"><i class="p" style="width:${(p / t) * 100}%"></i><i class="s" style="width:${(s / t) * 100}%"></i></div>` : ''}
      <div class="meta"><span class="tag gold">${esc(r.size_band)}</span>${tags}${inactive}<span class="naics">${esc(title(r.top_naics))}</span></div>
    </a>`;
  }

  async function loadList(reset) {
    if (reset) { offset = 0; rows = []; }
    const d = await api(`/api/companies?${params({limit: 50, offset})}`);
    total = d.total; rows = rows.concat(d.rows); offset = rows.length;
    const fy = meta?.latest_fy;
    const area = F.bbox ? ' in the map area' : '';
    $('#summary').innerHTML = `<b>${total.toLocaleString()}</b> companies${area}` +
      (fy ? ` · FY${fy} prime contract $ to these companies: <b>${money(d.area_prime_latest)}</b> <span title="Subcontract dollars are already inside the primes' totals, so area totals count prime dollars only.">ⓘ</span>` : '') +
      (F.bbox ? ` · <a href="#" id="clearArea">Clear map area</a>` : '');
    const ca = $('#clearArea'); if (ca) ca.onclick = (e) => { e.preventDefault(); F.bbox = ''; loadList(true); };
    $('#results').innerHTML = rows.length ? rows.map(card).join('') :
      `<div class="empty">${meta && !meta.companies ? 'Data is still loading for the first time. Check back in a little while.' : 'No companies match these filters.'}</div>`;
    $('#moreBtn').hidden = rows.length >= total;
  }
  $('#moreBtn').onclick = () => loadList(false);

  /* ---------- map ---------- */
  // CARTO basemap, switching to OpenStreetMap's own tiles if CARTO keeps failing.
  function baseLayer(m) {
    const osmAttr = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';
    let errors = 0;
    const carto = L.tileLayer('https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png',
      {maxZoom: 19, subdomains: 'abcd', attribution: osmAttr + ' &copy; <a href="https://carto.com/">CARTO</a>'}).addTo(m);
    carto.on('tileerror', () => {
      if (++errors === 4) { m.removeLayer(carto); L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {maxZoom: 19, attribution: osmAttr}).addTo(m); }
    });
  }
  function ensureMap() {
    if (map) return;
    if (!window.L) { $('#map').innerHTML = '<p class="empty">The map library didn’t load. Check your connection and reload.</p>'; throw new Error('Leaflet missing'); }
    map = L.map('map', {zoomControl: true, preferCanvas: true}).setView([38.6, -77.3], 8);
    baseLayer(map);
    cluster = L.markerClusterGroup({chunkedLoading: true, showCoverageOnHover: false, maxClusterRadius: 50});
    map.addLayer(cluster);
  }
  function sizeMap() {
    const el = $('#map');
    el.style.height = Math.max(320, window.innerHeight - el.getBoundingClientRect().top) + 'px';
    if (map) map.invalidateSize();
  }
  window.addEventListener('resize', () => { if (!$('#mapView').hidden) sizeMap(); });
  async function loadMap() {
    ensureMap();
    sizeMap();
    const pts = await api(`/api/map?${params({bbox: ''}).replace(/&?bbox=[^&]*/, '')}`);
    cluster.clearLayers();
    const fy = meta?.latest_fy;
    const markers = pts.map(([id, name, lat, lon, rev, band]) => {
      const m = L.marker([lat, lon], {icon: L.divIcon({className: '', html: `<div class="pin" style="background:${BAND_COLORS[band] || '#16335c'}"></div>`, iconSize: [14, 14]})});
      m.bindPopup(`<b>${esc(title(name))}</b><br>FY${fy}: ${money(rev)} · ${esc(band)}<br><a href="#/company/${encodeURIComponent(id)}">Open company →</a>`);
      return m;
    });
    cluster.addLayers(markers);
    $('#mapCount').textContent = `${pts.length.toLocaleString()} HQs`;
    if (pts.length && !map._fitted) {
      // Fit to the middle 96% of HQs so a few far-away addresses don't zoom the map out to the whole country.
      const q = (arr, f) => arr[Math.min(arr.length - 1, Math.max(0, Math.floor(f * (arr.length - 1))))];
      const la = pts.map((p) => p[2]).sort((a, b) => a - b), lo = pts.map((p) => p[3]).sort((a, b) => a - b);
      map.fitBounds([[q(la, 0.02), q(lo, 0.02)], [q(la, 0.98), q(lo, 0.98)]], {padding: [10, 10], maxZoom: 11});
      map._fitted = true;
    }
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
        <div class="tags"><span class="tag gold">${esc(d.size_band)}</span>${tags}</div>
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
      <div class="cols">
        <div class="panel"><h2>Headquarters</h2><div id="miniMap" class="minimap"></div><table class="rows">${hq ? loc(hq) : ''}</table>
          ${others.length ? `<h2 style="margin-top:14px">Other locations (${others.length})</h2><table class="rows">${others.slice(0, 50).map(loc).join('')}</table>` : ''}</div>
        <div class="panel"><h2>Top agencies (prime, all years)</h2><table class="rows">${d.agencies.map((a) => `<tr><td>${esc(title(a.agency))}</td><td class="n">${money(a.amount)}</td></tr>`).join('') || '<tr><td class="sub">None</td></tr>'}</table></div>
        <div class="panel"><h2>Top NAICS (prime, all years)</h2><table class="rows">${d.naics.map((a) => `<tr><td>${esc(a.naics)} <span class="sub">${esc(title(a.descr))}</span></td><td class="n">${money(a.amount)}</td></tr>`).join('') || '<tr><td class="sub">None</td></tr>'}</table></div>
        ${d.primes.length ? `<div class="panel"><h2>Primes it subcontracts to</h2><table class="rows">${d.primes.map((a) => `<tr><td>${esc(title(a.prime_name))}</td><td class="n">${money(a.amount)}</td></tr>`).join('')}</table></div>` : ''}
        ${d.officers.length ? `<div class="panel"><h2>Executives reported to USAspending</h2><table class="rows">${d.officers.map((o) => `<tr><td>${esc(o.name)}</td><td class="n sub">as of ${esc((o.last_date || '').slice(0, 7))}</td></tr>`).join('')}</table><p class="note">Highly compensated officers that the company reported with its contracts.</p></div>` : ''}
      </div>
      <p class="note" style="margin-top:16px">Parent UEI ${esc(d.id)} · <a href="https://sam.gov/entity/${encodeURIComponent(d.hq_uei)}/coreData" target="_blank" rel="noopener">SAM.gov entity</a></p>`;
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
  setInterval(async () => { const was = meta?.refresh?.running; await loadMeta(); if (was && !meta?.refresh?.running) refresh(); }, 30000);

  /* ---------- routing ---------- */
  async function route() {
    const h = location.hash || '#/list';
    const [, view, arg] = h.split('/');
    document.querySelectorAll('.views a').forEach((a) => a.classList.toggle('on', a.dataset.view === (view === 'company' ? '' : view || 'list')));
    $('#listView').hidden = view !== 'list' && view !== undefined && view !== '';
    $('#mapView').hidden = view !== 'map';
    $('#detailView').hidden = view !== 'company';
    $('#toolbar').hidden = view === 'company';
    if (view === 'company') { $('#listView').hidden = true; return showCompany(decodeURIComponent(arg || '')); }
    lastListHash = view === 'map' ? '#/map' : '#/list';
    if (view === 'map') return loadMap();
    return loadList(true);
  }
  window.addEventListener('hashchange', route);
  (async () => { await loadMeta(); filterCount(); route(); })();
})();

// ══════════════════════════════════════════════════════════
//  CONFIG
// ══════════════════════════════════════════════════════════
// Server mode: detected by meta tag injected by okami_server.py
const _meta = document.querySelector('meta[name="okami-server"]');
const SERVER_MODE = !!_meta;
const SERVER_BASE = "";  // all API calls are relative: /api/library etc.

// Settings
let S = {
  autoSkipIntro: false,
  autoSkipOutro: false,
  autoNext: true,
  nextEpDelay: 5,
  resumeOffset: 20,
  subLang: 'de',
  streamQuality: 'medium',
  ...JSON.parse(localStorage.getItem('okami_player_settings') || '{}')
};
function saveS() { localStorage.setItem('okami_player_settings', JSON.stringify(S)); }

// Progress: { animeId: { epNumber: { position, completed, updated } } }
let progress = JSON.parse(localStorage.getItem('okami_player_progress') || '{}');
function saveProgress() {
  localStorage.setItem('okami_player_progress', JSON.stringify(progress));
  if (SERVER_MODE) {
    fetch('/api/progress/save', {
      method: 'POST',
      headers: {'Content-Type':'application/json'},
      credentials: 'include',
      body: JSON.stringify(progress)
    }).catch(() => {});
  }
}

// Session
let lastSession = JSON.parse(localStorage.getItem('okami_player_session') || 'null');
function saveSession(id, epIdx, pos) {
  lastSession = {id, epIdx, pos};
  localStorage.setItem('okami_player_session', JSON.stringify(lastSession));
}

// ══════════════════════════════════════════════════════════
//  LIBRARY LOADING
// ══════════════════════════════════════════════════════════
let library = [];       // array of series objects from series.json
let filtered = [];      // current search results
let _lib_map  = {};     // id → series for fast lookup

// ── Social state ──────────────────────────────────────────────────────────
let _curProfile   = null;
let _curFriends   = [];
let _curChatFriend= null;
let _chatPollInt  = null;
let _curSeriesPage= null; // series currently shown in series page
let _myRatings    = JSON.parse(localStorage.getItem('okami_ratings') || '{}'); // seriesId → rating
let _offlineProgress = JSON.parse(localStorage.getItem('okami_offline_prog') || '{}');
let _unreadPollInt = null;

async function loadLibrary() {
  document.getElementById('loading-state').style.display = 'block';
  document.getElementById('empty-state').style.display  = 'none';
  document.getElementById('lib-header').style.display   = 'none';

  if (SERVER_MODE) {
    // Server mode: always fetch fresh — localStorage is just a skeleton for instant paint
    const cached = localStorage.getItem('okami_player_library');
    if (cached) {
      try {
        library = JSON.parse(cached).map(normalizeSeriesFromAdmin);
        filtered = [...library];
        renderGrid(filtered);  // instant paint from cache
      } catch {}
    }

    try {
      const [libR, progR] = await Promise.all([
        fetch('/api/library'),
        fetch('/api/progress')
      ]);
      if (!libR.ok) throw new Error(`/api/library returned ${libR.status}`);
      const libData = await libR.json();
      library = (Array.isArray(libData) ? libData : []).map(normalizeSeriesFromAdmin);
      // Always overwrite cache with fresh server data
      localStorage.setItem('okami_player_library', JSON.stringify(libData));
      localStorage.setItem('okami_library_cache',  JSON.stringify(libData));

      const serverProg = progR.ok ? ((await progR.json()) || {}) : {};
      for (const [sid, eps] of Object.entries(serverProg)) {
        if (!progress[sid]) progress[sid] = {};
        for (const [epn, p] of Object.entries(eps)) {
          if (!progress[sid][epn] || p.updated > (progress[sid][epn]?.updated||0))
            progress[sid][epn] = p;
        }
      }
    } catch(e) {
      console.error('Server library fetch failed:', e);
      // Keep whatever we rendered from cache — don't wipe it
    }

  } else {
    // file:// mode — read from admin's localStorage
    const adminLib = localStorage.getItem('okami_admin_lib');
    library = adminLib ? JSON.parse(adminLib).map(normalizeSeriesFromAdmin) : [];
  }

  filtered = [...library];
  renderGrid(filtered);
  updateContinueBtn();
}

// Normalize admin JSON format → player format
function proxyCover(url) {
  if (!url) return null;
  // Proxy external URLs through server to avoid COEP header issues
  if (SERVER_MODE && url.startsWith('http')) return `/api/proxy/image?url=${encodeURIComponent(url)}`;
  return url;
}

function normalizeSeriesFromAdmin(s) {
  return {
    id:          s.id,
    title:       s.title,
    cover:       proxyCover(s.cover) || null,
    year:        s.year   || null,
    description: s.description || '',
    genres:      s.genres || [],
    type:        s.type || s.category || '',
    status:      s.status || '',
    studio:      s.studio || '',
    malId:       s.malId  || null,
    folderPath:  s.folderPath || null,
    subsPathEn:  s.subsPathEn || null,
    subsPathDe:  s.subsPathDe || null,
    nextSeriesId: s.nextSeriesId || null,
    defaultIntro: s.defaultIntro || null,
    defaultOutro: s.defaultOutro || null,
    episodes: (s.episodes || []).map(ep => ({
      number:    ep.number,
      title:     ep.title || `Episode ${ep.number}`,
      file:      ep.file  || null,
      duration:  ep.duration || null,
      thumbnail: ep.thumbnail || null,
      intro:     ep.intro || s.defaultIntro || null,
      outro:     ep.outro || s.defaultOutro || null,
      subtitles: ep.subtitles || {},
    }))
  };
}

// ── STORAGE BAR ──────────────────────────────────────────────────────────────
function fmtBytes(b) {
  if (b >= 1e12) return (b/1e12).toFixed(1) + ' TB';
  if (b >= 1e9)  return (b/1e9).toFixed(1) + ' GB';
  if (b >= 1e6)  return (b/1e6).toFixed(1) + ' MB';
  return (b/1e3).toFixed(0) + ' KB';
}
async function loadStorageBar() {
  if (!SERVER_MODE) return;
  try {
    const d = await fetch('/api/storage', {credentials:'include'}).then(r=>r.json());
    if (!d.ok) return;
    const pct  = Math.round((d.used / d.total) * 100);
    const wrap = document.getElementById('storage-bar-wrap');
    const fill = document.getElementById('storage-fill');
    const text = document.getElementById('storage-text');
    if (!wrap) return;
    text.textContent   = fmtBytes(d.used) + ' / ' + fmtBytes(d.total);
    fill.style.width   = pct + '%';
    fill.className     = 'storage-fill' + (pct > 90 ? ' danger' : pct > 75 ? ' warn' : '');
  } catch {}
}

// ── NOT INTERESTED ───────────────────────────────────────────────────────────
async function toggleNotInterested(seriesId, cardEl) {
  const current   = _userStatus[seriesId] || '';
  const newStatus = current === 'not_interested' ? '' : 'not_interested';
  _userStatus[seriesId] = newStatus;

  // Update card visually
  if (cardEl) {
    const btn = cardEl.querySelector('.card-not-interested');
    if (newStatus === 'not_interested') {
      cardEl.classList.add('not-interested-active');
      if (btn) btn.textContent = '↩';
    } else {
      cardEl.classList.remove('not-interested-active');
      if (btn) btn.textContent = '✕';
    }
  }

  // Save to server
  await fetch('/api/series/set-status', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({seriesId, status: newStatus}),
    credentials:'include'
  }).catch(()=>{});

  // Check if active filter is now empty → go home
  const niFilterActive  = _activeFilters.userStatus.has('not_interested');
  const canFilterActive = _activeFilters.userStatus.has('cancelled');
  const niCount  = Object.values(_userStatus).filter(v => v === 'not_interested').length;
  const canCount = Object.values(_userStatus).filter(v => v === 'cancelled').length;

  if ((niFilterActive && niCount === 0) || (canFilterActive && canCount === 0)) {
    clearFilters(); // filter is now empty → go back to homepage
  } else {
    buildFilterBar();
    applyFilters();
  }
}

// ── FILTERS ──────────────────────────────────────────────────────────────────
const _activeFilters = {
  genres:     new Set(),
  types:      new Set(),
  status:     new Set(),
  decades:    new Set(),
  userStatus: new Set(),  // watching, completed, all
};
let _userProgress = {};  // seriesId -> {watching, completed, manual}
let _userStatus   = {};  // seriesId -> "cancelled"|"not_interested"|""
let _searchQ = '';

// Fixed type/category pills (not derived from library)
const TYPE_PILLS = ['Anime','Hollywood','Bollywood','K-Drama','Donghua','Animation','Documentary'];
const STATUS_PILLS = ['Ongoing','Finished','Upcoming'];

function buildFilterBar() {
  const nav = document.getElementById('filter-nav');
  if (!nav) return;

  // Keep the header and storage bar, rebuild sections after it
  const head    = nav.querySelector('.fnav-head');
  nav.innerHTML = '';
  nav.appendChild(head);

  const allGenres = [...new Set(library.flatMap(s => s.genres || []))].sort();
  const years     = library.map(s => s.year).filter(Boolean).map(Number);
  const decades   = [...new Set(years.map(y => Math.floor(y/10)*10))].sort((a,b)=>b-a);

  const countFor = (category, value) => {
    return library.filter(s => {
      if (category === 'userStatus') {
        const sp = _userProgress[s.id] || {};
        const st = _userStatus[s.id] || '';
        if (value === 'watching')       return sp.watching;
        if (value === 'completed')      return sp.completed;
        if (value === 'cancelled')      return st === 'cancelled';
        if (value === 'not_interested') return st === 'not_interested';
      }
      if (category === 'genres'  && !(s.genres||[]).some(g=>g===value)) return false;
      if (category === 'types') {
        const st=(s.type||s.category||'').toLowerCase(), sg=(s.genres||[]).map(g=>g.toLowerCase());
        if(!st.includes(value.toLowerCase())&&!sg.some(g=>g.includes(value.toLowerCase()))) return false;
      }
      if (category === 'status'  && !(s.status||'').toLowerCase().includes(value.toLowerCase())) return false;
      if (category === 'decades' && (s.year?String(Math.floor(Number(s.year)/10)*10):'')!==value) return false;
      return true;
    }).length;
  };

  const addSection = (label, items, category) => {
    const sec = document.createElement('div');
    sec.className = 'fnav-section';
    const lbl = document.createElement('div');
    lbl.className = 'fnav-label';
    lbl.textContent = label;
    sec.appendChild(lbl);
    items.forEach(([text, value]) => {
      const count = countFor(category, value);
      if (count === 0) return; // hide empty options
      const p = document.createElement('button');
      p.className = 'fpill';
      p.dataset.cat = category;
      p.dataset.val = value;
      const bar = document.createElement('span'); bar.className = 'fpill-bar';
      const dot = document.createElement('span'); dot.className = 'fpill-dot';
      const cnt = document.createElement('span'); cnt.className = 'fpill-count'; cnt.textContent = count;
      p.appendChild(bar);
      p.appendChild(dot);
      p.appendChild(document.createTextNode(text));
      p.appendChild(cnt);
      p.onclick = () => toggleFilter(category, value, p);
      sec.appendChild(p);
    });
    if (sec.querySelectorAll('.fpill').length) nav.appendChild(sec);
  };

  addSection('My Library', [
    ['Watching',       'watching'],
    ['Completed',      'completed'],
    ['Cancelled',      'cancelled'],
    ['Not Interested', 'not_interested'],
  ], 'userStatus');
  addSection('Category', TYPE_PILLS.map(t=>[t,t]), 'types');
  addSection('Status',   STATUS_PILLS.map(s=>[s,s]), 'status');
  if (allGenres.length) addSection('Genre', allGenres.map(g=>[g,g]), 'genres');
  if (decades.length)   addSection('Decade', decades.map(d=>[d+'s', String(d)]), 'decades');
}

function toggleMobileFilters(e) {
  if (window.innerWidth > 768) return;
  const nav   = document.getElementById('filter-nav');
  const arrow = document.getElementById('fnav-mob-arrow');
  if (!nav) return;
  nav.classList.toggle('mob-open');
  const isOpen = nav.classList.contains('mob-open');
  if (arrow) {
    arrow.style.display    = 'inline';
    arrow.style.transform  = isOpen ? 'rotate(0deg)' : 'rotate(180deg)';
  }
}

function toggleFilter(cat, val, el) {
  // Close mobile drawer after selecting
  if (window.innerWidth <= 768) {
    document.getElementById('filter-nav')?.classList.remove('mob-open');
  }
  const set = _activeFilters[cat];
  if (set.has(val)) {
    set.delete(val);
    el.classList.remove('active');
  } else {
    set.add(val);
    el.classList.add('active');
  }
  const hasAny = Object.values(_activeFilters).some(s => s.size > 0);
  const clearBtn = document.getElementById('fnav-clear');
  if (clearBtn) clearBtn.style.display = hasAny ? 'inline' : 'none';
  applyFilters();
}

function clearFilters() {
  Object.values(_activeFilters).forEach(s => s.clear());
  document.querySelectorAll('.fpill.active').forEach(p => p.classList.remove('active'));
  const clearBtn = document.getElementById('fnav-clear');
  if (clearBtn) clearBtn.style.display = 'none';
  applyFilters();
}

function applyFilters() {
  const q       = _searchQ.toLowerCase();
  const genres  = _activeFilters.genres;
  const types   = _activeFilters.types;
  const status  = _activeFilters.status;
  const decades = _activeFilters.decades;

  const userStatus = _activeFilters.userStatus;
  filtered = library.filter(s => {
    if (q && !s.title.toLowerCase().includes(q) &&
        !(s.genres||[]).some(g => g.toLowerCase().includes(q))) return false;
    if (genres.size && !(s.genres||[]).some(g => genres.has(g))) return false;
    if (types.size) {
      const sType=(s.type||s.category||'').toLowerCase(), sGenres=(s.genres||[]).map(g=>g.toLowerCase());
      if(![...types].some(t=>sType.includes(t.toLowerCase())||sGenres.some(g=>g.includes(t.toLowerCase())))) return false;
    }
    if (status.size) {
      if(![...status].some(st=>(s.status||'').toLowerCase().includes(st.toLowerCase()))) return false;
    }
    if (decades.size) {
      if(!decades.has(s.year?String(Math.floor(Number(s.year)/10)*10):'')) return false;
    }
    // User library status filter
    if (userStatus.size) {
      const sp = _userProgress[s.id] || {};
      const st = _userStatus[s.id] || '';

      // Union mode: keep series if it matches ANY selected status
      const ok =
        (userStatus.has('watching')       && sp.watching  && st !== 'not_interested') ||
        (userStatus.has('completed')      && sp.completed) ||
        (userStatus.has('cancelled')      && st === 'cancelled') ||
        (userStatus.has('not_interested') && st === 'not_interested');
      if (!ok) return false;
    } else {
      // No filter active — hide cancelled and not-interested from default view
      const st = _userStatus[s.id] || '';
      if (st === 'cancelled' || st === 'not_interested') return false;
    }
    return true;
  });
  renderGrid(filtered);
}

function filterLibrary(q) {
  _searchQ = q.trim();
  applyFilters();
}

// ══════════════════════════════════════════════════════════
//  GRID RENDER
// ══════════════════════════════════════════════════════════
let _observer = null;

function renderGrid(series) {
  // Update lookup map
  _lib_map = {};
  library.forEach(s => _lib_map[s.id] = s);
  const grid   = document.getElementById('series-grid');
  const header = document.getElementById('lib-header');
  const empty  = document.getElementById('empty-state');
  const loading= document.getElementById('loading-state');

  loading.style.display = 'none';

  if (!series.length) {
    empty.style.display  = 'flex';
    header.style.display = 'none';
    grid.innerHTML = '';
    return;
  }
  empty.style.display  = 'none';
  header.style.display = 'flex';
  document.getElementById('lib-count').textContent = series.length + ' series';

  // Set up lazy cover observer
  if (!_observer) {
    _observer = new IntersectionObserver(entries => {
      for (const e of entries) {
        if (!e.isIntersecting) continue;
        const card = e.target;
        const url  = card.dataset.cover;
        if (!url) { _observer.unobserve(card); continue; }
        const thumb = card.querySelector('.card-thumb');
        const shim  = thumb?.querySelector('.card-shimmer');
        const img   = new Image();
        img.src     = url;
        img.onload  = () => { if (shim) shim.replaceWith(img); else thumb?.prepend(img); };
        img.onerror = () => { if (shim) shim.style.background = 'var(--surface)'; };
        img.style.cssText = 'width:100%;height:100%;object-fit:cover;display:block;';
        delete card.dataset.cover;
        _observer.unobserve(card);
      }
    }, {rootMargin: '300px'});
  }

  // Re-use existing cards keyed by data-id
  const existing = new Map();
  grid.querySelectorAll('[data-id]').forEach(c => existing.set(c.dataset.id, c));

  series.forEach(s => {
    let card = existing.get(s.id);
    if (card) { existing.delete(s.id); updateCard(card, s); return; }

    card = document.createElement('div');
    card.className = 'card';
    card.dataset.id = s.id;
    buildCard(card, s);
    grid.appendChild(card);
  });

  // Remove stale cards
  existing.forEach(c => c.remove());
}

function buildCard(card, s) {
  const prog    = progress[s.id] || {};
  const watched = Object.values(prog).filter(p => p?.completed).length;
  const total   = s.episodes.length;
  const pct     = total > 0 ? (watched / total) * 100 : 0;

  // Find resume episode
  let resumeIdx = 0, resumePos = 0, resumeLabel = '';
  for (let i = 0; i < s.episodes.length; i++) {
    const p = prog[s.episodes[i].number];
    if (!p || (!p.completed && !p.position)) { resumeIdx = i; break; }
    if (p && !p.completed && p.position > 0) {
      resumeIdx = i; resumePos = p.position;
      resumeLabel = `Ep ${s.episodes[i].number} · ${fmt(Math.max(0, resumePos - (S.resumeOffset||20)))}`;
      break;
    }
  }
  if (lastSession?.id === s.id && lastSession.epIdx != null) {
    resumeIdx = lastSession.epIdx;
    const ep  = s.episodes[resumeIdx];
    const p   = ep ? prog[ep.number] : null;
    if (p?.position > 0 && !p.completed) {
      resumePos   = p.position;
      resumeLabel = `Ep ${ep.number} · ${fmt(Math.max(0, resumePos - (S.resumeOffset||20)))}`;
    }
  }

  const hasProgress = watched > 0 || resumePos > 0;
  const btnLabel    = hasProgress ? '▶ Continue' : '▶ Start';
  const isNI        = (_userStatus[s.id] === 'not_interested');
  if (isNI) card.classList.add('not-interested-active');

  card.innerHTML = `
    <div class="card-thumb" onclick="location.href='/series/${esc(s.id)}'"  style="cursor:pointer">
      <div class="card-shimmer"></div>
      <div class="pb"><div class="pb-fill" style="width:${pct}%"></div></div>
      ${watched === 0 ? '<div class="badge-new">NEW</div>' : ''}
      <div class="card-overlay"></div>
      <div class="card-play"><svg viewBox="0 0 24 24"><polygon points="5 3 19 12 5 21 5 3"/></svg></div>
      ${resumeLabel ? `<div class="card-resume-badge">${esc(resumeLabel)}</div>` : ''}
      <div class="card-not-interested" title="${isNI ? 'Remove from Not Interested' : 'Not Interested'}"
        onclick="event.stopPropagation();toggleNotInterested('${esc(s.id)}',this.closest('.card'))">${isNI ? '↩' : '✕'}</div>
    </div>
    <div class="card-info">
      <div class="card-title">${esc(s.title)}</div>
      <div class="card-meta">${s.episodes.length} eps${s.year ? ' · ' + s.year : ''}</div>
      <button class="card-continue-btn" onclick="event.stopPropagation();openSeries(_lib_map['${esc(s.id)}'],${resumeIdx})">${esc(btnLabel)}</button>
    </div>`;

  if (s.cover) { card.dataset.cover = s.cover; _observer?.observe(card); }
  // card click = series page (already on thumb), but clicking info area also goes to series page
  card.querySelector('.card-info .card-title').onclick = () => location.href = '/series/' + s.id;
}

function updateCard(card, s) {
  const prog    = progress[s.id] || {};
  const watched = Object.values(prog).filter(p => p?.completed).length;
  const total   = s.episodes.length;
  const pct     = total > 0 ? (watched / total) * 100 : 0;
  const fill    = card.querySelector('.pb-fill');
  if (fill) fill.style.width = pct + '%';
}

// ══════════════════════════════════════════════════════════
//  PLAYER
// ══════════════════════════════════════════════════════════
const video = document.getElementById('main-video');
let curSeries = null;
let curEpIdx  = 0;
let dragging  = false;
let uiTimer   = null;
let lastSave  = 0;
let inIntro   = false, inOutro = false;
let asDone    = {intro:false, outro:false};
let skipTarget= null;
let nepCount  = 0;
let nepTimer  = null;
let sidebarOpen = false;
let _hlsInst    = null;
let _hlsSid     = null;
let _realDur    = 0;
let _hlsPath    = null;   // current file path for HLS restart on seek
let _hlsQuality = 'medium';
let _hlsOffset  = 0;      // start_offset of current HLS session

// Seek to a time — if beyond buffer, restart HLS from that position
async function seekTo(targetTime) {
  // Route through doSkip which handles the full-file HLS model correctly
  skipTarget = targetTime;
  return doSkip();
}
let curEpTs   = null;  // resolved timestamps for current episode

function openSeries(s, forcedStartIdx) {
  curSeries = s;
  const prog = progress[s.id] || {};

  // Use forced index if provided (from Continue button), otherwise find best start
  let startIdx = 0;
  if (forcedStartIdx != null) {
    startIdx = forcedStartIdx;
  } else {
    for (let i = 0; i < s.episodes.length; i++) {
      const p = prog[s.episodes[i].number];
      if (!p || (!p.completed && p.position > 0)) { startIdx = i; break; }
      if (!p) { startIdx = i; break; }
    }
    if (lastSession?.id === s.id && lastSession.epIdx != null) {
      startIdx = lastSession.epIdx;
    }
  }

  history.pushState({ okamiPlayer: true, seriesId: s.id }, '', `#watch/${s.id}`);
  document.getElementById('player').classList.add('active');
  document.getElementById('library-view').style.display = 'none';
  document.getElementById('friends-fab-wrap')?.style && (document.getElementById('friends-fab-wrap').style.display = 'none');
  document.getElementById('msg-fab-wrap')?.style && (document.getElementById('msg-fab-wrap').style.display = 'none');
  document.getElementById('sb-series-title').textContent = s.title;
  loadEp(startIdx);
}

// Timestamp cache: malId:epNumber → {intro, outro}
const tsCache = {};

async function fetchAniSkip(malId, epNum, duration) {
  const key = `${malId}:${epNum}`;
  if (tsCache[key] !== undefined) return tsCache[key];
  try {
    let data;
    if (SERVER_MODE) {
      // Proxy through server to bypass COEP cross-origin restrictions
      const lenParam = duration > 10 ? `&epLen=${Math.round(duration)}` : '';
      const r = await fetch(`/api/proxy/aniskip?malId=${malId}&epNum=${epNum}${lenParam}`);
      data = await r.json();
    } else {
      const lenParam = `&episodeLength=${duration > 10 ? Math.round(duration) : 0}`;
      const r = await fetch(
        `https://api.aniskip.com/v2/skip-times/${malId}/${epNum}?types[]=op&types[]=ed&types[]=mixed-op&types[]=mixed-ed${lenParam}`
      );
      data = await r.json();
    }
    if (!data.found || !data.results?.length) { tsCache[key]=null; return null; }
    const ts = {};
    for (const result of data.results) {
      const type = result.skip_type || result.skipType;
      const iv   = result.interval;
      const start = iv.startTime ?? iv.start_time;
      const end   = iv.endTime   ?? iv.end_time;
      if (type==='op' || type==='mixed-op')  ts.intro = {start, end};
      if (type==='ed' || type==='mixed-ed')  ts.outro = {start, end};
    }
    tsCache[key] = (ts.intro || ts.outro) ? ts : null;
    return tsCache[key];
  } catch { tsCache[key]=null; return null; }
}

// Get timestamps for current episode: JSON file > AniSkip > null
async function resolveTimestamps(ep, duration) {
  // Priority 1: timestamps baked into the series JSON (from .intro.json files)
  if (ep.intro?.end != null || ep.outro?.end != null) {
    return {intro: ep.intro||null, outro: ep.outro||null};
  }
  // Priority 2: AniSkip (needs malId)
  if (curSeries.malId) {
    const ts = await fetchAniSkip(curSeries.malId, ep.number, duration);
    if (ts && (ts.intro || ts.outro)) return ts;
  }
  return null;
}

async function loadEp(idx) {
  if (!curSeries) return;
  const ep = curSeries.episodes[idx];
  if (!ep) return;

  saveProg();

  // If jumping forward, mark all skipped episodes as completed
  // so they don't show as "in progress" and resume positions are cleared
  if (idx > curEpIdx + 1 && curSeries) {
    const prog = progress[curSeries.id] || {};
    let changed = false;
    for (let i = curEpIdx + 1; i < idx; i++) {
      const skipped = curSeries.episodes[i];
      if (!skipped) continue;
      // Only mark as completed if they had some progress (were started)
      // or if they're explicitly being skipped past
      prog[skipped.number] = {
        position:  prog[skipped.number]?.position || 0,
        completed: true,
        updated:   Date.now(),
        skipped:   true,
      };
      changed = true;
    }
    if (changed) {
      progress[curSeries.id] = prog;
      saveProgress();
    }
  }

  // Also clear resume position of the previous episode if we're moving away from it
  // (so it doesn't resume from 18min next time)
  if (curEpIdx !== idx && curSeries) {
    const prevEp = curSeries.episodes[curEpIdx];
    if (prevEp) {
      const prevProg = (progress[curSeries.id] || {})[prevEp.number];
      if (prevProg && !prevProg.completed) {
        // Not completed — keep position so they can resume
        // But if they're jumping forward, mark it completed
        if (idx > curEpIdx) {
          progress[curSeries.id][prevEp.number] = {
            ...prevProg,
            completed: true,
            updated: Date.now(),
          };
          saveProgress();
        }
      }
    }
  }

  curEpIdx = idx;
  inIntro = false; inOutro = false; asDone = {intro:false, outro:false};
  curEpTs = null;
  clearTimeout(nepTimer); hideNep(); hideSkip();
  _realDur = 0;

  stopHls();

  document.getElementById('p-series').textContent = curSeries.title;
  document.getElementById('p-ep').textContent     = ep.title;
  const nxt = curSeries.episodes[idx + 1];
  if (nxt) document.getElementById('nep-title').textContent = nxt.title;

  renderEpSidebar();

  // Resolve JSON-based timestamps immediately (no duration needed for those)
  if (ep.intro?.end != null || ep.outro?.end != null) {
    curEpTs = {intro: ep.intro||null, outro: ep.outro||null};
  }

  if (SERVER_MODE && curSeries.folderPath && ep.file) {
    const folder   = curSeries.folderPath.replace(/[\\/]+$/, '');
    const filePath = folder + (folder.includes('\\') ? '\\' : '/') + ep.file;
    _hlsPath    = filePath;
    _hlsQuality = S.streamQuality || 'medium';
    _hlsOffset  = 0;

    // ── Check OPFS for offline copy first ──────────────────────────────
    const offlineUrl = await getOfflineVideoUrl(curSeries.id, ep.number);
    if (offlineUrl) {
      showToast('▶ Playing offline copy');
      video.src = offlineUrl;
      loadSubtitles(ep);
      curEpTs = await resolveTimestamps(ep, 0);
      const prog = (progress[curSeries.id]||{})[ep.number];
      if (prog?.position && !prog.completed) {
        const rp = Math.max(0, prog.position - (S.resumeOffset||20));
        if (rp > 5) video.currentTime = rp;
      }
      video.play().catch(()=>{});
      setTimeout(() => preloadAhead(curSeries, idx, _hlsQuality), 8000);
      lastSave = 0;
      return;
    }

    // ── Stream via HLS ──────────────────────────────────────────────────
    const sid = `${curSeries.id}_${idx}`;
    _hlsSid = sid;
    try {
      showToast('Starting stream…');
      const r = await fetch(`/api/hls/start?path=${encodeURIComponent(filePath)}&q=${_hlsQuality}&sid=${sid}`);
      if (!r.ok) throw new Error(await r.text());
      const data = await r.json();
      _realDur = data.duration || 0;

      if (Hls.isSupported()) {
        if (_hlsInst) { _hlsInst.destroy(); _hlsInst = null; }
        _hlsInst = new Hls({enableWorker:true, backBufferLength:120});
        _hlsInst.loadSource(data.playlist);
        _hlsInst.attachMedia(video);
        _hlsInst.on(Hls.Events.MANIFEST_PARSED, async () => {
          if (_realDur > 0) {
            try { Object.defineProperty(video,'duration',{get:()=>_realDur,configurable:true}); } catch {}
            document.getElementById('dur-time').textContent = fmt(_realDur);
          }
          curEpTs = await resolveTimestamps(ep, _realDur);
          if (curEpTs?.intro) showToast('Skip timestamps ready');
          // Load subtitles now that the video element is fully set up
          loadSubtitles(ep);

          // Resume position
          const prog = (progress[curSeries.id]||{})[ep.number];
          if (prog?.position && !prog.completed) {
            const rp = Math.max(0, prog.position - (S.resumeOffset || 20));
            if (rp > 5) {
              showToast(`Resuming from ${fmt(rp)}`);
              video.currentTime = rp;
              video.play().catch(()=>{});
              return;
            }
          }
          video.play().catch(()=>{});
        });
        _hlsInst.on(Hls.Events.ERROR, (e, d) => { if (d.fatal) _hlsInst.startLoad(); });
      } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
        video.src = data.playlist;
      } else {
        showToast('HLS not supported'); return;
      }
      // Preload next 2 episodes in background (staggered so it doesn't compete)
      setTimeout(() => preloadAhead(curSeries, idx, _hlsQuality), 8000);
    } catch(e) {
      const m = (e.message||'').match(/<p>(.*?)<\/p>/s);
      showToast(m ? m[1].slice(0,120) : 'Stream failed'); return;
    }
  }
  lastSave = 0;
}

function stopHls() {
  if (_hlsInst) { _hlsInst.destroy(); _hlsInst = null; }
  if (_hlsSid && SERVER_MODE) {
    fetch(`/api/hls/stop?sid=${_hlsSid}`, {method:'POST'}).catch(()=>{});
    _hlsSid = null;
  }
  video.pause(); video.src = '';
}

function exitPlayer() {
  if (_wtRoom) leaveWatchTogether();
  saveProg();
  // Reload so filter bar, grid and profile counts are fresh
  setTimeout(() => location.reload(), 400);
  stopHls();
  curSeries = null;
  document.getElementById('player').classList.remove('active');
  document.getElementById('library-view').style.display = 'block';
  document.getElementById('friends-fab-wrap')?.style && (document.getElementById('friends-fab-wrap').style.display = 'flex');
  document.getElementById('msg-fab-wrap')?.style && (document.getElementById('msg-fab-wrap').style.display = 'flex');
  closeSidebar();
  closeSettings();
  renderGrid(filtered);
  // Clear the #watch/... hash without adding a history entry
  history.replaceState(null, '', location.pathname);
}

// Browser back button → exit player
window.addEventListener('popstate', (e) => {
  if (document.getElementById('player').classList.contains('active')) {
    exitPlayer();
  }
});

function getRealDur() {
  if (_realDur > 0) return _realDur;
  const d = video.duration;
  return (d && isFinite(d)) ? d : 0;
}

// ── Video events ────────────────────────────────────────────────────────────
video.addEventListener('timeupdate', onTU);
video.addEventListener('ended', onEnd);
video.addEventListener('durationchange', () => {
  document.getElementById('dur-time').textContent = fmt(getRealDur());
});
video.addEventListener('play',  () => { document.getElementById('play-ic').style.display='none'; document.getElementById('pause-ic').style.display=''; showUI(); });
video.addEventListener('pause', () => { document.getElementById('play-ic').style.display=''; document.getElementById('pause-ic').style.display='none'; showUI(); });
video.addEventListener('waiting', () => showUI());

let lastSaveT = 0;
function getAbsTime() {
  // Full-file playlist: video.currentTime IS the absolute file position
  return video.currentTime;
}

let _seekPending = false;  // true while waiting for seek segment to buffer

function onTU() {
  const at = getAbsTime();
  const d  = getRealDur();
  // Don't update seek bar while a seek is pending — keep showing target position
  if (!dragging && !_seekPending && d > 0) {
    const p = (at / d) * 100;
    document.getElementById('seek-fill').style.width = p + '%';
    document.getElementById('seek-thumb').style.left = p + '%';
  }
  document.getElementById('cur-time').textContent = _seekPending ? document.getElementById('cur-time').textContent : fmt(at);
  document.getElementById('dur-time').textContent = fmt(d);
  if (at - lastSave > 5) { saveProg(); lastSave = at; }
  checkTs(at, d);
}

function onEnd() {
  saveProg(true);
  if (!curSeries) return;

  // Auto-delete offline copy 2 episodes behind
  if (OFFLINE_SUPPORTED && curSeries) {
    const ep = curSeries.episodes[curEpIdx - 2];
    if (ep) deleteOfflineEpisode(curSeries.id, ep.number).then(() => renderEpSidebar());
  }

  const isLastEp = curEpIdx >= curSeries.episodes.length - 1;
  if (!isLastEp && S.autoNext) {
    // Normal next episode
    startNep();
  } else if (isLastEp && curSeries.nextSeriesId && S.autoNext) {
    // Last episode of season — continue to next season
    const nextSeries = library.find(s => s.id === curSeries.nextSeriesId);
    if (nextSeries) {
      showToast(`Starting ${nextSeries.title}…`);
      setTimeout(() => openSeries(nextSeries), 2000);
    }
  }
}

function saveProg(completed = false) {
  if (!curSeries) return;
  const ep = curSeries.episodes[curEpIdx];
  if (!ep) return;
  const at = getAbsTime(), d = getRealDur();
  if (!progress[curSeries.id]) progress[curSeries.id] = {};

  const existing = progress[curSeries.id][ep.number];

  // Never overwrite with a lower position unless marking completed or already completed
  const newCompleted = completed || (d > 0 && at / d > 0.9);
  const existingPos  = existing?.position || 0;
  const savePos      = newCompleted ? at : Math.max(at, existingPos);

  // Don't save if position is near 0 and we already have a real save
  if (!newCompleted && at < 5 && existingPos > 30) return;

  progress[curSeries.id][ep.number] = {
    position:  savePos,
    completed: newCompleted || existing?.completed || false,
    updated:   Date.now()
  };
  saveProgress();

  // Never save a session with a lower episode index than what's already saved
  const existingSession = lastSession;
  if (existingSession?.id === curSeries.id && existingSession.epIdx > curEpIdx) return;
  saveSession(curSeries.id, curEpIdx, savePos);
}

function clearSeriesSaves() {
  if (!curSeries) { showToast('No series open'); return; }
  if (!confirm(`Reset all progress for "${curSeries.title}"?`)) return;
  delete progress[curSeries.id];
  if (lastSession?.id === curSeries.id) {
    lastSession = null;
    localStorage.removeItem('okami_player_session');
  }
  saveProgress();
  renderEpSidebar();
  showToast('Progress cleared');
}
function loadSubtitles(ep) {
  Array.from(video.querySelectorAll('track')).forEach(t => t.remove());
  if (!SERVER_MODE || !curSeries) return;

  const subs   = ep.subtitles || {};
  const sep    = curSeries.folderPath?.includes('\\') ? '\\' : '/';
  const folder = (curSeries.folderPath || '').replace(/[\\/]+$/, '');

  console.log('[subs] ep.subtitles:', JSON.stringify(subs));
  console.log('[subs] folderPath:', folder);
  console.log('[subs] subsPathEn:', curSeries.subsPathEn);
  console.log('[subs] subsPathDe:', curSeries.subsPathDe);

  // Build tracks — detect actual language from filename to avoid swapped data issues
  const allSubs = [
    { file: subs.en, subFolder: curSeries.subsPathEn },
    { file: subs.de, subFolder: curSeries.subsPathDe },
  ].filter(x => x.file);

  allSubs.forEach(({ file, subFolder }) => {
    const dir  = (subFolder || folder).replace(/[\\/]+$/, '');
    const full = dir + sep + file;
    const url  = `/api/sub?path=${encodeURIComponent(full)}`;

    // Detect language from filename: .ger./.de./.deu. = German, .en./.eng. = English
    let lang, label;
    if (/\.(ger|de|deu)\.(srt|ass|vtt)$/i.test(file)) {
      lang = 'de'; label = 'Deutsch';
    } else if (/\.(en|eng)\.(srt|ass|vtt)$/i.test(file)) {
      lang = 'en'; label = 'English';
    } else {
      // Fallback: use whichever key it came from
      lang = file === subs.de ? 'de' : 'en';
      label = lang === 'de' ? 'Deutsch' : 'English';
    }

    console.log(`[subs] adding ${lang} (${label}) track: ${url}`);
    const track = document.createElement('track');
    track.kind    = 'subtitles';
    track.label   = label;
    track.srclang = lang;
    track.src     = url;
    video.appendChild(track);
  });

  setTimeout(() => {
    const preferred = (S.subLang && S.subLang !== 'none' && S.subLang !== 'off') ? S.subLang : null;
    console.log('[subs] activating:', preferred, '| tracks:', Array.from(video.textTracks).map(t => `${t.language}:${t.mode}`));
    Array.from(video.textTracks).forEach(t => {
      t.mode = (preferred && t.language === preferred) ? 'showing' : 'disabled';
    });
  }, 300);
}

function applySubLang() {
  const preferred = (S.subLang && S.subLang !== 'none' && S.subLang !== 'off') ? S.subLang : null;
  Array.from(video.textTracks).forEach(t => {
    t.mode = (preferred && t.language === preferred) ? 'showing' : 'disabled';
  });
  // If no tracks loaded yet (e.g. after page load), reload them
  if (video.textTracks.length === 0 && curSeries) {
    loadSubtitles(curSeries.episodes[curEpIdx]);
  }
}

function checkTs(t, d) {
  const ts = curEpTs;
  if (!ts) return;
  const intro = ts.intro, outro = ts.outro;

  const ni = intro && intro.start != null && intro.end != null
    && t >= intro.start && t < intro.end;
  const no = outro && outro.start != null
    && t >= outro.start && (outro.end == null || t < outro.end);

  if (ni && !inIntro) {
    inIntro = true;
    if (S.autoSkipIntro && !asDone.intro) {
      asDone.intro = true;
      doSkipTo(parseFloat(intro.end));
      return;
    }
    showSkip('Skip Opening', parseFloat(intro.end));
  }
  if (!ni && inIntro) { inIntro=false; hideSkip(); }

  if (no && !inOutro) {
    inOutro = true;
    if (S.autoSkipOutro && !asDone.outro) {
      asDone.outro = true;
      doSkipTo(outro.end != null ? parseFloat(outro.end) : d);
      return;
    }
    showSkip('Skip Ending', outro.end != null ? parseFloat(outro.end) : d);
  }
  if (!no && inOutro) { inOutro=false; hideSkip(); }
}
function showSkip(lbl, tgt) {
  skipTarget = tgt;
  document.getElementById('skip-lbl').textContent = lbl;
  document.getElementById('skip-banner').classList.add('vis');
}
function hideSkip() {
  document.getElementById('skip-banner').classList.remove('vis');
  skipTarget = null;
}
function doSkipTo(target) { skipTarget = target; doSkip(); }

async function doSkip() {
  if (skipTarget == null) return;
  const target = skipTarget;
  hideSkip();

  // Update display immediately so user sees the target position right away
  const d = getRealDur();
  if (d > 0) {
    const pct = (target / d) * 100;
    document.getElementById('seek-fill').style.width  = pct + '%';
    document.getElementById('seek-thumb').style.left  = pct + '%';
    document.getElementById('cur-time').textContent   = fmt(target);
  }

  if (!SERVER_MODE || !_hlsPath) {
    video.currentTime = target;
    video.play().catch(()=>{});
    return;
  }

  showToast('Seeking…');
  _seekPending = true;
  const sid = `${curSeries.id}_${curEpIdx}`;
  try {
    // Tell server to start seek transcoder for this position
    const r = await fetch(
      `/api/hls/start?path=${encodeURIComponent(_hlsPath)}&q=${_hlsQuality}&sid=${sid}&seek=${target.toFixed(3)}`
    );
    if (!r.ok) { showToast('Seek failed'); return; }
    const data = await r.json();
    if (data.duration > 0) _realDur = data.duration;
    lastSave = target;

    // Destroy old hls.js and create fresh one
    // This is necessary so hls.js starts fetching from the right position
    if (_hlsInst) { _hlsInst.destroy(); _hlsInst = null; }

    _hlsSid  = sid;
    _hlsInst = new Hls({ enableWorker: true, backBufferLength: 120 });
    _hlsInst.loadSource(data.playlist);
    _hlsInst.attachMedia(video);
    _hlsInst.on(Hls.Events.MANIFEST_PARSED, () => {
      video.currentTime = target;
    });
    // Play as soon as the seek position is buffered
    video.addEventListener('canplay', function onCanPlay() {
      video.removeEventListener('canplay', onCanPlay);
      _seekPending = false;
      if (Math.abs(video.currentTime - target) > 2) video.currentTime = target;
      video.play().catch(()=>{});
      // Reattach subtitles — hls.js destroy/recreate clears <track> elements
      if (curSeries) loadSubtitles(curSeries.episodes[curEpIdx]);
    }, {once: true});
    _hlsInst.on(Hls.Events.ERROR, (_, d) => {
      if (d.fatal) { _hlsInst?.destroy(); _hlsInst = null; }
    });
  } catch(e) {
    showToast('Seek failed');
  }
}

// ── Controls ─────────────────────────────────────────────────────────────────
function togglePlay()  { video.paused ? video.play() : video.pause(); }
function seekRel(s) {
  const absTarget = Math.max(0, Math.min(getRealDur(), getAbsTime() + s));
  skipTarget = absTarget;
  doSkip();
}
function toggleMute()  { video.muted=!video.muted; document.getElementById('vol-ic').style.display=video.muted?'none':''; document.getElementById('mute-ic').style.display=video.muted?'':'none'; }
function toggleFS()    { document.fullscreenElement ? document.exitFullscreen() : document.getElementById('player').requestFullscreen(); }
function setVolume(v)  { video.volume = v; }
function goNext()      { hideNep(); if(curSeries && curEpIdx < curSeries.episodes.length-1) loadEp(curEpIdx+1); else showToast('Last episode'); }
function goPrev()      { hideNep(); if(curEpIdx > 0) loadEp(curEpIdx-1); else showToast('First episode'); }

// ── Seek bar ─────────────────────────────────────────────────────────────────
const seekWrap = document.getElementById('seek-wrap');
seekWrap.addEventListener('mousedown', e => { dragging=true; doSeek(e); });
seekWrap.addEventListener('touchstart', e => { dragging=true; doSeekTouch(e); }, {passive:true});
document.addEventListener('mousemove',  e => { if(dragging) doSeek(e); });
document.addEventListener('touchmove',  e => { if(dragging) doSeekTouch(e); }, {passive:true});
document.addEventListener('mouseup',    () => { dragging=false; });
document.addEventListener('touchend',   () => { dragging=false; });
let _seekDebounce = null;
function doSeek(e) {
  const rect = seekWrap.getBoundingClientRect();
  const pct  = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  const d    = getRealDur();
  if (!d) return;
  const absTarget = pct * d;
  // Update UI immediately while dragging
  document.getElementById('seek-fill').style.width = (pct * 100) + '%';
  document.getElementById('seek-thumb').style.left = (pct * 100) + '%';
  document.getElementById('cur-time').textContent  = fmt(absTarget);
  // Debounce — restart HLS from the target position when user stops dragging
  clearTimeout(_seekDebounce);
  _seekDebounce = setTimeout(() => {
    skipTarget = absTarget;  // route through doSkip which handles HLS restart
    doSkip();
  }, 300);
}
function doSeekTouch(e) { if(e.touches[0]) doSeek(e.touches[0]); }

// ── Click to pause/play ──────────────────────────────────────────────────────
document.getElementById('player').addEventListener('click', e => {
  // Only toggle play if clicking the video area, not controls/sidebar/banners
  const ui = document.getElementById('player-ui');
  const controls = document.getElementById('player-controls');
  const sidebar  = document.getElementById('ep-sidebar');
  const settings = document.getElementById('settings-panel');
  const skipBanner = document.getElementById('skip-banner');
  const nepBanner  = document.getElementById('nep-banner');
  if (controls.contains(e.target)) return;
  if (sidebar.contains(e.target)) return;
  if (settings.contains(e.target)) return;
  if (skipBanner.contains(e.target)) return;
  if (nepBanner.contains(e.target)) return;
  // Block interaction when Watch Together overlay is active
  if (document.getElementById('wt-overlay')?.style.display !== 'none') return;
  // Tapping top bar just shows UI, doesn't toggle
  const topBar = document.querySelector('.player-top');
  if (topBar.contains(e.target)) { showUI(); return; }
  togglePlay();
  showUI();
});
function showUI() {
  document.getElementById('player-ui').classList.remove('hidden');
  clearTimeout(uiTimer);
  if (!video.paused) uiTimer = setTimeout(() => { if(!sidebarOpen) document.getElementById('player-ui').classList.add('hidden'); }, 3500);
}
document.getElementById('player').addEventListener('mousemove', showUI);
document.getElementById('player').addEventListener('touchstart', showUI, {passive:true});
document.getElementById('player-ui').addEventListener('mouseenter', () => { clearTimeout(uiTimer); document.getElementById('player-ui').classList.remove('hidden'); });

// ── Episode sidebar ───────────────────────────────────────────────────────────
let settingsOpen = false;
function toggleSettings() {
  if (settingsOpen) {
    settingsOpen = false;
    document.getElementById('settings-panel').classList.remove('open');
  } else {
    settingsOpen = true;
    closeSidebar();
    document.getElementById('settings-panel').classList.add('open');
  }
}
function closeSettings() {
  settingsOpen = false;
  document.getElementById('settings-panel').classList.remove('open');
}
function togS(k) {
  S[k] = !S[k];
  document.getElementById('tog-'+k)?.classList.toggle('on', S[k]);
  saveS();
}
function applySettings() {
  ['autoSkipIntro','autoSkipOutro','autoNext'].forEach(k =>
    document.getElementById('tog-'+k)?.classList.toggle('on', S[k])
  );
  const sl = document.getElementById('sel-subLang');
  if (sl) sl.value = S.subLang || 'en';
  const sq = document.getElementById('sel-quality');
  if (sq) sq.value = S.streamQuality || 'medium';
  const nd = document.getElementById('inp-nextEpDelay');
  if (nd) nd.value = S.nextEpDelay ?? 5;
  const ro = document.getElementById('inp-resumeOffset');
  if (ro) ro.value = S.resumeOffset ?? 20;
}

function toggleSidebar() {
  if (sidebarOpen) closeSidebar();
  else { closeSettings(); openSidebar(); }
}
function openSidebar()  { sidebarOpen=true; document.getElementById('ep-sidebar').classList.add('open'); clearTimeout(uiTimer); }
function closeSidebar() { sidebarOpen=false; document.getElementById('ep-sidebar').classList.remove('open'); }

async function renderEpSidebar() {
  if (!curSeries) return;
  const prog    = progress[curSeries.id] || {};
  const offline = await getOfflineEpisodes(curSeries.id);
  document.getElementById('ep-list-sb').innerHTML = curSeries.episodes.map((ep, i) => {
    const p       = prog[ep.number];
    const dotCls  = p?.completed ? 'watched' : (p?.position > 5 ? 'partial' : '');
    const isOffline = offline.has(ep.number);
    const hasFile = SERVER_MODE && curSeries.folderPath && ep.file;
    return `<div class="ep-item ${i===curEpIdx?'active':''}" onclick="loadEp(${i}); closeSidebar();">
      <div class="ep-num-badge">${ep.number}</div>
      <div style="flex:1;min-width:0">
        <div class="ep-title-s">${esc(ep.title)}</div>
        ${ep.duration ? `<div class="ep-meta-s">${fmt(ep.duration)}${isOffline ? ' · <span style="color:#4ade80">●&nbsp;offline</span>' : ''}</div>` : (isOffline ? '<div class="ep-meta-s" style="color:#4ade80">● offline</div>' : '')}
      </div>
      ${hasFile ? `<div style="position:relative;display:inline-block" onclick="event.stopPropagation()">
        <button onclick="toggleDlMenu(${i},this)" title="Download" style="background:none;border:none;color:var(--muted);cursor:pointer;padding:4px;border-radius:4px;flex-shrink:0" onmouseover="this.style.color='#fff'" onmouseout="this.style.color='var(--muted)'">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>
        </button>
        <div id="dlmenu-${i}" style="display:none;position:absolute;right:0;bottom:28px;background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:6px;min-width:160px;z-index:100;box-shadow:0 8px 24px rgba(0,0,0,.5)">
          <div onclick="downloadEp(${i})" style="padding:7px 12px;cursor:pointer;border-radius:5px;font-size:13px;white-space:nowrap" onmouseover="this.style.background='var(--surface3)'" onmouseout="this.style.background=''">📹 Download MP4</div>
          ${ep.subtitles?.en ? `<div onclick="downloadSub(${i},'en')" style="padding:7px 12px;cursor:pointer;border-radius:5px;font-size:13px;white-space:nowrap" onmouseover="this.style.background='var(--surface3)'" onmouseout="this.style.background=''">💬 English Subs</div>` : ''}
          ${ep.subtitles?.de ? `<div onclick="downloadSub(${i},'de')" style="padding:7px 12px;cursor:pointer;border-radius:5px;font-size:13px;white-space:nowrap" onmouseover="this.style.background='var(--surface3)'" onmouseout="this.style.background=''">💬 German Subs</div>` : ''}
        </div>
      </div>` : ''}
      <div class="ep-dot ${dotCls}"></div>
    </div>`;
  }).join('');
}

// ── Next ep countdown ─────────────────────────────────────────────────────────
function startNep() { nepCount=S.nextEpDelay; document.getElementById('nep-banner').classList.add('vis'); tickNep(); }
function tickNep()  { if(nepCount<=0){goNext();return;} document.getElementById('nep-fill').style.width=((S.nextEpDelay-nepCount)/S.nextEpDelay*100)+'%'; nepCount--; nepTimer=setTimeout(tickNep,1000); }
function hideNep()  { document.getElementById('nep-banner').classList.remove('vis'); clearTimeout(nepTimer); document.getElementById('nep-fill').style.width='0'; }
function dismissNep(){ hideNep(); }

// ── Continue session ──────────────────────────────────────────────────────────
function updateContinueBtn() {
  const btn = document.getElementById('continue-btn');
  if (!lastSession) { btn.style.display='none'; return; }
  const s = library.find(x => x.id === lastSession.id);
  if (!s) { btn.style.display='none'; return; }
  const ep = s.episodes[lastSession.epIdx];
  document.getElementById('continue-label').textContent = `${s.title} · ${ep?.title||'Episode'}`;
  btn.style.display = 'block';
}

function continueSession() {
  if (!lastSession) return;
  const s = library.find(x => x.id === lastSession.id);
  if (!s) return;
  openSeries(s);
}

// ── Preloading ────────────────────────────────────────────────────────────────
// Warm up HLS transcoding for upcoming episodes without playing them
const _preloadedSids = new Set();

async function preloadEp(series, epIdx, quality) {
  if (!SERVER_MODE || !series?.folderPath) return;
  const ep = series.episodes[epIdx];
  if (!ep?.file) return;
  const folder   = series.folderPath.replace(/[\\/]+$/, '');
  const filePath = folder + (folder.includes('\\') ? '\\' : '/') + ep.file;
  const sid      = `${series.id}_${epIdx}`;
  if (_preloadedSids.has(sid)) return;  // already warming
  _preloadedSids.add(sid);
  try {
    await fetch(`/api/hls/start?path=${encodeURIComponent(filePath)}&q=${quality||'high'}&sid=${sid}`);
    console.log(`[preload] warmed ep ${epIdx + 1}: ${ep.title||ep.file}`);
  } catch {}
}

async function preloadAhead(series, currentIdx, quality) {
  // Preload next 2 episodes
  if (!series) return;
  for (let i = 1; i <= 2; i++) {
    const idx = currentIdx + i;
    if (idx < series.episodes.length) {
      // Small delay between each so we don't hammer the server
      await new Promise(r => setTimeout(r, i * 1500));
      preloadEp(series, idx, quality);
    }
  }
}

function preloadTopSeries() {
  // On page load: preload the resume episode of the 3 most recently watched series
  if (!SERVER_MODE) return;
  const withProgress = library
    .map(s => {
      const vals = Object.values(progress[s.id] || {});
      const latest = vals.reduce((a, b) => ((b?.updated||0) > (a?.updated||0) ? b : a), {});
      return { s, updated: latest?.updated || 0 };
    })
    .filter(x => x.updated > 0)
    .sort((a, b) => b.updated - a.updated)
    .slice(0, 3);

  withProgress.forEach(({s}, i) => {
    setTimeout(() => {
      const prog = progress[s.id] || {};
      // Find the episode to preload (first incomplete)
      let epIdx = 0;
      for (let j = 0; j < s.episodes.length; j++) {
        const p = prog[s.episodes[j].number];
        if (!p || !p.completed) { epIdx = j; break; }
      }
      if (lastSession?.id === s.id && lastSession.epIdx != null) {
        epIdx = lastSession.epIdx;
      }
      preloadEp(s, epIdx, S.streamQuality || 'high');
    }, i * 2000);  // stagger: 0s, 2s, 4s
  });
}

// ── Keyboard shortcuts ────────────────────────────────────────────────────────
document.addEventListener('keydown', e => {
  if (!document.getElementById('player').classList.contains('active')) return;
  if (e.target.tagName === 'INPUT') return;
  switch(e.key) {
    case ' ': case 'k': e.preventDefault(); if (document.getElementById('wt-overlay')?.style.display !== 'none') break; togglePlay(); break;
    case 'ArrowLeft':  seekRel(-10); break;
    case 'ArrowRight': seekRel(10);  break;
    case 'ArrowUp':    video.volume=Math.min(1,video.volume+.1); break;
    case 'ArrowDown':  video.volume=Math.max(0,video.volume-.1); break;
    case 'f': case 'F': toggleFS(); break;
    case 'm': case 'M': toggleMute(); break;
    case 'Escape': sidebarOpen ? closeSidebar() : exitPlayer(); break;
    case 'n': case 'N': goNext(); break;
    case 'p': case 'P': goPrev(); break;
  }
});

// ── Helpers ───────────────────────────────────────────────────────────────────
function fmt(s) {
  if (!s || isNaN(s)) return '0:00';
  const h=Math.floor(s/3600), m=Math.floor((s%3600)/60), sc=Math.floor(s%60);
  return h>0 ? `${h}:${String(m).padStart(2,'0')}:${String(sc).padStart(2,'0')}` : `${m}:${String(sc).padStart(2,'0')}`;
}
function esc(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }

let _toastTimer;
function showToast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg; el.className='toast vis';
  clearTimeout(_toastTimer); _toastTimer=setTimeout(()=>el.classList.remove('vis'),3000);
}

// ── Troll clip interrupt ──────────────────────────────────────────────────────
let _trollPollInterval = null;
let _trollOverlay = null;

function startTrollPolling() {
  if (!SERVER_MODE) return;
  _trollPollInterval = setInterval(async () => {
    try {
      const r = await fetch('/api/troll/poll');
      const d = await r.json();
      if (d.ok && d.clip) showTrollClip(d.clip);
    } catch {}
  }, 8000);
}

function showTrollClip(clip) {
  // Pause current video
  const wasPaused = video.paused;
  video.pause();

  // Create fullscreen overlay
  const overlay = document.createElement('div');
  overlay.style.cssText = 'position:fixed;inset:0;background:#000;z-index:9999;display:flex;align-items:center;justify-content:center';
  const v = document.createElement('video');
  v.src = clip.url;
  v.style.cssText = 'max-width:100%;max-height:100%;outline:none';
  v.autoplay = true;
  v.controls = false;  // no controls — they can't skip it!
  v.playsInline = true;
  v.onended = () => {
    overlay.remove();
    if (!wasPaused) video.play().catch(()=>{});
  };
  // Emergency escape after 70 seconds max
  setTimeout(() => { if (overlay.parentNode) { overlay.remove(); if (!wasPaused) video.play().catch(()=>{}); } }, 70000);
  overlay.appendChild(v);
  document.body.appendChild(overlay);
  _trollOverlay = overlay;
}

// ── Offline / Download ────────────────────────────────────────────────────────
async function downloadEp(epIdx) {
  if (!curSeries || !SERVER_MODE) return;
  const ep = curSeries.episodes[epIdx];
  if (!ep?.file) return;
  const sep    = curSeries.folderPath.includes('\\') ? '\\' : '/';
  const folder = curSeries.folderPath.replace(/[\\/]+$/,'');
  const base   = ep.file.replace(/\.(mkv|avi|mov|wmv|m4v|webm)$/i, '');

  showToast(`Preparing download for Ep ${ep.number}…`);

  // Build download URL — server muxes video + subs into one MP4
  const videoPath = folder + sep + ep.file;
  let params = `path=${encodeURIComponent(videoPath)}`;

  if (ep.subtitles?.en) {
    const enDir = (curSeries.subsPathEn || folder).replace(/[\\/]+$/,'');
    params += `&subEn=${encodeURIComponent(enDir + sep + ep.subtitles.en)}`;
  }
  if (ep.subtitles?.de) {
    const deDir = (curSeries.subsPathDe || folder).replace(/[\\/]+$/,'');
    params += `&subDe=${encodeURIComponent(deDir + sep + ep.subtitles.de)}`;
  }

  // Trigger single MP4 download (video + embedded subs)
  triggerDownload(`/api/download?${params}`, base + '.mp4');

  // Also save timestamps as a small JSON sidecar (instant, no server needed)
  if (ep.intro || ep.outro) {
    await new Promise(r => setTimeout(r, 600));
    const tsData = JSON.stringify({
      episode: ep.number,
      title:   ep.title,
      series:  curSeries.title,
      intro:   ep.intro  || null,
      outro:   ep.outro  || null,
    }, null, 2);
    const blob = new Blob([tsData], {type:'application/json'});
    const blobUrl = URL.createObjectURL(blob);
    triggerDownload(blobUrl, base + '.timestamps.json');
    setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
  }

  const hasSubs = ep.subtitles?.en || ep.subtitles?.de;
  const hasTs   = ep.intro || ep.outro;
  showToast(`Downloading Ep ${ep.number} — MP4${hasSubs?' (subs embedded)':''}${hasTs?' + timestamps':''}`);
}

function triggerDownload(url, filename) {
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
}

// ══════════════════════════════════════════════════════════════════════════════
//  OFFLINE STORAGE  — Origin Private File System (OPFS)
//  Files stored here are private to this website, can be played and deleted
//  automatically. User never sees them in Explorer.
// ══════════════════════════════════════════════════════════════════════════════

const OFFLINE_SUPPORTED = 'storage' in navigator && 'getDirectory' in navigator.storage;

// Get or create the okami offline root dir
async function getOfflineRoot() {
  const root = await navigator.storage.getDirectory();
  return root.getDirectoryHandle('okami_offline', {create:true});
}

// Key for a specific episode: seriesId_epNumber
function offlineKey(seriesId, epNum) { return `${seriesId}_ep${epNum}`; }

// Check which episodes are already downloaded
async function getOfflineEpisodes(seriesId) {
  if (!OFFLINE_SUPPORTED) return new Set();
  try {
    const root = await getOfflineRoot();
    const dir  = await root.getDirectoryHandle(seriesId, {create:false}).catch(()=>null);
    if (!dir) return new Set();
    const keys = new Set();
    for await (const [name] of dir.entries()) {
      const m = name.match(/^ep(\d+)\.mp4$/);
      if (m) keys.add(parseInt(m[1]));
    }
    return keys;
  } catch { return new Set(); }
}

// Download a single episode to OPFS
async function saveEpisodeOffline(seriesId, ep, videoPath, subEnPath, subDePath, onProgress) {
  if (!OFFLINE_SUPPORTED) throw new Error('OPFS not supported in this browser');
  const root    = await getOfflineRoot();
  const dir     = await root.getDirectoryHandle(seriesId, {create:true});

  const dlFile  = async (url, filename) => {
    const fh     = await dir.getFileHandle(filename, {create:true});
    const writable = await fh.createWritable();
    const r      = await fetch(url);
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const total  = parseInt(r.headers.get('Content-Length') || '0');
    let loaded   = 0;
    const reader = r.body.getReader();
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      await writable.write(value);
      loaded += value.length;
      if (onProgress && total) onProgress(loaded / total);
    }
    await writable.close();
    // Flag for the Tauri login screen to know downloads exist
    localStorage.setItem('okami_has_downloads', '1');
  };

  // Download video
  await dlFile(`/api/download?path=${encodeURIComponent(videoPath)}`, `ep${ep.number}.mp4`);

  // Download subs
  if (subEnPath) await dlFile(`/api/download-sub?path=${encodeURIComponent(subEnPath)}`, `ep${ep.number}.en.${subEnPath.split('.').pop()}`).catch(()=>{});
  if (subDePath) await dlFile(`/api/download-sub?path=${encodeURIComponent(subDePath)}`, `ep${ep.number}.de.${subDePath.split('.').pop()}`).catch(()=>{});
}

// Delete one episode from OPFS
async function deleteOfflineEpisode(seriesId, epNum) {
  if (!OFFLINE_SUPPORTED) return;
  try {
    const root = await getOfflineRoot();
    const dir  = await root.getDirectoryHandle(seriesId, {create:false}).catch(()=>null);
    if (!dir) return;
    for (const prefix of [`ep${epNum}.mp4`, `ep${epNum}.en.`, `ep${epNum}.de.`]) {
      for await (const [name] of dir.entries()) {
        if (name.startsWith(prefix) || name === prefix) {
          await dir.removeEntry(name).catch(()=>{});
        }
      }
    }
  } catch {}
}

// Get OPFS video URL for an episode (returns null if not downloaded)
async function getOfflineVideoUrl(seriesId, epNum) {
  if (!OFFLINE_SUPPORTED) return null;
  try {
    const root = await getOfflineRoot();
    const dir  = await root.getDirectoryHandle(seriesId, {create:false});
    const fh   = await dir.getFileHandle(`ep${epNum}.mp4`);
    const file = await fh.getFile();
    return URL.createObjectURL(file);
  } catch { return null; }
}

// Show OPFS storage usage
async function getStorageInfo() {
  if (!OFFLINE_SUPPORTED) return null;
  try {
    const est = await navigator.storage.estimate();
    const used  = est.usage  || 0;
    const quota = est.quota  || 0;
    const opfsUsed = est.usageDetails?.fileSystem || 0;
    return {
      used:      (opfsUsed / 1024**3).toFixed(2) + ' GB',
      quota:     (quota    / 1024**3).toFixed(1)  + ' GB',
      pct:       quota ? ((used / quota)*100).toFixed(0) + '%' : '?',
    };
  } catch { return null; }
}
async function deleteDownloadedSeason() {
  if (!curSeries || !OFFLINE_SUPPORTED) return;
  const existing = await getOfflineEpisodes(curSeries.id);
  if (!existing.size) { showToast('No downloaded episodes to delete'); return; }
  try {
    const root = await getOfflineRoot();
    const dir  = await root.getDirectoryHandle(curSeries.id, {create:false}).catch(()=>null);
    if (dir) {
      // Delete all files in the series directory
      const names = [];
      for await (const [name] of dir.entries()) names.push(name);
      for (const name of names) await dir.removeEntry(name).catch(()=>{});
      // Remove the directory itself
      await root.removeEntry(curSeries.id, {recursive:true}).catch(()=>{});
    }
    renderEpSidebar();
    showToast(`Deleted ${existing.size} downloaded episode${existing.size!==1?'s':''}`);
  } catch(e) {
    showToast('Delete failed: ' + e.message);
  }
}
async function downloadSeason() {
  if (!curSeries || !SERVER_MODE) return;
  if (!OFFLINE_SUPPORTED) {
    showToast('Offline storage not supported in this browser');
    return;
  }

  // Snapshot series NOW — curSeries can change if user navigates during download
  const series = curSeries;
  const sep    = series.folderPath?.includes('\\') ? '\\' : '/';
  const folder = (series.folderPath || '').replace(/[\\/]+$/,'');
  const eps    = series.episodes.filter(ep => ep.file);
  if (!eps.length) { showToast('No episodes to download'); return; }

  // Show progress overlay
  const overlay = document.createElement('div');
  overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.85);z-index:9998;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px';
  overlay.innerHTML = `
    <div style="color:#fff;font-size:18px;font-weight:600">Downloading Season</div>
    <div id="dl-ep-name" style="color:#9ca3af;font-size:14px">Preparing…</div>
    <div style="width:340px;background:#1e1e2e;border-radius:8px;overflow:hidden;height:8px">
      <div id="dl-ep-bar" style="height:100%;background:#6366f1;width:0%;transition:width .2s"></div>
    </div>
    <div id="dl-ep-count" style="color:#6b7280;font-size:13px">0 / ${eps.length}</div>
    <button onclick="this.closest('div').dataset.cancelled='1'" style="margin-top:8px;background:#374151;color:#fff;border:none;border-radius:6px;padding:8px 20px;cursor:pointer">Cancel</button>
  `;
  document.body.appendChild(overlay);

  const existing = await getOfflineEpisodes(series.id);
  let done = 0;

  for (const ep of eps) {
    if (overlay.dataset.cancelled) break;
    if (existing.has(ep.number)) { done++; continue; }

    overlay.querySelector('#dl-ep-name').textContent = `Episode ${ep.number}: ${ep.title||''}`;
    overlay.querySelector('#dl-ep-count').textContent = `${done} / ${eps.length}`;

    const videoPath = folder + sep + ep.file;
    const subEnPath = ep.subtitles?.en ? ((series.subsPathEn||folder).replace(/[\\/]+$/,'') + sep + ep.subtitles.en) : null;
    const subDePath = ep.subtitles?.de ? ((series.subsPathDe||folder).replace(/[\\/]+$/,'') + sep + ep.subtitles.de) : null;

    try {
      await saveEpisodeOffline(
        series.id, ep, videoPath, subEnPath, subDePath,
        pct => { overlay.querySelector('#dl-ep-bar').style.width = (pct*100).toFixed(0)+'%'; }
      );
    } catch(e) {
      console.error(`[offline] ep ${ep.number} failed:`, e);
    }
    done++;
  }

  overlay.remove();
  renderEpSidebar();  // refresh to show offline indicators
  showToast(overlay.dataset.cancelled ? 'Download cancelled' : `${done} episodes saved offline`);
}
function toggleDlMenu(epIdx, btn) {
  const id   = `dlmenu-${epIdx}`;
  // Close previously open menu
  if (_openDlMenu && _openDlMenu !== id) {
    const prev = document.getElementById(_openDlMenu);
    if (prev) prev.style.display = 'none';
  }
  const menu = document.getElementById(id);
  if (!menu) return;
  const opening = menu.style.display === 'none' || !menu.style.display;
  menu.style.display = opening ? 'block' : 'none';
  _openDlMenu = opening ? id : null;
  if (opening) {
    setTimeout(() => document.addEventListener('click', function close(e) {
      if (!menu.contains(e.target) && e.target !== btn) {
        menu.style.display = 'none';
        _openDlMenu = null;
        document.removeEventListener('click', close);
      }
    }), 50);
  }
}

function downloadSub(epIdx, lang) {
  if (!curSeries || !SERVER_MODE) return;
  const ep      = curSeries.episodes[epIdx];
  const subFile = lang === 'en' ? ep?.subtitles?.en : ep?.subtitles?.de;
  if (!subFile) { showToast('No subtitle file found'); return; }
  const subFolder = (lang === 'en' ? curSeries.subsPathEn : curSeries.subsPathDe)
                    || curSeries.folderPath || '';
  const sep  = subFolder.includes('\\') ? '\\' : '/';
  const path = subFolder.replace(/[\\/]+$/,'') + sep + subFile;
  triggerDownload(`/api/download-sub?path=${encodeURIComponent(path)}`, subFile);
  showToast(`Downloading ${lang === 'en' ? 'English' : 'German'} subtitles…`);
}

// Register Service Worker for offline support
if ('serviceWorker' in navigator && SERVER_MODE) {
  navigator.serviceWorker.register('/sw.js', {scope:'/'}).then(reg => {
    console.log('[SW] registered, scope:', reg.scope);
  }).catch(e => console.log('[SW] failed:', e));
}

// ── Init ──────────────────────────────────────────────────────────────────────
applySettings();
// ══════════════════════════════════════════════════════════════════════════════
//  HEADER PROFILE DROPDOWN
// ══════════════════════════════════════════════════════════════════════════════
let _myUserId = null;

function toggleProfileDropdown() {
  const dd = document.getElementById('profile-dropdown');
  dd.classList.toggle('open');
}
// Close dropdown when clicking outside
document.addEventListener('click', e => {
  if (!e.target.closest('#header-profile')) {
    document.getElementById('profile-dropdown')?.classList.remove('open');
  }
});

async function initHeader() {
  if (!SERVER_MODE) return;
  try {
    const r = await fetch('/api/auth/me');
    const d = await r.json();
    if (!d.ok) return;
    _myUserId = d.user.id;
    document.getElementById('header-name').textContent = d.user.username;
    // Load avatar
    const pr = await fetch('/api/profile');
    const pd = await pr.json();
    if (pd.avatar) {
      const av = document.getElementById('header-av');
      av.innerHTML = `<img src="${pd.avatar}" alt="" style="width:100%;height:100%;object-fit:cover;border-radius:50%;">`;
    }
  } catch {}
}

// ══════════════════════════════════════════════════════════════════════════════
//  PAGE HELPERS
// ══════════════════════════════════════════════════════════════════════════════
function openPage(id) {
  document.getElementById(id)?.classList.add('active');
  document.getElementById('friends-fab-wrap')?.style && (document.getElementById('friends-fab-wrap').style.display = 'none');
  document.getElementById('msg-fab-wrap')?.style && (document.getElementById('msg-fab-wrap').style.display = 'none');
}
function closePage(id) {
  document.getElementById(id)?.classList.remove('active');
  document.getElementById('friends-fab-wrap')?.style && (document.getElementById('friends-fab-wrap').style.display = 'flex');
  document.getElementById('msg-fab-wrap')?.style && (document.getElementById('msg-fab-wrap').style.display = 'flex');
}

// ══════════════════════════════════════════════════════════════════════════════
//  SERIES PAGE
// ══════════════════════════════════════════════════════════════════════════════
async function openSeriesPage(seriesId) {
  // Navigate to dedicated series page — supports browser back/forward
  history.pushState(null, '', '/series/' + encodeURIComponent(seriesId));
  location.href = '/series/' + encodeURIComponent(seriesId);
  return; // rest is dead code but kept for safety

  // Hero
  const heroImg = document.getElementById('sp-hero-img');
  const hero    = document.getElementById('sp-hero');
  if (s.cover) {
    heroImg.src = SERVER_MODE && s.cover.startsWith('http') ? `/api/proxy/image?url=${encodeURIComponent(s.cover)}` : s.cover;
    heroImg.style.display = 'block';
    hero.style.background = 'var(--surface)';
  } else {
    heroImg.style.display = 'none';
    hero.style.background = 'linear-gradient(135deg,var(--surface),var(--surface2))';
  }

  document.getElementById('sp-title').textContent = s.title;
  document.getElementById('sp-meta').textContent  = [s.year, `${s.episodes.length} episodes`, s.genre].filter(Boolean).join(' · ');

  const prog     = progress[s.id] || {};
  const hasWatch = Object.values(prog).some(p => p?.completed || p?.position > 0);
  document.getElementById('sp-play-lbl').textContent = hasWatch ? 'Continue' : 'Play';

  renderStars(_myRatings[s.id] || 0);
  document.getElementById('sp-review-inp').value = '';

  // Episodes
  const epList = document.getElementById('sp-ep-list');
  epList.innerHTML = s.episodes.map((ep, i) => {
    const p   = prog[ep.number] || {};
    const sub = p.completed ? '✓ Watched' : (p.position > 0 ? `Resume ${fmt(p.position)}` : '');
    return `<div class="sp-ep" onclick="closeSeriesPage();openSeries(_lib_map['${esc(s.id)}'],${i})">
      <div class="sp-ep-num">${ep.number}</div>
      <div class="sp-ep-info">
        <div class="sp-ep-t">${esc(ep.title || 'Episode ' + ep.number)}</div>
        ${sub ? `<div class="sp-ep-s">${sub}</div>` : ''}
      </div>
    </div>`;
  }).join('');

  // Reviews
  document.getElementById('sp-reviews').innerHTML = '';
  document.getElementById('sp-avg').textContent   = '';
  if (SERVER_MODE) {
    fetch(`/api/reviews?seriesId=${encodeURIComponent(s.id)}`)
      .then(r => r.json()).then(renderReviews).catch(()=>{});
  }
}

function closeSeriesPage() { closePage('series-page'); }

function renderStars(rating) {
  document.querySelectorAll('#sp-stars .star').forEach(el => {
    el.classList.toggle('lit', parseInt(el.dataset.v) <= rating);
  });
}
function spRate(v) {
  if (!_curSeriesPage) return;
  _myRatings[_curSeriesPage.id] = v;
  localStorage.setItem('okami_ratings', JSON.stringify(_myRatings));
  renderStars(v);
}
async function spSubmitReview() {
  if (!_curSeriesPage || !SERVER_MODE) return;
  const rating = _myRatings[_curSeriesPage.id] || 5;
  const text   = document.getElementById('sp-review-inp').value.trim();
  try {
    const r = await fetch('/api/reviews/save', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ seriesId: _curSeriesPage.id, rating, text })
    });
    const d = await r.json();
    if (d.ok) {
      showToast('Review saved ✓');
      const r2 = await fetch(`/api/reviews?seriesId=${encodeURIComponent(_curSeriesPage.id)}`);
      renderReviews(await r2.json());
    }
  } catch { showToast('Save failed'); }
}
function renderReviews(data) {
  const avg = data.avgRating || 0;
  document.getElementById('sp-avg').textContent = avg ? `⭐ ${avg} (${data.reviews?.length || 0} reviews)` : 'No reviews yet';
  document.getElementById('sp-reviews').innerHTML = (data.reviews || []).map(r => `
    <div class="review-card">
      <div class="rv-head">
        <strong class="rv-user">${esc(r.username)}</strong>
        <span style="color:#f59e0b;font-size:13px">${'★'.repeat(r.rating)}${'☆'.repeat(5-r.rating)}</span>
      </div>
      ${r.text ? `<div class="rv-text">${esc(r.text)}</div>` : ''}
    </div>`).join('');
}
function spPlay() {
  if (!_curSeriesPage) return;
  closeSeriesPage();
  openSeries(_curSeriesPage);
}
function spShare() {
  if (!_curSeriesPage) return;
  const url = `${location.origin}/player#series/${_curSeriesPage.id}`;
  if (navigator.share) navigator.share({ title: _curSeriesPage.title, url });
  else navigator.clipboard?.writeText(url).then(() => showToast('Link copied!'));
}

// ══════════════════════════════════════════════════════════════════════════════
//  PROFILE PAGE
// ══════════════════════════════════════════════════════════════════════════════
function openProfilePage() {
  document.getElementById('profile-dropdown')?.classList.remove('open');
  location.href = '/profile';
}

async function loadProfile() {
  if (!SERVER_MODE) return;
  try {
    const r = await fetch('/api/profile');
    const d = await r.json();
    _curProfile = d;
    document.getElementById('prof-name').textContent = d.username || '';
    document.getElementById('prof-ep-n').textContent = d.episodesWatched || 0;
    document.getElementById('prof-bio').value         = d.bio || '';
    if (d.avatar) {
      document.getElementById('prof-av-img').src          = d.avatar;
      document.getElementById('prof-av-img').style.display= 'block';
      document.getElementById('prof-av-ph').style.display = 'none';
    }
    renderTop10(d.top10 || []);
    // Friends count
    fetch('/api/friends').then(r=>r.json()).then(d=>{
      document.getElementById('prof-fr-n').textContent = d.friends?.length || 0;
    }).catch(()=>{});
  } catch(e) { console.error('Profile load failed', e); }
}

function renderTop10(top10) {
  _lib_map = {};
  library.forEach(s => _lib_map[s.id] = s);
  const grid = document.getElementById('top10-grid');
  grid.innerHTML = '';
  for (let i = 0; i < 10; i++) {
    const sid  = top10[i] || null;
    const s    = sid ? _lib_map[sid] : null;
    const slot = document.createElement('div');
    slot.className = 't10-slot';
    slot.innerHTML = `<span class="t10-num">${i+1}</span>`;
    if (s?.cover) {
      const img = document.createElement('img');
      img.src   = s.cover.startsWith('http') ? `/api/proxy/image?url=${encodeURIComponent(s.cover)}` : s.cover;
      slot.appendChild(img);
      const rm  = document.createElement('button');
      rm.className = 't10-rm'; rm.textContent = '✕';
      rm.onclick = e => { e.stopPropagation(); removeTop10(i); };
      slot.appendChild(rm);
    } else {
      slot.innerHTML += '<span style="font-size:20px;color:var(--muted)">+</span>';
    }
    if (!s) slot.onclick = () => pickTop10(i);
    grid.appendChild(slot);
  }
}

function pickTop10(idx) {
  const name = prompt('Search series name:');
  if (!name) return;
  const matches = library.filter(s => s.title.toLowerCase().includes(name.toLowerCase()));
  if (!matches.length) { showToast('No series found'); return; }
  let choice = matches[0];
  if (matches.length > 1) {
    const list = matches.map((m,i) => String(i+1) + ': ' + m.title).join(', ');
    const num  = parseInt(prompt('Multiple found: ' + list + ' — Enter number:')) - 1;
    choice = matches[num] || matches[0];
  }
  if (!_curProfile) _curProfile = { top10: [] };
  const t = Array.from({ length: 10 }, (_,i) => (_curProfile.top10 || [])[i] || null);
  t[idx] = choice.id;
  _curProfile.top10 = t;
  renderTop10(t);
}

function removeTop10(idx) {
  if (!_curProfile?.top10) return;
  _curProfile.top10[idx] = null;
  renderTop10(_curProfile.top10);
}
async function saveProfile() {
  if (!SERVER_MODE) return;
  const bio   = document.getElementById('prof-bio').value;
  const top10 = (_curProfile?.top10 || []).filter(Boolean);
  try {
    const r = await fetch('/api/profile/save', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ bio, top10 })
    });
    if ((await r.json()).ok) { showToast('Profile saved ✓'); initHeader(); }
  } catch { showToast('Save failed'); }
}
function changeAvatar() { document.getElementById('avatar-file-inp').click(); }
async function onAvatarFile(inp) {
  const file = inp.files[0]; if (!file) return;
  const r = new FileReader();
  r.onload = async e => {
    try {
      const res = await fetch('/api/profile/avatar', {
        method: 'POST', headers: {'Content-Type':'application/json'},
        body: JSON.stringify({ image: e.target.result })
      });
      const d = await res.json();
      if (d.ok) {
        document.getElementById('prof-av-img').src          = e.target.result;
        document.getElementById('prof-av-img').style.display= 'block';
        document.getElementById('prof-av-ph').style.display = 'none';
        showToast('Avatar updated ✓');
        initHeader();
      }
    } catch { showToast('Upload failed'); }
  };
  r.readAsDataURL(file);
}
async function doLogout() {
  await fetch('/api/auth/logout', {method:'POST'}).catch(()=>{});
  location.href = '/login';
}

async function syncOfflineProgress() {
  if (!SERVER_MODE) return;
  const offline = JSON.parse(localStorage.getItem('okami_offline_prog') || '{}');
  if (!Object.keys(offline).length) return;
  try {
    const r = await fetch('/api/watched/sync', {
      method: 'POST', headers: {'Content-Type':'application/json'},
      body: JSON.stringify({ progress: offline }), credentials: 'include'
    });
    if ((await r.json()).ok) localStorage.removeItem('okami_offline_prog');
  } catch {}
}

// Send watch position to server every 10s so troll panel shows it
setInterval(() => {
  if (!SERVER_MODE || !curSeries) return;
  const pos = getAbsTime().toFixed(0);
  fetch('/ping?sid=' + encodeURIComponent(curSeries.id) + '&ep=' + curEpIdx + '&pos=' + pos).catch(() => {});
}, 10000);


// ══════════════════════════════════════════════════════════════════════════════
//  WATCH TOGETHER
// ══════════════════════════════════════════════════════════════════════════════
let _wtRoom        = null;
let _wtPollInt     = null;
let _wtSyncInt     = null;
let _wtLastEvTs    = 0;
let _wtIgnoreSync  = false;
let _wtGuestPaused = false;
let _wtReadyClicked   = false; // user pressed Ready button
let _wtReadyBuffered  = false; // video fired canplay
let _wtFirstStart     = true;  // show Ready button only on first start of room

function initWatchTogether() {
  const stored = localStorage.getItem('okami_wt_room');
  if (!stored) return;
  localStorage.removeItem('okami_wt_room');
  try { _wtRoom = JSON.parse(stored); } catch { return; }
  getMyId().then(() => _startWatchTogether());
}

function _startWatchTogether() {
  const waitForVideo = (cb) => {
    const check = () => {
      const v = document.getElementById('main-video');
      if (v && v.readyState >= 1) { cb(v); return true; }
      return false;
    };
    if (check()) return;
    const iv = setInterval(() => { if (check()) clearInterval(iv); }, 200);
    setTimeout(() => { clearInterval(iv); const v = document.getElementById('main-video'); if (v) cb(v); }, 4000);
  };

  waitForVideo(video => {
    // Pause immediately for everyone
    _wtIgnoreSync = true;
    video.pause();
    setTimeout(() => _wtIgnoreSync = false, 800);

    showWtOverlay('⏳ Waiting for friends…');
    showWtBar();
    attachWtVideoListeners(video);
    if (_wtRoom.isHost) startWtHostSync();

    // Seek guest to host's position
    if (!_wtRoom.isHost && _wtRoom.position > 2) {
      const doSeek = () => { _wtIgnoreSync=true; video.currentTime=_wtRoom.position; setTimeout(()=>_wtIgnoreSync=false,600); };
      if (video.readyState >= 2) doSeek();
      else video.addEventListener('canplay', doSeek, {once:true});
    }

    // Show Ready button right away — canplay gates the server start, not button visibility
    if (_wtFirstStart) {
      const btn = document.getElementById('wt-ready-btn');
      if (btn) btn.style.display = 'block';
    }

    // Track canplay — sends buffered=true to server (required for start)
    // Also set a 5s fallback so slow connections don't get stuck forever
    const onCanPlay = () => {
      if (_wtReadyBuffered) return;
      _wtReadyBuffered = true;
      sendWtReady();
    };
    if (video.readyState >= 3) {
      onCanPlay();
    } else {
      video.addEventListener('canplay', onCanPlay, {once:true});
      // Fallback: after 5s assume buffered enough to start
      setTimeout(onCanPlay, 5000);
    }

    // Start poll loop for all members
    _wtPollInt = setInterval(async () => {
      const d = await fetch('/api/wt/poll?roomId='+_wtRoom.roomId+'&since='+_wtLastEvTs,
        {credentials:'include'}).then(r=>r.json()).catch(()=>null);
      if (!d?.ok) {
        if (_wtRoom) endWatchTogether('Session ended');
        return;
      }
      (d.events||[]).forEach(e => { _wtLastEvTs = Math.max(_wtLastEvTs, e.ts||0); });
      handleWtEvents(d.events||[]);
      updateWtBar(d.members||[], d.ready||{}, d.invited||{});

      // Position drift correction (only while playing)
      if (!_wtIgnoreSync && !_wtGuestPaused && !_wtRoom.isHost) {
        const vid = document.getElementById('main-video');
        if (vid && !vid.paused && Math.abs(vid.currentTime - d.position) > 3) {
          _wtIgnoreSync = true;
          vid.currentTime = d.position;
          setTimeout(() => _wtIgnoreSync = false, 600);
        }
      }
    }, 500);
  });
}

async function sendWtReady() {
  if (!_wtRoom) return;
  // Only called for buffered signal — clicked is sent separately by clickWtReady
  await fetch('/api/wt/ready', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({roomId: _wtRoom.roomId, buffered: true}),
    credentials:'include'
  }).catch(()=>{});
}

function clickWtReady() {
  if (_wtReadyClicked) return;
  _wtReadyClicked = true;
  const btn = document.getElementById('wt-ready-btn');
  if (btn) { btn.textContent = '✓ Ready!'; btn.disabled = true; btn.style.opacity = '.6'; }
  // Only send clicked=true — buffered is sent separately via canplay
  fetch('/api/wt/ready', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({roomId: _wtRoom.roomId, clicked: true}),
    credentials:'include'
  }).catch(()=>{});
}

function updateWtBar(members, ready, invited) {
  // Update top bar pill
  const barEl = document.getElementById('wt-members-bar');
  if (barEl) barEl.textContent = '👥 ' + (members||[]).map(m=>m.username).join(', ');

  // Build combined list from invited (source of truth for who should be here)
  const listEl = document.getElementById('wt-members-list');
  if (!listEl) return;
  const inv = invited || {};
  const entries = Object.entries(inv);
  console.log('[WT] updateWtBar invited:', JSON.stringify(inv), 'entries:', entries.length);
  if (!entries.length) {
    // Fallback: show current members if no invited data yet
    const fallback = (members||[]).map(m => `<div style="font-size:14px;color:#fff;padding:4px 0">${m.username}</div>`).join('');
    listEl.innerHTML = fallback;
    return;
  }

  listEl.innerHTML = '';
  entries.forEach(([uid, info]) => {
    const r = (ready||{})[uid] || {};
    const member = (members||[]).find(m=>m.id===uid);
    const joined   = info.joined;
    const buffered = joined && r.buffered;
    const clicked  = joined && r.clicked;

    let statusIcon, statusColor;
    if (!joined)         { statusIcon='⏳ invited';  statusColor='rgba(255,255,255,.35)'; }
    else if (clicked && buffered) { statusIcon='✓ ready'; statusColor='#4ade80'; }
    else if (buffered)   { statusIcon='📶 buffered'; statusColor='#facc15'; }
    else                 { statusIcon='● joined';    statusColor='rgba(255,255,255,.6)'; }

    const row = document.createElement('div');
    row.style.cssText = 'display:flex;align-items:center;gap:10px;padding:4px 0;';

    const nameSpan = document.createElement('span');
    nameSpan.style.cssText = 'font-size:14px;color:#fff;min-width:100px;';
    nameSpan.textContent = info.username;

    const statusSpan = document.createElement('span');
    statusSpan.style.cssText = `font-size:12px;color:${statusColor};min-width:80px;`;
    statusSpan.textContent = statusIcon;

    const kickBtn = document.createElement('button');
    kickBtn.textContent = '✕';
    kickBtn.title = 'Kick ' + info.username;
    kickBtn.style.cssText = 'background:rgba(255,50,50,.25);border:1px solid rgba(255,50,50,.4);color:#fff;border-radius:5px;padding:2px 8px;font-size:11px;cursor:pointer;';
    kickBtn.onclick = () => kickWtMember(uid, info.username);

    row.appendChild(nameSpan);
    row.appendChild(statusSpan);
    row.appendChild(kickBtn);
    listEl.appendChild(row);
  });

  // Ready status line
  const statusEl = document.getElementById('wt-ready-status');
  if (statusEl) {
    const total   = entries.length;
    const readyCt = entries.filter(([uid]) => {
      const r = (ready||{})[uid]||{};
      return r.clicked && r.buffered;
    }).length;
    statusEl.textContent = readyCt < total ? `${readyCt}/${total} ready` : 'All ready! Starting…';
  }
}

async function kickWtMember(targetId, targetName) {
  if (!_wtRoom) return;
  await fetch('/api/wt/kick', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({roomId: _wtRoom.roomId, targetId}),
    credentials:'include'
  }).catch(()=>{});
}

function showWtBar() {
  const el = document.getElementById('wt-bar');
  if (el) el.style.display = 'flex';
}
function hideWtBar() {
  const el = document.getElementById('wt-bar');
  if (el) el.style.display = 'none';
}
function showWtOverlay(msg) {
  const el = document.getElementById('wt-overlay');
  if (!el) return;
  el.style.display = 'flex';
  const title = document.getElementById('wt-overlay-title');
  if (title && msg) title.textContent = msg;
}
function hideWtOverlay() {
  const el = document.getElementById('wt-overlay');
  if (el) el.style.display = 'none';
  // Reset ready button for next time
  const btn = document.getElementById('wt-ready-btn');
  if (btn) { btn.style.display='none'; btn.textContent='▶ I\'m Ready'; btn.disabled=false; btn.style.opacity='1'; }
}

function startWtHostSync() {
  const video = document.getElementById('main-video');
  if (!video) return;
  _wtSyncInt = setInterval(async () => {
    if (!_wtRoom?.isHost) return;
    await fetch('/api/wt/sync',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({roomId:_wtRoom.roomId,position:video.currentTime,paused:video.paused,epIdx:curEpIdx||0}),
      credentials:'include'}).catch(()=>{});
  }, 400);
}

function attachWtVideoListeners(video) {
  let _pauseTimer = null;

  video.addEventListener('pause', () => {
    if (_wtIgnoreSync || !_wtRoom) return;
    // Delay 1s then pause at that exact position and broadcast it
    clearTimeout(_pauseTimer);
    _pauseTimer = setTimeout(() => {
      _wtGuestPaused = true;
      _wtIgnoreSync = true;
      const pauseAt = video.currentTime;
      fetch('/api/wt/sync', {method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify({
          roomId: _wtRoom.roomId, position: pauseAt,
          paused: true, epIdx: curEpIdx||0, event: 'pause', pauseAt
        }), credentials:'include'
      }).catch(()=>{});
      // Actually pause at this position
      video.currentTime = pauseAt;
      setTimeout(() => _wtIgnoreSync = false, 1200);
    }, 1000);
  });

  // If user plays again within the 1s window, cancel the pending pause
  video.addEventListener('play', () => {
    clearTimeout(_pauseTimer);
    if (_wtIgnoreSync || !_wtRoom) return;
    // Pause immediately again — we delay 0.5s before actually playing
    _wtIgnoreSync = true;
    video.pause();
    const playAt = video.currentTime;
    // Send play event immediately so receiver starts right away
    fetch('/api/wt/sync', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({
        roomId: _wtRoom.roomId, position: playAt,
        paused: false, epIdx: curEpIdx||0, event: 'play', pauseAt: playAt
      }), credentials:'include'
    }).catch(()=>{});
    // Sender waits 0.5s then plays — receiver plays immediately on event receipt
    setTimeout(() => {
      _wtGuestPaused = false;
      video.play().catch(()=>{});
      setTimeout(() => _wtIgnoreSync = false, 800);
    }, 500);
  });

  video.addEventListener('seeked', () => {
    if (!_wtIgnoreSync && _wtRoom?.isHost) sendWtEvent('seek');
  });
}

async function sendWtEvent(type) {
  if (!_wtRoom) return;
  const video = document.getElementById('main-video');
  await fetch('/api/wt/sync',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({
      roomId:   _wtRoom.roomId,
      position: video?.currentTime||0,
      paused:   type==='pause'?true:type==='play'?false:(video?.paused||false),
      epIdx:    curEpIdx||0,
      event:    type
    }), credentials:'include'}).catch(()=>{});
}

const _wtShownEvents = new Set();
function handleWtEvents(events) {
  if (!events?.length) return;
  const video = document.getElementById('main-video');
  events.forEach(e => {
    const eKey = (e.type||'')+'|'+(e.ts||'')+'|'+(e.userId||'');
    if (_wtShownEvents.has(eKey)) return;
    _wtShownEvents.add(eKey);

    if (e.type==='ended') { endWatchTogether('Session ended'); return; }
    if (e.type==='left')   { showToast((e.username||'Someone')+' left'); }
    if (e.type==='joined') { showToast((e.username||'Someone')+' joined!'); }
    if (e.type==='kicked') {
      if (e.userId === window._myId) {
        endWatchTogether('You were kicked from the session');
        return;
      }
      showToast((e.username||'Someone')+' was kicked by '+(e.kickedBy||'someone'));
    }

    if (e.type==='start') {
      _wtFirstStart = false;
      _wtGuestPaused = false;
      _wtIgnoreSync = false; // clear any lock so play works
      hideWtOverlay();
      // Reset ready button state
      const btn = document.getElementById('wt-ready-btn');
      if (btn) { btn.style.display='none'; btn.textContent='▶ I\'m Ready'; btn.disabled=false; btn.style.opacity='1'; }
      if (video) {
        // Snap to server position
        if (e.position != null && Math.abs(video.currentTime - e.position) > 1) {
          video.currentTime = e.position;
        }
        _wtIgnoreSync = true;
        video.play().catch(()=>{});
        setTimeout(() => _wtIgnoreSync = false, 1000);
      }
    }

    // pause/play/seek from any member
    if (e.type==='pause') _wtGuestPaused = true;
    if (e.type==='play')  _wtGuestPaused = false;
    if (!_wtIgnoreSync && video) {
      if (e.type==='pause') {
        clearTimeout(window._wtPlayTimer);
        _wtIgnoreSync = true;
        // Snap to exact position host paused at
        const snapTo = e.pauseAt ?? e.position;
        if (snapTo != null) video.currentTime = snapTo;
        video.pause();
        setTimeout(() => _wtIgnoreSync = false, 1200);
      }
      if (e.type==='play') {
        _wtIgnoreSync = true;
        // Snap to exact position then play
        const snapTo = e.pauseAt ?? e.position;
        if (snapTo != null) video.currentTime = snapTo;
        clearTimeout(window._wtPlayTimer);
        window._wtPlayTimer = setTimeout(() => {
          video.play().catch(()=>{});
          setTimeout(() => _wtIgnoreSync = false, 800);
        }, 200);
      }
      if (e.type==='seek') {
        _wtIgnoreSync = true;
        if (e.position != null) video.currentTime = e.position;
        setTimeout(() => _wtIgnoreSync = false, 600);
      }
    }
  });
}

async function acceptWatchTogether(roomId) {
  try {
    const d = await fetch('/api/wt/accept',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({roomId}),credentials:'include'}).then(r=>r.json());
    if (!d.ok) { showToast('Room expired'); return; }
    localStorage.setItem('okami_open_series', d.seriesId);
    localStorage.setItem('okami_open_ep', String(d.epIdx));
    localStorage.setItem('okami_wt_room', JSON.stringify({roomId, isHost:false, position:d.position}));
    location.href = '/player';
  } catch(e) { showToast('Failed: '+e.message); }
}

async function leaveWatchTogether() {
  if (!_wtRoom) return;
  const roomId = _wtRoom.roomId;
  _wtRoom = null;
  await fetch('/api/wt/leave',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({roomId}),credentials:'include'}).catch(()=>{});
  endWatchTogether(null);
}

function endWatchTogether(msg) {
  clearInterval(_wtPollInt); clearInterval(_wtSyncInt);
  clearTimeout(window._wtPlayTimer); clearTimeout(window._wtSyncTimer);
  _wtRoom = null; _wtGuestPaused = false;
  _wtReadyClicked = false; _wtReadyBuffered = false; _wtFirstStart = true;
  hideWtOverlay(); hideWtBar();
  if (msg) showToast(msg);
  saveProg();
}

// ── STARTUP ───────────────────────────────────────────────────────────────────
// Check intent BEFORE loadLibrary so we know if we need to auto-play
const _pendingSeriesId = localStorage.getItem('okami_open_series');
const _pendingEpIdx    = localStorage.getItem('okami_open_ep');
if (_pendingSeriesId) {
  localStorage.removeItem('okami_open_series');
  localStorage.removeItem('okami_open_ep');
}

loadLibrary().catch(() => {}).then(() => {
  _lib_map = {};
  library.forEach(s => _lib_map[s.id] = s);
  buildFilterBar();
  loadStorageBar();
  // Load user progress for "Watching"/"Completed" filters
  if (SERVER_MODE) {
    fetch('/api/progress', {credentials:'include'}).then(r=>r.json()).then(prog => {
      _userProgress = {}; _userStatus = {};
      Object.entries(prog).forEach(([sid, eps]) => {
        if (!eps || typeof eps !== 'object') return;
        const total = library.find(s=>s.id===sid)?.episodes?.length || 0;
        const status = eps.__status__ || '';
        const completed = Object.entries(eps).filter(([k,e])=>k!=='__manual_complete__'&&k!=='__status__'&&e?.completed).length;
        const manual = eps.__manual_complete__;
        const hasProgress = Object.entries(eps).some(([k,e])=>k!=='__manual_complete__'&&k!=='__status__'&&(e?.position>0||e?.completed));
        _userProgress[sid] = {
          watching:  hasProgress && !manual && completed < total && status !== 'cancelled' && status !== 'not_interested',
          completed: manual || (total > 0 && completed >= total),
        };
        if (status) _userStatus[sid] = status;
      });
      // Rebuild filter bar now that status counts are known
      buildFilterBar();
      // Re-render grid to apply not_interested/cancelled visibility
      renderGrid(filtered);
    }).catch(()=>{});
  }
  setTimeout(preloadTopSeries, 3000);
  startTrollPolling();
  syncOfflineProgress();
  initFabs();
  // Mobile: close filter drawer when clicking outside it
  if (window.innerWidth <= 768) {
    document.addEventListener('click', e => {
      const nav = document.getElementById('filter-nav');
      if (nav && nav.classList.contains('mob-open') && !nav.contains(e.target)) {
        nav.classList.remove('mob-open');
      }
    });
  }
  // Handle WT accept redirect (when accepted from a page without acceptWatchTogether function)
  const _wtAccept = localStorage.getItem('okami_wt_accept');
  if (_wtAccept) {
    localStorage.removeItem('okami_wt_accept');
    acceptWatchTogether(_wtAccept);
  } else {
    initWatchTogether();
  }
  initHeader();

  // Handle open series intent from /series/ID page
  if (_pendingSeriesId) {
    const s = library.find(x => x.id === _pendingSeriesId)
           || library.find(x => x.id === decodeURIComponent(_pendingSeriesId));
    if (s) {
      const epIdx = (_pendingEpIdx != null && _pendingEpIdx !== '') ? parseInt(_pendingEpIdx) : null;
      openSeries(s, epIdx);
      return;
    }
    // Not found even after library load - show library
    console.warn('Series not found in library:', _pendingSeriesId);
  }

  // Handle offline play intent
  const offlinePlay = localStorage.getItem('okami_offline_play');
  if (offlinePlay) {
    localStorage.removeItem('okami_offline_play');
    try {
      const { seriesId, startEp } = JSON.parse(offlinePlay);
      const s = library.find(x => x.id === seriesId);
      if (s) {
        const epIdx = s.episodes.findIndex(ep => ep.number === startEp);
        openSeries(s);
        if (epIdx > 0) setTimeout(() => loadEp(epIdx), 500);
        return;
      }
    } catch {}
  }

  // Handle direct #watch/seriesId URL
  const hash = location.hash;
  const m = hash.match(/^#watch\/(.+)$/);
  if (m) {
    const s = library.find(x => x.id === m[1]);
    if (s) { history.replaceState({}, '', hash); openSeries(s); return; }
    history.replaceState(null, '', location.pathname);
  }
});
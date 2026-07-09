// ══════════════════════════════════════════════════════════════════════════════
//  STATE
// ══════════════════════════════════════════════════════════════════════════════
const IS_SERVER = !!document.querySelector('meta[name="okami-server"]');

function proxyCover(url) {
  if (!url) return null;
  if (IS_SERVER && url.startsWith('http')) return `/api/proxy/image?url=${encodeURIComponent(url)}`;
  return url;
}
let library   = JSON.parse(localStorage.getItem('okami_admin_lib') || '[]');
let editingId   = null;
let episodes    = [];
let genres      = [];
let _fetchingTs = false;  // lock: prevents folder re-scan during AniSkip fetch
let coverDataUrl = null;
let selMalId  = null;
let selMalCover = null;
let selMalData  = null;

async function saveLib() {
  localStorage.setItem('okami_admin_lib', JSON.stringify(library));
  // Also invalidate the player's cached copy so it reloads fresh
  localStorage.removeItem('okami_player_library');
  if (IS_SERVER) {
    try {
      const r = await fetch('/api/library/save', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body: JSON.stringify(library)
      });
      if (!r.ok) { showToast('Server save failed — check server is running','err'); return false; }
    } catch(e) {
      showToast('Could not reach server','err'); return false;
    }
  }
  return true;
}

// ══════════════════════════════════════════════════════════════════════════════
//  NAVIGATION
// ══════════════════════════════════════════════════════════════════════════════
function showPage(name) {
  ['library','add','import','export','convert','torrent','users','downloads'].forEach(p => {
    document.getElementById(`page-${p}`).style.display = p===name ? 'block' : 'none';
    document.getElementById(`nav-${p}`)?.classList.toggle('active', p===name);
  });
  if (name==='library') renderLibrary();
  if (name==='add')     initEditor(editingId);
  if (name==='export')  renderExport();
  if (name==='convert') initConvertPage();
  if (name==='users')     loadUsers();
  if (name==='downloads') { startDlPolling(); } else { stopDlPolling(); }
}
function switchTab(name) {
  ['info','episodes','json'].forEach(t => {
    document.getElementById(`tab-content-${t}`).style.display = t===name?'block':'none';
    document.getElementById(`tab-${t}`).classList.toggle('active', t===name);
  });
  if (name==='json') updateJsonPreview();
  if (name==='episodes') {
    const folder = document.getElementById('s-folder').value.trim();
    if (folder && !episodes.length) scanEpisodeFolder();
  }
}

// ══════════════════════════════════════════════════════════════════════════════
//  LIBRARY
// ══════════════════════════════════════════════════════════════════════════════
function renderLibrary() {
  const grid  = document.getElementById('series-grid');
  const empty = document.getElementById('lib-empty');
  document.getElementById('lib-count').textContent = library.length + ' series';
  grid.innerHTML = '';
  if (!library.length) { empty.style.display='block'; return; }
  empty.style.display = 'none';
  library.forEach((s,i) => {
    const card = document.createElement('div');
    card.className = 'series-card';
    const cover = proxyCover(s.cover)
      ? `<img src="${proxyCover(s.cover)}" alt="" onerror="this.style.display='none'">`
      : `<div class="no-cover"><svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg><span>${esc(s.title)}</span></div>`;
    card.innerHTML = `
      <div class="sc-thumb">${cover}</div>
      <div class="sc-info">
        <div class="sc-title">${esc(s.title)}</div>
        <div class="sc-meta" style="display:flex;justify-content:space-between;align-items:center">
          <span>${s.episodes?.length||0} eps · ${s.year||'—'}</span>
          <button onclick="event.stopPropagation();deleteSeries('${s.id}')" style="background:none;border:none;color:var(--muted);cursor:pointer;padding:2px;font-size:16px;line-height:1" title="Remove">×</button>
        </div>
      </div>`;
    card.onclick = () => { editingId=s.id; showPage('add'); };
    grid.appendChild(card);
  });
  const addBtn = document.createElement('div');
  addBtn.className='series-card add-card';
  addBtn.innerHTML=`<svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg><span>Add Series</span>`;
  addBtn.onclick = () => { editingId=null; showPage('add'); };
  grid.appendChild(addBtn);
}

async function deleteSeries(id) {
  if (!confirm('Remove this series from the library?')) return;
  library = library.filter(s => s.id !== id);
  await saveLib();
  renderLibrary();
  showToast('Series removed');
}

function initEditor(id) {
  genres=[]; episodes=[]; coverDataUrl=null; selMalId=null; selMalCover=null; selMalData=null;
  document.getElementById('mal-dropdown').style.display='none';
  document.getElementById('mal-results').innerHTML='';
  document.getElementById('ts-status-box').style.display='none';
  document.getElementById('folder-scan-result').textContent='';
  document.getElementById('ep-scan-info').style.display='none';
  document.getElementById('mal-linked-badge').style.display='none';
  document.getElementById('cover-preview').innerHTML=`<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>`;

  if (id) {
    const s = library.find(x=>x.id===id);
    if (!s) return;
    document.getElementById('editor-page-title').textContent = 'Edit: ' + s.title;
    document.getElementById('s-title').value  = s.title||'';
    document.getElementById('s-year').value   = s.year||'';
    document.getElementById('s-malid').value  = s.malId||'';
    document.getElementById('s-desc').value   = s.description||'';
    document.getElementById('s-studio').value = s.studio||'';
    document.getElementById('s-status').value = s.status||'finished';
    document.getElementById('s-folder').value = s.folderPath||'';
    document.getElementById('s-subs-en').value = s.subsPathEn||'';
    document.getElementById('s-subs-de').value = s.subsPathDe||'';
    populateNextSeriesDropdown(editingId, s.nextSeriesId||'');
    document.getElementById('cover-url-input').value = s.cover?.startsWith('http') ? s.cover : '';
    selMalId = s.malId || null;
    if (selMalId) {
      document.getElementById('mal-linked-badge').style.display='inline';
    }
    genres   = [...(s.genres||[])];
    episodes = JSON.parse(JSON.stringify(s.episodes||[]));
    if (s.cover) {
      const img=document.createElement('img'); img.src=s.cover;
      document.getElementById('cover-preview').innerHTML='';
      document.getElementById('cover-preview').appendChild(img);
    }
  } else {
    document.getElementById('editor-page-title').textContent='Add New Series';
    ['s-title','s-year','s-malid','s-desc','s-studio','s-folder','s-subs-en','s-subs-de','cover-url-input']
      .forEach(id=>{ document.getElementById(id).value=''; });
    document.getElementById('s-status').value='finished';
    populateNextSeriesDropdown(null,'');
  }
  renderGenres(); renderEpisodes(); switchTab('info');
  updateAniSkipBtn();
  // Auto-scan folder if editing existing series with a folder path but no episodes loaded
  if (id && !episodes.length) {
    const folder = document.getElementById('s-folder').value.trim();
    if (folder) setTimeout(() => scanEpisodeFolder(), 100);
  }
}

// ══════════════════════════════════════════════════════════════════════════════
//  MAL SEARCH
// ══════════════════════════════════════════════════════════════════════════════
let _malTimer = null;
function onTitleInput(q) {
  clearTimeout(_malTimer);
  if (q.length < 2) { document.getElementById('mal-dropdown').style.display='none'; return; }
  _malTimer = setTimeout(() => doMalSearch(q), 500);
}

async function doMalSearch(q) {
  const dropdown = document.getElementById('mal-dropdown');
  const results  = document.getElementById('mal-results');
  const searching= document.getElementById('mal-searching');
  dropdown.style.display='block';
  searching.style.display='block';
  results.innerHTML='';
  try {
    // Use server proxy when available (COEP blocks direct Jikan calls)
    const url = IS_SERVER
      ? `/api/proxy/jikan?q=${encodeURIComponent(q)}&limit=6`
      : `https://api.jikan.moe/v4/anime?q=${encodeURIComponent(q)}&limit=6&sfw=true`;
    const r = await fetch(url);
    const data = await r.json();
    searching.style.display='none';
    if (!data.data?.length) { results.innerHTML='<div style="padding:10px;font-size:12px;color:var(--muted)">No results</div>'; return; }
    results.innerHTML = data.data.map(a => `
      <div onclick="selectMalEntry(${a.mal_id})" style="display:flex;align-items:center;gap:10px;padding:8px 12px;cursor:pointer;transition:background .12s;border-bottom:1px solid var(--border)" onmouseover="this.style.background='var(--surface3)'" onmouseout="this.style.background=''">
        <img src="${a.images?.jpg?.small_image_url||''}" alt="" style="width:32px;height:44px;object-fit:cover;border-radius:3px;flex-shrink:0" onerror="this.style.display='none'">
        <div style="min-width:0">
          <div style="font-size:13px;font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(a.title)}</div>
          <div style="font-size:11px;color:var(--muted)">${a.aired?.prop?.from?.year||''} · ${a.episodes||'?'} eps · ${a.score||'?'} ★</div>
        </div>
      </div>`).join('');
    // Store data for selection
    window._malSearchData = data.data;
  } catch(e) {
    searching.style.display='none';
    results.innerHTML='<div style="padding:10px;font-size:12px;color:var(--err)">Search failed</div>';
  }
}

function selectMalEntry(malId) {
  const entry = window._malSearchData?.find(a=>a.mal_id===malId);
  if (!entry) return;
  selMalId   = malId;
  selMalData = entry;
  selMalCover= entry.images?.jpg?.large_image_url || entry.images?.jpg?.image_url || null;

  // Fill form fields
  document.getElementById('s-title').value  = entry.title;
  document.getElementById('s-year').value   = entry.aired?.prop?.from?.year||'';
  document.getElementById('s-malid').value  = malId;
  document.getElementById('s-desc').value   = entry.synopsis||'';
  document.getElementById('s-studio').value = entry.studios?.[0]?.name||'';

  // Genres
  genres = (entry.genres||[]).map(g=>g.name);
  renderGenres();

  // Cover
  if (selMalCover) {
    document.getElementById('cover-url-input').value = selMalCover;
    coverDataUrl = null;
    const img=document.createElement('img'); img.src=selMalCover;
    document.getElementById('cover-preview').innerHTML='';
    document.getElementById('cover-preview').appendChild(img);
  }

  // Badge
  document.getElementById('mal-linked-badge').style.display='inline';

  // Hide dropdown
  document.getElementById('mal-dropdown').style.display='none';

  showToast(`Linked: ${entry.title}`);
  updateJsonPreview();
  updateAniSkipBtn();

  // Auto-scan folder if already set
  const folder = document.getElementById('s-folder').value.trim();
  if (folder) scanEpisodeFolder();
}

// ══════════════════════════════════════════════════════════════════════════════
//  COVER
// ══════════════════════════════════════════════════════════════════════════════
function handleCoverDrop(file) {
  if (!file) return;
  const reader=new FileReader();
  reader.onload=e=>{
    coverDataUrl=e.target.result;
    document.getElementById('cover-url-input').value='';
    const img=document.createElement('img'); img.src=coverDataUrl;
    document.getElementById('cover-preview').innerHTML='';
    document.getElementById('cover-preview').appendChild(img);
    updateJsonPreview();
  };
  reader.readAsDataURL(file);
}
function coverUrlChanged() {
  const url=document.getElementById('cover-url-input').value.trim();
  if (!url) return;
  coverDataUrl=null;
  const img=document.createElement('img');
  img.src=url;
  img.onerror=()=>{ document.getElementById('cover-preview').innerHTML=`<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><polyline points="21 15 16 10 5 21"/></svg>`; };
  document.getElementById('cover-preview').innerHTML='';
  document.getElementById('cover-preview').appendChild(img);
  updateJsonPreview();
}

function generateThumbnail() {
  const title = document.getElementById('s-title').value.trim() || 'Untitled';
  const year  = document.getElementById('s-year').value.trim();

  const W = 300, H = 450;
  const canvas = document.createElement('canvas');
  canvas.width = W; canvas.height = H;
  const ctx = canvas.getContext('2d');

  // Pick gradient color from title hash
  const palette = [
    ['#6366f1','#4f46e5'], ['#8b5cf6','#7c3aed'], ['#ec4899','#db2777'],
    ['#f97316','#ea580c'], ['#06b6d4','#0891b2'], ['#10b981','#059669'],
    ['#f59e0b','#d97706'], ['#ef4444','#dc2626'],
  ];
  let hash = 0;
  for (const c of title) hash = (hash * 31 + c.charCodeAt(0)) & 0xffffffff;
  const [c1, c2] = palette[Math.abs(hash) % palette.length];

  // Background gradient
  const grad = ctx.createLinearGradient(0, 0, W, H);
  grad.addColorStop(0, c1);
  grad.addColorStop(1, c2);
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, W, H);

  // Dark overlay at bottom for text readability
  const overlay = ctx.createLinearGradient(0, H * 0.45, 0, H);
  overlay.addColorStop(0, 'rgba(0,0,0,0)');
  overlay.addColorStop(1, 'rgba(0,0,0,0.85)');
  ctx.fillStyle = overlay;
  ctx.fillRect(0, 0, W, H);

  // Decorative circle
  ctx.beginPath();
  ctx.arc(W * 0.75, H * 0.3, 90, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(255,255,255,0.07)';
  ctx.fill();

  ctx.beginPath();
  ctx.arc(W * 0.2, H * 0.15, 50, 0, Math.PI * 2);
  ctx.fillStyle = 'rgba(255,255,255,0.05)';
  ctx.fill();

  // Title text — word wrap, centered in middle
  ctx.fillStyle = '#ffffff';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  const maxW = W - 40;
  const words = title.split(' ');
  let lines = [];
  let line = '';

  let fontSize = 32;
  ctx.font = `bold ${fontSize}px "Segoe UI", system-ui, sans-serif`;
  for (const word of words) {
    const test = line ? line + ' ' + word : word;
    if (ctx.measureText(test).width > maxW && line) {
      lines.push(line); line = word;
    } else { line = test; }
  }
  if (line) lines.push(line);

  // Shrink font if too many lines
  if (lines.length > 4) { fontSize = 24; lines = []; line = ''; ctx.font = `bold ${fontSize}px "Segoe UI", system-ui, sans-serif`; for (const word of words) { const test = line ? line + ' ' + word : word; if (ctx.measureText(test).width > maxW && line) { lines.push(line); line = word; } else { line = test; } } if (line) lines.push(line); }
  if (lines.length > 6) { fontSize = 18; lines = []; line = ''; ctx.font = `bold ${fontSize}px "Segoe UI", system-ui, sans-serif`; for (const word of words) { const test = line ? line + ' ' + word : word; if (ctx.measureText(test).width > maxW && line) { lines.push(line); line = word; } else { line = test; } } if (line) lines.push(line); }

  const lineH = fontSize * 1.35;
  const totalTextH = (lines.length - 1) * lineH;
  // Center vertically in the middle of the canvas
  let textY = H / 2 - totalTextH / 2;

  ctx.font = `bold ${fontSize}px "Segoe UI", system-ui, sans-serif`;
  for (const l of lines) {
    ctx.fillText(l, W / 2, textY);
    textY += lineH;
  }

  // Year badge — bottom center
  if (year) {
    ctx.font = '14px "Segoe UI", system-ui, sans-serif';
    ctx.fillStyle = 'rgba(255,255,255,0.6)';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(year, W / 2, H - 16);
  }

  // Convert to data URL and set as cover
  coverDataUrl = canvas.toDataURL('image/png');
  document.getElementById('cover-url-input').value = '';
  const img = document.createElement('img');
  img.src = coverDataUrl;
  document.getElementById('cover-preview').innerHTML = '';
  document.getElementById('cover-preview').appendChild(img);
  updateJsonPreview();
  showToast('Cover generated');
}

// ══════════════════════════════════════════════════════════════════════════════
//  GENRES
// ══════════════════════════════════════════════════════════════════════════════
function renderGenres() {
  const container=document.getElementById('genre-tags');
  const input=document.getElementById('genre-input');
  container.innerHTML='';
  genres.forEach((g,i)=>{
    const tag=document.createElement('div'); tag.className='tag';
    tag.innerHTML=`${esc(g)}<button onclick="removeGenre(${i})">×</button>`;
    container.appendChild(tag);
  });
  container.appendChild(input);
}
function handleGenreKey(e) {
  if (e.key!=='Enter' && e.key!==',') return;
  e.preventDefault();
  const val=e.target.value.trim();
  if (val && !genres.includes(val)) { genres.push(val); renderGenres(); updateJsonPreview(); }
  e.target.value='';
}
function removeGenre(i) { genres.splice(i,1); renderGenres(); updateJsonPreview(); }

// ══════════════════════════════════════════════════════════════════════════════
//  FOLDER BROWSE
// ══════════════════════════════════════════════════════════════════════════════
async function browseFolder() {
  openFolderPicker(path => {
    document.getElementById('s-folder').value = path;
    updateJsonPreview();
    scanEpisodeFolder();
  });
}

async function browseSubFolder(lang) {
  const inputId = `s-subs-${lang}`;
  openFolderPicker(path => {
    document.getElementById(inputId).value = path;
    updateJsonPreview();
  });
}

// ══════════════════════════════════════════════════════════════════════════════
//  EPISODE SCANNING
// ══════════════════════════════════════════════════════════════════════════════
async function scanEpisodeFolder() {
  const folderPath=document.getElementById('s-folder').value.trim();
  if (!folderPath) { showToast('Set the folder path in Series Info first','err'); return; }

  const resultEl=document.getElementById('folder-scan-result');
  resultEl.innerHTML='<span style="color:var(--muted)">Scanning…</span>';

  try {
    const r=await fetch(`/api/browse?dir=${encodeURIComponent(folderPath)}`);
    if (!r.ok) {
      const msg = await r.text().catch(()=>'');
      resultEl.innerHTML=`<span style="color:var(--err)">✗ Server error ${r.status}: ${msg.slice(0,120)}<br>Make sure the path exists on the server PC.</span>`;
      return;
    }
    const data=await r.json();
    if (!data.videos.length) {
      resultEl.innerHTML=`<span style="color:var(--warn)">⚠ No video files found in "${data.path}".<br>Check the path is correct and the folder contains MKV/MP4 files.</span>`;
      return;
    }
    document.getElementById('s-folder').value = data.path;

    // Scan subtitle folders if set
    const subsEnPath = document.getElementById('s-subs-en').value.trim();
    const subsDePath = document.getElementById('s-subs-de').value.trim();
    let subsEn = [], subsDe = [];
    if (subsEnPath) {
      try {
        const sr = await fetch(`/api/browse?dir=${encodeURIComponent(subsEnPath)}`);
        if (sr.ok) {
          const all = (await sr.json()).subs || [];
          // Filter by EN codes even in dedicated folder
          subsEn = all.filter(s => /\.(en|eng)\.(srt|ass|vtt)$/i.test(s.name));
          // If no language-coded files found, take all (folder is EN-only)
          if (!subsEn.length) subsEn = all;
        }
      } catch {}
    }
    if (subsDePath) {
      try {
        const sr = await fetch(`/api/browse?dir=${encodeURIComponent(subsDePath)}`);
        if (sr.ok) {
          const all = (await sr.json()).subs || [];
          // Filter by DE codes even in dedicated folder
          subsDe = all.filter(s => /\.(de|ger|deu)\.(srt|ass|vtt)$/i.test(s.name));
          // If no language-coded files found, take all (folder is DE-only)
          if (!subsDe.length) subsDe = all;
        }
      } catch {}
    }
    // Auto-detect from video folder if no dedicated paths set
    data.subsEn = subsEn.length ? subsEn : data.subs.filter(s => /\.(en|eng)\.(srt|ass|vtt)$/i.test(s.name));
    data.subsDe = subsDe.length ? subsDe : data.subs.filter(s => /\.(de|ger|deu)\.(srt|ass|vtt)$/i.test(s.name));

    fillEpisodesFromServerData(data);
    let scanInfo = `✓ ${data.videos.length} video file${data.videos.length!==1?'s':''}`;
    if (data.jsons.length)  scanInfo += ` · ${data.jsons.length} timestamp file${data.jsons.length!==1?'s':''}`;
    if (data.subsEn.length) scanInfo += ` · ${data.subsEn.length} EN subs`;
    if (data.subsDe.length) scanInfo += ` · ${data.subsDe.length} DE subs`;
    resultEl.innerHTML = `<span style="color:var(--success)">${scanInfo}</span>`;
    if (data.jsons.length) await importJsonTimestamps(data.jsons, data.path);
  } catch(e) {
    resultEl.innerHTML=`<span style="color:var(--err)">✗ Could not reach server. Is okami_server.py running?<br>${e.message}</span>`;
  }
}

function fillEpisodesFromServerData(data) {
  const filenames = data.videos.map(v=>v.name);
  if (!filenames.length) { showToast('No video files found in folder','err'); return; }

  // Never replace episodes while AniSkip is running
  if (_fetchingTs) { console.log('[scan] blocked: AniSkip fetch in progress'); return; }

  // If we already have episodes with timestamps, preserve them but also update subtitles
  const hadTimestamps = episodes.some(e => e.intro || e.outro);
  if (hadTimestamps) {
    const subsEn = data.subsEn || data.subs?.filter(s => /\.(en|eng)\.(srt|ass|vtt)$/i.test(s.name)) || [];
    const subsDe = data.subsDe || data.subs?.filter(s => /\.(de|ger|deu)\.(srt|ass|vtt)$/i.test(s.name)) || [];
    const stripLang = n => n.replace(/\.(en|eng|de|ger|deu)\.(srt|ass|vtt)$/i, '').replace(/\.(srt|ass|vtt)$/i, '');
    filenames.forEach((name, i) => {
      if (!episodes[i]) return;
      episodes[i].file = name;
      // Match subtitles
      const base = name.replace(/\.(mkv|mp4|avi|mov|wmv|m4v|webm)$/i, '');
      const enMatch = subsEn.find(s => stripLang(s.name) === base || stripLang(s.name) === name);
      const deMatch = subsDe.find(s => stripLang(s.name) === base || stripLang(s.name) === name);
      const subs = {...(episodes[i].subtitles || {})};
      if (enMatch) subs.en = enMatch.name;
      if (deMatch) subs.de = deMatch.name;
      episodes[i].subtitles = subs;
    });
    renderEpisodes(); updateJsonPreview();
    const subCount = episodes.filter(e => e.subtitles?.en || e.subtitles?.de).length;
    showToast(`${filenames.length} files refreshed${subCount ? ` · ${subCount} subtitle matches` : ''}`);
    updateAniSkipBtn();
    return;
  }

  episodes = filenames.map((name,i) => {
    const base=name.replace(/\.(mkv|mp4|avi|mov|wmv|m4v|webm)$/i,'');
    // Strip CRC hashes like [D187670F] and quality tags like [1080p] before parsing
    const clean = base
      .replace(/\[[0-9A-Fa-f]{6,8}\]/g, '')   // CRC hash [D187670F]
      .replace(/\[\d{3,4}p[^\]]*\]/g, '')       // quality [1080p]
      .replace(/\[HEVC\]/gi, '')
      .replace(/\[AAC[^\]]*\]/gi, '');
    // Priority: explicit ep marker > " - 01" pattern > bare 2-digit number
    const numMatch =
      clean.match(/(?:ep?|episode|s\d+e)(\d+)/i) ||
      clean.match(/[-\s](\d{2,3})(?:\s*[-\[_]|$)/) ||
      clean.match(/\b(\d{2,3})\b(?![\d])/);
    // Sanity check: if detected number is > total files*2 or 0, fall back to sequential
    const rawNum = numMatch ? parseInt(numMatch[1]) : 0;
    const num = (rawNum > 0 && rawNum <= filenames.length * 2) ? rawNum : i + 1;
    // Match subtitle files to this episode
    const subs = {};
    const subsEn = data.subsEn || data.subs?.filter(s => /\.(en|eng)\.(srt|ass|vtt)$/i.test(s.name)) || [];
    const subsDe = data.subsDe || data.subs?.filter(s => /\.(de|ger|deu)\.(srt|ass|vtt)$/i.test(s.name)) || [];

    // Match by stripping the lang+ext suffix and comparing with video base name
    const stripLang = n => n.replace(/\.(en|eng|de|ger|deu)\.(srt|ass|vtt)$/i, '').replace(/\.(srt|ass|vtt)$/i, '');
    const videoBase = base.replace(/\.(mkv|mp4|avi|mov|wmv|m4v|webm)$/i, '');
    const enMatch = subsEn.find(s => stripLang(s.name) === videoBase || stripLang(s.name) === name);
    const deMatch = subsDe.find(s => stripLang(s.name) === videoBase || stripLang(s.name) === name);
    if (enMatch) subs.en = enMatch.name;
    if (deMatch) subs.de = deMatch.name;
    return {
      number:num, title:guessEpTitle(base,num),
      file:name, duration:null,
      intro:null, outro:null,
      subtitles:subs
    };
  });

  document.getElementById('ep-scan-info').style.display='block';
  document.getElementById('ep-scan-info').textContent=
    `✓ ${filenames.length} episodes loaded.`;

  renderEpisodes(); updateJsonPreview();
  showToast(`${filenames.length} episodes loaded`);
  updateAniSkipBtn();
}

function updateAniSkipBtn() {
  const malId = parseInt(document.getElementById('s-malid').value) || 0;
  const hasEps = episodes.length > 1;  // need 2+ for fingerprinting
  const btn  = document.getElementById('btn-fetch-aniskip');
  const fpBtn = document.getElementById('btn-fingerprint');
  const hint = document.getElementById('aniskip-btn-hint');
  if (!btn) return;

  // Fingerprint button — needs 2+ episodes with files, no MAL ID required
  if (fpBtn) fpBtn.disabled = !hasEps;

  // Extract subs button — needs at least 1 episode with a file
  const extBtn = document.getElementById('btn-extract-subs');
  const extHint = document.getElementById('extract-subs-hint');
  if (extBtn) {
    const hasMkv = episodes.some(ep => ep.file && /\.mkv$/i.test(ep.file));
    extBtn.disabled = !hasMkv;
    if (extHint) extHint.textContent = hasMkv ? `${episodes.filter(ep=>ep.file&&/\.mkv$/i.test(ep.file)).length} MKV files ready for extraction` : 'Scan a folder with MKV files to enable';
  }

  if (!episodes.length) {
    btn.disabled = true;
    hint.textContent = 'Scan a folder first to enable';
  } else if (!malId) {
    btn.disabled = true;
    hint.textContent = 'Link a MAL ID to fetch AniSkip · or use Audio Fingerprint below';
  } else {
    btn.disabled = false;
    hint.textContent = `${episodes.length} episodes ready · will probe durations then fetch`;
  }
}

async function importJsonTimestamps(jsonFiles, folderPath) {
  for (const jf of jsonFiles) {
    try {
      const r=await fetch(`/api/file?path=${encodeURIComponent(folderPath.replace(/[/\\]+$/,'') + '/' + jf.name)}`);
      if (!r.ok) continue;
      applyJsonTs(jf.name, await r.json());
    } catch {}
  }
  renderEpisodes(); updateJsonPreview();
}

function applyJsonTs(filename, data) {
  const base=filename.slice(0,filename.toLowerCase().lastIndexOf('.intro.json'));
  const ep=episodes.find(e=>e.file.replace(/\.(mkv|mp4|avi|mov|wmv|m4v|webm)$/i,'')===base);
  if (!ep) return;
  if (data.intro?.found && data.intro.start!=null) ep.intro={start:data.intro.start,end:data.intro.end};
  if (data.outro?.found && data.outro.start!=null) ep.outro={start:data.outro.start,end:data.outro.end};
}

function guessEpTitle(base,num) {
  let t=base
    .replace(/^\[.*?\]\s*/,'')
    .replace(/\s*[\[(]\d{3,4}p[\])].*$/,'')
    .replace(/[-_]\s*\d{2,3}\s*$/,'')
    .replace(/^.*?-\s*/,'').trim();
  return (!t||t.length<3) ? `Episode ${num}` : t;
}

// Called after episodes are scanned — probes real duration then fetches AniSkip for every episode
async function fetchAllAniSkip() {
  const malId = parseInt(document.getElementById('s-malid').value);
  if (!malId)        { showToast('Link a MAL ID first','err'); return; }
  if (!episodes.length) { showToast('Scan a folder first','err'); return; }

  const folder   = document.getElementById('s-folder').value.trim();
  const btn      = document.getElementById('btn-fetch-aniskip');
  const box      = document.getElementById('ts-status-box');
  btn.disabled   = true;
  btn.textContent= 'Fetching…';
  _fetchingTs    = true;

  box.style.display = 'block';
  box.style.color   = 'var(--muted)';
  box.textContent   = 'Starting…';

  // Take a deep copy of episodes RIGHT NOW — immune to any array replacement
  const epsCopy = JSON.parse(JSON.stringify(episodes));
  const total   = epsCopy.length;
  let probed = 0, found = 0, missing = 0;

  for (let i = 0; i < total; i++) {
    const ep = epsCopy[i];
    const aniSkipEpNum = i + 1;

    // Step 1: probe duration if missing
    if ((!ep.duration || ep.duration < 1) && folder && ep.file) {
      box.textContent = `${aniSkipEpNum}/${total} — probing duration…`;
      try {
        const sep      = folder.includes('\\') ? '\\' : '/';
        const fullPath = folder.replace(/[\\/]+$/, '') + sep + ep.file;
        const r        = await fetch(`/api/duration?path=${encodeURIComponent(fullPath)}`);
        if (r.ok) {
          const d = await r.json();
          if (d.duration > 0) { ep.duration = d.duration; probed++; }
        }
      } catch {}
    } else if (ep.duration > 0) {
      probed++;
    }

    // Step 2: fetch AniSkip
    box.textContent = `${aniSkipEpNum}/${total} — AniSkip… (${ep.duration ? Math.round(ep.duration)+'s' : '?'})`;
    try {
      const lenParam = ep.duration > 10 ? `&epLen=${Math.round(ep.duration)}` : '';
      const url = IS_SERVER
        ? `/api/proxy/aniskip?malId=${malId}&epNum=${aniSkipEpNum}${lenParam}`
        : `https://api.aniskip.com/v2/skip-times/${malId}/${aniSkipEpNum}?types[]=op&types[]=ed&types[]=mixed-op&types[]=mixed-ed&episodeLength=${Math.round(ep.duration||0)}`;
      const r    = await fetch(url);
      const data = await r.json();
      if (i === 0) console.log('[AniSkip ep1 raw]', JSON.stringify(data).slice(0, 500));
      if (data.found && data.results?.length) {
        for (const result of data.results) {
          const t = result.skip_type || result.skipType;
          const iv = result.interval;
          if (t === 'op' || t === 'mixed-op')
            ep.intro = {start: iv.startTime ?? iv.start_time, end: iv.endTime ?? iv.end_time};
          if (t === 'ed' || t === 'mixed-ed')
            ep.outro = {start: iv.startTime ?? iv.start_time, end: iv.endTime ?? iv.end_time};
        }
        found++;
      } else {
        missing++;
      }
    } catch { missing++; }

    await new Promise(res => setTimeout(res, 120));
  }

  // Write results back into the live episodes array positionally
  for (let i = 0; i < epsCopy.length && i < episodes.length; i++) {
    episodes[i].duration = epsCopy[i].duration;
    episodes[i].intro    = epsCopy[i].intro  || null;
    episodes[i].outro    = epsCopy[i].outro  || null;
  }

  renderEpisodes();

  const summary = [];
  if (probed)  summary.push(`${probed} durations probed`);
  if (found)   summary.push(`${found}/${total} got timestamps`);
  if (missing) summary.push(`${missing} not in AniSkip`);

  box.style.color = found > 0 ? 'var(--success)' : 'var(--warn)';
  box.textContent = (found > 0 ? '✓ ' : '⚠ ') + (summary.join(' · ') || 'No timestamps found');

  if (found > 0) {
    showToast(`${found}/${total} episodes timestamped`);
    // Build save payload directly from epsCopy — guaranteed to have timestamps
    const title = document.getElementById('s-title').value.trim();
    if (title) {
      box.textContent += ' — saving…';
      const seriesData = {
        ...buildSeriesJson(),
        episodes: epsCopy.map(ep => ({
          number:    ep.number,
          title:     ep.title,
          file:      ep.file     || undefined,
          duration:  ep.duration || undefined,
          intro:     (ep.intro  && ep.intro.start  != null) ? ep.intro  : undefined,
          outro:     (ep.outro  && ep.outro.start  != null) ? ep.outro  : undefined,
          subtitles: (ep.subtitles?.en || ep.subtitles?.de)
            ? Object.fromEntries(Object.entries(ep.subtitles).filter(([,v]) => v))
            : undefined,
        })),
      };
      if (editingId) {
        const idx = library.findIndex(x => x.id === editingId);
        if (idx >= 0) library[idx] = seriesData; else library.push(seriesData);
      } else {
        library.push(seriesData);
        editingId = seriesData.id;
      }
      // Also sync live episodes array with saved data so UI stays consistent
      episodes.length = 0;
      seriesData.episodes.forEach(ep => episodes.push(ep));
      renderEpisodes();
      const ok = await saveLib();
      const withTs = seriesData.episodes.filter(e => e.intro || e.outro).length;
      console.log('[save] epsCopy[0]:', JSON.stringify(epsCopy[0]));
      console.log('[save] seriesData.episodes[0]:', JSON.stringify(seriesData.episodes[0]));
      console.log('[save] withTs:', withTs, '/', seriesData.episodes.length);
      box.textContent = '✓ ' + summary.join(' · ') + (ok !== false ? ` — saved ✓ (${withTs} timestamped)` : ' — save FAILED');
    }
  }

  btn.disabled    = false;
  btn.textContent = 'Fetch AniSkip Timestamps';
  _fetchingTs     = false;  // unlock
}

// ══════════════════════════════════════════════════════════════════════════════
//  EPISODE LIST RENDER
// ══════════════════════════════════════════════════════════════════════════════
function renderEpisodes() {
  const list=document.getElementById('ep-list');
  const empty=document.getElementById('ep-empty');
  document.getElementById('ep-count-badge').textContent=episodes.length;
  if (!episodes.length) { list.innerHTML=''; empty.style.display='block'; return; }
  empty.style.display='none';

  list.innerHTML=episodes.map((ep,i)=>`
    <div class="ep-row">
      <div class="ep-num">${String(ep.number).padStart(2,'0')}</div>
      <div class="ep-title-cell">
        <input type="text" value="${esc(ep.title)}" style="background:none;border:none;padding:0;font-size:13px;color:var(--text);width:100%;outline:none"
          onchange="episodes[${i}].title=this.value;updateJsonPreview()"
          onfocus="this.style.background='var(--surface3)';this.style.padding='4px 8px';this.style.borderRadius='4px'"
          onblur="this.style.background='none';this.style.padding='0'">
        <div style="font-size:11px;color:var(--muted);margin-top:2px">${esc(ep.file||'')}</div>
      </div>
      <div class="ts-cell">${ep.duration?fmtDur(ep.duration):'—'}</div>
      <div class="ts-cell ${ep.intro?'set':''}">${ep.intro?`${ep.intro.start}s–${ep.intro.end}s`:'AniSkip/JSON'}</div>
      <div class="ts-cell ${ep.outro?'set':''}">${ep.outro?`${ep.outro.start}s–${ep.outro.end}s`:'AniSkip/JSON'}</div>
      <div class="ep-actions">
        <button class="icon-btn" title="Remove" onclick="removeEpisode(${i})">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
        </button>
      </div>
    </div>`).join('');
}

function removeEpisode(i) { episodes.splice(i,1); renderEpisodes(); updateJsonPreview(); }

// ══════════════════════════════════════════════════════════════════════════════
//  BUILD & SAVE JSON
// ══════════════════════════════════════════════════════════════════════════════
function buildSeriesJson() {
  const title      = document.getElementById('s-title').value.trim();
  const year       = parseInt(document.getElementById('s-year').value)||null;
  const malId      = selMalId || parseInt(document.getElementById('s-malid').value)||null;
  const description= document.getElementById('s-desc').value.trim();
  const studio     = document.getElementById('s-studio').value.trim();
  const status     = document.getElementById('s-status').value;
  const folderPath = document.getElementById('s-folder').value.trim();
  const subsPathEn = document.getElementById('s-subs-en').value.trim();
  const subsPathDe = document.getElementById('s-subs-de').value.trim();
  const nextSeriesId = document.getElementById('s-next-series')?.value || null;
  const coverUrl   = document.getElementById('cover-url-input').value.trim();
  const id         = editingId || slugify(title)+'-'+Date.now().toString(36);
  const existing   = library.find(x => x.id === editingId);

  return {
    id, title:title||'Untitled', year, studio:studio||undefined,
    status, description:description||undefined,
    genres:genres.length?genres:undefined, malId,
    cover: coverDataUrl||coverUrl||undefined,
    folderPath:folderPath||undefined,
    subsPathEn: subsPathEn||undefined,
    subsPathDe: subsPathDe||undefined,
    nextSeriesId: nextSeriesId||undefined,
    episodes: episodes.map(ep=>({
      number:ep.number, title:ep.title,
      file:ep.file||undefined, duration:ep.duration||undefined,
      intro:ep.intro?.start!=null?ep.intro:undefined,
      outro:ep.outro?.start!=null?ep.outro:undefined,
      subtitles:(ep.subtitles?.en||ep.subtitles?.de)
        ?Object.fromEntries(Object.entries(ep.subtitles).filter(([,v])=>v)):undefined,
    })),
    createdAt: existing?.createdAt || new Date().toISOString(),
    updatedAt: new Date().toISOString(),
  };
}

function populateNextSeriesDropdown(currentId, selectedId) {
  const sel = document.getElementById('s-next-series');
  if (!sel) return;
  sel.innerHTML = '<option value="">— None —</option>';
  library
    .filter(s => s.id !== currentId)  // can't link to itself
    .forEach(s => {
      const opt = document.createElement('option');
      opt.value = s.id;
      opt.textContent = s.title + (s.year ? ` (${s.year})` : '');
      if (s.id === selectedId) opt.selected = true;
      sel.appendChild(opt);
    });
}

function slugify(s) {
  return (s||'series').toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,'').slice(0,40);
}

function updateJsonPreview() {
  const el=document.getElementById('json-preview');
  if (!el) return;
  try { el.textContent=JSON.stringify(buildSeriesJson(),null,2); } catch {}
}

async function saveSeries() {
  const title=document.getElementById('s-title').value.trim();
  if (!title) { showToast('Enter a title first','err'); switchTab('info'); return; }
  const data=buildSeriesJson();
  if (editingId) {
    const idx=library.findIndex(x=>x.id===editingId);
    if (idx>=0) library[idx]=data; else library.push(data);
  } else {
    library.push(data);
    editingId=data.id;
  }
  const ok = await saveLib();
  if (ok !== false) {
    showToast(`"${title}" saved${IS_SERVER?' — visible in player now':''}`,'ok');
    showPage('library');
  }
}

function downloadJson() {
  const data=buildSeriesJson();
  const blob=new Blob([JSON.stringify(data,null,2)],{type:'application/json'});
  const a=document.createElement('a');
  a.href=URL.createObjectURL(blob);
  a.download=`${slugify(data.title)}.series.json`;
  a.click(); URL.revokeObjectURL(a.href);
}

function copyJson() {
  navigator.clipboard.writeText(JSON.stringify(buildSeriesJson(),null,2))
    .then(()=>showToast('Copied!')).catch(()=>showToast('Copy failed','err'));
}

// ══════════════════════════════════════════════════════════════════════════════
//  IMPORT / EXPORT
// ══════════════════════════════════════════════════════════════════════════════
async function handleImportDrop(files) {
  const results=document.getElementById('import-results');
  results.innerHTML=''; let imported=0;
  for (const file of files) {
    try {
      const data=JSON.parse(await file.text());
      if (!data.title) throw new Error('Missing title');
      const existing=library.findIndex(x=>x.id===data.id);
      if (existing>=0) library[existing]=data; else library.push(data);
      imported++;
      results.innerHTML+=`<div style="color:var(--success);font-size:13px;margin-bottom:6px">✓ ${file.name} — "${esc(data.title)}" (${data.episodes?.length||0} episodes)</div>`;
    } catch(e) {
      results.innerHTML+=`<div style="color:var(--err);font-size:13px;margin-bottom:6px">✗ ${file.name} — ${e.message}</div>`;
    }
  }
  if (imported) { saveLib(); showToast(`${imported} series imported`); }
}

function renderExport() {
  const list=document.getElementById('export-list');
  list.innerHTML=library.map((s,i)=>`
    <div style="display:flex;align-items:center;justify-content:space-between;padding:10px 0;border-bottom:1px solid var(--border)">
      <div>
        <div style="font-size:13px">${esc(s.title)}</div>
        <div style="font-size:11px;color:var(--muted)">${s.episodes?.length||0} episodes · ${s.year||'—'}</div>
      </div>
      <button class="btn btn-ghost" style="font-size:12px" onclick="exportSingle(${i})">Download JSON</button>
    </div>`).join('')||'<div style="color:var(--muted);font-size:13px">No series in library.</div>';
}

function exportSingle(i) {
  const s=library[i];
  const blob=new Blob([JSON.stringify(s,null,2)],{type:'application/json'});
  const a=document.createElement('a');
  a.href=URL.createObjectURL(blob);
  a.download=`${slugify(s.title)}.series.json`;
  a.click(); URL.revokeObjectURL(a.href);
}

function exportAll() {
  const blob=new Blob([JSON.stringify(library,null,2)],{type:'application/json'});
  const a=document.createElement('a'); a.href=URL.createObjectURL(blob);
  a.download='library.json'; a.click(); URL.revokeObjectURL(a.href);
}

function exportIndividual() { library.forEach((s,i)=>setTimeout(()=>exportSingle(i),i*200)); }

// ══════════════════════════════════════════════════════════════════════════════
//  HELPERS
// ══════════════════════════════════════════════════════════════════════════════
function fmtDur(s) {
  if (!s||isNaN(s)) return '—';
  const h=Math.floor(s/3600),m=Math.floor((s%3600)/60),sc=Math.floor(s%60);
  return h>0?`${h}:${String(m).padStart(2,'0')}:${String(sc).padStart(2,'0')}`:`${m}:${String(sc).padStart(2,'0')}`;
}
function esc(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
let _toastTimer;
function showToast(msg,type) {
  const el=document.getElementById('toast');
  el.textContent=msg;
  el.className='toast vis'+(type==='err'?' err':type==='ok'?' ok':'');
  clearTimeout(_toastTimer); _toastTimer=setTimeout(()=>el.classList.remove('vis'),3500);
}

// ── Subtitle extraction ───────────────────────────────────────────────────────
async function extractSubsFromEpisodes() {
  const folder = document.getElementById('s-folder').value.trim();
  if (!folder || !episodes.length) { showToast('Scan a folder first'); return; }
  const sep = folder.includes('\\') ? '\\' : '/';
  const mkvEps = episodes.filter(ep => ep.file && /\.mkv$/i.test(ep.file));
  if (!mkvEps.length) { showToast('No MKV files found'); return; }
  const enPath = folder.replace(/[\\/]+$/, '') + sep + 'eng_sub';
  const dePath = folder.replace(/[\\/]+$/, '') + sep + 'ger_sub';
  if (!document.getElementById('s-subs-en').value.trim()) document.getElementById('s-subs-en').value = enPath;
  if (!document.getElementById('s-subs-de').value.trim()) document.getElementById('s-subs-de').value = dePath;
  const btn = document.getElementById('btn-extract-subs');
  const status = document.getElementById('extract-subs-status');
  btn.disabled = true; btn.textContent = 'Extracting…';
  status.style.display = 'block'; status.style.color = 'var(--muted)';
  status.textContent = `Extracting from ${mkvEps.length} MKV files…`;
  const files = mkvEps.map(ep => folder.replace(/[\\/]+$/, '') + sep + ep.file);
  try {
    const r = await fetch('/api/extract-subs', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({files, outDirEn: enPath, outDirDe: dePath})
    });
    const data = await r.json();
    if (data.ok) {
      status.style.color = 'var(--success)';
      status.textContent = `✓ EN: ${data.enCount} files, DE: ${data.deCount} files → eng_sub/ and ger_sub/`;
      showToast('Subtitles extracted — rescanning…');
      await scanEpisodeFolder();
    } else {
      status.style.color = 'var(--err)';
      status.textContent = '✗ ' + (data.error||'Extraction failed');
    }
  } catch(e) { status.style.color='var(--err)'; status.textContent='✗ '+e.message; }
  btn.disabled = false; btn.textContent = 'Extract Subs from MKV Files';
}

// ══════════════════════════════════════════════════════════════════════════════
//  AUDIO FINGERPRINTING
// ══════════════════════════════════════════════════════════════════════════════
async function runFingerprint() {
  const folder = document.getElementById('s-folder').value.trim();
  if (!folder || !episodes.length) { showToast('Scan a folder first'); return; }

  const btn = document.getElementById('btn-fingerprint');
  const box = document.getElementById('ts-status-box');
  btn.disabled = true;
  btn.textContent = 'Analyzing audio…';
  box.style.display = 'block';
  box.style.color   = 'var(--muted)';
  box.textContent   = '⏳ Extracting audio fingerprints… this takes 1-3 min depending on episode count.';

  const sep = folder.includes('\\') ? '\\' : '/';
  const files = episodes
    .filter(ep => ep.file)
    .map(ep => folder.replace(/[\\/]+$/, '') + sep + ep.file);

  try {
    const r = await fetch('/api/fingerprint', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        files,
        introWindow: 300,   // scan first 5 min
        outroWindow: 300,   // scan last 5 min
        minDuration: 20,    // minimum 20s match
      })
    });
    const data = await r.json();

    if (!data.ok) {
      box.style.color   = 'var(--err)';
      box.textContent   = '✗ ' + (data.error || 'Fingerprinting failed');
      return;
    }

    // Apply results to episodes
    let introCount = 0, outroCount = 0;
    data.timestamps.forEach((ts, i) => {
      if (!episodes[i]) return;
      if (ts.intro) { episodes[i].intro = ts.intro; introCount++; }
      if (ts.outro) { episodes[i].outro = ts.outro; outroCount++; }
    });

    renderEpisodes();
    updateJsonPreview();

    const summary = [];
    if (introCount) summary.push(`${introCount} intros`);
    if (outroCount) summary.push(`${outroCount} outros`);

    if (introCount || outroCount) {
      box.style.color = 'var(--success)';
      box.textContent = `✓ Detected: ${summary.join(', ')} — review timestamps below then Save`;
      showToast(`Fingerprint: ${summary.join(', ')} detected`);
    } else {
      box.style.color   = 'var(--warn)';
      box.textContent   = '⚠ No common segments found — episodes may have unique intros/outros, or try adjusting the window';
    }
  } catch(e) {
    box.style.color = 'var(--err)';
    box.textContent = '✗ Error: ' + e.message;
  } finally {
    btn.disabled    = false;
    btn.textContent = 'Detect Timestamps (Audio Fingerprint)';
  }
}
let _convStopped = false;

function initConvertPage() {
  const list = document.getElementById('conv-file-list');
  // Collect all video files from all series
  const files = [];
  library.forEach(s => {
    if (!s.folderPath) return;
    (s.episodes||[]).forEach(ep => {
      if (ep.file) files.push({
        series: s.title,
        folder: s.folderPath,
        file: ep.file,
        fullPath: s.folderPath.replace(/[\\/]+$/,'') + (s.folderPath.includes('\\') ? '\\' : '/') + ep.file
      });
    });
  });

  if (!files.length) {
    list.innerHTML = '<span style="color:var(--warn)">No video files found. Make sure series have folder paths set.</span>';
    return;
  }

  // Group by series
  const byS = {};
  files.forEach(f => { (byS[f.series] = byS[f.series]||[]).push(f); });
  list.innerHTML = Object.entries(byS).map(([s,eps]) =>
    `<div style="margin-bottom:8px">
      <div style="font-weight:500;margin-bottom:4px">${esc(s)} <span style="color:var(--muted);font-weight:400">(${eps.length} episodes)</span></div>
      <div style="color:var(--muted);font-size:12px">${esc(eps[0].folder)}</div>
    </div>`
  ).join('') + `<div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border);font-weight:500">${files.length} total files</div>`;

  window._convFiles = files;
}

async function startConversion() {
  const files = window._convFiles;
  if (!files?.length) { showToast('No files to convert','err'); return; }

  const outputDir = document.getElementById('conv-output').value.trim();
  const quality   = document.getElementById('conv-quality').value;

  _convStopped = false;
  document.getElementById('conv-start-btn').style.display = 'none';
  document.getElementById('conv-stop-btn').style.display  = '';
  document.getElementById('conv-progress').style.display  = 'block';
  document.getElementById('conv-log').style.display       = 'block';
  document.getElementById('conv-log').textContent         = '';

  let done = 0, skipped = 0, failed = 0;

  for (const f of files) {
    if (_convStopped) break;

    document.getElementById('conv-status').textContent  = `Converting ${done+1}/${files.length}…`;
    document.getElementById('conv-percent').textContent = `${Math.round((done/files.length)*100)}%`;
    document.getElementById('conv-bar').style.width     = ((done/files.length)*100) + '%';
    document.getElementById('conv-current').textContent = `${f.series} — ${f.file}`;

    // Skip already-H264 files
    if (/\.(mp4)$/i.test(f.file)) {
      log(`⏭ Skip (already MP4): ${f.file}`);
      skipped++; done++; continue;
    }

    try {
      const r = await fetch('/api/convert', {
        method: 'POST',
        headers: {'Content-Type':'application/json'},
        body: JSON.stringify({
          input: f.fullPath,
          outputDir: outputDir || null,
          quality: parseInt(quality)
        })
      });
      const data = await r.json();
      if (data.ok) {
        log(`✓ ${f.file} → ${data.output}`);
        done++;
      } else {
        log(`✗ ${f.file}: ${data.error}`);
        failed++; done++;
      }
    } catch(e) {
      log(`✗ ${f.file}: ${e.message}`);
      failed++; done++;
    }
  }

  document.getElementById('conv-bar').style.width     = '100%';
  document.getElementById('conv-percent').textContent = '100%';
  document.getElementById('conv-status').textContent  =
    _convStopped
      ? `Stopped. ${done} done, ${failed} failed.`
      : `Done! ${done - failed} converted, ${skipped} skipped, ${failed} failed.`;
  document.getElementById('conv-start-btn').style.display = '';
  document.getElementById('conv-stop-btn').style.display  = 'none';
}

function stopConversion() {
  _convStopped = true;
  fetch('/api/convert/stop', {method:'POST'}).catch(()=>{});
  showToast('Stopping after current file…');
}

function log(msg) {
  const el = document.getElementById('conv-log');
  el.textContent += msg + '\n';
  el.scrollTop = el.scrollHeight;
}
async function init() {
  const localLib = JSON.parse(localStorage.getItem('okami_admin_lib') || '[]');

  if (IS_SERVER) {
    try {
      const r = await fetch('/api/library');
      const serverLib = await r.json();

      if (Array.isArray(serverLib) && serverLib.length) {
        // Server has data — use it (it's the source of truth)
        library = serverLib;
        localStorage.setItem('okami_admin_lib', JSON.stringify(library));
        showSyncBanner(`Loaded ${library.length} series from server.`);
      } else if (localLib.length) {
        // Server is empty but we have local data — push it up
        library = localLib;
        const ok = await saveLib();
        if (ok !== false) {
          showSyncBanner(`Synced ${library.length} series from this browser to server. They are now visible in the player.`, 'ok');
        }
      } else {
        library = [];
      }
    } catch(e) {
      console.warn('Server init failed, using localStorage:', e);
      library = localLib;
    }
  } else {
    library = localLib;
  }

  renderLibrary();
}

function showSyncBanner(msg, type) {
  const banner = document.createElement('div');
  banner.style.cssText = `position:fixed;top:0;left:0;right:0;padding:12px 24px;background:${type==='ok'?'var(--success)':'var(--surface)'};color:${type==='ok'?'#fff':'var(--text)'};font-size:13px;z-index:9999;display:flex;justify-content:space-between;align-items:center;border-bottom:1px solid var(--border)`;
  banner.innerHTML = `<span>${msg}</span><button onclick="this.parentNode.remove()" style="background:none;border:none;color:inherit;cursor:pointer;font-size:18px;line-height:1">×</button>`;
  document.body.appendChild(banner);
  setTimeout(() => banner.remove(), 6000);
}

// ══════════════════════════════════════════════════════════════════════════════
//  USERS
// ══════════════════════════════════════════════════════════════════════════════
async function loadUsers() {
  const el = document.getElementById('user-list');
  try {
    const r = await fetch('/api/users');
    const users = await r.json();
    if (!users.length) { el.innerHTML = '<div style="color:var(--muted);font-size:13px">No users yet.</div>'; return; }
    el.innerHTML = users.map(u => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-bottom:1px solid var(--border)">
        <div>
          <div style="font-weight:500">${esc(u.username)} ${u.isAdmin ? '<span style="font-size:11px;background:var(--accent);color:#fff;padding:1px 7px;border-radius:4px;margin-left:6px">Admin</span>' : ''}</div>
          <div style="font-size:12px;color:var(--muted);font-family:\'Space Mono\',monospace">${u.id}</div>
        </div>
        <div style="display:flex;gap:8px">
          <button class="btn btn-ghost" style="font-size:12px" onclick="resetPassword('${u.id}','${esc(u.username)}')">Reset Password</button>
          <button class="btn btn-ghost" style="font-size:12px;color:var(--err)" onclick="deleteUser('${u.id}','${esc(u.username)}')">Delete</button>
        </div>
      </div>`).join('');
  } catch(e) { el.innerHTML = `<div style="color:var(--err)">Error: ${e.message}</div>`; }
}

async function createUser() {
  const username = document.getElementById('new-username').value.trim();
  const password = document.getElementById('new-password').value;
  const isAdmin  = document.getElementById('new-isadmin').checked;
  if (!username || !password) { showToast('Enter username and password'); return; }
  const r = await fetch('/api/users/save', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({action:'create', username, password, isAdmin})
  });
  const d = await r.json();
  if (d.ok) {
    document.getElementById('new-username').value = '';
    document.getElementById('new-password').value = '';
    document.getElementById('new-isadmin').checked = false;
    showToast(`User "${username}" created`);
    loadUsers();
  } else { showToast(d.error || 'Failed to create user'); }
}

async function resetPassword(id, username) {
  const pw = prompt(`New password for "${username}":`);
  if (!pw) return;
  const r = await fetch('/api/users/save', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({action:'password', id, password:pw})
  });
  const d = await r.json();
  showToast(d.ok ? 'Password updated' : (d.error || 'Failed'));
}

async function deleteUser(id, username) {
  if (!confirm(`Delete user "${username}"? Their progress will be kept but they won't be able to log in.`)) return;
  const r = await fetch('/api/users/save', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({action:'delete', id})
  });
  const d = await r.json();
  if (d.ok) { showToast(`Deleted "${username}"`); loadUsers(); }
  else showToast(d.error || 'Failed');
}
// ── Torrent MAL search ────────────────────────────────────────────────────────
let _torMalTimer = null, _torMalData = null, _torMalSelected = null;

function onTorTitleInput(q) {
  _torMalSelected = null;
  document.getElementById('tor-mal-badge').style.display = 'none';
  clearTimeout(_torMalTimer);
  if (q.length < 2) { document.getElementById('tor-mal-dropdown').style.display='none'; return; }
  _torMalTimer = setTimeout(() => doTorMalSearch(q), 500);
}

async function doTorMalSearch(q) {
  const dropdown = document.getElementById('tor-mal-dropdown');
  const results  = document.getElementById('tor-mal-results');
  const searching= document.getElementById('tor-mal-searching');
  dropdown.style.display='block'; searching.style.display='block'; results.innerHTML='';
  try {
    const url = IS_SERVER
      ? `/api/proxy/jikan?q=${encodeURIComponent(q)}&limit=6`
      : `https://api.jikan.moe/v4/anime?q=${encodeURIComponent(q)}&limit=6&sfw=true`;
    const data = await (await fetch(url)).json();
    searching.style.display='none';
    _torMalData = data.data||[];
    if (!_torMalData.length) { results.innerHTML='<div style="padding:10px;font-size:12px;color:var(--muted)">No results</div>'; return; }
    results.innerHTML = _torMalData.map(a=>`
      <div onclick="selectTorMal(${a.mal_id})" style="display:flex;align-items:center;gap:10px;padding:8px 12px;cursor:pointer;transition:background .12s;border-bottom:1px solid var(--border)" onmouseover="this.style.background='var(--surface3)'" onmouseout="this.style.background=''">
        <img src="${a.images?.jpg?.small_image_url||''}" style="width:32px;height:44px;object-fit:cover;border-radius:3px;flex-shrink:0" onerror="this.style.display='none'">
        <div style="min-width:0">
          <div style="font-size:13px;font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(a.title)}</div>
          <div style="font-size:11px;color:var(--muted)">${a.aired?.prop?.from?.year||''} · ${a.episodes||'?'} eps · ${a.score||'?'} ★</div>
        </div>
      </div>`).join('');
  } catch { searching.style.display='none'; results.innerHTML='<div style="padding:10px;font-size:12px;color:var(--err)">Search failed</div>'; }
}

function selectTorMal(malId) {
  const entry = _torMalData?.find(a=>a.mal_id===malId);
  if (!entry) return;
  _torMalSelected = entry;
  document.getElementById('tor-title').value = entry.title;
  document.getElementById('tor-malid').value = malId;
  document.getElementById('tor-mal-badge').style.display = 'block';
  document.getElementById('tor-mal-dropdown').style.display = 'none';
  showToast(`Linked: ${entry.title}`);
}

const _torrentPollers = {};

async function startTorrent() {
  const title   = document.getElementById('tor-title').value.trim();
  const magnet  = document.getElementById('tor-magnet').value.trim();
  const malId   = parseInt(document.getElementById('tor-malid').value)||null;
  const outDir  = document.getElementById('tor-outdir').value.trim();
  const coverUrl = _torMalSelected?.images?.jpg?.large_image_url || _torMalSelected?.images?.jpg?.image_url || null;
  if (!title)  { showToast('Enter a series title'); return; }
  if (!magnet.startsWith('magnet:')) { showToast('Invalid magnet link'); return; }
  const btn = document.getElementById('tor-start-btn');
  btn.disabled = true;
  try {
    const r = await fetch('/api/torrent/add', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({title, magnet, malId, coverUrl, outputDir: outDir||null})
    });
    const data = await r.json();
    if (!data.ok) { showToast(data.error||'Failed to start'); btn.disabled=false; return; }
    document.getElementById('tor-title').value  = '';
    document.getElementById('tor-magnet').value = '';
    document.getElementById('tor-malid').value  = '';
    document.getElementById('tor-mal-badge').style.display='none';
    _torMalSelected = null;
    showToast('Download started!');
    renderTorrentJob(data.id, title);
    pollTorrentJob(data.id);
  } catch(e) { showToast('Server error: '+e.message); }
  btn.disabled = false;
}

function pollTorrentJob(id) {
  if (_torrentPollers[id]) clearInterval(_torrentPollers[id]);
  let interval = 1000;
  const poll = async () => {
    try {
      const r = await fetch(`/api/torrent/status?id=${id}`);
      const data = await r.json();
      if (!data.ok) return;
      updateTorrentJob(data);
      // Slow down polling when not actively downloading
      const newInterval = data.status === 'downloading' ? 1000 : 2000;
      if (newInterval !== interval) {
        interval = newInterval;
        clearInterval(_torrentPollers[id]);
        _torrentPollers[id] = setInterval(poll, interval);
      }
      if (['done','error','cancelled'].includes(data.status)) {
        clearInterval(_torrentPollers[id]);
        delete _torrentPollers[id];
        if (data.status === 'done') { await loadLib(); renderLibrary(); }
      }
    } catch {}
  };
  _torrentPollers[id] = setInterval(poll, interval);
  poll(); // immediate first call
}

function renderTorrentJob(id, title) {
  const jobs = document.getElementById('tor-jobs');
  const div = document.createElement('div');
  div.id = `torjob-${id}`;
  div.style.cssText = 'background:var(--surface2);border:1px solid var(--border);border-radius:12px;overflow:hidden;margin-bottom:20px';

  const stages = [
    {key:'downloading',    label:'Download'},
    {key:'extracting',     label:'Subs'},
    {key:'converting',     label:'Convert'},
    {key:'fingerprinting', label:'Fingerprint'},
    {key:'aniskip',        label:'AniSkip'},
    {key:'finalizing',     label:'Save'},
  ];

  const stageBars = stages.map(s => `
    <div style="flex:1;min-width:0;text-align:center">
      <div style="height:3px;background:var(--border);border-radius:2px;overflow:hidden;margin-bottom:4px">
        <div id="torjob-stage-${id}-${s.key}" style="height:100%;width:0%;background:var(--accent);border-radius:2px;transition:width .3s"></div>
      </div>
      <div style="font-size:9px;color:var(--muted);font-family:'Space Mono',monospace;text-transform:uppercase;letter-spacing:.06em">${s.label}</div>
    </div>`).join('<div style="width:6px;flex-shrink:0"></div>');

  div.innerHTML = `
    <!-- Header -->
    <div style="padding:16px 20px 12px;border-bottom:1px solid var(--border);display:flex;align-items:center;justify-content:space-between">
      <div style="font-size:15px;font-weight:600">${esc(title||'Downloading…')}</div>
      <div style="display:flex;gap:8px;align-items:center">
        <span id="torjob-badge-${id}" style="font-size:11px;font-family:'Space Mono',monospace;padding:3px 10px;border-radius:20px;background:#d69e2e;color:#fff">↓ Downloading</span>
        <button class="btn btn-ghost" style="font-size:11px;padding:3px 10px" onclick="cancelTorrent('${id}')">Cancel</button>
      </div>
    </div>

    <!-- Big stats — shown only while downloading -->
    <div id="torjob-dlstats-${id}" style="display:none;padding:20px;border-bottom:1px solid var(--border)">
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr 1fr;gap:16px">
        <div style="background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:14px 16px">
          <div style="font-size:10px;font-family:'Space Mono',monospace;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);margin-bottom:6px">↓ Download Speed</div>
          <div id="torjob-speed-${id}" style="font-size:22px;font-weight:700;color:var(--accent);font-family:'Space Mono',monospace;line-height:1">—</div>
        </div>
        <div style="background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:14px 16px">
          <div style="font-size:10px;font-family:'Space Mono',monospace;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);margin-bottom:6px">Downloaded</div>
          <div style="display:flex;align-items:baseline;gap:6px">
            <div id="torjob-done-${id}" style="font-size:22px;font-weight:700;font-family:'Space Mono',monospace;line-height:1">—</div>
            <div style="font-size:13px;color:var(--muted)">/ <span id="torjob-total-${id}">—</span></div>
          </div>
        </div>
        <div style="background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:14px 16px">
          <div style="font-size:10px;font-family:'Space Mono',monospace;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);margin-bottom:6px">Progress</div>
          <div style="display:flex;align-items:baseline;gap:4px">
            <div id="torjob-pct-${id}" style="font-size:22px;font-weight:700;font-family:'Space Mono',monospace;line-height:1">0</div>
            <div style="font-size:14px;color:var(--muted)">%</div>
          </div>
          <div style="margin-top:8px;height:6px;background:var(--border);border-radius:3px;overflow:hidden">
            <div id="torjob-dlbar-${id}" style="height:100%;width:0%;background:var(--accent);border-radius:3px;transition:width .5s"></div>
          </div>
        </div>
        <div style="background:var(--surface);border:1px solid var(--border);border-radius:8px;padding:14px 16px">
          <div style="font-size:10px;font-family:'Space Mono',monospace;text-transform:uppercase;letter-spacing:.1em;color:var(--muted);margin-bottom:6px">ETA</div>
          <div id="torjob-eta-${id}" style="font-size:22px;font-weight:700;font-family:'Space Mono',monospace;line-height:1">—</div>
        </div>
      </div>
    </div>

    <!-- Stage pipeline -->
    <div style="padding:14px 20px;border-bottom:1px solid var(--border)">
      <div style="display:flex;align-items:flex-end;gap:0">${stageBars}</div>
    </div>

    <!-- Log -->
    <div id="torjob-log-${id}" style="padding:10px 16px;font-size:11px;font-family:'Space Mono',monospace;max-height:120px;overflow-y:auto;color:var(--muted);line-height:1.6"></div>`;

  jobs.prepend(div);
}

const STAGE_INFO = {
  downloading:    {label:'↓ Downloading',      color:'#d69e2e'},
  extracting:     {label:'📄 Extracting Subs', color:'#3182ce'},
  converting:     {label:'⚡ Converting',       color:'#805ad5'},
  fingerprinting: {label:'🔍 Fingerprinting',  color:'#e67e22'},
  aniskip:        {label:'⏱ AniSkip',          color:'#16a085'},
  finalizing:     {label:'💾 Saving',           color:'#38a169'},
  done:           {label:'✓ Done',              color:'#38a169'},
  error:          {label:'✗ Error',             color:'#e53e3e'},
  cancelled:      {label:'⊘ Cancelled',        color:'#718096'},
};
const STAGE_ORDER = ['downloading','extracting','converting','fingerprinting','aniskip','finalizing','done'];

function updateTorrentJob(data) {
  const badge = document.getElementById(`torjob-badge-${data.id}`);
  const logEl  = document.getElementById(`torjob-log-${data.id}`);
  if (!badge) { renderTorrentJob(data.id, data.title); return; }

  const info = STAGE_INFO[data.status] || {label:data.status, color:'#718096'};
  badge.textContent = info.label;
  badge.style.background = info.color;

  // Big download stats — only visible while actively downloading
  const statsEl = document.getElementById(`torjob-dlstats-${data.id}`);
  if (statsEl) {
    const isDl = data.status === 'downloading';
    statsEl.style.display = isDl ? 'block' : 'none';
    if (isDl) {
      const set = (sid, val) => { const el = document.getElementById(sid); if (el && val) el.textContent = val; };
      set(`torjob-speed-${data.id}`,  data.dl_speed || '—');
      set(`torjob-done-${data.id}`,   data.dl_done  || '—');
      set(`torjob-total-${data.id}`,  data.dl_total || '—');
      set(`torjob-eta-${data.id}`,    data.dl_eta   || '—');
      set(`torjob-pct-${data.id}`,    data.progress + '');
      const bar = document.getElementById(`torjob-dlbar-${data.id}`);
      if (bar) bar.style.width = data.progress + '%';
    }
  }

  // Stage pipeline progress bars
  const curStageIdx = STAGE_ORDER.indexOf(data.status);
  STAGE_ORDER.forEach((stage, idx) => {
    const bar = document.getElementById(`torjob-stage-${data.id}-${stage}`);
    if (!bar) return;
    if (idx < curStageIdx)      bar.style.width = '100%';
    else if (idx === curStageIdx) bar.style.width = data.progress + '%';
    else                          bar.style.width = '0%';
  });

  if (logEl && data.log?.length) {
    logEl.innerHTML = data.log.slice(-40).map(l=>`<div>${esc(l)}</div>`).join('');
    logEl.scrollTop = logEl.scrollHeight;
  }
}

async function cancelTorrent(id) {
  await fetch(`/api/torrent/cancel?id=${id}`,{method:'POST'}).catch(()=>{});
  clearInterval(_torrentPollers[id]);
  const badge = document.getElementById(`torjob-badge-${id}`);
  if (badge) { badge.textContent='cancelled'; badge.style.background='#718096'; }
}

// ══════════════════════════════════════════════════════════════════════════════
//  FOLDER PICKER
// ══════════════════════════════════════════════════════════════════════════════
let _fpCallback = null;  // function(path) called when user confirms
let _fpCurrentPath = '';

async function openFolderPicker(callback) {
  _fpCallback = callback;
  const modal = document.getElementById('folder-picker-modal');
  modal.style.display = 'flex';
  // Start at drives list
  await fpLoadDrives();
}

function closeFolderPicker() {
  document.getElementById('folder-picker-modal').style.display = 'none';
  _fpCallback = null;
}

function confirmFolderPicker() {
  if (_fpCallback && _fpCurrentPath) {
    _fpCallback(_fpCurrentPath);
  }
  closeFolderPicker();
}

async function fpLoadDrives() {
  const list = document.getElementById('fp-list');
  const pathEl = document.getElementById('fp-path');
  list.innerHTML = '<div style="padding:12px;color:var(--muted);font-size:13px">Loading…</div>';
  try {
    const r = await fetch('/api/drives');
    const drives = await r.json();
    _fpCurrentPath = '';
    pathEl.textContent = 'Select a drive';
    list.innerHTML = drives.map(d => `
      <div onclick="fpNavigate(${JSON.stringify(d.path)})" style="display:flex;align-items:center;gap:10px;padding:10px 12px;cursor:pointer;border-radius:6px;transition:background .1s" onmouseover="this.style.background='var(--surface2)'" onmouseout="this.style.background=''">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="var(--accent)" stroke-width="2"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M2 10h20"/></svg>
        <span style="font-weight:500">${esc(d.name)}</span>
      </div>`).join('');
  } catch(e) {
    list.innerHTML = `<div style="padding:12px;color:var(--err);font-size:13px">Failed to load drives: ${e.message}</div>`;
  }
}

async function fpNavigate(path) {
  const list = document.getElementById('fp-list');
  const pathEl = document.getElementById('fp-path');
  list.innerHTML = '<div style="padding:12px;color:var(--muted);font-size:13px">Loading…</div>';
  try {
    const r = await fetch('/api/browse?dir=' + encodeURIComponent(path));
    if (!r.ok) { list.innerHTML = `<div style="padding:12px;color:var(--err);font-size:13px">Cannot open folder</div>`; return; }
    const data = await r.json();
    _fpCurrentPath = data.path || path;
    pathEl.textContent = _fpCurrentPath;

    // Build parent path for ".." button
    const sep = _fpCurrentPath.includes('\\') ? '\\' : '/';
    const parts = _fpCurrentPath.replace(/[\\/]+$/, '').split(/[\\/]/);
    const parentPath = parts.length > 1 ? parts.slice(0,-1).join(sep) || sep : null;

    let html = '';
    if (parentPath) {
      html += `<div onclick="fpNavigate(${JSON.stringify(parentPath)})" style="display:flex;align-items:center;gap:10px;padding:10px 12px;cursor:pointer;border-radius:6px;transition:background .1s" onmouseover="this.style.background='var(--surface2)'" onmouseout="this.style.background=''">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="var(--muted)" stroke-width="2"><polyline points="15 18 9 12 15 6"/></svg>
        <span style="color:var(--muted);font-size:13px">.. (up)</span>
      </div>`;
    }
    if (!data.dirs?.length) {
      html += '<div style="padding:10px 12px;color:var(--muted);font-size:13px;font-style:italic">No subfolders</div>';
    }
    html += (data.dirs||[]).map(d => `
      <div onclick="fpNavigate(${JSON.stringify(d.path)})" style="display:flex;align-items:center;gap:10px;padding:10px 12px;cursor:pointer;border-radius:6px;transition:background .1s" onmouseover="this.style.background='var(--surface2)'" onmouseout="this.style.background=''">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="var(--accent)" stroke-width="2"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>
        <span style="font-size:14px">${esc(d.name)}</span>
        ${(data.videos||[]).filter(v=>true).length === 0 ? '' : ''}
      </div>`).join('');

    // Show video file count as hint
    if (data.videos?.length) {
      html += `<div style="padding:8px 12px;font-size:12px;color:var(--muted);border-top:1px solid var(--border);margin-top:4px">📹 ${data.videos.length} video file${data.videos.length!==1?'s':''} in this folder</div>`;
    }
    list.innerHTML = html;
  } catch(e) {
    list.innerHTML = `<div style="padding:12px;color:var(--err);font-size:13px">Error: ${e.message}</div>`;
  }
}

// ══════════════════════════════════════════════════════════════════════════════
//  DOWNLOADS
// ══════════════════════════════════════════════════════════════════════════════
let _dlPollInterval = null;

async function loadDownloads() {
  const el = document.getElementById('dl-list');
  try {
    const r = await fetch('/api/downloads');
    const d = await r.json();
    if (!d.ok) { el.innerHTML = '<div style="color:var(--err);font-size:13px">Failed to load</div>'; return; }
    const dls = d.downloads;
    if (!dls.length) {
      el.innerHTML = '<div style="color:var(--muted);font-size:13px;padding:20px 0;text-align:center">No active downloads</div>';
      return;
    }
    el.innerHTML = dls.map(d => {
      const bar = d.totalMB > 0 ? `
        <div style="margin:8px 0 4px;background:var(--surface);border-radius:4px;height:6px;overflow:hidden">
          <div style="height:100%;background:var(--accent);width:${d.pct}%;transition:width .5s"></div>
        </div>` : '';
      const size = d.totalMB > 0
        ? `${d.sentMB} / ${d.totalMB} MB (${d.pct}%)`
        : `${d.sentMB} MB`;
      const elapsed = d.elapsed >= 60
        ? `${Math.floor(d.elapsed/60)}m ${d.elapsed%60}s`
        : `${d.elapsed}s`;
      return `<div style="background:var(--surface2);border:1px solid var(--border);border-radius:8px;padding:14px 16px;margin-bottom:10px">
        <div style="display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:4px">
          <div>
            <span style="font-weight:600">${esc(d.username)}</span>
            <span style="color:var(--muted);font-size:12px;margin-left:8px">${esc(d.filename)}</span>
          </div>
          <div style="text-align:right;font-size:12px;color:var(--muted)">
            <span style="color:var(--accent);font-weight:600">${d.speedMBs} MB/s</span>
            &nbsp;·&nbsp; ${elapsed}
          </div>
        </div>
        ${bar}
        <div style="font-size:12px;color:var(--muted)">${size}</div>
      </div>`;
    }).join('');
  } catch(e) {
    el.innerHTML = `<div style="color:var(--err);font-size:13px">Error: ${e.message}</div>`;
  }
}

function startDlPolling() {
  loadDownloads();
  _dlPollInterval = setInterval(loadDownloads, 3000);
}

function stopDlPolling() {
  clearInterval(_dlPollInterval);
  _dlPollInterval = null;
}

init();
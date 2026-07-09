let clips = [], onlineUsers = [];

async function refresh() {
  const r = await fetch('/api/troll/online');
  const d = await r.json();
  if (!d.ok) return;
  onlineUsers = d.online;
  clips = d.clips;
  renderOnline(); renderClips();
}

function renderOnline() {
  const el = document.getElementById('online-list');
  document.getElementById('count').textContent = onlineUsers.length ? `(${onlineUsers.length})` : '';
  if (!onlineUsers.length) { el.innerHTML = '<div class="empty">No one watching right now</div>'; return; }
  el.innerHTML = onlineUsers.map(u => {
    const pos = u.position ? fmtTime(parseFloat(u.position)) : '';
    const opts = clips.map(c => `<option value="${c}">${c}</option>`).join('');
    return `<div class="user-row">
      <div>
        <div class="uname">${u.username}<span class="badge">LIVE</span></div>
        <div class="minfo">${u.series || 'Library'} ${u.epIdx ? '· Ep '+(parseInt(u.epIdx)+1) : ''} ${pos ? '· '+pos : ''}</div>
      </div>
      <div>
        <select id="clip-sel-${u.userId}">${opts || '<option>No clips</option>'}</select>
        <button class="send" onclick="sendClip('${u.userId}')">Send</button>
      </div>
    </div>`;
  }).join('');
}

function renderClips() {
  const el = document.getElementById('clip-list');
  if (!clips.length) { el.innerHTML = '<div class="empty">No clips yet — upload below</div>'; return; }
  el.innerHTML = clips.map(c => `<div class="user-row"><div class="uname" style="font-size:13px">${c}</div></div>`).join('');
}

async function sendClip(userId) {
  const sel = document.getElementById('clip-sel-'+userId);
  if (!sel?.value) return;
  const r = await fetch('/api/troll/send', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({userId, clip: sel.value})
  });
  const d = await r.json();
  showToast(d.ok ? `Sent to ${onlineUsers.find(u=>u.userId===userId)?.username}! 😈` : 'Failed: '+d.error);
}

async function uploadClip(input) {
  const file = input.files[0];
  if (!file) return;
  if (file.size > 200*1024*1024) { showToast('File too large (max ~200MB)'); return; }
  showToast('Uploading…');
  const r = await fetch('/api/clip/upload?name='+encodeURIComponent(file.name), {
    method:'POST', body: file, headers:{'Content-Length':file.size}
  });
  const d = await r.json();
  showToast(d.ok ? 'Clip uploaded!' : 'Upload failed');
  refresh();
}

function fmtTime(s) {
  const m = Math.floor(s/60), sc = Math.floor(s%60);
  return m+':'+String(sc).padStart(2,'0');
}

function showToast(msg) {
  const t = document.getElementById('toast');
  t.textContent = msg; t.style.display='block';
  setTimeout(()=>t.style.display='none', 3000);
}

refresh();
setInterval(refresh, 5000);
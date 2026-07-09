#!/usr/bin/env python3
"""
EasyStream Server
══════════════════════
Routes:
  /          → redirect to /player
  /player    → player.html  (public viewer)
  /admin     → admin.html   (local only — NOT accessible from other devices)
  /ping      → health check

API:
  GET  /api/library          → full library JSON (series list)
  POST /api/library/save     → save entire library
  GET  /api/progress         → watch progress for all series
  POST /api/progress/save    → save progress patch
  GET  /api/settings         → player settings
  POST /api/settings/save    → save settings
  GET  /api/browse?dir=PATH  → directory listing
  GET  /api/drives           → root drives / home dirs
  GET  /api/file?path=PATH   → serve subtitle/image file
  GET  /api/hls/start?path=PATH&q=QUALITY&sid=SID  → start HLS transcode
  GET  /api/hls/seg/SID/FILE → serve HLS playlist or segment
  POST /api/hls/stop?sid=SID → stop transcoder
  POST /api/covers/upload    → upload cover image
  GET  /api/covers/NAME      → serve cover image

Requirements:
  Python 3.10+
  FFmpeg on PATH: winget install ffmpeg
"""

import argparse, gzip, io, json, mimetypes, re, shutil
import socket, subprocess, sys, tempfile, threading, time, webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse, parse_qs, quote

# ══════════════════════════════════════════════════════════════════════════════
#  PATHS & CONFIG
# ══════════════════════════════════════════════════════════════════════════════
SCRIPT_DIR   = Path(__file__).parent.resolve()
PLAYER_FILE  = SCRIPT_DIR / "player.html"
ADMIN_FILE   = SCRIPT_DIR / "admin.html"

def _find_html(name: str):
    """Find an HTML file — check repo layout (web/pages/) then flat layout (same dir)."""
    for p in [
        SCRIPT_DIR / name,
        SCRIPT_DIR.parent / "web" / "pages" / name,
        SCRIPT_DIR / "web" / "pages" / name,
    ]:
        try:
            if p.resolve().exists(): return p.resolve()
        except: pass
    return SCRIPT_DIR / name  # fallback even if missing

PLAYER_FILE = _find_html("player.html")
ADMIN_FILE  = _find_html("admin.html")
LIBRARY_FILE = SCRIPT_DIR / "library.json"       # series list
PROGRESS_FILE= SCRIPT_DIR / "progress.json"      # watch progress
SETTINGS_FILE= SCRIPT_DIR / "settings.json"      # player settings
ADMIN_USERNAME = "Admin"
ADMIN_PASSWORD_HASH: str = ""  # set at startup via _load_admin_credentials()

import hashlib as _hl
_ADMIN_CRED_FILE = None  # set after SCRIPT_DIR is defined

def _load_admin_credentials():
    """Load or prompt for admin credentials on first run."""
    global ADMIN_USERNAME, ADMIN_PASSWORD_HASH
    import hashlib as _hl2, json as _j2
    cred_file = SCRIPT_DIR / ".admin_creds"
    if cred_file.exists():
        try:
            data = _j2.loads(cred_file.read_text(encoding="utf-8"))
            ADMIN_USERNAME      = data.get("username", "Admin")
            ADMIN_PASSWORD_HASH = data.get("password_hash", "")
            if ADMIN_PASSWORD_HASH: return
        except: pass

    # First run — prompt for credentials
    print()
    print("  ══════════════════════════════════════════════")
    print("   First Run — Admin Account Setup")
    print("  ══════════════════════════════════════════════")
    print()
    try:
        username = input("  Admin username [Admin]: ").strip() or "Admin"
    except: username = "Admin"

    while True:
        try:
            import getpass as _gp
            pw  = _gp.getpass("  Admin password: ")
            pw2 = _gp.getpass("  Confirm password: ")
        except Exception:
            # getpass fails in some Windows terminals — fall back to visible input
            print("  (password will be visible — run in a real terminal for hidden input)")
            pw  = input("  Admin password: ").strip()
            pw2 = input("  Confirm password: ").strip()
        if len(pw) < 6:
            print("  Password must be at least 6 characters."); continue
        if pw != pw2:
            print("  Passwords do not match, try again."); continue
        break

    ADMIN_USERNAME      = username
    ADMIN_PASSWORD_HASH = _hl2.sha256(pw.encode()).hexdigest()
    try:
        cred_file.write_text(_j2.dumps({
            "username": username,
            "password_hash": ADMIN_PASSWORD_HASH
        }), encoding="utf-8")
        try: cred_file.chmod(0o600)  # ignored on Windows, fine
        except: pass
    except Exception as e:
        print(f"  Warning: could not save credentials file: {e}")
        print(f"  Credentials will work this session only.")
    print(f"  Admin account '{username}' created.")
    print()

del _hl

USERS_FILE   = SCRIPT_DIR / "users.json"          # user accounts
SESSIONS_DIR = SCRIPT_DIR / "sessions"            # active session tokens
CLIPS_DIR    = SCRIPT_DIR / "clips"               # uploaded troll clips
COVERS_DIR   = SCRIPT_DIR / "covers"
HLS_DIR      = SCRIPT_DIR / "okami_hls"   # same drive as server, not system temp

DEFAULT_PORT = 8080
IS_WINDOWS   = sys.platform == "win32"

COVERS_DIR.mkdir(exist_ok=True)
HLS_DIR.mkdir(parents=True, exist_ok=True)
SESSIONS_DIR.mkdir(parents=True, exist_ok=True)
CLIPS_DIR.mkdir(parents=True, exist_ok=True)

# HLS quality presets: (video bitrate, audio bitrate, max height)
QUALITY = {
    "low":    ("800k",  "96k",  "480"),
    "medium": ("1500k", "128k", "720"),
    "high":   ("4000k", "192k", "1080"),
}
DEFAULT_QUALITY = "medium"

# File lock for safe concurrent writes
_write_lock = threading.Lock()

# MIME types
for ext, mime in [
    (".mkv","video/x-matroska"), (".mp4","video/mp4"), (".webm","video/webm"),
    (".avi","video/x-msvideo"),  (".mov","video/quicktime"),
    (".vtt","text/vtt"),         (".srt","text/plain"),
    (".m3u8","application/vnd.apple.mpegurl"),
    (".ts","video/mp2t"),
    (".jpg","image/jpeg"), (".jpeg","image/jpeg"),
    (".png","image/png"),  (".webp","image/webp"),
    (".json","application/json"),
]:
    mimetypes.add_type(mime, ext)

# Required for ffmpeg.wasm SharedArrayBuffer
SECURITY_HEADERS = {
    "Cross-Origin-Opener-Policy":   "same-origin",
    "Cross-Origin-Resource-Policy": "cross-origin",
}


# ══════════════════════════════════════════════════════════════════════════════
#  PERSISTENCE
# ══════════════════════════════════════════════════════════════════════════════
def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default

def write_json(path: Path, data):
    with _write_lock:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        # Windows doesn't allow rename over existing file — remove first
        try:
            tmp.replace(path)
        except PermissionError:
            try:
                path.unlink(missing_ok=True)
                tmp.rename(path)
            except Exception:
                # Last resort: write directly
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                try: tmp.unlink(missing_ok=True)
                except: pass



import hashlib, secrets, os as _os

# ══════════════════════════════════════════════════════════════════════════════
#  AUTH  — sessions, users, per-user progress
# ══════════════════════════════════════════════════════════════════════════════

def hash_pw(pw: str) -> str:
    return hashlib.sha256(pw.encode()).hexdigest()

def create_session(user_id: str, remember: bool = False) -> str:
    token   = secrets.token_hex(32)
    max_age = 86400 * 30 if remember else 86400
    sess    = {"userId": user_id, "created": time.time(), "expires": time.time() + max_age}
    (SESSIONS_DIR / token).write_text(json.dumps(sess))
    return token

def get_session(token: str) -> dict | None:
    if not token: return None
    p = SESSIONS_DIR / token
    if not p.exists(): return None
    try:
        sess = json.loads(p.read_text())
        # Check expiry
        if time.time() > sess.get("expires", 0):
            p.unlink(missing_ok=True); return None
        return sess
    except: return None

def get_users() -> dict:
    return read_json(USERS_FILE, {})

def save_users(users: dict):
    write_json(USERS_FILE, users)
    
def progress_file(user_id: str) -> Path:
    return SCRIPT_DIR / f"progress_{user_id}.json"

# Active download tracking: dl_id → {userId, username, filename, totalBytes, sentBytes, startTime, speed}
_downloads: dict = {}
_dl_lock = threading.Lock()
_dl_counter = 0

def _dl_register(user_id: str, username: str, filename: str, total_bytes: int) -> str:
    global _dl_counter
    with _dl_lock:
        _dl_counter += 1
        dl_id = f"dl_{_dl_counter}"
        _downloads[dl_id] = {
            "id": dl_id, "userId": user_id, "username": username,
            "filename": filename, "totalBytes": total_bytes,
            "sentBytes": 0, "startTime": time.time(), "speed": 0.0,
        }
    return dl_id

def _dl_update(dl_id: str, sent: int):
    with _dl_lock:
        d = _downloads.get(dl_id)
        if not d: return
        elapsed = max(0.1, time.time() - d["startTime"])
        d["sentBytes"] = sent
        d["speed"] = sent / elapsed  # bytes/sec

def _dl_remove(dl_id: str):
    with _dl_lock:
        _downloads.pop(dl_id, None)

# Pending troll clips: {userId: [{clipFile, fromUser, sentAt}]}
# Admin sessions (separate from user sessions, stored in memory only)
_admin_sessions: set = set()
_admin_lock = threading.Lock()

_troll_queue: dict = {}
_troll_lock = threading.Lock()

# Online users: {userId: {seriesId, epIdx, position, lastSeen}}
_online: dict = {}
_online_lock = threading.Lock()

def update_online(user_id: str, data: dict):
    with _online_lock:
        _online[user_id] = {**data, "lastSeen": time.time()}

def get_online() -> dict:
    now = time.time()
    with _online_lock:
        # Remove users not seen in 75s (ping is every 60s, allow 15s grace)
        stale = [uid for uid, d in _online.items() if now - d.get("lastSeen",0) > 75]
        for uid in stale: del _online[uid]
        return dict(_online)


# ══════════════════════════════════════════════════════════════════════════════
#  INLINE HTML — Login & Troll pages
# ══════════════════════════════════════════════════════════════════════════════
LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EasyStream — Login</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0a0a0f;color:#e8e8f0;font-family:'Segoe UI',sans-serif;min-height:100vh;display:flex;align-items:center;justify-content:center}
.box{background:#13131a;border:1px solid #2a2a3a;border-radius:12px;padding:40px;width:360px;max-width:90vw}
h1{font-size:24px;font-weight:700;margin-bottom:6px;text-align:center}
.sub{color:#6b7280;font-size:13px;text-align:center;margin-bottom:28px}
label{display:block;font-size:12px;color:#9ca3af;margin-bottom:6px;margin-top:16px;text-transform:uppercase;letter-spacing:.05em}
input[type=text],input[type=password]{width:100%;background:#0d0d14;border:1px solid #2a2a3a;border-radius:6px;padding:10px 14px;color:#e8e8f0;font-size:14px;outline:none}
input:focus{border-color:#6366f1}
.check{display:flex;align-items:center;gap:8px;margin-top:14px;font-size:13px;color:#9ca3af;cursor:pointer}
.err{color:#f87171;font-size:13px;margin-top:12px;text-align:center;min-height:20px}
button{width:100%;margin-top:20px;padding:11px;background:#6366f1;color:#fff;border:none;border-radius:6px;font-size:15px;font-weight:600;cursor:pointer}
button:hover{background:#5558e3}
button:disabled{opacity:.5;cursor:default}
</style></head>
<body>
<div class="box">
  <h1>EasyStream</h1>
  <div class="sub">Sign in to continue</div>
  <label>Username</label>
  <input type="text" id="u" autocomplete="username" onkeydown="if(event.key==='Enter')login()">
  <label>Password</label>
  <input type="password" id="p" autocomplete="current-password" onkeydown="if(event.key==='Enter')login()">
  <label class="check"><input type="checkbox" id="r"> Remember me</label>
  <div class="err" id="err"></div>
  <button id="btn" onclick="login()">Sign In</button>
</div>
<script>
async function login() {
  const u = document.getElementById('u').value.trim();
  const p = document.getElementById('p').value;
  const r = document.getElementById('r').checked;
  const err = document.getElementById('err');
  const btn = document.getElementById('btn');
  if (!u || !p) { err.textContent='Enter username and password'; return; }
  btn.disabled = true; err.textContent = '';
  try {
    const res = await fetch('/api/auth/login', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({username:u, password:p, remember:r})
    });
    const data = await res.json();
    if (data.ok) {
      const redir = new URLSearchParams(location.search).get('next') || '/player';
      location.href = redir;
    } else {
      err.textContent = data.error || 'Login failed';
    }
  } catch(e) { err.textContent = 'Server error'; }
  btn.disabled = false;
}
document.getElementById('u').focus();
</script>
</body></html>"""


ADMIN_LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EasyStream — Admin Login</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0a0a0f;color:#e8e8f0;font-family:'Segoe UI',sans-serif;min-height:100vh;display:flex;align-items:center;justify-content:center}
.box{background:#13131a;border:1px solid #2a2a3a;border-radius:12px;padding:40px;width:360px;max-width:90vw}
h1{font-size:22px;font-weight:700;margin-bottom:4px;text-align:center}
.sub{color:#6b7280;font-size:13px;text-align:center;margin-bottom:28px}
.badge{display:inline-block;background:#7c3aed22;color:#a78bfa;font-size:11px;padding:2px 10px;border-radius:20px;border:1px solid #7c3aed44;margin:0 auto 20px;display:block;text-align:center;width:fit-content;margin:0 auto 24px}
label{display:block;font-size:12px;color:#9ca3af;margin-bottom:6px;margin-top:16px;text-transform:uppercase;letter-spacing:.05em}
input{width:100%;background:#0d0d14;border:1px solid #2a2a3a;border-radius:6px;padding:10px 14px;color:#e8e8f0;font-size:14px;outline:none}
input:focus{border-color:#7c3aed}
.err{color:#f87171;font-size:13px;margin-top:12px;text-align:center;min-height:20px}
button{width:100%;margin-top:20px;padding:11px;background:#7c3aed;color:#fff;border:none;border-radius:6px;font-size:15px;font-weight:600;cursor:pointer}
button:hover{background:#6d28d9}
button:disabled{opacity:.5;cursor:default}
</style></head>
<body>
<div class="box">
  <h1>EasyStream</h1>
  <div class="sub">Admin &amp; Troll Access</div>
  <div class="badge">🔒 Restricted Area</div>
  <label>Username</label>
  <input type="text" id="u" autocomplete="username" onkeydown="if(event.key==='Enter')login()">
  <label>Password</label>
  <input type="password" id="p" autocomplete="current-password" onkeydown="if(event.key==='Enter')login()">
  <div class="err" id="err"></div>
  <button id="btn" onclick="login()">Sign In</button>
</div>
<script>
const next = new URLSearchParams(location.search).get('next') || '/admin';
async function login() {
  const u = document.getElementById('u').value.trim();
  const p = document.getElementById('p').value;
  const err = document.getElementById('err');
  const btn = document.getElementById('btn');
  if (!u || !p) { err.textContent='Enter username and password'; return; }
  btn.disabled=true; err.textContent='';
  try {
    const res = await fetch('/api/admin/login', {
      method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({username:u, password:p, next})
    });
    const data = await res.json();
    if (data.ok) location.href = data.next || next;
    else err.textContent = data.error || 'Invalid credentials';
  } catch { err.textContent='Server error'; }
  btn.disabled=false;
}
document.getElementById('u').focus();
</script>
</body></html>"""

TROLL_HTML = """<!DOCTYPE html>
<html lang="en">
<head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>EasyStream — Troll</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{background:#0a0a0f;color:#e8e8f0;font-family:'Segoe UI',sans-serif;padding:24px}
h1{font-size:22px;font-weight:700;margin-bottom:4px}
.sub{color:#6b7280;font-size:13px;margin-bottom:24px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:20px}
.panel{background:#13131a;border:1px solid #2a2a3a;border-radius:10px;padding:20px}
.panel h2{font-size:14px;text-transform:uppercase;letter-spacing:.08em;color:#9ca3af;margin-bottom:14px}
.user-row{display:flex;align-items:center;justify-content:space-between;padding:10px 0;border-bottom:1px solid #1e1e2e}
.user-row:last-child{border:none}
.uname{font-weight:600;font-size:14px}
.minfo{font-size:12px;color:#6b7280;margin-top:2px}
.badge{display:inline-block;background:#1e3a2a;color:#4ade80;font-size:10px;padding:2px 8px;border-radius:4px;margin-left:8px}
select{background:#0d0d14;border:1px solid #2a2a3a;color:#e8e8f0;border-radius:6px;padding:6px 10px;font-size:13px}
button.send{background:#6366f1;color:#fff;border:none;border-radius:6px;padding:6px 14px;font-size:13px;cursor:pointer;margin-left:8px}
button.send:hover{background:#5558e3}
.upload{margin-top:16px}
.upload input[type=file]{display:none}
.upload label{display:inline-block;background:#1e1e2e;border:1px solid #2a2a3a;border-radius:6px;padding:8px 14px;cursor:pointer;font-size:13px}
.upload label:hover{background:#2a2a3a}
.toast{position:fixed;bottom:24px;right:24px;background:#4ade80;color:#000;padding:10px 18px;border-radius:8px;font-weight:600;display:none}
.empty{color:#6b7280;font-size:13px;text-align:center;padding:20px 0}
</style></head>
<body>
<div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px"><h1>EasyStream — Troll Panel</h1><button onclick="refresh()" style="background:#1e1e2e;border:1px solid #2a2a3a;color:#e8e8f0;border-radius:6px;padding:7px 16px;cursor:pointer;font-size:13px">↻ Refresh</button></div>
<div class="sub">See who's watching and send them clips</div>
<div class="grid">
  <div class="panel">
    <h2>Online Now <span id="count" style="color:#4ade80"></span></h2>
    <div id="online-list"><div class="empty">No one watching right now</div></div>
  </div>
  <div class="panel">
    <h2>Clips Library</h2>
    <div id="clip-list"><div class="empty">No clips yet — upload below</div></div>
    <div class="upload">
      <label for="clip-upload">⬆ Upload clip (max 1 min)</label>
      <input type="file" id="clip-upload" accept="video/*" onchange="uploadClip(this)">
    </div>
  </div>
</div>
<div class="toast" id="toast"></div>
<script>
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
</script>
</body></html>"""



# ══════════════════════════════════════════════════════════════════════════════
#  SERVICE WORKER  — offline PWA support
# ══════════════════════════════════════════════════════════════════════════════
SERVICE_WORKER_JS = """
const CACHE = 'okami-v1';
const STATIC = [
  '/player',
  '/api/library',
  '/api/progress',
  '/api/settings',
];

self.addEventListener('install', e => {
  e.waitUntil(
    caches.open(CACHE).then(c => c.addAll(STATIC)).then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', e => {
  e.waitUntil(
    caches.keys().then(keys =>
      Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);

  // Never intercept HLS segments, downloads, or non-GET
  if (e.request.method !== 'GET') return;
  if (url.pathname.startsWith('/api/hls/')) return;
  if (url.pathname.startsWith('/api/download')) return;
  if (url.pathname.startsWith('/api/sub')) return;
  if (url.pathname.startsWith('/api/clip')) return;

  // For API calls: network first, fall back to cache
  if (url.pathname.startsWith('/api/')) {
    e.respondWith(
      fetch(e.request)
        .then(res => {
          const clone = res.clone();
          caches.open(CACHE).then(c => c.put(e.request, clone));
          return res;
        })
        .catch(() => caches.match(e.request))
    );
    return;
  }

  // For HTML/assets: cache first, then network
  e.respondWith(
    caches.match(e.request).then(cached => {
      const net = fetch(e.request).then(res => {
        caches.open(CACHE).then(c => c.put(e.request, res.clone()));
        return res;
      });
      return cached || net;
    })
  );
});
"""

# ══════════════════════════════════════════════════════════════════════════════
#  HLS TRANSCODER
# ══════════════════════════════════════════════════════════════════════════════
#  HLS TRANSCODER  — full-file, YouTube-style
#  Transcodes the entire file from the start in one FFmpeg process.
#  Seeking is instant because segments are already on disk.
#  One transcoder per (file, quality) pair — shared across all sessions.
# ══════════════════════════════════════════════════════════════════════════════
class HLSTranscoder:
    SEGMENT_SECS = 4
    IDLE_TIMEOUT = 1800  # 30 min — keep segments alive while watching

    def __init__(self, file_path: Path, quality: str):
        self.file_path   = file_path
        self.quality     = quality
        self.key         = f"{file_path}::{quality}"
        self.out_dir     = HLS_DIR / re.sub(r"[^a-zA-Z0-9]", "_", self.key)[-60:]
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.playlist    = self.out_dir / "stream.m3u8"
        self.duration    = 0.0
        self.proc        = None
        self.last_use    = time.time()
        self._lock       = threading.Lock()
        self._started    = False

    def ensure_started(self):
        with self._lock:
            if self._started: return
            self._started = True
            self._start()

    def _probe_file(self) -> dict:
        """Probe duration and video codec in one ffprobe call."""
        try:
            r = subprocess.run(
                ["ffprobe","-v","quiet","-print_format","json",
                 "-show_format","-show_streams","-select_streams","v:0",
                 str(self.file_path)],
                capture_output=True, text=True, timeout=15)
            data = json.loads(r.stdout)
            duration = float(data.get("format",{}).get("duration", 0))
            codec = ""
            if data.get("streams"):
                codec = data["streams"][0].get("codec_name","").lower()
            return {"duration": duration, "codec": codec}
        except Exception:
            return {"duration": 0.0, "codec": ""}

    def _probe_duration(self) -> float:
        return self._probe_file().get("duration", 0.0)

    def _start(self):
        # Probe duration and codec (only once per file)
        if self.duration == 0:
            self.duration = _duration_cache.get(str(self.file_path), 0.0)
        cached_codec = _codec_cache.get(str(self.file_path), "")
        if self.duration == 0 or not cached_codec:
            info = self._probe_file()
            if info["duration"] > 0:
                self.duration = info["duration"]
                _duration_cache[str(self.file_path)] = self.duration
            cached_codec = info["codec"]
            if cached_codec:
                _codec_cache[str(self.file_path)] = cached_codec

        vbr, abr, maxh = QUALITY.get(self.quality, QUALITY[DEFAULT_QUALITY])
        bufsize = re.sub(r"[^0-9]","",vbr) or "1500"
        bufsize = str(int(bufsize) * 2) + "k"
        log = open(self.out_dir / "ffmpeg.log", "w")

        # Check GPU availability (cached after first call)
        gpu = _gpu_encoder_cache.get("enc")
        if gpu is None:
            detected = _detect_gpu_encoder()
            _gpu_encoder_cache["enc"] = detected
            gpu = detected

        # Choose encode strategy based on source codec:
        # H.264 → copy directly (instant, no quality loss, no CPU)
        # HEVC/AV1 + GPU → GPU encode (fast)
        # HEVC/AV1 + CPU → software decode + ultrafast H.264
        if cached_codec in ("h264", "avc"):
            # Stream copy — no re-encode, fastest possible
            vid_args = ["-c:v", "copy"]
            print(f"  [HLS] Stream copy (H.264): {self.file_path.name}")
        elif gpu:
            # GPU encode — CPU decodes source, GPU encodes to H.264
            # Don't use hwaccel decode (causes pixel format mismatches with HEVC)
            vid_args = [
                "-c:v", gpu,
                "-preset", "fast",
                "-b:v", vbr, "-maxrate", vbr, "-bufsize", bufsize,
                "-vf", f"scale=-2:'min({maxh},ih)',format=yuv420p",
            ]
            print(f"  [HLS] GPU {gpu}: {self.file_path.name}")
        else:
            vid_args = ["-c:v", "libx264", "-preset", "ultrafast",
                        "-tune", "zerolatency",
                        "-b:v", vbr, "-maxrate", vbr, "-bufsize", bufsize,
                        "-vf", f"scale=-2:'min({maxh},ih)'"]
            print(f"  [HLS] CPU ultrafast ({cached_codec or 'unknown'}): {self.file_path.name}")

        cmd = [
            "ffmpeg", "-y",
            "-fflags", "+genpts+discardcorrupt",
            "-analyzeduration", "5M", "-probesize", "5M",
            "-i", str(self.file_path),
            *vid_args,
            "-map", "0:v:0",   # first video stream only
            "-map", "0:a:0",   # first audio stream only
            "-c:a", "aac", "-b:a", abr, "-ac", "2",
            "-sn",             # no subtitle streams
            "-f", "hls",
            "-hls_time", str(self.SEGMENT_SECS),
            "-hls_list_size", "0",
            "-hls_flags", "independent_segments+split_by_time",
            "-hls_segment_type", "mpegts",
            "-hls_segment_filename", str(self.out_dir / "seg%05d.ts"),
            str(self.playlist),
        ]
        # Acquire GPU slot — wait if a conversion is running
        _gpu_sem.acquire()
        self.proc = subprocess.Popen(cmd, stdout=log, stderr=log)
        # Release immediately so HLS and other ops can proceed
        # (FFmpeg runs in background; semaphore just serializes startup)
        _gpu_sem.release()

    def get_static_playlist(self) -> str:
        """
        Generate a complete HLS playlist listing ALL segments upfront.
        Segments that aren't encoded yet will be fetched on demand — _hls_serve waits for them.
        This lets hls.js seek to any position immediately without waiting for FFmpeg.
        """
        if self.duration <= 0:
            # Fall back to live playlist if duration unknown
            return None
        seg_secs  = self.SEGMENT_SECS
        total_segs = int(self.duration / seg_secs) + 1
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{seg_secs}",
            "#EXT-X-MEDIA-SEQUENCE:0",
            "#EXT-X-PLAYLIST-TYPE:VOD",  # VOD = all segments listed, seekable
        ]
        remaining = self.duration
        for i in range(total_segs):
            seg_dur = min(seg_secs, remaining)
            if seg_dur <= 0: break
            lines.append(f"#EXTINF:{seg_dur:.3f},")
            lines.append(f"seg{i:05d}.ts")
            remaining -= seg_secs
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines)

    def touch(self): self.last_use = time.time()

    def wait_for_segment(self, seg_index: int, timeout: float = 20.0) -> bool:
        """Wait until the segment at seg_index exists on disk."""
        seg_path = self.out_dir / f"seg{seg_index:05d}.ts"
        deadline = time.time() + timeout
        while time.time() < deadline:
            if seg_path.exists() and seg_path.stat().st_size > 0:
                return True
            if self.proc and self.proc.poll() is not None:
                return seg_path.exists()  # might have finished and written it
            time.sleep(0.05)
        return False

    def wait_for_playlist(self, timeout=20) -> bool:
        """Wait for the playlist file to appear (first segment ready)."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.playlist.exists() and self.playlist.stat().st_size > 0:
                return True
            if self.proc and self.proc.poll() is not None:
                try:
                    tail = "\n".join((self.out_dir/"ffmpeg.log").read_text(errors="replace").splitlines()[-6:])
                    print(f"  [HLS] FFmpeg exited:\n{tail}")
                except: pass
                return False
            time.sleep(0.05)
        return False

    def highest_ready_seg(self) -> int:
        """Return the highest segment index that's fully written."""
        i = 0
        while (self.out_dir / f"seg{i:05d}.ts").exists():
            i += 1
        return max(0, i - 1)

    def stop(self):
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(timeout=5)
            except: self.proc.kill()
        shutil.rmtree(self.out_dir, ignore_errors=True)

    @property
    def idle(self): return time.time() - self.last_use


# Transcoder registry
_transcoders: dict[str, HLSTranscoder] = {}
_tc_lock = threading.Lock()

# Transcoder registry: "filepath::quality" → HLSTranscoder
_transcoders: dict[str, HLSTranscoder] = {}
_tc_lock = threading.Lock()

def get_transcoder(file_path: Path, quality: str) -> HLSTranscoder:
    key = f"{file_path}::{quality}"
    with _tc_lock:
        tc = _transcoders.get(key)
        if tc:
            tc.touch()
            return tc
        tc = HLSTranscoder(file_path, quality)
        _transcoders[key] = tc
    tc.ensure_started()
    return tc


def _cleanup_loop():
    while True:
        time.sleep(60)
        with _tc_lock:
            dead = [s for s,tc in _transcoders.items() if tc.idle > HLSTranscoder.IDLE_TIMEOUT]
            for s in dead:
                threading.Thread(target=_transcoders.pop(s).stop, daemon=True).start()

threading.Thread(target=_cleanup_loop, daemon=True).start()


# ══════════════════════════════════════════════════════════════════════════════
#  HTTPS HELPER  (used by proxy endpoints)
# ══════════════════════════════════════════════════════════════════════════════
def _https_get(host: str, path: str, timeout: int = 10) -> bytes | None:
    """Make a simple HTTPS GET and return the body, or None on failure."""
    import http.client, ssl
    try:
        ctx = ssl.create_default_context()
        conn = http.client.HTTPSConnection(host, timeout=timeout, context=ctx)
        conn.request("GET", path, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
            "Accept":     "application/json",
            "Connection": "close",
        })
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        if resp.status == 200:
            return data
        print(f"  [proxy] {host}{path[:60]} → HTTP {resp.status}")
        return None
    except Exception as e:
        print(f"  [proxy] {host} error: {e}")
        return None


def slugify_py(s):
    """Simple slug for series IDs."""
    import unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii","ignore").decode()
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:40] or "series"

# Duration cache: avoids re-probing on every seek
_duration_cache: dict = {}
# Watch Together rooms: roomId → {host, guests, series_id, ep_idx, position, paused, ts, members}
_wt_rooms: dict = {}
# Codec cache: video codec per file path
_codec_cache: dict = {}
# GPU encoder cache: checked once at startup
_gpu_encoder_cache: dict = {}
# GPU semaphore — only 1 NVENC job at a time (GPU has limited encode sessions)
# HLS gets priority; conversion waits if HLS is encoding
_gpu_sem = threading.Semaphore(1)
_hls_encoding = threading.local()  # track if current thread is doing HLS

def _detect_gpu_encoder() -> str:
    """Return the best available GPU H.264 encoder name, or empty string."""
    # Test with a real encode — some GPUs need actual video data to init
    test_cmd_base = [
        "ffmpeg", "-f", "lavfi", "-i", "color=size=1280x720:rate=1",
        "-t", "0.5", "-f", "null", "-"
    ]
    encoders = [
        ("h264_nvenc", ["-c:v", "h264_nvenc", "-preset", "fast"]),
        ("hevc_nvenc", ["-c:v", "hevc_nvenc", "-preset", "fast"]),  # faster decode for HEVC sources
        ("h264_amf",   ["-c:v", "h264_amf",   "-quality", "speed"]),
        ("h264_qsv",   ["-c:v", "h264_qsv",   "-preset", "veryfast"]),
    ]
    for name, enc_args in encoders:
        cmd = ["ffmpeg", "-f", "lavfi", "-i", "color=size=1280x720:rate=1",
               "-t", "0.5", *enc_args, "-f", "null", "-"]
        try:
            r = subprocess.run(cmd, capture_output=True, timeout=10)
            if r.returncode == 0:
                print(f"  [GPU] ✓ {name} available")
                return name
            else:
                err = r.stderr.decode(errors='replace').strip().splitlines()
                hint = next((l for l in err if 'error' in l.lower() or 'nvenc' in l.lower()), "")
                if hint: print(f"  [GPU] ✗ {name}: {hint[-80:]}")
        except Exception as e:
            print(f"  [GPU] ✗ {name}: {e}")
    print("  [GPU] No GPU encoder found — using CPU (ultrafast)")
    return ""

# ══════════════════════════════════════════════════════════════════════════════
#  REQUEST HANDLER
# ══════════════════════════════════════════════════════════════════════════════
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args): pass  # quiet; enable for debug
    def log_error(self, fmt, *args): print(f"[ERR] {fmt%args}", file=sys.stderr)

    # ── Header helpers ────────────────────────────────────────────────────
    def base_headers(self, code=200, ct="text/html; charset=utf-8", extra=None, length=None):
        self.send_response(code)
        self.send_header("Content-Type", ct)
        for k,v in SECURITY_HEADERS.items(): self.send_header(k,v)
        # CORS — reflect the request origin so credentials work from any origin
        origin = self.headers.get("Origin", "*")
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Cookie")
        if length is not None: self.send_header("Content-Length", str(length))
        if extra:
            for k,v in extra.items(): self.send_header(k,v)
        self.end_headers()

    def json_resp(self, data, code=200):
        b = json.dumps(data, ensure_ascii=False).encode()
        self.base_headers(code, "application/json", length=len(b))
        self.wfile.write(b)

    def read_body(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length",0)))

    # ── HTTP methods ──────────────────────────────────────────────────────
    def do_OPTIONS(self):
        self.send_response(204)
        origin = self.headers.get("Origin", "*")
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, Cookie")
        self.send_header("Access-Control-Max-Age", "86400")
        self.end_headers()

    def do_GET(self):
        try: self._route_get()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError): pass
        except Exception as e: print(f"[GET ERR] {e}"); self._try_send_error(500, str(e))

    def do_POST(self):
        try: self._route_post()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError): pass
        except Exception as e: print(f"[POST ERR] {e}"); self._try_send_error(500, str(e))

    def _try_send_error(self, code, msg):
        try: self.send_error(code, msg)
        except: pass

    # ── Auth helpers ─────────────────────────────────────────────────────
    def _get_token(self) -> str:
        """Extract session token from cookie or Authorization header."""
        cookies = self.headers.get("Cookie","")
        for part in cookies.split(";"):
            k,_,v = part.strip().partition("=")
            if k.strip() == "okami_session": return v.strip()
        return ""

    def _auth_user(self) -> dict | None:
        """Return user dict if authenticated, None otherwise."""
        token = self._get_token()
        sess  = get_session(token)
        if not sess: return None
        users = get_users()
        return users.get(sess["userId"])

    def _require_auth(self):
        """Redirect to login if not authenticated. Returns user or None."""
        user = self._auth_user()
        if not user:
            self._redirect("/login")
            return None
        return user

    # ── GET routing ───────────────────────────────────────────────────────
    def _route_get(self):
        parsed = urlparse(self.path)
        path   = unquote(parsed.path).rstrip("/") or "/"
        qs     = parse_qs(parsed.query)

        # Login page — always accessible
        if path in ("/login","/login/"): return self._serve_login()
        if path in ("/admin-login","/admin-login/"): return self._serve_admin_login()
        if path == "/favicon.svg" or path == "/favicon.ico":
            p = _find_html("../favicon.svg") or (_WEB_DIR / "favicon.svg" if hasattr(self,'_WEB_DIR') else None)
            # Search in web dir
            for candidate in [SCRIPT_DIR.parent/"web"/"favicon.svg", SCRIPT_DIR/"../web/favicon.svg"]:
                cp = Path(candidate).resolve()
                if cp.exists():
                    data = cp.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type","image/svg+xml")
                    self.send_header("Cache-Control","max-age=86400")
                    self.end_headers(); self.wfile.write(data); return
            self.send_error(404,"No favicon"); return
        if path.startswith("/series/"): return self._serve_series_page(path[len("/series/"):])
        if path == "/api/auth/me":       return self._auth_me()

        # Redirects
        if path in ("","/"): return self._redirect("/player")

        # HTML pages — require auth
        if path in ("/player","/player/"):
            if not self._auth_user(): return self._redirect("/login")
            return self._serve_html(PLAYER_FILE, inject_server=True)
        if path in ("/profile","/profile/"): return self._serve_profile_page()
        if path in ("/series","/series/"): return self._serve_series_page("")
        if path in ("/admin", "/admin/") : return self._serve_admin()
        if path in ("/troll", "/troll/") :
            if not self._is_localhost(): return self._redirect("/login")
            return self._serve_troll()

        # Health
        if path == "/sw.js":          return self._serve_sw()
        if path == "/manifest.json":   return self._serve_manifest()
        if path.startswith("/web/"):   return self._serve_web_static(path)
        if path == "/manifest.json":   return self._serve_manifest()
        if path == "/api/download":     return self._serve_download(qs)
        if path == "/api/downloads":    return self._get_downloads()
        if path == "/api/download-sub": return self._serve_download_sub(qs)
        if path == "/ping":
            # Update online presence if authenticated
            user = self._auth_user()
            if user:
                body_qs = parse_qs(parsed.query)
                update_online(user["id"], {
                    "username": user.get("username","?"),
                    "seriesId": body_qs.get("sid",[""])[0],
                    "epIdx":    body_qs.get("ep",[""])[0],
                    "position": body_qs.get("pos",[""])[0],
                })
            return self.json_resp({"ok":True,"server":"okami"})
        if path == "/api/troll/online":  return self._troll_online()
        if path == "/api/troll/poll":    return self._troll_poll()
        if path == "/api/clip":          return self._serve_clip(qs.get("f",[""])[0])

        # Library & state
        if path == "/api/library":  return self.json_resp(read_json(LIBRARY_FILE, []))
        if path == "/api/series":   return self._get_series(qs.get("id",[""])[0])
        if path == "/api/progress":
            user = self._auth_user()
            uid  = user["id"] if user else "guest"
            return self.json_resp(read_json(progress_file(uid), {}))
        if path == "/api/settings": return self.json_resp(read_json(SETTINGS_FILE, {}))

        # Filesystem
        if path == "/api/drives":  return self._drives()
        if path == "/api/browse":  return self._browse(qs.get("dir",[""])[0])
        if path == "/api/file":    return self._serve_file(qs.get("path",[""])[0])
        if path == "/api/sub":     return self._serve_sub_as_vtt(qs.get("path",[""])[0])
        if path == "/api/torrent/status": return self._torrent_get_status(qs)
        if path == "/api/duration": return self._probe_duration_ep(qs.get("path",[""])[0])
        if path == "/api/users":    return self._get_users_list()
        if path == "/api/profile":        return self._get_profile(qs.get("userId",[""])[0])
        if path == "/api/profile/activity": return self._get_profile_activity(qs.get("userId",[""])[0])
        if path == "/api/profile/friends":  return self._get_profile_friends(qs.get("userId",[""])[0])
        if path == "/api/friends":        return self._get_friends()
        if path == "/api/friends/online": return self._get_friends_online()
        if path == "/api/messages":       return self._get_messages(qs.get("friendId",[""])[0])
        if path == "/api/reviews":        return self._get_reviews(qs.get("seriesId",[""])[0])
        if path == "/api/friends/progress": return self._get_friends_progress(qs.get("seriesId",[""])[0])
        if path.startswith("/api/avatar/"): return self._serve_avatar(path[len("/api/avatar/"):])
        if path.startswith("/api/banner/"): return self._serve_banner(path[len("/api/banner/"):])
        if path == "/api/storage":        return self._get_storage()
        if path == "/api/wt/poll":         return self._wt_poll(qs)
        if path == "/api/unread":         return self._get_unread_count()
        if path == "/api/online/ping":    return self._presence_ping(qs)
        if path == "/api/events":         return self._sse_stream()

        # Covers
        if path.startswith("/api/covers/"): return self._serve_cover(path[len("/api/covers/"):])
        if path == "/api/proxy/image":    return self._proxy_image(qs.get("url",[""])[0])
        if path == "/api/proxy/aniskip":  return self._proxy_aniskip(qs)
        if path == "/api/proxy/jikan":    return self._proxy_jikan(qs)

        # HLS
        if path == "/api/hls/start":
            seek = 0.0
            try: seek = float(qs.get("seek",["0"])[0])
            except: pass
            return self._hls_start(qs.get("path",[""])[0], qs.get("q",[DEFAULT_QUALITY])[0], qs.get("sid",[""])[0], seek=seek)
        if path.startswith("/api/hls/seg/"):
            return self._hls_serve(path[len("/api/hls/seg/"):])

        if path in ("/favicon.ico","/favicon.png"):
            self.send_response(204); self.end_headers(); return

        print(f"  [404] {path}")
        self.send_error(404, "Not found")

    # ── POST routing ──────────────────────────────────────────────────────
    def _route_post(self):
        parsed = urlparse(self.path)
        path   = unquote(parsed.path).rstrip("/") or "/"

        if path == "/api/library/save":  return self._save_library()
        if path == "/api/progress/save": return self._save_progress()
        if path == "/api/settings/save": return self._save_settings()
        if path == "/api/covers/upload": return self._upload_cover()
        if path == "/api/hls/stop":
            return self.json_resp({"ok":True})
        if path == "/api/convert":        return self._convert_file()
        if path == "/api/convert/stop":   return self._convert_stop()
        if path == "/api/auth/login":   return self._auth_login()
        if path == "/api/admin/login":  return self._admin_login()
        if path == "/api/admin/logout": return self._admin_logout()
        if path == "/api/auth/logout":  return self._auth_logout()
        if path == "/api/profile/save":   return self._save_profile()
        if path == "/api/profile/avatar": return self._upload_avatar()
        if path == "/api/profile/banner": return self._upload_banner()
        if path == "/api/friends/add":    return self._add_friend()
        if path == "/api/friends/remove": return self._remove_friend()
        if path == "/api/messages/send":  return self._send_message()
        if path == "/api/messages/read":  return self._mark_messages_read()
        if path == "/api/reviews/save":   return self._save_review()
        if path == "/api/series/mark-watched": return self._mark_series_watched()
        if path == "/api/series/set-status":    return self._set_series_status()
        if path == "/api/wt/create":       return self._wt_create()
        if path == "/api/wt/invite":       return self._wt_invite()
        if path == "/api/wt/accept":       return self._wt_accept()
        if path == "/api/wt/ready":        return self._wt_ready()
        if path == "/api/wt/leave":        return self._wt_leave()
        if path == "/api/wt/sync":         return self._wt_sync()
        if path == "/api/wt/kick":         return self._wt_kick()
        if path == "/api/watched/sync":   return self._sync_watched()
        if path == "/api/users/save":   return self._users_save()
        if path == "/api/troll/send":   return self._troll_send()
        if path == "/api/clip/upload":   return self._upload_clip()
        if path == "/api/torrent/add":    return self._torrent_add()
        if path == "/api/torrent/status": return self._torrent_status()
        if path == "/api/torrent/cancel": return self._torrent_cancel()
        if path == "/api/fingerprint":    return self._fingerprint()
        if path == "/api/extract-subs":   return self._extract_subs_batch()

        self.send_error(404, "Not found")

    # ── HTML serving ──────────────────────────────────────────────────────
    def _redirect(self, to):
        self.send_response(302)
        self.send_header("Location", to)
        self.end_headers()

    def _serve_html(self, path: Path, inject_server=False):
        if not path.exists():
            b = f"<h2>File not found: {path.name}</h2><p>Put it in: {SCRIPT_DIR}</p>".encode()
            self.base_headers(503, length=len(b)); self.wfile.write(b); return
        raw = path.read_bytes()
        if inject_server:
            raw = raw.replace(b"<head>", b'<head>\n  <meta name="okami-server" content="">', 1)
        ae = self.headers.get("Accept-Encoding","")
        if "gzip" in ae:
            buf = io.BytesIO()
            with gzip.GzipFile(fileobj=buf, mode="wb") as gz: gz.write(raw)
            body = buf.getvalue()
            self.base_headers(200, extra={"Content-Encoding":"gzip"}, length=len(body))
        else:
            body = raw
            self.base_headers(200, length=len(body))
        self.wfile.write(body)

    def _serve_web_static(self, path: str):
        """Serve CSS/JS files from web/ directory."""
        rel = path.lstrip("/")  # e.g. "web/css/player.css"
        # Try relative to server script, then one level up (repo root)
        for base in [SCRIPT_DIR, SCRIPT_DIR.parent]:
            p = base / rel
            try:
                if p.exists() and p.is_file():
                    mime, _ = mimetypes.guess_type(str(p))
                    raw = p.read_bytes()
                    ae  = self.headers.get("Accept-Encoding","")
                    if "gzip" in ae and mime and any(t in mime for t in ["javascript","css","html"]):
                        buf = io.BytesIO()
                        with gzip.GzipFile(fileobj=buf, mode="wb") as gz: gz.write(raw)
                        body = buf.getvalue()
                        self.base_headers(200, mime, extra={"Content-Encoding":"gzip","Cache-Control":"max-age=3600"}, length=len(body))
                    else:
                        self.base_headers(200, mime or "application/octet-stream", extra={"Cache-Control":"max-age=3600"}, length=len(raw))
                        body = raw
                    self.wfile.write(body)
                    return
            except: pass
        self.send_error(404, f"Not found: {rel}")

    def _serve_manifest(self):
        manifest = json.dumps({
            "name": "Okami Player", "short_name": "Okami",
            "start_url": "/player", "display": "standalone",
            "background_color": "#0a0a0f", "theme_color": "#0a0a0f",
            "icons": [{"src": "data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='64' font-weight='bold' text-anchor='middle' x='50' y='75'>E</text></svg>", "sizes": "any", "type": "image/svg+xml"}]
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/manifest+json")
        self.send_header("Content-Length", str(len(manifest)))
        self.end_headers(); self.wfile.write(manifest)

    def _serve_sw(self):
        """Serve the Service Worker JS for offline PWA support."""
        sw = SERVICE_WORKER_JS.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/javascript")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(sw)))
        self.send_header("Service-Worker-Allowed", "/")
        self.end_headers()
        self.wfile.write(sw)

    def _serve_manifest(self):
        manifest = {
            "name": "EasyStream",
            "short_name": "EasyStream",
            "start_url": "/player",
            "display": "standalone",
            "background_color": "#0a0a0f",
            "theme_color": "#0a0a0f",
            "description": "Private anime streaming",
            "icons": [{"src": "data:image/svg+xml,<svg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0 0 100 100\'><text y=\'.9em\' font-size=\'90\'>E</text></svg>","sizes":"any","type":"image/svg+xml"}]
        }
        body = json.dumps(manifest).encode()
        self.send_response(200)
        self.send_header("Content-Type","application/manifest+json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def _get_downloads(self):
        """Admin: list active downloads."""
        if not self._is_localhost(): self.send_error(403,"Admin only"); return
        now = time.time()
        with _dl_lock:
            result = []
            for d in _downloads.values():
                elapsed = max(0.1, now - d["startTime"])
                pct = int(d["sentBytes"] / d["totalBytes"] * 100) if d["totalBytes"] > 0 else 0
                speed = d["sentBytes"] / elapsed
                result.append({
                    "id":         d["id"],
                    "userId":     d["userId"],
                    "username":   d["username"],
                    "filename":   d["filename"],
                    "totalMB":    round(d["totalBytes"] / 1048576, 1),
                    "sentMB":     round(d["sentBytes"]  / 1048576, 1),
                    "pct":        pct,
                    "speedMBs":   round(speed / 1048576, 2),
                    "elapsed":    int(elapsed),
                })
        self.json_resp({"ok": True, "downloads": result})

    def _serve_download(self, qs):
        """Stream an episode as MP4 with subtitles muxed in."""
        file_path = qs.get("path",[""])[0]
        sub_en    = qs.get("subEn",[""])[0]  # full path to EN sub file
        sub_de    = qs.get("subDe",[""])[0]  # full path to DE sub file
        if not file_path: self.send_error(400,"path required"); return
        p = Path(file_path)
        if not p.exists() or not p.is_file(): self.send_error(404,f"Not found: {file_path}"); return

        src_codec = _codec_cache.get(str(p),"")
        if not src_codec:
            try:
                r2 = subprocess.run(["ffprobe","-v","quiet","-print_format","json",
                                    "-show_streams","-select_streams","v:0",str(p)],
                                   capture_output=True, text=True, timeout=15)
                src_codec = json.loads(r2.stdout).get("streams",[{}])[0].get("codec_name","").lower()
                if src_codec: _codec_cache[str(p)] = src_codec
            except: pass

        safe_name = re.sub(r'[^a-zA-Z0-9._\- ]','_', p.stem) + ".mp4"

        # Get file size
        try: total_bytes = p.stat().st_size
        except: total_bytes = 0

        # Identify user for tracking
        user    = self._auth_user()
        user_id = user["id"]       if user else self.client_address[0]
        uname   = user["username"] if user else self.client_address[0]
        dl_id   = _dl_register(user_id, uname, p.name, total_bytes)

        sent = 0

        # ── Fast path: H.264 MP4 — serve file directly, no FFmpeg ────────────
        is_mp4    = p.suffix.lower() == ".mp4"
        is_h264   = src_codec in ("h264", "avc")
        no_subs   = not sub_en and not sub_de

        if is_h264 and is_mp4 and no_subs:
            # Pure file serve — maximum speed, limited only by disk+network
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
            self.send_header("Content-Length", str(total_bytes))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                CHUNK = 1048576  # 1MB chunks for maximum throughput
                with open(p, "rb") as f:
                    while True:
                        chunk = f.read(CHUNK)
                        if not chunk: break
                        self.wfile.write(chunk)
                        sent += len(chunk)
                        _dl_update(dl_id, sent)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError): pass
            except Exception: pass
            finally: _dl_remove(dl_id)
            return

        # ── Slow path: needs FFmpeg (HEVC/MKV/subs) ───────────────────────────
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()

        # Subtitle args
        sub_inputs, sub_maps, sub_meta = [], [], []
        sub_idx = 1
        for lang, sub_path in [("eng", sub_en), ("ger", sub_de)]:
            if sub_path:
                sp = Path(sub_path)
                if sp.exists():
                    sub_inputs += ["-i", str(sp)]
                    sub_maps   += ["-map", f"{sub_idx}:s:0"]
                    sub_meta   += [f"-metadata:s:s:{sub_idx-1}", f"language={lang}",
                                   f"-metadata:s:s:{sub_idx-1}", f"title={'English' if lang=='eng' else 'German'}"]
                    sub_idx += 1

        gpu = _gpu_encoder_cache.get("enc","")
        if is_h264:
            vid_args = ["-c:v","copy"]
        elif gpu and "nvenc" in gpu:
            # p1 = fastest NVENC preset
            vid_args = ["-c:v","h264_nvenc","-preset","p1","-cq","22","-vf","format=yuv420p"]
        else:
            vid_args = ["-c:v","libx264","-preset","ultrafast","-crf","22"]

        sub_codec = ["-c:s","mov_text"] if sub_inputs else ["-sn"]

        cmd = [
            "ffmpeg","-y",
            "-i", str(p),
            *sub_inputs,
            "-map","0:v:0","-map","0:a:0",
            *sub_maps,
            *vid_args,
            "-c:a","aac","-b:a","192k","-ac","2",
            *sub_codec,
            *sub_meta,
            "-movflags","frag_keyframe+empty_moov",
            "-f","mp4","pipe:1"
        ]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    bufsize=1048576)
            CHUNK = 1048576  # 1MB chunks
            while True:
                chunk = proc.stdout.read(CHUNK)
                if not chunk: break
                try:
                    self.wfile.write(chunk)
                    sent += len(chunk)
                    _dl_update(dl_id, sent)
                except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, OSError):
                    break
            proc.wait()
        except Exception: pass
        finally:
            _dl_remove(dl_id)

    def _serve_download_sub(self, qs):
        """Serve a subtitle file as a download with correct filename."""
        sub_path = qs.get("path",[""])[0]
        if not sub_path: self.send_error(400,"path required"); return
        p = Path(sub_path)
        if not p.exists() or not p.is_file(): self.send_error(404,f"Not found: {sub_path}"); return
        mime, _ = mimetypes.guess_type(str(p))
        size = p.stat().st_size
        safe_name = re.sub(r'[^a-zA-Z0-9._\- ]','_', p.name)
        self.send_response(200)
        self.send_header("Content-Type", mime or "text/plain")
        self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("Content-Length", str(size))
        self.send_header("Access-Control-Allow-Origin","*")
        self.end_headers()
        with open(p,"rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk: break
                try: self.wfile.write(chunk)
                except: break

    # ── Library / state API ───────────────────────────────────────────────
    def _save_library(self):
        try:
            data = json.loads(self.read_body())
            write_json(LIBRARY_FILE, data)
            self.json_resp({"ok":True})
        except Exception as e:
            self.send_error(400, str(e))

    def _save_progress(self):
        try:
            user  = self._auth_user()
            patch = json.loads(self.read_body())
            # Write to per-user file if logged in, fall back to global file
            if user:
                prog_file = SCRIPT_DIR / f"progress_{user['id']}.json"
            else:
                prog_file = PROGRESS_FILE
            existing = read_json(prog_file, {})
            for series_id, eps in patch.items():
                if series_id not in existing: existing[series_id] = {}
                existing[series_id].update(eps)
            write_json(prog_file, existing)
            self.json_resp({"ok":True})
        except Exception as e:
            self.send_error(400, str(e))

    def _save_settings(self):
        try:
            data = json.loads(self.read_body())
            write_json(SETTINGS_FILE, data)
            self.json_resp({"ok":True})
        except Exception as e:
            self.send_error(400, str(e))

    # ── HLS ───────────────────────────────────────────────────────────────
    def _hls_start(self, file_path: str, quality: str, sid: str, seek: float = 0.0):
        if not file_path or not sid:
            self.send_error(400, "path and sid required"); return
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            self.send_error(404, f"File not found: {file_path}"); return
        if quality not in QUALITY: quality = DEFAULT_QUALITY

        tc = get_transcoder(p, quality)

        if seek > 0:
            # Wait for target segment — NVENC is fast enough, no seek transcoder needed
            seg_index = int(seek / tc.SEGMENT_SECS)
            tc.wait_for_segment(seg_index, timeout=15)
        else:
            # Initial play — wait for first segment
            if not tc.wait_for_playlist():
                ok = shutil.which("ffmpeg") is not None
                msg = "FFmpeg not found" if not ok else "FFmpeg failed to start"
                try:
                    tail = " | ".join((tc.out_dir/"ffmpeg.log").read_text(errors="replace").splitlines()[-3:])
                    if tail: msg += f" | {tail}"
                except: pass
                self.send_error(503, msg); return

        self.json_resp({
            "playlist":    f"/api/hls/seg/{tc.out_dir.name}/stream.m3u8",
            "duration":    round(tc.duration, 3),
            "startOffset": 0,
        })

    def _hls_serve(self, rel_path: str):
        parts = rel_path.split("/")
        if len(parts) != 2: self.send_error(400, "Bad HLS path"); return
        dir_name, filename = parts[0], parts[1]

        # Wait up to 15s for transcoder to be registered (race: hls.js can request
        # segments before _hls_start finishes adding the transcoder to _transcoders)
        tc = None
        deadline = time.time() + 15
        while time.time() < deadline:
            with _tc_lock:
                tc = next((t for t in _transcoders.values()
                           if t.out_dir.name == dir_name), None)
            if tc: break
            time.sleep(0.05)

        if not tc:
            with _tc_lock:
                available = [t.out_dir.name for t in _transcoders.values()]
            print(f"  [404] dir_name={dir_name!r} available={available}")
            self.send_error(404, "No active transcoder"); return
        tc.touch()

        fp = tc.out_dir / filename

        if filename.endswith(".m3u8"):
            deadline = time.time() + 15
            while not tc.playlist.exists() and time.time() < deadline: time.sleep(0.05)
            if not tc.playlist.exists(): self.send_error(404, "Playlist not ready"); return

            # Serve static full-VOD playlist so hls.js can seek to any position instantly
            static = tc.get_static_playlist()
            if static:
                body = static.encode()
            else:
                # Fallback: rewrite live playlist with bare segment names
                raw = tc.playlist.read_text(encoding="utf-8", errors="replace")
                lines = []
                for line in raw.splitlines():
                    s = line.strip()
                    if s and not s.startswith("#"):
                        s = Path(s).name
                    lines.append(s)
                body = "\n".join(lines).encode()

            self.send_response(200)
            self.send_header("Content-Type","application/vnd.apple.mpegurl")
            self.send_header("Cache-Control","no-cache")
            self.send_header("Access-Control-Allow-Origin","*")
            for k,v in SECURITY_HEADERS.items(): self.send_header(k,v)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        # Segment — wait up to 60s for FFmpeg to reach this point
        deadline = time.time() + 60
        while not fp.exists() and time.time() < deadline: time.sleep(0.05)
        if not fp.exists():
            # 503 = retry later; hls.js will retry. 404 = give up permanently.
            try: self.send_error(503, f"Segment not ready yet: {filename}")
            except: pass
            return

        size = fp.stat().st_size
        self.base_headers(200, "video/mp2t",
            extra={"Cache-Control":"public,max-age=3600","Access-Control-Allow-Origin":"*"},
            length=size)
        try:
            with open(fp,"rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk: break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass  # client disconnected (normal during seeks)

    # ── Covers ────────────────────────────────────────────────────────────
    def _proxy_jikan(self, qs):
        """Proxy Jikan (MAL) API calls."""
        query = qs.get("q", [""])[0]
        limit = qs.get("limit", ["8"])[0]
        if not query:
            self.send_error(400, "q required"); return
        path = f"/v4/anime?q={quote(query)}&limit={limit}&sfw=true"
        data = _https_get("api.jikan.moe", path)
        if data is None:
            data = b'{"data":[]}' 
        b = data
        self.base_headers(200, "application/json",
            extra={"Cache-Control":"public,max-age=300","Access-Control-Allow-Origin":"*"},
            length=len(b))
        self.wfile.write(b)

    def _proxy_aniskip(self, qs):
        """Proxy AniSkip API calls to bypass COEP restrictions."""
        mal_id = qs.get("malId", [""])[0]
        ep_num = qs.get("epNum", [""])[0]
        ep_len = qs.get("epLen", ["0"])[0]
        if not mal_id or not ep_num:
            self.send_error(400, "malId and epNum required"); return
        # AniSkip v2 REQUIRES episodeLength — 0 disables length filtering
        try: ep_len_int = max(0, int(ep_len)) if ep_len else 0
        except: ep_len_int = 0
        path = (f"/v2/skip-times/{mal_id}/{ep_num}"
                f"?types[]=op&types[]=ed&types[]=mixed-op&types[]=mixed-ed"
                f"&episodeLength={ep_len_int}")
        data = _https_get("api.aniskip.com", path)
        if data is None:
            data = b'{"found":false,"results":[]}'
        b = data
        self.base_headers(200, "application/json",
            extra={"Cache-Control":"public,max-age=3600","Access-Control-Allow-Origin":"*"},
            length=len(b))
        self.wfile.write(b)

    def _proxy_image(self, url: str):
        """Proxy external images (MAL covers etc.) to avoid COEP/CORP issues."""
        import urllib.request
        if not url or not url.startswith(("http://","https://")):
            self.send_error(400, "Invalid URL"); return
        # Block obviously local/internal addresses
        from urllib.parse import urlparse as _up
        host = _up(url).netloc.lower().split(":")[0]
        blocked = ("localhost","127.","0.0.0.0","::1","10.","192.168.","172.")
        if any(host.startswith(b) or host==b for b in blocked):
            self.send_error(403, "Local addresses not allowed"); return
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
            })
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = resp.read(5_000_000)  # max 5MB
                ct   = resp.headers.get("Content-Type","image/jpeg").split(";")[0]
            self.base_headers(200, ct,
                extra={"Cache-Control":"public,max-age=86400","Access-Control-Allow-Origin":"*"},
                length=len(data))
            self.wfile.write(data)
        except Exception as e:
            self.send_error(502, f"Proxy error: {e}")

    def _serve_cover(self, name: str):
        p = COVERS_DIR / Path(name).name
        if not p.exists(): self.send_error(404,"Cover not found"); return
        mime, _ = mimetypes.guess_type(str(p))
        data = p.read_bytes()
        self.base_headers(200, mime or "image/jpeg",
            extra={"Cache-Control":"public,max-age=604800"}, length=len(data))
        self.wfile.write(data)

    def _upload_cover(self):
        length = int(self.headers.get("Content-Length",0))
        if length > 8_000_000: self.send_error(413,"Image too large"); return
        data = self.rfile.read(length)
        ct  = self.headers.get("Content-Type","image/jpeg").split(";")[0].strip()
        ext = {"image/jpeg":".jpg","image/png":".png","image/webp":".webp"}.get(ct,".jpg")
        qs  = parse_qs(urlparse(self.path).query)
        aid = re.sub(r"[^a-zA-Z0-9_-]","", qs.get("id",[""])[0]) or str(int(time.time()))
        fname = f"cover_{aid}{ext}"
        (COVERS_DIR / fname).write_bytes(data)
        self.json_resp({"url": f"/api/covers/{fname}"})

    # ── Filesystem ────────────────────────────────────────────────────────
    # ── Conversion ───────────────────────────────────────────────────────────
    _conv_proc = None  # current conversion FFmpeg process

    def _extract_subs_batch(self):
        """Extract EN and DE subtitles from a batch of MKV files."""
        try:
            body     = json.loads(self.read_body())
            files    = body.get("files", [])
            en_dir   = Path(body.get("outDirEn",""))
            de_dir   = Path(body.get("outDirDe",""))
            if not files: self.json_resp({"ok":False,"error":"No files provided"}); return
            en_dir.mkdir(parents=True, exist_ok=True)
            de_dir.mkdir(parents=True, exist_ok=True)
            en_count = de_count = 0
            for f in files:
                p = Path(f)
                if not p.exists(): continue
                before_en = set(en_dir.iterdir())
                before_de = set(de_dir.iterdir())
                self._extract_subs(p, en_dir, de_dir)
                en_count += len(set(en_dir.iterdir()) - before_en)
                de_count += len(set(de_dir.iterdir()) - before_de)
            self.json_resp({"ok":True,"enCount":en_count,"deCount":de_count})
        except Exception as e:
            self.json_resp({"ok":False,"error":str(e)})

    # ── Audio Fingerprinting ──────────────────────────────────────────────────
    def _fingerprint(self):
        """
        Detect intro/outro timestamps by cross-correlating audio fingerprints
        across episodes. Works without MAL ID — pure audio analysis.
        """
        try:
            import numpy as np
            body       = json.loads(self.read_body())
            files      = body.get("files", [])   # list of full file paths
            scan_intro = int(body.get("introWindow", 300))   # seconds to scan from start
            scan_outro = int(body.get("outroWindow", 300))   # seconds to scan from end
            min_match  = float(body.get("minDuration", 20))  # minimum match length (s)

            if len(files) < 2:
                self.json_resp({"ok":False,"error":"Need at least 2 episodes"}); return

            SR       = 8000   # sample rate for fingerprinting
            HOP_S    = 0.5    # fingerprint frame hop in seconds
            HOP      = int(SR * HOP_S)
            FRAME    = HOP * 2
            MIN_FR   = int(min_match / HOP_S)  # min frames for a valid match

            def extract_pcm(path, start=0, duration=300):
                """Extract mono 8kHz PCM as numpy array via FFmpeg."""
                cmd = [
                    "ffmpeg", "-v", "quiet",
                    "-ss", str(start), "-t", str(duration),
                    "-i", path,
                    "-ac", "1", "-ar", str(SR),
                    "-f", "s16le", "-"
                ]
                r = subprocess.run(cmd, capture_output=True, timeout=60)
                if r.returncode != 0 or not r.stdout: return np.array([], dtype=np.float32)
                pcm = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
                return pcm

            def fingerprint(pcm):
                """Compute spectral energy fingerprint."""
                if len(pcm) < FRAME: return np.array([])
                frames = []
                window = np.hanning(FRAME)
                for i in range(0, len(pcm) - FRAME, HOP):
                    spec = np.abs(np.fft.rfft(pcm[i:i+FRAME] * window))
                    bands = np.array_split(spec[:FRAME//4], 12)
                    frames.append([np.mean(b**2 + 1e-8) for b in bands])
                return np.log1p(np.array(frames, dtype=np.float32))

            def best_match(fp1, fp2):
                """Find best overlapping segment between two fingerprints."""
                if len(fp1) < MIN_FR or len(fp2) < MIN_FR: return None
                n1, n2 = fp1 / (np.linalg.norm(fp1,axis=1,keepdims=True)+1e-8), \
                         fp2 / (np.linalg.norm(fp2,axis=1,keepdims=True)+1e-8)
                best = None; best_s = 0.0
                for off in range(-len(fp2)+MIN_FR, len(fp1)-MIN_FR+1):
                    s1 = max(0, off);  s2 = max(0, -off)
                    L  = min(len(fp1)-s1, len(fp2)-s2)
                    if L < MIN_FR: continue
                    sim = float(np.mean(np.einsum('ij,ij->i', n1[s1:s1+L], n2[s2:s2+L])))
                    if sim > best_s: best_s = sim; best = (s1, s1+L, s2, s2+L, sim)
                return best if best and best[4] > 0.80 else None

            print(f"  [FP] Fingerprinting {len(files)} episodes (intro:{scan_intro}s outro:{scan_outro}s)")

            # Extract fingerprints for intro window and outro window
            intro_fps, outro_fps, durations = [], [], []
            for f in files:
                print(f"  [FP] Extracting: {Path(f).name}")
                dur = _duration_cache.get(f, 0.0)
                if not dur:
                    try:
                        r = subprocess.run(["ffprobe","-v","quiet","-print_format","json",
                                            "-show_format",f], capture_output=True, text=True, timeout=15)
                        dur = float(json.loads(r.stdout).get("format",{}).get("duration",0))
                        if dur: _duration_cache[f] = dur
                    except: pass
                durations.append(dur)
                intro_fps.append(fingerprint(extract_pcm(f, 0, scan_intro)))
                outro_fps.append(fingerprint(extract_pcm(f, max(0, dur-scan_outro), scan_outro)))

            # Find common intro across all episodes (pairwise, take median)
            intro_results, outro_results = [], []

            for i in range(len(files)-1):
                m = best_match(intro_fps[i], intro_fps[i+1])
                if m:
                    s = round(m[0] * HOP_S, 2)
                    e = round(m[1] * HOP_S, 2)
                    intro_results.append({"ep_i": i, "ep_j": i+1, "start": s, "end": e, "score": round(m[4],3)})

                dur_i = durations[i]
                dur_j = durations[i+1]
                m2 = best_match(outro_fps[i], outro_fps[i+1])
                if m2 and dur_i and dur_j:
                    # Convert from scan-window-relative to absolute file time
                    off_i = max(0, dur_i - scan_outro)
                    off_j = max(0, dur_j - scan_outro)
                    s = round(off_i + m2[0] * HOP_S, 2)
                    e = round(off_i + m2[1] * HOP_S, 2)
                    outro_results.append({"ep_i": i, "ep_j": i+1, "start": s, "end": e, "score": round(m2[4],3)})

            # Aggregate: for each episode, collect all matched timestamps and average
            n = len(files)
            ep_intros = [[] for _ in range(n)]
            ep_outros = [[] for _ in range(n)]

            for r in intro_results:
                ep_intros[r["ep_i"]].append((r["start"], r["end"]))
                ep_intros[r["ep_j"]].append((r["start"], r["end"]))
            for r in outro_results:
                ep_outros[r["ep_i"]].append((r["start"], r["end"]))
                ep_outros[r["ep_j"]].append((r["start"], r["end"]))

            timestamps = []
            for i in range(n):
                ts = {"file": files[i]}
                if ep_intros[i]:
                    s = round(float(np.median([x[0] for x in ep_intros[i]])), 2)
                    e = round(float(np.median([x[1] for x in ep_intros[i]])), 2)
                    ts["intro"] = {"start": s, "end": e}
                if ep_outros[i]:
                    s = round(float(np.median([x[0] for x in ep_outros[i]])), 2)
                    e = round(float(np.median([x[1] for x in ep_outros[i]])), 2)
                    ts["outro"] = {"start": s, "end": e}
                timestamps.append(ts)

            intro_found = sum(1 for t in timestamps if t.get("intro"))
            outro_found = sum(1 for t in timestamps if t.get("outro"))
            print(f"  [FP] Done: {intro_found} intros, {outro_found} outros detected")
            self.json_resp({"ok": True, "timestamps": timestamps,
                            "introFound": intro_found, "outroFound": outro_found})

        except ImportError:
            self.json_resp({"ok":False,"error":"numpy not installed — run: pip install numpy"})
        except Exception as e:
            import traceback
            self.json_resp({"ok":False,"error":str(e),"trace":traceback.format_exc()[-500:]})
    # State: torrent_id → {status, progress, log, series_id, proc}
    _torrent_jobs: dict = {}

    def _log_print(self, msg): print(msg)

    # ── Auth handlers ─────────────────────────────────────────────────────
    def _is_admin_authed(self) -> bool:
        """Check if request has a valid admin session cookie."""
        cookies = self.headers.get("Cookie","")
        for part in cookies.split(";"):
            k,_,v = part.strip().partition("=")
            if k.strip() == "okami_admin":
                with _admin_lock:
                    return v.strip() in _admin_sessions
        return False

    def _serve_admin(self):
        """Serve admin panel — localhost + admin auth required."""
        client_ip = self.client_address[0]
        if client_ip not in ("127.0.0.1","::1","localhost"):
            b = b"<h2>Admin access restricted to localhost</h2>"
            self.base_headers(403, length=len(b)); self.wfile.write(b); return
        if not self._is_admin_authed():
            return self._redirect("/admin-login")
        p = _find_html("admin.html")
        self._serve_html(p, inject_server=True)

    def _serve_admin_login(self):
        """Serve the admin/troll login page."""
        body = ADMIN_LOGIN_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def _admin_login(self):
        try:
            body = json.loads(self.read_body())
            username = body.get("username","").strip()
            password = body.get("password","")
            if username != ADMIN_USERNAME or hash_pw(password) != ADMIN_PASSWORD_HASH:
                self.json_resp({"ok":False,"error":"Invalid credentials"}); return
            token = secrets.token_hex(32)
            with _admin_lock:
                _admin_sessions.add(token)
            next_page = body.get("next", "/admin")
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Set-Cookie", f"okami_admin={token}; Path=/; Max-Age=86400; HttpOnly; SameSite=Strict")
            self.end_headers()
            self.wfile.write(json.dumps({"ok":True,"next":next_page}).encode())
        except Exception as e:
            self.json_resp({"ok":False,"error":str(e)})

    def _admin_logout(self):
        cookies = self.headers.get("Cookie","")
        for part in cookies.split(";"):
            k,_,v = part.strip().partition("=")
            if k.strip() == "okami_admin":
                with _admin_lock:
                    _admin_sessions.discard(v.strip())
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Set-Cookie","okami_admin=; Path=/; Max-Age=0")
        self.end_headers(); self.wfile.write(b'{"ok":true}')

    def _serve_profile_page(self):
        user = self._auth_user()
        if not user: return self._redirect("/login")
        p = _find_html("profile.html")
        self._serve_html(p, inject_server=True)

    def _serve_series_page(self, series_id: str):
        user = self._auth_user()
        if not user: return self._redirect("/login")
        p = _find_html("series.html")
        self._serve_html(p, inject_server=True)

    def _serve_login(self):
        # If already logged in, skip login and go to player
        if self._auth_user():
            return self._redirect("/player")
        p = _find_html("login.html")
        body = p.read_bytes() if p.exists() else LOGIN_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def _serve_troll(self):
        if not self._is_admin_authed():
            return self._redirect("/admin-login")
        p = _find_html("troll.html")
        body = p.read_bytes() if p.exists() else TROLL_HTML.encode()
        self.send_response(200)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def _auth_me(self):
        user = self._auth_user()
        if user: self.json_resp({"ok":True,"user":{"id":user["id"],"username":user["username"],"isAdmin":user.get("isAdmin",False)}})
        else:    self.json_resp({"ok":False})

    def _auth_login(self):
        try:
            body = json.loads(self.read_body())
            username = body.get("username","").strip()
            password = body.get("password","")
            remember = body.get("remember", False)
            users = get_users()
            user = next((u for u in users.values() if u.get("username","").lower() == username.lower()), None)
            if not user or user.get("password") != hash_pw(password):
                self.json_resp({"ok":False,"error":"Invalid username or password"}); return
            token = create_session(user["id"], remember=remember)
            max_age = 86400*30 if remember else 86400
            # Migrate global progress.json → per-user file if not done yet
            per_user_prog = SCRIPT_DIR / f"progress_{user['id']}.json"
            if not per_user_prog.exists() and PROGRESS_FILE.exists():
                try:
                    global_prog = read_json(PROGRESS_FILE, {})
                    if global_prog:
                        per_user_prog.write_text(json.dumps(global_prog, ensure_ascii=False))
                except: pass
            self.send_response(200)
            self.send_header("Content-Type","application/json")
            self.send_header("Set-Cookie", f"okami_session={token}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax")
            self.end_headers()
            self.wfile.write(json.dumps({"ok":True,"user":{"id":user["id"],"username":user["username"],"isAdmin":user.get("isAdmin",False)}}).encode())
        except Exception as e:
            self.json_resp({"ok":False,"error":str(e)})

    def _auth_logout(self):
        token = self._get_token()
        if token:
            try: (SESSIONS_DIR / token).unlink(missing_ok=True)
            except: pass
        self.send_response(200)
        self.send_header("Content-Type","application/json")
        self.send_header("Set-Cookie","okami_session=; Path=/; Max-Age=0")
        self.end_headers(); self.wfile.write(b'{"ok":true}')

    # ── SERIES PAGE ───────────────────────────────────────────────────────────
    def _get_series(self, series_id: str):
        if not series_id: self.send_error(400,"seriesId required"); return
        lib = read_json(LIBRARY_FILE, [])
        s   = next((x for x in lib if x.get("id") == series_id), None)
        if not s: self.send_error(404,"Series not found"); return
        reviews = read_json(SCRIPT_DIR/"reviews.json", {}).get(series_id, [])
        avg = round(sum(r["rating"] for r in reviews)/len(reviews),1) if reviews else 0
        user = self._auth_user()
        manual_complete = False
        if user:
            prog = read_json(progress_file(user["id"]), {})
            manual_complete = bool(prog.get(series_id,{}).get("__manual_complete__", False))
        self.json_resp({**s, "reviews": reviews, "avgRating": avg, "reviewCount": len(reviews), "manualComplete": manual_complete})

    # ── PROFILE ───────────────────────────────────────────────────────────────
    def _get_profile(self, user_id: str):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        target_id = user_id or user["id"]
        profiles  = read_json(SCRIPT_DIR/"profiles.json", {})
        prof      = profiles.get(target_id, {})
        users     = get_users()
        u         = users.get(target_id, {})
        # Episode count
        prog_file = SCRIPT_DIR / f"progress_{target_id}.json"
        progress  = read_json(prog_file, {})
        ep_count  = sum(1 for eps in progress.values() for k,e in (eps.items() if isinstance(eps,dict) else []) if k != "__manual_complete__" and isinstance(e,dict) and e.get("completed"))
        # Friend count for this user
        friends_db   = read_json(SCRIPT_DIR/"friends.json", {})
        friend_count = len(friends_db.get(target_id, []))
        self.json_resp({
            "id":              target_id,
            "username":        u.get("username","?"),
            "avatar":          prof.get("avatar",""),
            "banner":          prof.get("banner",""),
            "bio":             prof.get("bio",""),
            "top10":           prof.get("top10",[]),
            "episodesWatched": ep_count,
            "friendCount":     friend_count,
            "isMe":            target_id == user["id"],
        })

    def _save_profile(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data     = json.loads(self.read_body())
        profiles = read_json(SCRIPT_DIR/"profiles.json", {})
        prof     = profiles.get(user["id"], {})
        if "bio"   in data: prof["bio"]   = str(data["bio"])[:200]
        if "top10" in data: prof["top10"] = data["top10"][:10]
        profiles[user["id"]] = prof
        (SCRIPT_DIR/"profiles.json").write_text(json.dumps(profiles, ensure_ascii=False))
        self.json_resp({"ok": True})

    def _upload_avatar(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        try:
            import base64 as _b64
            data   = json.loads(self.read_body())
            img_b64= data.get("image","")
            if not img_b64: self.json_resp({"ok":False,"error":"No image"}); return
            avatars_dir = SCRIPT_DIR / "avatars"
            avatars_dir.mkdir(exist_ok=True)
            avatar_path = avatars_dir / f"{user['id']}.jpg"
            raw = _b64.b64decode(img_b64.split(",")[-1])
            avatar_path.write_bytes(raw)
            url = f"/api/avatar/{user['id']}"
            profiles = read_json(SCRIPT_DIR/"profiles.json", {})
            profiles.setdefault(user["id"], {})["avatar"] = url
            (SCRIPT_DIR/"profiles.json").write_text(json.dumps(profiles, ensure_ascii=False))
            self.json_resp({"ok": True, "url": url})
        except Exception as e:
            self.json_resp({"ok": False, "error": str(e)})

    def _upload_banner(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        try:
            import base64 as _b64
            data    = json.loads(self.read_body())
            img_b64 = data.get("image","")
            if not img_b64: self.json_resp({"ok":False,"error":"No image"}); return
            banners_dir = SCRIPT_DIR / "banners"
            banners_dir.mkdir(exist_ok=True)
            banner_path = banners_dir / f"{user['id']}.jpg"
            raw = _b64.b64decode(img_b64.split(",")[-1])
            banner_path.write_bytes(raw)
            url = f"/api/banner/{user['id']}"
            profiles = read_json(SCRIPT_DIR/"profiles.json", {})
            profiles.setdefault(user["id"], {})["banner"] = url
            (SCRIPT_DIR/"profiles.json").write_text(json.dumps(profiles, ensure_ascii=False))
            self.json_resp({"ok": True, "url": url})
        except Exception as e:
            self.json_resp({"ok": False, "error": str(e)})

    # ── FRIENDS ───────────────────────────────────────────────────────────────
    def _get_friends(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        friends_db = read_json(SCRIPT_DIR/"friends.json", {})
        friend_ids = friends_db.get(user["id"], [])
        users      = get_users()
        profiles   = read_json(SCRIPT_DIR/"profiles.json", {})
        result = []
        for fid in friend_ids:
            u = users.get(fid, {})
            if not u: continue
            prof = profiles.get(fid, {})
            result.append({
                "id":       fid,
                "username": u.get("username","?"),
                "avatar":   prof.get("avatar",""),
            })
        self.json_resp({"ok": True, "friends": result})

    def _get_friends_online(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        friends_db = read_json(SCRIPT_DIR/"friends.json", {})
        friend_ids = set(friends_db.get(user["id"], []))
        users      = get_users()
        profiles   = read_json(SCRIPT_DIR/"profiles.json", {})
        now        = time.time()
        lib        = read_json(LIBRARY_FILE, [])
        result = []
        online_now = get_online()  # uses lastSeen key, already cleaned up
        for uid, info in online_now.items():
            if uid not in friend_ids: continue
            u    = users.get(uid, {})
            prof = profiles.get(uid, {})
            sid  = info.get("seriesId","")
            series_title = next((s.get("title","") for s in lib if s.get("id")==sid), "")
            result.append({
                "id":          uid,
                "username":    u.get("username","?"),
                "avatar":      prof.get("avatar",""),
                "seriesId":    sid,
                "seriesTitle": series_title,
                "episode":     info.get("epIdx",""),
                "position":    info.get("position",""),
            })
        self.json_resp({"ok": True, "online": result})

    def _add_friend(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data       = json.loads(self.read_body())
        friend_id  = data.get("friendId","")
        users      = get_users()
        if friend_id not in users: self.json_resp({"ok":False,"error":"User not found"}); return
        if friend_id == user["id"]: self.json_resp({"ok":False,"error":"Cannot friend yourself"}); return
        friends_db = read_json(SCRIPT_DIR/"friends.json", {})
        # Add both ways — mutual friendship, no accept needed
        lst_me     = friends_db.setdefault(user["id"], [])
        lst_them   = friends_db.setdefault(friend_id, [])
        if friend_id not in lst_me:   lst_me.append(friend_id)
        if user["id"] not in lst_them: lst_them.append(user["id"])
        (SCRIPT_DIR/"friends.json").write_text(json.dumps(friends_db, ensure_ascii=False))
        fname = users[friend_id].get("username", friend_id)
        self.json_resp({"ok": True, "friendName": fname})

    def _remove_friend(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data       = json.loads(self.read_body())
        friend_id  = data.get("friendId","")
        friends_db = read_json(SCRIPT_DIR/"friends.json", {})
        lst        = friends_db.get(user["id"], [])
        if friend_id in lst: lst.remove(friend_id)
        friends_db[user["id"]] = lst
        (SCRIPT_DIR/"friends.json").write_text(json.dumps(friends_db, ensure_ascii=False))
        self.json_resp({"ok": True})

    # ── MESSAGES ─────────────────────────────────────────────────────────────
    def _get_messages(self, friend_id: str):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        msgs_db = read_json(SCRIPT_DIR/"messages.json", {})
        key     = "_".join(sorted([user["id"], friend_id]))
        msgs    = msgs_db.get(key, [])
        # Mark as read
        for m in msgs:
            if m.get("to") == user["id"]: m["read"] = True
        (SCRIPT_DIR/"messages.json").write_text(json.dumps(msgs_db, ensure_ascii=False))
        self.json_resp({"ok": True, "messages": msgs})

    def _send_message(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        to_id   = data.get("to","")
        text    = str(data.get("text","")).strip()[:500]
        series  = data.get("series", None)  # {id, title, cover} for share cards
        if not to_id: self.json_resp({"ok":False,"error":"Missing to"}); return
        if not text and not series: self.json_resp({"ok":False,"error":"Missing content"}); return
        msgs_db = read_json(SCRIPT_DIR/"messages.json", {})
        key     = "_".join(sorted([user["id"], to_id]))
        msg     = {"id":secrets.token_hex(8),"from":user["id"],"to":to_id,
                   "text":text,"ts":int(time.time()),"read":False}
        if series: msg["series"] = {"id":series.get("id",""),"title":str(series.get("title",""))[:100],"cover":str(series.get("cover",""))[:300]}
        msgs_db.setdefault(key, []).append(msg)
        (SCRIPT_DIR/"messages.json").write_text(json.dumps(msgs_db, ensure_ascii=False))
        self.json_resp({"ok": True, "message": msg})

    def _mark_messages_read(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        friend_id = data.get("friendId","")
        msgs_db = read_json(SCRIPT_DIR/"messages.json", {})
        key     = "_".join(sorted([user["id"], friend_id]))
        for m in msgs_db.get(key, []):
            if m.get("to") == user["id"]: m["read"] = True
        (SCRIPT_DIR/"messages.json").write_text(json.dumps(msgs_db, ensure_ascii=False))
        self.json_resp({"ok": True})

    # ── REVIEWS ──────────────────────────────────────────────────────────────
    def _get_reviews(self, series_id: str):
        if not series_id: self.send_error(400,"seriesId required"); return
        reviews = read_json(SCRIPT_DIR/"reviews.json", {}).get(series_id, [])
        avg     = round(sum(r["rating"] for r in reviews)/len(reviews),1) if reviews else 0
        self.json_resp({"ok":True,"reviews":reviews,"avgRating":avg,"count":len(reviews)})

    def _get_profile_friends(self, user_id: str):
        """Return public friends list for a profile."""
        viewer = self._auth_user()
        if not viewer: self.send_error(401,"Not logged in"); return
        target_id  = user_id or viewer["id"]
        friends_db = read_json(SCRIPT_DIR/"friends.json", {})
        friend_ids = friends_db.get(target_id, [])
        users      = get_users()
        profiles   = read_json(SCRIPT_DIR/"profiles.json", {})
        result = []
        for fid in friend_ids:
            u = users.get(fid, {})
            if not u: continue
            prof = profiles.get(fid, {})
            result.append({"id": fid, "username": u.get("username","?"), "avatar": prof.get("avatar","")})
        self.json_resp({"ok": True, "friends": result})

    def _set_series_status(self):
        """Set per-user series status: cancelled, not_interested, or clear."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data      = json.loads(self.read_body())
        series_id = data.get("seriesId","")
        status    = data.get("status","")   # "cancelled" | "not_interested" | ""
        if not series_id: self.json_resp({"ok":False,"error":"seriesId required"}); return
        prog_file = SCRIPT_DIR / f"progress_{user['id']}.json"
        progress  = read_json(prog_file, {})
        if series_id not in progress:
            progress[series_id] = {}
        if status:
            progress[series_id]["__status__"] = status
        else:
            progress[series_id].pop("__status__", None)
        write_json(prog_file, progress)
        self.json_resp({"ok":True,"status":status})

    def _mark_series_watched(self):
        """Mark an entire series as manually completed (doesn't count toward episode stats)."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data      = json.loads(self.read_body())
        series_id = data.get("seriesId","")
        watched   = bool(data.get("watched", True))
        if not series_id: self.json_resp({"ok":False,"error":"seriesId required"}); return
        prog_file = SCRIPT_DIR / f"progress_{user['id']}.json"
        progress  = read_json(prog_file, {})
        if series_id not in progress: progress[series_id] = {}
        progress[series_id]["__manual_complete__"] = watched
        write_json(prog_file, progress)
        self.json_resp({"ok": True, "watched": watched})

    def _get_profile_activity(self, user_id: str):
        """Return watching + finished series for a user profile."""
        viewer = self._auth_user()
        if not viewer: self.send_error(401,"Not logged in"); return
        target_id = user_id or viewer["id"]
        prog_file = SCRIPT_DIR / f"progress_{target_id}.json"
        progress  = read_json(prog_file, {})
        # Also merge from old global progress.json if it exists (migration)
        old_prog = read_json(PROGRESS_FILE, {})
        for sid, eps in old_prog.items():
            if sid not in progress:
                progress[sid] = eps
        lib       = read_json(LIBRARY_FILE, [])
        lib_map   = {s["id"]: s for s in lib}

        watching  = []
        finished  = []
        cancelled = []

        for sid, eps in progress.items():
            if not isinstance(eps, dict) or not eps: continue
            s = lib_map.get(sid)
            if not s: continue
            total     = len(s.get("episodes", []))
            if total == 0: continue
            status    = eps.get("__status__","")
            completed = sum(1 for k,e in eps.items() if k not in ("__status__","__manual_complete__") and isinstance(e,dict) and e.get("completed"))

            # Find the most recently touched episode (any — completed or not)
            last_ep  = None
            last_ts  = 0
            last_pos = 0
            last_done= False
            for epnum, epdata in eps.items():
                if epnum in ("__status__","__manual_complete__") or not isinstance(epdata, dict): continue
                ts = epdata.get("updated", 0)
                if ts > last_ts:
                    last_ts   = ts
                    last_ep   = epnum
                    last_pos  = epdata.get("position", 0)
                    last_done = epdata.get("completed", False)

            if status == "cancelled":
                cancelled.append({
                    "id":        sid,
                    "title":     s.get("title",""),
                    "cover":     s.get("cover",""),
                    "episode":   last_ep,
                    "position":  last_pos if not last_done else 0,
                    "completed": completed,
                    "total":     total,
                    "lastTs":    last_ts,
                })
            elif completed >= total or eps.get("__manual_complete__"):
                finished.append({
                    "id": sid, "title": s.get("title",""),
                    "cover": s.get("cover",""), "episodes": total,
                    "manual": bool(eps.get("__manual_complete__"))
                })
            elif (completed > 0 or last_ep) and status != "not_interested":
                watching.append({
                    "id":        sid,
                    "title":     s.get("title",""),
                    "cover":     s.get("cover",""),
                    "episode":   last_ep,
                    "position":  last_pos if not last_done else 0,
                    "completed": completed,
                    "total":     total,
                    "lastTs":    last_ts,
                })

        # Sort watching by most recently updated
        watching.sort(key=lambda x: x.pop("lastTs", 0), reverse=True)
        self.json_resp({"ok":True,"watching":watching,"finished":finished,"cancelled":cancelled})

    def _get_friends_progress(self, series_id: str):
        """Return last-watched episode for each friend for a given series."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        if not series_id: self.json_resp({"ok":True,"friends":[]}); return
        friends_db = read_json(SCRIPT_DIR/"friends.json", {})
        friend_ids = friends_db.get(user["id"], [])
        users      = get_users()
        profiles   = read_json(SCRIPT_DIR/"profiles.json", {})
        result = []
        for fid in friend_ids:
            u = users.get(fid, {})
            if not u: continue
            prog_file = SCRIPT_DIR / f"progress_{fid}.json"
            prog = read_json(prog_file, {}).get(series_id, {})
            # Also check old global progress.json
            if not prog:
                prog = read_json(PROGRESS_FILE, {}).get(series_id, {})
            if not prog: continue
            # Find last watched episode (highest completed or furthest position)
            last_ep = None
            last_ts = 0
            for epnum, epdata in prog.items():
                if isinstance(epdata, dict):
                    ts = epdata.get("updated", epdata.get("ts", 0))
                    if ts > last_ts:
                        last_ts = ts
                        last_ep = epnum
            if last_ep is None: continue
            prof = profiles.get(fid, {})
            result.append({
                "id":       fid,
                "username": u.get("username","?"),
                "avatar":   prof.get("avatar",""),
                "episode":  last_ep,
                "completed": prog.get(last_ep, {}).get("completed", False),
            })
        self.json_resp({"ok":True,"friends":result})

    def _save_review(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data      = json.loads(self.read_body())
        series_id = data.get("seriesId","")
        rating    = max(1, min(5, int(data.get("rating",5))))
        text      = str(data.get("text","")).strip()[:1000]
        if not series_id: self.json_resp({"ok":False,"error":"seriesId required"}); return
        reviews_db = read_json(SCRIPT_DIR/"reviews.json", {})
        lst = reviews_db.setdefault(series_id, [])
        # Update existing or add new
        existing = next((r for r in lst if r["userId"]==user["id"]), None)
        rev = {"userId":user["id"],"username":user.get("username","?"),
               "rating":rating,"text":text,"ts":int(time.time())}
        if existing: lst[lst.index(existing)] = rev
        else: lst.append(rev)
        (SCRIPT_DIR/"reviews.json").write_text(json.dumps(reviews_db, ensure_ascii=False))
        self.json_resp({"ok": True, "review": rev})

    # ── WATCHED SYNC ─────────────────────────────────────────────────────────
    def _sync_watched(self):
        """Receive offline-accumulated progress and merge into server progress."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        offline = data.get("progress", {})
        prog_file = SCRIPT_DIR / f"progress_{user['id']}.json"
        server  = read_json(prog_file, {})
        for sid, eps in offline.items():
            if not isinstance(eps, dict): continue
            srv_eps = server.setdefault(sid, {})
            for epnum, epdata in eps.items():
                srv_ep  = srv_eps.get(epnum, {})
                if isinstance(epdata,dict) and epdata.get("updated",0) > srv_ep.get("updated",0):
                    srv_eps[epnum] = epdata
        prog_file.write_text(json.dumps(server, ensure_ascii=False))
        self.json_resp({"ok": True})

    def _serve_avatar(self, user_id: str):
        p = SCRIPT_DIR / "avatars" / f"{user_id}.jpg"
        if not p.exists(): self.send_error(404,"No avatar"); return
        data = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type","image/jpeg")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","max-age=3600")
        self.end_headers(); self.wfile.write(data)

    def _serve_banner(self, user_id: str):
        p = SCRIPT_DIR / "banners" / f"{user_id}.jpg"
        if not p.exists(): self.send_error(404,"No banner"); return
        data = p.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type","image/jpeg")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-cache, no-store, must-revalidate")
        self.end_headers(); self.wfile.write(data)


    # ══════════════════════════════════════════════════════════════════════════════
    #  WATCH TOGETHER
    # ══════════════════════════════════════════════════════════════════════════════

    def _wt_create(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data      = json.loads(self.read_body())
        series_id = data.get("seriesId","")
        ep_idx    = int(data.get("epIdx", 0))
        position  = float(data.get("position", 0))
        if not series_id: self.json_resp({"ok":False,"error":"seriesId required"}); return
        room_id = secrets.token_hex(6)
        profiles = read_json(SCRIPT_DIR/"profiles.json",{})
        prof     = profiles.get(user["id"],{})
        _wt_rooms[room_id] = {
            "id":        room_id,
            "host":      user["id"],
            "host_name": user.get("username","?"),
            "host_avatar": prof.get("avatar",""),
            "series_id": series_id,
            "ep_idx":    ep_idx,
            "position":  position,
            "paused":    True,
            "ts":        time.time(),
            "members":   {user["id"]: {"username": user.get("username","?"), "status":"host", "ts": time.time()}},
            "pending":   {},
            "events":    [],
            "ready":     {user["id"]: {"clicked": False, "buffered": False}},
            "invited":   {user["id"]: {"username": user.get("username","?"), "joined": True}},  # all who should be present
        }
        self.json_resp({"ok":True,"roomId":room_id})

    def _wt_invite(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        room_id = data.get("roomId","")
        friends = data.get("friends",[])
        room    = _wt_rooms.get(room_id)
        if not room or room["host"] != user["id"]:
            self.json_resp({"ok":False,"error":"Room not found or not host"}); return
        msgs_db = read_json(SCRIPT_DIR/"messages.json", {})
        lib     = read_json(LIBRARY_FILE, [])
        series  = next((s for s in lib if s.get("id")==room["series_id"]), {})
        users_db = get_users()
        for fid in friends:
            room["pending"][fid] = True
            fname = users_db.get(fid,{}).get("username","?")
            room["invited"][fid] = {"username": fname, "joined": False}
            # Send invite as a special message
            key = "_".join(sorted([user["id"], fid]))
            msg = {
                "id":   secrets.token_hex(8),
                "from": user["id"],
                "to":   fid,
                "text": f"Watch Together invite",
                "ts":   int(time.time()),
                "read": False,
                "wt":   {"roomId": room_id, "seriesId": room["series_id"],
                         "seriesTitle": series.get("title",""), "cover": series.get("cover",""),
                         "epIdx": room["ep_idx"]}
            }
            msgs_db.setdefault(key,[]).append(msg)
        (SCRIPT_DIR/"messages.json").write_text(json.dumps(msgs_db,ensure_ascii=False))
        self.json_resp({"ok":True})

    def _wt_accept(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        room_id = data.get("roomId","")
        room    = _wt_rooms.get(room_id)
        if not room: self.json_resp({"ok":False,"error":"Room not found or expired"}); return
        profiles = read_json(SCRIPT_DIR/"profiles.json",{})
        prof     = profiles.get(user["id"],{})
        room["members"][user["id"]] = {"username": user.get("username","?"), "status":"joined", "ts": time.time()}
        room["pending"].pop(user["id"],None)
        room["ready"][user["id"]]   = {"clicked": False, "buffered": False}
        if user["id"] in room.get("invited",{}):
            room["invited"][user["id"]]["joined"] = True
        room["events"].append({"type":"joined","userId":user["id"],"username":user.get("username","?"),"ts":time.time()})
        self.json_resp({
            "ok":True,
            "seriesId": room["series_id"],
            "epIdx":    room["ep_idx"],
            "position": room["position"],
            "paused":   room["paused"],
            "hostName": room["host_name"],
        })

    def _wt_leave(self):
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        room_id = data.get("roomId","")
        room    = _wt_rooms.get(room_id)
        if room:
            room["members"].pop(user["id"],None)
            room["events"].append({"type":"left","userId":user["id"],"username":user.get("username","?"),"ts":time.time()})
            if user["id"] == room["host"] or len(room["members"]) == 0:
                # Host left or everyone gone — close room
                room["events"].append({"type":"ended","ts":time.time()})
                room["paused"] = True
                # Keep room briefly for guests to see the event
                threading.Timer(30, lambda: _wt_rooms.pop(room_id,None)).start()
        self.json_resp({"ok":True})


    def _wt_ready(self):
        """Member signals clicked-ready or buffered-ready. Starts when all are both."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data     = json.loads(self.read_body())
        room_id  = data.get("roomId","")
        room     = _wt_rooms.get(room_id)
        if not room: self.json_resp({"ok":False,"error":"Room not found"}); return
        uid = user["id"]
        if uid not in room["ready"]:
            room["ready"][uid] = {"clicked": False, "buffered": False}
        if "clicked"  in data: room["ready"][uid]["clicked"]  = bool(data["clicked"])
        if "buffered" in data: room["ready"][uid]["buffered"] = bool(data["buffered"])
        # Require ALL invited people to have joined and be ready
        invited_ids = set(room.get("invited",{}).keys())
        all_joined  = all(room["invited"][uid]["joined"] for uid in invited_ids)
        all_ready   = (
            all_joined and
            len(invited_ids) >= 2 and
            invited_ids == set(room["ready"].keys()) and
            all(r["clicked"] and r["buffered"] for r in room["ready"].values())
        )
        if all_ready and room["paused"]:
            room["paused"] = False
            room["ts"]     = time.time()
            room["events"].append({"type":"start","position":room["position"],"epIdx":room["ep_idx"],"ts":time.time()})
        self.json_resp({"ok":True,"allReady":all_ready,
                        "ready":{uid:{"clicked":r["clicked"],"buffered":r["buffered"]} for uid,r in room["ready"].items()}})


    def _wt_kick(self):
        """Any member can kick any other member."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data      = json.loads(self.read_body())
        room_id   = data.get("roomId","")
        target_id = data.get("targetId","")
        room      = _wt_rooms.get(room_id)
        if not room: self.json_resp({"ok":False,"error":"Room not found"}); return
        if target_id not in room["members"]:
            self.json_resp({"ok":False,"error":"User not in room"}); return
        target_name = room["members"][target_id]["username"]
        # Remove from all room dicts
        room["members"].pop(target_id, None)
        room["ready"].pop(target_id, None)
        room["invited"].pop(target_id, None)
        room["events"].append({
            "type":"kicked","userId":target_id,"username":target_name,
            "kickedBy":user.get("username","?"),"ts":time.time()
        })
        self.json_resp({"ok":True})

    def _wt_sync(self):
        """Any room member can send pause/play/seek events; host also sends position."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        data    = json.loads(self.read_body())
        room_id = data.get("roomId","")
        room    = _wt_rooms.get(room_id)
        if not room: self.json_resp({"ok":False,"error":"Room not found"}); return
        # Only host updates the authoritative position; any member can send events
        is_host = user["id"] == room["host"]
        if is_host:
            room["position"] = float(data.get("position",0))
            room["paused"]   = bool(data.get("paused",False))
            room["ep_idx"]   = int(data.get("epIdx", room["ep_idx"]))
            room["ts"]       = time.time()
        if "event" in data:
            ev = data["event"]
            ev_data = {"type":ev,"position":float(data.get("position",0)),"pauseAt":data.get("pauseAt"),"epIdx":int(data.get("epIdx",room["ep_idx"])),"ts":time.time(),"userId":user["id"],"username":user.get("username","?")}
            room["events"].append(ev_data)
            # If guest pauses, also update room paused state so host syncs
            if ev == "pause":
                room["paused"] = True
                room["ts"] = time.time()
            elif ev == "play":
                room["paused"] = False
                room["ts"] = time.time()
        self.json_resp({"ok":True})

    def _wt_poll(self, qs):
        """Guest polls for sync state. Returns current room state + any new events."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        room_id  = qs.get("roomId",[""])[0]
        since    = float(qs.get("since",["0"])[0])
        room     = _wt_rooms.get(room_id)
        if not room: self.json_resp({"ok":False,"error":"Room ended"}); return
        # Update member heartbeat
        if user["id"] in room["members"]:
            room["members"][user["id"]]["ts"] = time.time()
        new_events = [e for e in room["events"] if e["ts"] > since]
        self.json_resp({
            "ok":       True,
            "position": room["position"],
            "paused":   room["paused"],
            "epIdx":    room["ep_idx"],
            "ts":       room["ts"],
            "members":  [{"id":uid,"username":m["username"],"status":m["status"]} for uid,m in room["members"].items()],
            "events":   new_events,
            "ready":    {uid:{"clicked":r["clicked"],"buffered":r["buffered"]} for uid,r in room.get("ready",{}).items()},
            "invited":  {uid:{"username":v["username"],"joined":v["joined"]} for uid,v in room.get("invited",{}).items()},
        })

    def _get_storage(self):
        try:
            usage = shutil.disk_usage(SCRIPT_DIR)
            self.json_resp({
                "ok":    True,
                "total": usage.total,
                "used":  usage.used,
                "free":  usage.free,
            })
        except Exception as e:
            self.json_resp({"ok": False, "error": str(e)})

    def _get_unread_count(self):
        user = self._auth_user()
        if not user: self.json_resp({"unread": 0}); return
        msgs_db = read_json(SCRIPT_DIR/"messages.json", {})
        count   = sum(1 for thread in msgs_db.values()
                      for m in thread if m.get("to")==user["id"] and not m.get("read"))
        self.json_resp({"unread": count})

    def _presence_ping(self, qs):
        """Mark user as online. Called every 60s by the client."""
        user = self._auth_user()
        if not user: self.json_resp({"ok":False}); return
        update_online(user["id"], {
            "username": user.get("username","?"),
            "seriesId": qs.get("sid",[""])[0],
            "epIdx":    qs.get("ep",[""])[0],
            "position": qs.get("pos",[""])[0],
        })
        self.json_resp({"ok": True})

    def _sse_stream(self):
        """Lightweight long-poll replacement for SSE — just returns unread count immediately."""
        user = self._auth_user()
        if not user: self.send_error(401,"Not logged in"); return
        msgs_db = read_json(SCRIPT_DIR/"messages.json", {})
        count   = sum(1 for thread in msgs_db.values()
                      for m in thread if m.get("to")==user["id"] and not m.get("read"))
        self.json_resp({"unread": count})

    def _users_save(self):
        if not self._is_localhost(): self.send_error(403,"Admin only"); return
        try:
            data  = json.loads(self.read_body())
            users = get_users()
            action = data.get("action")
            if action == "create":
                uid = secrets.token_hex(8)
                users[uid] = {"id":uid,"username":data["username"],
                    "password":hash_pw(data["password"]),"isAdmin":data.get("isAdmin",False),
                    "createdAt":time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())}
            elif action == "delete":
                users.pop(data["id"], None)
            elif action == "password":
                if data["id"] in users: users[data["id"]]["password"] = hash_pw(data["password"])
            save_users(users)
            self.json_resp({"ok":True,"users":[{"id":u["id"],"username":u["username"],"isAdmin":u.get("isAdmin",False)} for u in users.values()]})
        except Exception as e:
            self.json_resp({"ok":False,"error":str(e)})

    # ── Troll handlers ────────────────────────────────────────────────────
    def _troll_online(self):
        if not self._is_localhost(): self.send_error(403,"Admin only"); return
        online  = get_online()
        lib_map = {s["id"]:s["title"] for s in read_json(LIBRARY_FILE,[])}
        result  = [{"userId":uid,"username":d.get("username","?"),
                    "series":lib_map.get(d.get("seriesId",""),d.get("seriesId","")),
                    "epIdx":d.get("epIdx",""),"position":d.get("position",""),
                    "lastSeen":d.get("lastSeen",0)} for uid,d in online.items()]
        clips   = [f.name for f in CLIPS_DIR.iterdir() if f.suffix.lower() in {".mp4",".webm",".mov",".mkv"}]
        self.json_resp({"ok":True,"online":result,"clips":clips})

    def _troll_poll(self):
        user = self._auth_user()
        if not user: self.json_resp({"ok":False}); return
        with _troll_lock:
            queue = _troll_queue.get(user["id"], [])
            clip  = queue.pop(0) if queue else None
            if clip is not None: _troll_queue[user["id"]] = queue
        self.json_resp({"ok":True,"clip":clip})

    def _troll_send(self):
        if not self._is_localhost(): self.send_error(403,"Admin only"); return
        try:
            body = json.loads(self.read_body())
            user_id, clip = body["userId"], body["clip"]
            if not (CLIPS_DIR / clip).exists(): self.json_resp({"ok":False,"error":"Clip not found"}); return
            with _troll_lock:
                _troll_queue.setdefault(user_id, []).append(
                    {"file":clip,"url":f"/api/clip?f={quote(clip)}","sentAt":time.time()})
            print(f"  [TROLL] Sent '{clip}' to {user_id}")
            self.json_resp({"ok":True})
        except Exception as e: self.json_resp({"ok":False,"error":str(e)})

    def _serve_clip(self, filename: str):
        if not filename: self.send_error(400,"filename required"); return
        p = CLIPS_DIR / Path(filename).name
        if not p.exists(): self.send_error(404,"Clip not found"); return
        mime, _ = mimetypes.guess_type(str(p))
        size = p.stat().st_size
        self.base_headers(200, mime or "video/mp4",
            extra={"Cache-Control":"no-cache","Access-Control-Allow-Origin":"*"}, length=size)
        with open(p,"rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk: break
                try: self.wfile.write(chunk)
                except: break

    def _upload_clip(self):
        if not self._is_localhost(): self.send_error(403,"Admin only"); return
        try:
            length = int(self.headers.get("Content-Length",0))
            qs     = parse_qs(urlparse(self.path).query)
            name   = Path(qs.get("name",["clip.mp4"])[0]).name
            (CLIPS_DIR / name).write_bytes(self.rfile.read(length))
            self.json_resp({"ok":True,"name":name})
        except Exception as e: self.json_resp({"ok":False,"error":str(e)})

    def _is_localhost(self):
        return self.client_address[0] in ("127.0.0.1","::1","localhost")

    def _get_users_list(self):
        if not self._is_localhost(): self.send_error(403,"Admin only"); return
        users = get_users()
        self.json_resp([{"id":u["id"],"username":u["username"],"isAdmin":u.get("isAdmin",False)} for u in users.values()])

    def _generate_default_cover(self, title: str, series_id: str) -> str:
        """Generate a simple SVG cover as a data URL when no cover image is available."""
        # Pick a color based on title hash
        colors = ["#6366f1","#8b5cf6","#ec4899","#f97316","#06b6d4","#10b981","#f59e0b"]
        color = colors[hash(title) % len(colors)]
        # Wrap title at ~12 chars per line
        words = title.split()
        lines, cur = [], ""
        for w in words:
            if len(cur) + len(w) + 1 > 12 and cur:
                lines.append(cur); cur = w
            else:
                cur = (cur + " " + w).strip()
        if cur: lines.append(cur)
        lines = lines[:4]  # max 4 lines
        line_h = 28
        total_h = len(lines) * line_h
        y_start = (280 - total_h) // 2
        text_els = "".join(
            f'<text x="100" y="{y_start + i*line_h}" fill="white" font-size="18" font-weight="700" text-anchor="middle" font-family="system-ui,sans-serif">{line}</text>'
            for i, line in enumerate(lines)
        )
        svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="200" height="280" viewBox="0 0 200 280">
  <defs><linearGradient id="g" x1="0%" y1="0%" x2="100%" y2="100%">
    <stop offset="0%" style="stop-color:{color};stop-opacity:1"/>
    <stop offset="100%" style="stop-color:{color}88;stop-opacity:1"/>
  </linearGradient></defs>
  <rect width="200" height="280" fill="url(#g)" rx="4"/>
  <rect x="0" y="0" width="200" height="280" fill="rgba(0,0,0,0.3)" rx="4"/>
  {text_els}
</svg>'''
        import base64
        b64 = base64.b64encode(svg.encode()).decode()
        return f"data:image/svg+xml;base64,{b64}"

    def _torrent_add(self):
        """Start a torrent download + process pipeline."""
        try:
            body     = json.loads(self.read_body())
            magnet   = (body.get("magnet") or "").strip()
            title    = (body.get("title")  or "").strip() or "Unknown Series"
            mal_id   = body.get("malId") or None
            cover_url= (body.get("coverUrl") or "").strip() or None
            out_root = (body.get("outputDir") or "").strip() or str(SCRIPT_DIR / "downloads")
            if not magnet.startswith("magnet:"):
                self.json_resp({"ok":False,"error":"Invalid magnet link"}); return

            # Check aria2c availability
            if not shutil.which("aria2c"):
                aria2_target = SCRIPT_DIR / "aria2c.exe"
                if not aria2_target.exists():
                    # Return immediately with instructions — don't block the request
                    self.json_resp({"ok":False,"error":
                        "aria2c.exe not found. Download it from:\n"
                        "https://github.com/aria2/aria2/releases\n"
                        "and place aria2c.exe in the same folder as okami_server.py, then try again."
                    }); return
                # aria2c.exe exists in server dir but not in PATH — add it
                import os
                os.environ["PATH"] = str(SCRIPT_DIR) + os.pathsep + os.environ.get("PATH","")
                if not shutil.which("aria2c"):
                    self.json_resp({"ok":False,"error":
                        "aria2c.exe found but not executable. Place it next to okami_server.py."
                    }); return

            job_id = f"torrent_{int(time.time()*1000)}"
            job = {
                "id":       job_id,
                "title":    title,
                "malId":    mal_id,
                "coverUrl": cover_url,
                "magnet":   magnet,
                "outDir":   out_root,
                "status":   "downloading",
                "progress": 0,
                "log":      [],
                "proc":     None,
                "series_id": None,
                "dl_done":  "",
                "dl_total": "",
                "dl_speed": "",
                "dl_eta":   "",
            }
            Handler._torrent_jobs[job_id] = job
            threading.Thread(target=self._run_torrent_pipeline, args=(job,), daemon=True).start()
            self.json_resp({"ok":True,"id":job_id})
        except Exception as e:
            self.json_resp({"ok":False,"error":str(e)})

    def _torrent_status(self):
        qs = parse_qs(urlparse(self.path).query)
        job_id = qs.get("id",[""])[0]
        job = Handler._torrent_jobs.get(job_id)
        if not job: self.json_resp({"ok":False,"error":"Job not found"}); return
        self.json_resp({
            "ok":True, "id":job_id, "title":job["title"],
            "status":job["status"], "progress":job["progress"],
            "step": job.get("step",""),
            "log":job["log"][-50:],
            "series_id": job.get("series_id"),
            "dl_done":  job.get("dl_done",""),
            "dl_total": job.get("dl_total",""),
            "dl_speed": job.get("dl_speed",""),
            "dl_eta":   job.get("dl_eta",""),
        })

    def _torrent_cancel(self):
        qs = parse_qs(urlparse(self.path).query)
        job_id = qs.get("id",[""])[0]
        job = Handler._torrent_jobs.get(job_id)
        if job:
            proc = job.get("proc")
            if proc and proc.poll() is None: proc.terminate()
            job["status"] = "cancelled"
        self.json_resp({"ok":True})

    def _log(self, job, msg):
        print(f"  [TORRENT:{job['id'][-6:]}] {msg}")
        job["log"].append(msg)

    def _run_torrent_pipeline(self, job):
        """Full pipeline: download → extract subs → convert → AniSkip → save."""
        try:
            base_dir = Path(job["outDir"])
            base_dir.mkdir(parents=True, exist_ok=True)

            VIDEO_EXT = {".mkv",".mp4",".avi",".mov"}
            before = set(
                f for f in base_dir.rglob("*")
                if f.suffix.lower() in VIDEO_EXT and f.is_file()
            )

            # ── Step 1: Download via aria2c ──────────────────────────────────
            self._log(job, f"▶ Downloading: {job['title']}")
            job["status"]   = "downloading"
            job["progress"] = 0

            # On Windows, create a junction (symlink) at a short path pointing to the real dir.
            # This bypasses the 260-char limit without needing a reboot or registry change.
            dl_dir_str = str(base_dir)
            _junction_path = None
            if IS_WINDOWS:
                import hashlib, subprocess as _sp
                # Delete any partial folders (.aria2 control files present = incomplete)
                try:
                    for item in base_dir.iterdir():
                        if item.is_dir():
                            aria2_files = list(item.rglob("*.aria2"))
                            if aria2_files:
                                shutil.rmtree(str(item), ignore_errors=True)
                                self._log(job, f"  Removed incomplete download: {item.name}")
                except Exception: pass

                short_id   = hashlib.md5(str(base_dir).encode()).hexdigest()[:8]
                junction   = Path(f"C:\\es{short_id}")
                real_path  = str(base_dir.resolve())
                # Remove stale junction/dir if exists
                if junction.exists() or junction.is_symlink():
                    _sp.run(["cmd","/c","rmdir",str(junction)], capture_output=True)
                # Create junction: mklink /J <junction> <target>
                r_junc = _sp.run(["cmd","/c","mklink","/J",str(junction),real_path],
                                  capture_output=True, text=True)
                if r_junc.returncode == 0:
                    dl_dir_str = str(junction)
                    _junction_path = junction
                    self._log(job, f"  Output: {real_path} (via short junction {junction})")
                else:
                    self._log(job, f"  Output: {real_path}")
                    dl_dir_str = real_path

            cmd = [
                "aria2c",
                "--dir", dl_dir_str,
                "--seed-time=0",
                "--file-allocation=none",
                "--max-connection-per-server=16",
                "--max-concurrent-downloads=5",
                "--split=16",
                "--min-split-size=1M",
                "--bt-max-peers=100",
                "--bt-request-peer-speed-limit=0",
                "--summary-interval=3",
                "--console-log-level=notice",
                "--enable-color=false",
            ]
            if IS_WINDOWS:
                cmd += [
                    "--allow-overwrite=true",
                    "--auto-file-renaming=false",
                    "--enable-mmap=false",
                    "--bt-force-encryption=false",
                ]
            cmd.append(job["magnet"])
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace")
            job["proc"] = proc

            for line in proc.stdout:
                line = line.rstrip()
                if line: self._log(job, line)
                # Parse progress percentage
                m = re.search(r'\((\d+)%\)', line)
                if m: job["progress"] = int(m.group(1))
                # Parse download stats: [#xxx 288KiB/1.6MiB(16%) CN:44 SD:2 DL:512KiB]
                # Or: [#xxx 1.2GiB/1.333GiB(90%) CN:12 SD:3 DL:2.1MiB ETA:1m]
                ms = re.search(r'\[#\w+\s+([\d.,]+\s*\w+)/([\d.,]+\s*\w+)\(\d+%\)(?:.*?DL:([\d.,]+\s*\w+))?', line)
                if ms:
                    job["dl_done"]  = ms.group(1).strip()
                    job["dl_total"] = ms.group(2).strip()
                    if ms.group(3): job["dl_speed"] = ms.group(3).strip() + "/s"
                # Also catch ETA
                meta = re.search(r'ETA:([\w:]+)', line)
                if meta: job["dl_eta"] = meta.group(1)
            proc.wait()

            if proc.returncode not in (0, 16, 18) and job["status"] != "cancelled":
                job["status"] = "error"
                self._log(job, f"✗ aria2c failed (code {proc.returncode})")
                return
            if proc.returncode in (16, 18):
                self._log(job, "⚠ Some files had path issues — continuing with downloaded files")

            job["proc"] = None
            job["progress"] = 100

            # Remove junction point if we created one
            if IS_WINDOWS and _junction_path and _junction_path.exists():
                try:
                    import subprocess as _sp2
                    _sp2.run(["cmd","/c","rmdir",str(_junction_path)], capture_output=True)
                except Exception: pass

            # Find new video files in the output dir
            after = set(
                f for f in base_dir.rglob("*")
                if f.suffix.lower() in VIDEO_EXT and f.is_file()
                and f.stat().st_size > 10_000_000
            )
            new_files = sorted(f for f in after if f not in before)

            if not new_files:
                job["status"] = "error"
                self._log(job, "✗ No new video files found after download")
                return
            self._log(job, f"✓ Found {len(new_files)} new video files")

            # All new files should be in the same parent directory (the torrent folder)
            # Use that as the working directory for this job
            out_dir = new_files[0].parent
            mkv_files = new_files

            # If files landed directly in base_dir (no torrent subfolder created),
            # move them into a named subfolder to keep things organized
            if out_dir == base_dir:
                safe_title = re.sub(r"[^\w\s\-.]", "", job["title"])[:50].strip()
                named_dir = base_dir / (safe_title or f"series_{job['id'][-6:]}")
                named_dir.mkdir(exist_ok=True)
                moved = []
                for f in mkv_files:
                    dest = named_dir / f.name
                    try: f.rename(dest); moved.append(dest)
                    except: moved.append(f)
                mkv_files = moved
                out_dir = named_dir
                self._log(job, f"  Organized into subfolder: {named_dir.name}")

            # ── Step 2: Extract subtitles ────────────────────────────────────
            job["status"]   = "extracting"
            job["progress"] = 0
            sub_dir_en = out_dir / "eng_sub"
            sub_dir_de = out_dir / "ger_sub"
            sub_dir_en.mkdir(exist_ok=True)
            sub_dir_de.mkdir(exist_ok=True)

            for i, mkv in enumerate(mkv_files):
                job["progress"] = int((i / len(mkv_files)) * 100)
                self._log(job, f"  Extracting subs: {mkv.name}")
                self._extract_subs(mkv, sub_dir_en, sub_dir_de)

            self._log(job, f"✓ Subtitles extracted")

            # ── Step 3: Convert video to H.264 NVENC ────────────────────────
            job["status"]   = "converting"
            job["progress"] = 0
            job["step"]     = "3/5: Converting video"
            converted = []

            gpu = _gpu_encoder_cache.get("enc")
            if gpu is None:  # not detected yet — run detection now
                gpu = _detect_gpu_encoder()
                _gpu_encoder_cache["enc"] = gpu
            gpu = gpu or ""
            gpu_label = gpu if gpu else "CPU (libx264)"
            self._log(job, f"  GPU encoder: {gpu_label}")
            for i, mkv in enumerate(mkv_files):
                job["progress"] = int((i / len(mkv_files)) * 100)
                self._log(job, f"  Converting ({i+1}/{len(mkv_files)}): {mkv.name}")
                out_mp4 = mkv.with_suffix(".mp4")

                if gpu and "nvenc" in gpu:
                    vid_args = ["-c:v","h264_nvenc","-preset","p4","-cq","20","-vf","format=yuv420p"]
                elif gpu:
                    vid_args = ["-c:v",gpu,"-preset","speed","-vf","format=yuv420p"]
                else:
                    vid_args = ["-c:v","libx264","-preset","fast","-crf","20"]

                cmd = [
                    "ffmpeg","-y","-i",str(mkv),
                    *vid_args,
                    "-c:a","aac","-b:a","192k","-ac","2",
                    "-movflags","+faststart",
                    "-sn",  # no subtitle streams in output
                    str(out_mp4)
                ]
                _gpu_sem.acquire()
                try:
                    conv_proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                                 text=True, encoding="utf-8", errors="replace")
                    job["proc"] = conv_proc
                finally:
                    _gpu_sem.release()

                for line in conv_proc.stdout:
                    if "time=" in line:
                        job["log"][-1] = f"  Converting: {mkv.name} — {line.strip()}"
                conv_proc.wait()
                job["proc"] = None

                if conv_proc.returncode == 0:
                    converted.append(out_mp4)
                    self._log(job, f"  ✓ {out_mp4.name}")
                    # Delete original MKV to save space
                    try: mkv.unlink()
                    except: pass
                else:
                    self._log(job, f"  ✗ Conversion failed for {mkv.name}")
                    converted.append(mkv)  # keep original if conversion failed

            # ── Step 4: Build episode list ───────────────────────────────────
            job["status"]   = "finalizing"
            job["progress"] = 0

            series_id  = f"{slugify_py(job['title'])}-{int(time.time()*1000) % 1_000_000:06d}"
            episodes   = []
            sep_char   = "\\" if str(out_dir).count("\\") > str(out_dir).count("/") else "/"
            en_files   = sorted(sub_dir_en.iterdir()) if sub_dir_en.exists() else []
            de_files   = sorted(sub_dir_de.iterdir()) if sub_dir_de.exists() else []

            for i, f in enumerate(sorted(converted)):
                job["progress"] = int((i / max(len(converted),1)) * 30)
                base     = f.stem
                ep_num   = i + 1
                m = re.search(r'[-\s_](\d{2,3})(?:\s*[-\[_]|$)', base)
                if m: ep_num = int(m.group(1))

                subs = {}
                en_match = next((s for s in en_files if base[:20] in s.stem or s.stem.startswith(base[:15])), None)
                de_match = next((s for s in de_files if base[:20] in s.stem or s.stem.startswith(base[:15])), None)
                if en_match: subs["en"] = en_match.name
                if de_match: subs["de"] = de_match.name

                dur = _duration_cache.get(str(f), 0.0)
                if not dur:
                    try:
                        r2 = subprocess.run(
                            ["ffprobe","-v","quiet","-print_format","json","-show_format",str(f)],
                            capture_output=True, text=True, timeout=15)
                        dur = float(json.loads(r2.stdout).get("format",{}).get("duration",0))
                        if dur: _duration_cache[str(f)] = dur
                    except: pass

                episodes.append({
                    "number":    ep_num,
                    "title":     f"Episode {ep_num}",
                    "file":      f.name,
                    "duration":  round(dur,3) if dur else None,
                    "subtitles": subs if subs else None,
                })

            # ── Step 5: Fingerprint intro/outro detection ─────────────────────
            # Only run if no MAL ID (AniSkip will handle it otherwise)
            if not job.get("malId"):
                job["status"]   = "fingerprinting"
                job["progress"] = 0
                job["step"]     = "4/5: Fingerprinting audio"
                self._log(job, "▶ Detecting intros/outros via audio fingerprinting…")
                fp_results = self._fingerprint_episodes(
                    [out_dir / ep["file"] for ep in episodes],
                    job
                )
                for ep in episodes:
                    if ep["file"] in fp_results:
                        r2 = fp_results[ep["file"]]
                        if r2.get("intro"): ep["intro"] = r2["intro"]
                        if r2.get("outro"): ep["outro"] = r2["outro"]
                ts_count = sum(1 for ep in episodes if ep.get("intro") or ep.get("outro"))
                self._log(job, f"✓ Fingerprint: {ts_count}/{len(episodes)} episodes with timestamps")

            # ── Step 6: Fetch AniSkip timestamps ─────────────────────────────
            if job.get("malId"):
                job["status"]   = "aniskip"
                job["progress"] = 0
                job["step"]     = "4/5: Fetching AniSkip"
                self._log(job, "▶ Fetching AniSkip timestamps…")
                import urllib.request
                for i, ep in enumerate(episodes):
                    job["progress"] = int((i / max(len(episodes),1)) * 100)
                    try:
                        dur = ep.get("duration") or 0
                        url = f"https://api.aniskip.com/v2/skip-times/{job['malId']}/{ep['number']}?types[]=op&types[]=ed&types[]=mixed-op&types[]=mixed-ed&episodeLength={int(dur)}"
                        with urllib.request.urlopen(url, timeout=5) as resp:
                            data = json.loads(resp.read())
                        if data.get("found") and data.get("results"):
                            for result in data["results"]:
                                t = result.get("skipType") or result.get("skip_type","")
                                iv = result.get("interval",{})
                                s  = iv.get("startTime") or iv.get("start_time",0)
                                e  = iv.get("endTime")   or iv.get("end_time",0)
                                if t in ("op","mixed-op"):  ep["intro"] = {"start":s,"end":e}
                                if t in ("ed","mixed-ed"):  ep["outro"] = {"start":s,"end":e}
                        time.sleep(0.12)
                    except: pass
                ts_count = sum(1 for ep in episodes if ep.get("intro") or ep.get("outro"))
                self._log(job, f"✓ AniSkip: {ts_count}/{len(episodes)} episodes")

            # Generate default cover if no MAL cover
            cover_url = job.get("coverUrl")
            if not cover_url:
                cover_url = self._generate_default_cover(job["title"], series_id)

            series = {
                "id":          series_id,
                "title":       job["title"],
                "malId":       job.get("malId"),
                "cover":       cover_url,
                "folderPath":  str(out_dir),
                "subsPathEn":  str(sub_dir_en) if sub_dir_en.exists() and any(sub_dir_en.iterdir()) else None,
                "subsPathDe":  str(sub_dir_de) if sub_dir_de.exists() and any(sub_dir_de.iterdir()) else None,
                "nextSeriesId": None,  # can be linked later for season continuation
                "episodes":    episodes,
                "createdAt":   time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "updatedAt":   time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }

            # Save to library
            lib = read_json(LIBRARY_FILE, [])
            lib.append(series)
            LIBRARY_FILE.write_text(json.dumps(lib, ensure_ascii=False, indent=2), encoding="utf-8")

            job["status"]    = "done"
            job["progress"]  = 100
            job["series_id"] = series_id
            self._log(job, f"✓ Done! Added '{job['title']}' with {len(episodes)} episodes")

        except Exception as e:
            job["status"] = "error"
            self._log(job, f"✗ Pipeline error: {e}")
            import traceback
            self._log(job, traceback.format_exc()[-500:])

    def _fingerprint_episodes(self, files: list, job: dict) -> dict:
        """
        Detect intro/outro by comparing audio fingerprints between adjacent episodes.
        Uses fpcalc (Chromaprint) to generate fingerprints, then finds matching
        audio segments. Compares each episode with N-1, N+1, N+2 neighbors so
        arc changes (One Piece style) are handled correctly.
        """
        results = {}

        if not shutil.which("fpcalc"):
            self._log(job, "⚠ fpcalc not found — install: winget install Chromaprint.fpcalc")
            self._log(job, "  Skipping fingerprint detection")
            return results

        # Extract fingerprints for each episode
        # fpcalc outputs a raw chromaprint fingerprint as integers
        fingerprints = {}  # filename → {duration, fp: list[int]}

        for i, fpath in enumerate(files):
            job["progress"] = int((i / max(len(files),1)) * 50)
            self._log(job, f"  Fingerprinting ({i+1}/{len(files)}): {fpath.name}")
            try:
                r = subprocess.run(
                    ["fpcalc", "-raw", "-json", str(fpath)],
                    capture_output=True, text=True, timeout=120
                )
                if r.returncode != 0: continue
                data = json.loads(r.stdout)
                fingerprints[fpath.name] = {
                    "duration": data.get("duration", 0),
                    "fp":       data.get("fingerprint", []),
                    "path":     fpath,
                }
            except Exception as e:
                self._log(job, f"  ✗ fpcalc failed: {e}")
                continue

        if len(fingerprints) < 2:
            self._log(job, "  Not enough fingerprints to compare")
            return results

        # Compare each episode with its neighbors to find matching segments
        # Each fingerprint int represents ~0.1238s of audio (chromaprint default)
        SAMPLE_RATE = 1 / 0.1238  # ~8.08 samples per second

        def xcorr(a, b):
            """Cross-correlation of two integer lists — returns (offset, score)."""
            if not a or not b: return 0, 0.0
            best_score, best_off = 0.0, 0
            # Only check first 400 samples (~50s) for intro, last 400 for outro
            la, lb = min(len(a), 400), min(len(b), 400)
            for off in range(-la//4, la//4):
                matches = sum(
                    bin(a[j] ^ b[j+off]).count('0')  # matching bits
                    for j in range(la)
                    if 0 <= j+off < lb
                ) 
                score = matches / (32 * la)
                if score > best_score:
                    best_score, best_off = score, off
            return best_off, best_score

        fnames = [f.name for f in files if f.name in fingerprints]

        for i, fname in enumerate(fnames):
            job["progress"] = 50 + int((i / max(len(fnames),1)) * 50)
            fp_data = fingerprints[fname]
            fp      = fp_data["fp"]
            dur     = fp_data["duration"]
            n       = len(fp)

            intro_votes = []
            outro_votes = []

            # Compare with neighbors: i-2, i-1, i+1, i+2
            for j in [i-2, i-1, i+1, i+2]:
                if j < 0 or j >= len(fnames): continue
                nbr_name = fnames[j]
                if nbr_name not in fingerprints: continue
                nbr_fp  = fingerprints[nbr_name]["fp"]
                nbr_dur = fingerprints[nbr_name]["duration"]

                # Compare intro region: first 25% of episode (max 3 min)
                intro_samples = min(int(SAMPLE_RATE * min(dur * 0.25, 180)), n, len(nbr_fp))
                intro_a = fp[:intro_samples]
                intro_b = nbr_fp[:intro_samples]

                # Find best matching window in intro region
                best_start, best_end, best_score = 0, 0, 0.0
                win = min(120, intro_samples // 2)  # ~15s window
                if win > 10:
                    for start in range(0, intro_samples - win, max(1, win//4)):
                        seg_a = intro_a[start:start+win]
                        for start_b in range(0, len(intro_b) - win, max(1, win//4)):
                            seg_b = intro_b[start_b:start_b+win]
                            score = sum(bin(a^b).count('0') for a,b in zip(seg_a,seg_b)) / (32*win)
                            if score > best_score and score > 0.55:
                                best_score = score
                                best_start = start / SAMPLE_RATE
                                best_end   = (start + win) / SAMPLE_RATE
                    if best_score > 0.55:
                        intro_votes.append((best_start, best_end, best_score))

                # Compare outro region: last 25% of episode (max 5 min)
                outro_samples = min(int(SAMPLE_RATE * min(dur * 0.25, 300)), n, len(nbr_fp))
                outro_a = fp[-outro_samples:]
                outro_b = nbr_fp[-outro_samples:]
                best_start, best_end, best_score = 0, 0, 0.0
                if win > 10:
                    for start in range(0, outro_samples - win, max(1, win//4)):
                        seg_a = outro_a[start:start+win]
                        for start_b in range(0, len(outro_b) - win, max(1, win//4)):
                            seg_b = outro_b[start_b:start_b+win]
                            score = sum(bin(a^b).count('0') for a,b in zip(seg_a,seg_b)) / (32*win)
                            if score > best_score and score > 0.55:
                                best_score = score
                                # Convert from end-relative to absolute time
                                abs_start = dur - (outro_samples / SAMPLE_RATE) + (start / SAMPLE_RATE)
                                abs_end   = abs_start + (win / SAMPLE_RATE)
                                best_start = abs_start
                                best_end   = abs_end
                    if best_score > 0.55:
                        outro_votes.append((best_start, best_end, best_score))

            # Aggregate votes — take median of start/end times weighted by score
            if intro_votes:
                intro_votes.sort(key=lambda x: -x[2])
                # Take the most confident vote
                intro_start = round(intro_votes[0][0], 2)
                intro_end   = round(intro_votes[0][1], 2)
                results.setdefault(fname, {})["intro"] = {"start": intro_start, "end": intro_end}
                self._log(job, f"  ✓ {fname}: intro {intro_start:.1f}s–{intro_end:.1f}s (score:{intro_votes[0][2]:.2f})")

            if outro_votes:
                outro_votes.sort(key=lambda x: -x[2])
                outro_start = round(outro_votes[0][0], 2)
                outro_end   = round(min(outro_votes[0][1], dur - 1), 2)
                results.setdefault(fname, {})["outro"] = {"start": outro_start, "end": outro_end}
                self._log(job, f"  ✓ {fname}: outro {outro_start:.1f}s–{outro_end:.1f}s (score:{outro_votes[0][2]:.2f})")

        return results

    def _fingerprint_episodes(self, files: list, job: dict) -> dict:
        """
        Detect intro/outro timestamps using audio fingerprinting.
        Works for shows with changing intros (One Piece arcs) by clustering
        episodes that share the same fingerprint.

        Returns: {filename: {"intro": {"start":s,"end":e}, "outro": ...}}
        """
        import numpy as np

        SAMPLE_RATE  = 8000    # Hz — low rate is fine for fingerprinting
        WIN_SECS     = 0.5     # fingerprint window size
        INTRO_SEARCH = 300     # search first N seconds for intro
        OUTRO_SEARCH = 300     # search last N seconds for outro
        MIN_MATCH    = 60      # minimum matching segment length (seconds)
        THRESHOLD    = 0.70    # fingerprint similarity threshold

        def extract_pcm(path: Path, start: float, duration: float) -> np.ndarray | None:
            """Extract raw PCM audio using FFmpeg."""
            cmd = [
                "ffmpeg", "-v", "quiet",
                "-ss", str(start), "-t", str(duration),
                "-i", str(path),
                "-ac", "1", "-ar", str(SAMPLE_RATE),
                "-f", "f32le", "pipe:1"
            ]
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=60)
                if r.returncode != 0 or not r.stdout: return None
                return np.frombuffer(r.stdout, dtype=np.float32)
            except: return None

        def make_fingerprint(pcm: np.ndarray) -> np.ndarray:
            """Convert PCM to energy fingerprint: RMS per window."""
            samples_per_win = int(SAMPLE_RATE * WIN_SECS)
            n_wins = len(pcm) // samples_per_win
            if n_wins == 0: return np.array([])
            fp = np.zeros(n_wins)
            for i in range(n_wins):
                chunk = pcm[i*samples_per_win:(i+1)*samples_per_win]
                fp[i] = np.sqrt(np.mean(chunk**2)) if len(chunk) > 0 else 0
            # Normalize
            mx = fp.max()
            if mx > 0: fp = fp / mx
            return fp

        def cross_correlate(a: np.ndarray, b: np.ndarray) -> tuple[float, int]:
            """Find best alignment between two fingerprints. Returns (score, offset)."""
            if len(a) == 0 or len(b) == 0: return 0.0, 0
            # Use shorter as template
            if len(a) > len(b): a, b = b, a
            best_score, best_off = 0.0, 0
            # Slide a over b
            for off in range(len(b) - len(a) + 1):
                segment = b[off:off+len(a)]
                # Pearson correlation
                if segment.std() > 0.001 and a.std() > 0.001:
                    score = float(np.corrcoef(a, segment)[0,1])
                    if score > best_score:
                        best_score, best_off = score, off
            return best_score, best_off

        def find_common_segment(fps: list[np.ndarray], threshold: float) -> tuple[int, int] | None:
            """
            Find a window range common to most fingerprints.
            Returns (start_win, end_win) in fingerprint windows, or None.
            """
            if len(fps) < 2: return None
            ref = fps[0]
            matches = []
            for fp in fps[1:]:
                score, off = cross_correlate(ref, fp)
                if score >= threshold:
                    matches.append(off)
            if len(matches) < max(1, len(fps) // 2): return None
            # Find the window range in ref that best matches others
            best_len = min(int(MIN_MATCH / WIN_SECS), len(ref))
            return (0, best_len)

        results = {}

        # ── Extract fingerprints for intro region ──────────────────────────
        self._log(job, f"  Fingerprinting {len(files)} episodes (intro region)…")
        intro_fps = {}
        for i, f in enumerate(files):
            job["progress"] = int((i / len(files)) * 50)
            if not f.exists(): continue
            pcm = extract_pcm(f, 0, INTRO_SEARCH)
            if pcm is not None and len(pcm) > 0:
                intro_fps[f.name] = make_fingerprint(pcm)
                self._log(job, f"  ✓ Intro FP: {f.name} ({len(intro_fps[f.name])} windows)")
            else:
                self._log(job, f"  ✗ Could not extract audio: {f.name}")

        # ── Cluster episodes by intro fingerprint ──────────────────────────
        # Group episodes that share similar intros (handles arc changes)
        clusters_intro: list[list[str]] = []
        assigned = set()
        names = list(intro_fps.keys())

        for i, name in enumerate(names):
            if name in assigned: continue
            cluster = [name]
            assigned.add(name)
            for j, other in enumerate(names):
                if j <= i or other in assigned: continue
                score, _ = cross_correlate(intro_fps[name], intro_fps[other])
                if score >= THRESHOLD:
                    cluster.append(other)
                    assigned.add(other)
            clusters_intro.append(cluster)

        self._log(job, f"  Found {len(clusters_intro)} intro cluster(s)")

        # ── Find common segment within each cluster ────────────────────────
        for cluster in clusters_intro:
            fps = [intro_fps[n] for n in cluster if n in intro_fps]
            if len(fps) < 2:
                # Single episode in cluster — try to detect by energy pattern
                # Look for sustained audio section (typical of OP themes)
                fp = fps[0] if fps else None
                if fp is not None and len(fp) > int(20/WIN_SECS):
                    # Find first sustained high-energy region ≥ 30s
                    wins_30 = int(30/WIN_SECS)
                    for start_w in range(min(int(60/WIN_SECS), len(fp)-wins_30)):
                        chunk = fp[start_w:start_w+wins_30]
                        if chunk.mean() > 0.3:
                            end_w = start_w + int(90/WIN_SECS)
                            for n in cluster:
                                results.setdefault(n, {})["intro"] = {
                                    "start": round(start_w * WIN_SECS, 2),
                                    "end":   round(min(end_w * WIN_SECS, INTRO_SEARCH), 2)
                                }
                            break
                continue

            seg = find_common_segment(fps, THRESHOLD)
            if seg:
                start_s = round(seg[0] * WIN_SECS, 2)
                end_s   = round(seg[1] * WIN_SECS, 2)
                for n in cluster:
                    results.setdefault(n, {})["intro"] = {"start": start_s, "end": end_s}
                self._log(job, f"  Intro cluster ({len(cluster)} eps): {start_s}s–{end_s}s")

        # ── Extract fingerprints for outro region ──────────────────────────
        self._log(job, f"  Fingerprinting outro region…")
        outro_fps = {}
        for i, f in enumerate(files):
            job["progress"] = 50 + int((i / len(files)) * 40)
            if not f.exists(): continue
            dur = _duration_cache.get(str(f), 0.0)
            outro_start = max(0, dur - OUTRO_SEARCH) if dur > OUTRO_SEARCH else 0
            pcm = extract_pcm(f, outro_start, OUTRO_SEARCH)
            if pcm is not None and len(pcm) > 0:
                outro_fps[f.name] = (make_fingerprint(pcm), outro_start)

        # ── Cluster and detect outros ──────────────────────────────────────
        clusters_outro: list[list[str]] = []
        assigned2 = set()
        onames = list(outro_fps.keys())
        for i, name in enumerate(onames):
            if name in assigned2: continue
            cluster = [name]
            assigned2.add(name)
            fp_a = outro_fps[name][0]
            for other in onames[i+1:]:
                if other in assigned2: continue
                score, _ = cross_correlate(fp_a, outro_fps[other][0])
                if score >= THRESHOLD:
                    cluster.append(other)
                    assigned2.add(other)
            clusters_outro.append(cluster)

        self._log(job, f"  Found {len(clusters_outro)} outro cluster(s)")

        for cluster in clusters_outro:
            fps   = [outro_fps[n][0] for n in cluster if n in outro_fps]
            offsets = [outro_fps[n][1] for n in cluster if n in outro_fps]
            if len(fps) < 2: continue
            seg = find_common_segment(fps, THRESHOLD)
            if seg and offsets:
                base_off = offsets[0]
                start_s  = round(base_off + seg[0] * WIN_SECS, 2)
                end_s    = round(base_off + seg[1] * WIN_SECS, 2)
                for n in cluster:
                    ep_off = outro_fps[n][1] if n in outro_fps else base_off
                    results.setdefault(n, {})["outro"] = {
                        "start": round(ep_off + seg[0] * WIN_SECS, 2),
                        "end":   round(ep_off + seg[1] * WIN_SECS, 2)
                    }
                self._log(job, f"  Outro cluster ({len(cluster)} eps): {start_s}s–{end_s}s")

        job["progress"] = 100
        return results

    def _extract_subs(self, mkv: Path, en_dir: Path, de_dir: Path):
        """Extract EN and DE subtitle tracks from MKV using ffprobe + ffmpeg."""
        try:
            # Probe subtitle streams
            r = subprocess.run(
                ["ffprobe","-v","quiet","-print_format","json","-show_streams",
                 "-select_streams","s", str(mkv)],
                capture_output=True, text=True, timeout=15)
            streams = json.loads(r.stdout).get("streams",[])
        except: return

        for s in streams:
            idx  = s.get("index")
            tags = s.get("tags",{})
            lang = (tags.get("language") or tags.get("LANGUAGE","")).lower()
            title= (tags.get("title") or tags.get("TITLE","")).lower()
            codec= s.get("codec_name","").lower()

            # Determine language
            is_en = lang in ("eng","en") or "english" in title or "eng" in title
            is_de = lang in ("ger","deu","de") or any(x in title for x in ("german","deutsch","ger","deu"))

            if not is_en and not is_de: continue

            # Choose output format
            ext = "ass" if codec in ("ass","ssa") else "srt" if codec in ("subrip","srt") else "srt"
            suffix = "en" if is_en else "de"
            out_dir = en_dir if is_en else de_dir
            out_file = out_dir / f"{mkv.stem}.{suffix}.{ext}"

            # Only extract if not already done
            if out_file.exists(): continue

            cmd = ["ffmpeg","-y","-i",str(mkv),"-map",f"0:{idx}","-c:s","copy",str(out_file)]
            r = subprocess.run(cmd, capture_output=True, timeout=60)
            if r.returncode != 0 and ext == "srt":
                # Try with srt conversion
                cmd[-1] = str(out_file)
                cmd[-2] = "srt"
                subprocess.run(cmd, capture_output=True, timeout=60)

    def _torrent_get_status(self, qs):
        """GET handler for torrent status."""
        job_id = qs.get("id",[""])[0]
        job = Handler._torrent_jobs.get(job_id)
        if not job: self.json_resp({"ok":False,"error":"Job not found"}); return
        self.json_resp({
            "ok":True, "id":job_id, "title":job["title"],
            "status":job["status"], "progress":job["progress"],
            "log":job["log"][-50:], "series_id":job.get("series_id"),
            "dl_done":  job.get("dl_done",""),
            "dl_total": job.get("dl_total",""),
            "dl_speed": job.get("dl_speed",""),
            "dl_eta":   job.get("dl_eta",""),
        })

    def _convert_file(self):
        """Convert a single video file to H.264 MP4 using GPU if available."""
        try:
            body = json.loads(self.read_body())
            inp  = Path(body["input"])
            if not inp.exists():
                self.json_resp({"ok":False,"error":f"File not found: {inp}"}); return

            out_dir = Path(body["outputDir"]) if body.get("outputDir") else inp.parent
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / (inp.stem + ".mp4")

            # Skip if already converted
            if out.exists() and out.stat().st_mtime > inp.stat().st_mtime:
                self.json_resp({"ok":True,"output":str(out),"skipped":True}); return

            quality = int(body.get("quality", 20))
            gpu = _gpu_encoder_cache.get("enc","")

            if gpu and "nvenc" in gpu:
                vid_args = ["-c:v","h264_nvenc","-preset","p4","-cq",str(quality),
                            "-vf","format=yuv420p"]
            elif gpu and "amf" in gpu:
                vid_args = ["-c:v","h264_amf","-quality","balanced",
                            "-vf","format=yuv420p"]
            elif gpu and "qsv" in gpu:
                vid_args = ["-c:v","h264_qsv","-global_quality",str(quality),
                            "-vf","format=yuv420p"]
            else:
                vid_args = ["-c:v","libx264","-preset","fast","-crf",str(quality)]

            cmd = [
                "ffmpeg", "-y",
                "-i", str(inp),
                *vid_args,
                "-c:a", "aac", "-b:a", "192k", "-ac", "2",
                "-movflags", "+faststart",
                str(out)
            ]
            print(f"  [CONV] {inp.name} → {out.name} ({gpu or 'CPU'})")

            # Run in a result holder so we can respond from this thread
            result = {}
            def run():
                # Wait for any active HLS transcoding to start before grabbing GPU
                # This ensures playback isn't interrupted by conversion startup
                _gpu_sem.acquire()
                try:
                    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                    Handler._conv_proc = proc
                finally:
                    _gpu_sem.release()  # Release so HLS can start new transcoders
                stdout, _ = proc.communicate()
                Handler._conv_proc = None
                result["returncode"] = proc.returncode
                result["stdout"] = stdout.decode(errors="replace")

            t = threading.Thread(target=run, daemon=True)
            t.start()
            t.join()  # Wait for completion — client also waits (one file at a time)

            if result.get("returncode") == 0:
                print(f"  [CONV] ✓ {out.name}")
                self.json_resp({"ok":True,"output":str(out)})
            else:
                lines = result.get("stdout","").strip().splitlines()
                err = " | ".join(lines[-3:]) if lines else "Unknown error"
                print(f"  [CONV] ✗ {err}")
                self.json_resp({"ok":False,"error":err})
        except Exception as e:
            self.json_resp({"ok":False,"error":str(e)})

    def _convert_stop(self):
        """Kill the current conversion process."""
        proc = Handler._conv_proc
        if proc and proc.poll() is None:
            proc.terminate()
            print("  [CONV] Stopped by user")
        self.json_resp({"ok":True})

    def _drives(self):
        roots = []
        if IS_WINDOWS:
            import string
            for l in string.ascii_uppercase:
                try:
                    p = Path(f"{l}:\\")
                    if p.exists(): roots.append({"name":f"{l}:\\","path":str(p)})
                except: pass
        else:
            for c in [Path.home(), Path("/media"), Path("/mnt"), Path("/home")]:
                if c.exists(): roots.append({"name":str(c),"path":str(c)})
        self.json_resp(roots)

    def _probe_duration_ep(self, file_path: str):
        """Return video duration in seconds using ffprobe."""
        if not file_path:
            self.send_error(400, "path required"); return
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            self.send_error(404, f"Not found: {file_path}"); return
        try:
            r = subprocess.run(
                ["ffprobe","-v","quiet","-print_format","json","-show_format",str(p)],
                capture_output=True, text=True, timeout=15)
            dur = float(json.loads(r.stdout).get("format",{}).get("duration",0))
            self.json_resp({"duration": round(dur, 3), "path": str(p)})
        except Exception as e:
            self.json_resp({"duration": 0, "error": str(e)})

    def _browse(self, dir_path: str):
        if not dir_path: self.send_error(400,"dir required"); return
        p = Path(dir_path)
        # If path doesn't exist, try to find it under common media locations
        if not p.exists() or not p.is_dir():
            found = None
            search_roots = []
            if IS_WINDOWS:
                import string
                for l in string.ascii_uppercase:
                    for sub in ["Videos","video","Media","media","Anime","anime","Downloads",""]:
                        base = Path(f"{l}:\\{sub}") if sub else Path(f"{l}:\\")
                        if base.exists(): search_roots.append(base)
            else:
                for r in [Path.home(), Path("/media"), Path("/mnt")]:
                    if r.exists(): search_roots.append(r)
            name_lower = p.name.lower()
            for root in search_roots:
                try:
                    for entry in root.iterdir():
                        if entry.is_dir() and entry.name.lower() == name_lower:
                            found = entry; break
                except: pass
                if found: break
            if found:
                p = found
            else:
                self.send_error(404, f"Folder not found: {dir_path}"); return
        VIDEO = {".mkv",".mp4",".avi",".mov",".wmv",".m4v",".webm"}
        SUB   = {".srt",".vtt",".ass",".ssa"}
        dirs,videos,subs,jsons = [],[],[],[]
        try:
            for e in sorted(p.iterdir(), key=lambda x:(not x.is_dir(), x.name.lower())):
                if e.name.startswith("."): continue
                try:
                    ext = e.suffix.lower()
                    if e.is_dir():
                        dirs.append({"name":e.name,"path":str(e)})
                    elif e.is_file():
                        item = {"name":e.name,"path":str(e),"size":e.stat().st_size}
                        if ext in VIDEO:                    videos.append(item)
                        elif ext in SUB:                    subs.append(item)
                        elif e.name.endswith(".intro.json"): jsons.append(item)
                except: pass
        except PermissionError: self.send_error(403,"Permission denied"); return
        self.json_resp({
            "path": str(p), "name": p.name,
            "parent": str(p.parent) if p.parent != p else None,
            "dirs": dirs, "videos": videos, "subs": subs, "jsons": jsons,
        })

    def _serve_sub_as_vtt(self, file_path: str):
        """Serve a subtitle file converted to WebVTT format for browser <track> elements."""
        if not file_path: self.send_error(400, "path required"); return
        p = Path(file_path)
        if not p.exists() or not p.is_file(): self.send_error(404, f"Not found: {file_path}"); return

        ext = p.suffix.lower()
        raw = p.read_text(encoding="utf-8-sig", errors="replace")

        if ext == ".vtt":
            vtt = raw
        elif ext in (".srt",):
            vtt = self._srt_to_vtt(raw)
        elif ext in (".ass", ".ssa"):
            vtt = self._ass_to_vtt(raw)
        else:
            vtt = raw  # serve as-is and hope for the best

        body = vtt.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/vtt; charset=utf-8")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        for k,v in SECURITY_HEADERS.items(): self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _srt_to_vtt(srt: str) -> str:
        """Convert SRT subtitle text to WebVTT."""
        lines = ["WEBVTT", ""]
        for line in srt.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            # Convert SRT timestamps: 00:01:23,456 → 00:01:23.456
            lines.append(re.sub(r"(\d{2}:\d{2}:\d{2}),(\d{3})", r"\1.\2", line))
        return "\n".join(lines)

    @staticmethod
    def _ass_to_vtt(ass: str) -> str:
        """Convert ASS/SSA subtitle text to WebVTT (strips formatting tags)."""
        lines = ["WEBVTT", ""]
        in_events = False
        fmt_indices = {}  # column name → index

        for raw_line in ass.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
            line = raw_line.strip()
            if line.lower() == "[events]":
                in_events = True
                continue
            if line.startswith("[") and line != "[Events]":
                in_events = False
                continue
            if not in_events:
                continue
            if line.lower().startswith("format:"):
                cols = [c.strip().lower() for c in line[7:].split(",")]
                fmt_indices = {c: i for i, c in enumerate(cols)}
                continue
            if not line.lower().startswith("dialogue:"):
                continue

            parts = line[9:].split(",", len(fmt_indices) - 1)
            if len(parts) < len(fmt_indices):
                continue

            try:
                start = parts[fmt_indices.get("start", 1)].strip()
                end   = parts[fmt_indices.get("end",   2)].strip()
                text  = parts[fmt_indices.get("text",  len(parts)-1)].strip()

                # Convert ASS time H:MM:SS.cc → HH:MM:SS.ccc
                def ass_time(t):
                    h, m, rest = t.split(":")
                    s, cs = rest.split(".")
                    ms = str(int(cs) * 10).zfill(3)
                    return f"{int(h):02d}:{m}:{s}.{ms}"

                start_vtt = ass_time(start)
                end_vtt   = ass_time(end)

                # Strip ASS override tags like {\an8}, {\b1}, {\pos(...)}, etc.
                text = re.sub(r"\{[^}]*\}", "", text)
                # Convert ASS newlines \N \n to actual newlines
                text = text.replace("\\N", "\n").replace("\\n", "\n")
                # Strip remaining backslash escapes
                text = re.sub(r"\\.", "", text)
                text = text.strip()
                if not text:
                    continue

                lines.append(f"{start_vtt} --> {end_vtt}")
                lines.append(text)
                lines.append("")
            except Exception:
                continue

        return "\n".join(lines)

    def _serve_file(self, file_path: str):
        if not file_path: self.send_error(400,"path required"); return
        p = Path(file_path)
        if not p.exists() or not p.is_file(): self.send_error(404, f"Not found: {file_path}"); return
        # Block video streaming — must use HLS
        if p.suffix.lower() in {".mkv",".mp4",".avi",".mov",".wmv",".m4v",".webm"}:
            self.json_resp({"error":"Use /api/hls/start for video"}, 400); return
        mime, _ = mimetypes.guess_type(str(p))
        size = p.stat().st_size
        # Range support (for large SRT files etc.)
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)", rng)
            if m:
                start = int(m.group(1)) if m.group(1) else 0
                end   = int(m.group(2)) if m.group(2) else size-1
                end   = min(end, size-1)
                length = end-start+1
                self.send_response(206)
                self.send_header("Content-Type", mime or "application/octet-stream")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges","bytes")
                for k,v in SECURITY_HEADERS.items(): self.send_header(k,v)
                self.end_headers()
                with open(p,"rb") as f:
                    f.seek(start); rem=length
                    while rem>0:
                        chunk=f.read(min(65536,rem))
                        if not chunk: break
                        self.wfile.write(chunk); rem-=len(chunk)
                return
        self.base_headers(200, mime or "application/octet-stream",
            extra={"Accept-Ranges":"bytes"}, length=size)
        with open(p,"rb") as f:
            while True:
                chunk=f.read(65536)
                if not chunk: break
                self.wfile.write(chunk)


# ══════════════════════════════════════════════════════════════════════════════
#  MAIN
# ══════════════════════════════════════════════════════════════════════════════
def get_all_ips():
    ips = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8",80))
            ip = s.getsockname()[0]
            if not ip.startswith("127."): ips.append(ip)
    except: pass
    if IS_WINDOWS:
        try:
            r = subprocess.run(["ipconfig"], capture_output=True, timeout=3,
                               encoding="cp850", errors="replace")
            for m in re.finditer(r"IPv4[^:]*:\s*([\d.]+)", r.stdout):
                ip = m.group(1).strip()
                if ip not in ips and not ip.startswith(("127.","169.254.")): ips.append(ip)
        except: pass
    return ips or ["127.0.0.1"]

def open_firewall(port):
    name = f"OkamiPlayer-{port}"
    try:
        r = subprocess.run(["netsh","advfirewall","firewall","show","rule",f"name={name}"],
                           capture_output=True, text=True, timeout=5)
        if r.returncode!=0 or "No rules match" in r.stdout:
            subprocess.run(["netsh","advfirewall","firewall","add","rule",
                            f"name={name}","dir=in","action=allow","protocol=TCP",
                            f"localport={port}","profile=private,public"],
                           capture_output=True, timeout=5)
            print(f"  ✓  Firewall rule added for port {port}")
        else:
            print(f"  ✓  Firewall already open for port {port}")
    except Exception as e:
        print(f"  ⚠  Firewall: {e}  (run as Administrator if needed)")

def main():
    _load_admin_credentials()
    parser = argparse.ArgumentParser(description="EasyStream Server")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    port = args.port

    # Check files
    missing = []
    for f in [PLAYER_FILE, ADMIN_FILE]:
        if not f.exists(): missing.append(f.name)
    if missing:
        print(f"\n  ⚠  Missing files: {', '.join(missing)}")
        print(f"     Put them in: {SCRIPT_DIR}\n")

    # Enable Windows long path support (avoids 260-char limit for deep torrent folders)
    if IS_WINDOWS:
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\FileSystem", 0, winreg.KEY_SET_VALUE)
            winreg.SetValueEx(key, "LongPathsEnabled", 0, winreg.REG_DWORD, 1)
            winreg.CloseKey(key)
        except Exception:
            pass  # Requires admin rights — silently skip if not available

    # Extend PATH to find ffmpeg/aria2c placed next to server or in common locations
    import os as _os
    extra_paths = [str(SCRIPT_DIR)]
    if IS_WINDOWS:
        # Common Windows FFmpeg install locations
        extra_paths += [
            str(SCRIPT_DIR / "bin"),
            r"C:\ffmpeg\bin",
            r"C:\Program Files\ffmpeg\bin",
            r"C:\Program Files (x86)\ffmpeg\bin",
            str(Path.home() / "ffmpeg" / "bin"),
        ]
    _os.environ["PATH"] = _os.pathsep.join(extra_paths) + _os.pathsep + _os.environ.get("PATH","")

    # Check FFmpeg
    has_ffmpeg = bool(shutil.which("ffmpeg"))
    if not has_ffmpeg:
        print("\n  ⚠  FFmpeg not found — video streaming won't work.")
        print("     Install: winget install ffmpeg   or   https://ffmpeg.org/download.html")
        print("     Or place ffmpeg.exe + ffprobe.exe in:", SCRIPT_DIR, "\n")

    # Detect GPU encoder upfront so it's ready for first play
    print()
    print("  Detecting GPU encoder…")
    gpu = _detect_gpu_encoder()
    _gpu_encoder_cache["enc"] = gpu
    if gpu:
        print(f"  GPU encoding active: {gpu}")
    print()

    try:
        server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        server.daemon_threads = True  # threads die when server stops, no zombie threads
    except OSError as e:
        print(f"\n  ✗  Cannot start on port {port}: {e}")
        print(f"     Try: python okami_server.py --port 8090\n")
        if IS_WINDOWS: input("Press Enter to exit...")
        sys.exit(1)

    ips = get_all_ips()
    port_s = f":{port}" if port not in (80,443) else ""

    if IS_WINDOWS: open_firewall(port)

    print()
    print("  ▶  EasyStream Server")
    print("  ══════════════════════════════════════════════")
    print(f"  Player   →  http://localhost{port_s}/player")
    print(f"  Admin    →  http://localhost{port_s}/admin  (localhost only)")
    print(f"  Troll    →  http://localhost{port_s}/troll  (localhost only)")
    print()
    if ips:
        print("  From phone / TV (same WiFi):")
        for ip in ips:
            print(f"             →  http://{ip}{port_s}/player")
        print()
    print(f"  FFmpeg:  {'✓ ready' if has_ffmpeg else '✗ not found'}")
    print(f"  Data:    {SCRIPT_DIR}")
    print()
    print(f"  Test connection: http://{ip}{port_s}/ping")
    print("  Close this window to stop.")
    print()

    if not args.no_browser:
        def _open():
            time.sleep(1.0)
            webbrowser.open(f"http://localhost{port_s}/player")
        threading.Thread(target=_open, daemon=True).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n  Stopped.")
    finally:
        if IS_WINDOWS: input("\nPress Enter to exit...")

if __name__ == "__main__":
    main()

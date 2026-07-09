# EasyStream — Private Streaming Server

A self-hosted streaming platform for your media library.

## Quick Start

### Windows
Double-click `START_SERVER.bat`

### Linux / Mac
```bash
chmod +x start_server.sh
./start_server.sh
```

Then open: http://localhost:8080/player

## Requirements
- Python 3.10+
- FFmpeg (in PATH or same folder as server)

## Structure
```
easystream/
├── server/
│   └── okami_server.py     ← Main server
├── web/
│   ├── pages/              ← HTML pages
│   ├── css/                ← Stylesheets
│   └── js/                 ← Scripts
├── START_SERVER.bat         ← Windows launcher
└── start_server.sh          ← Linux/Mac launcher
```

## Data files (auto-created in server/)
- `library.json`      — Your series list
- `profiles.json`     — User profiles
- `progress_*.json`   — Per-user watch progress
- `friends.json`      — Friend connections
- `messages.json`     — Chat messages
- `reviews.json`      — Star ratings
- `avatars/`          — Profile pictures
- `banners/`          — Profile banners
- `sessions/`         — Auth sessions

## Features
- HLS streaming with GPU acceleration (NVENC/VAAPI)
- User accounts with profiles, avatars, banners
- Friends system with chat and online presence
- Series ratings (star system)
- Watch progress sync across devices
- Top 10 favourites on profile
- Watching / Finished tracking
- Filter by genre, type, status, decade
- Storage usage display
- Admin panel + troll panel

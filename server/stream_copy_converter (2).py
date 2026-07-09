#!/usr/bin/env python3
"""
Stream Copy Converter
Converts all video files in a folder to H.264 stream copy (MKV),
then deletes the originals when done.
Requires: ffmpeg installed and accessible in PATH
"""

import tkinter as tk
from tkinter import filedialog, scrolledtext
import threading
import subprocess
import os
import sys
from pathlib import Path

def find_ffmpeg() -> str:
    """Return path to ffmpeg: prefer same folder as this script, fall back to PATH."""
    script_dir = Path(sys.executable if getattr(sys, "frozen", False) else __file__).parent
    for name in ("ffmpeg", "ffmpeg.exe"):
        local = script_dir / name
        if local.is_file():
            return str(local)
    return "ffmpeg"

VIDEO_EXTENSIONS = {
    ".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv",
    ".webm", ".m4v", ".ts", ".m2ts", ".mts", ".vob",
    ".mpg", ".mpeg", ".3gp", ".ogv", ".rmvb", ".rm"
}

BG       = "#0f0f0f"
SURFACE  = "#1a1a1a"
BORDER   = "#2a2a2a"
ACCENT   = "#e8ff47"
TEXT     = "#f0f0f0"
MUTED    = "#888888"
SUCCESS  = "#47ff8a"
DANGER   = "#ff4747"
WARN     = "#ffaa47"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Stream Copy Converter")
        self.configure(bg=BG)
        self.resizable(True, True)
        self.minsize(700, 520)

        self.folder_var    = tk.StringVar()
        self.ffmpeg_var    = tk.StringVar(value=find_ffmpeg())
        self.delete_var    = tk.BooleanVar(value=True)
        self.running       = False
        self.stop_flag     = False
        self.total_files   = 0
        self.done_files    = 0

        self._build_ui()
        self._center()

    def _center(self):
        self.update_idletasks()
        w, h = 740, 560
        x = (self.winfo_screenwidth()  - w) // 2
        y = (self.winfo_screenheight() - h) // 2
        self.geometry(f"{w}x{h}+{x}+{y}")

    def _build_ui(self):
        pad = dict(padx=20)

        # ── Header ──────────────────────────────────────────────
        hdr = tk.Frame(self, bg=BG)
        hdr.pack(fill="x", pady=(24, 0), **pad)

        tk.Label(hdr, text="STREAM COPY", font=("Courier New", 22, "bold"),
                 bg=BG, fg=ACCENT).pack(side="left")
        tk.Label(hdr, text="  CONVERTER", font=("Courier New", 22),
                 bg=BG, fg=TEXT).pack(side="left")

        tk.Label(self,
                 text="Remux all videos in a folder using ffmpeg stream copy → MKV",
                 font=("Courier New", 10), bg=BG, fg=MUTED).pack(anchor="w", pady=(4,0), **pad)

        # ── Divider ──────────────────────────────────────────────
        tk.Frame(self, bg=BORDER, height=1).pack(fill="x", pady=16, **pad)

        # ── Folder picker ────────────────────────────────────────
        row = tk.Frame(self, bg=BG)
        row.pack(fill="x", **pad)

        tk.Label(row, text="FOLDER", font=("Courier New", 9, "bold"),
                 bg=BG, fg=MUTED).pack(anchor="w")

        inner = tk.Frame(row, bg=SURFACE, highlightbackground=BORDER,
                         highlightthickness=1)
        inner.pack(fill="x", pady=(4,0))

        self.folder_entry = tk.Entry(
            inner, textvariable=self.folder_var,
            font=("Courier New", 11), bg=SURFACE, fg=TEXT,
            insertbackground=ACCENT, relief="flat",
            bd=0, highlightthickness=0
        )
        self.folder_entry.pack(side="left", fill="x", expand=True, ipady=10, padx=12)

        tk.Button(
            inner, text="BROWSE", font=("Courier New", 9, "bold"),
            bg=ACCENT, fg=BG, relief="flat", bd=0, cursor="hand2",
            activebackground=TEXT, activeforeground=BG,
            command=self._browse, padx=16, pady=10
        ).pack(side="right")

        # ── ffmpeg picker ────────────────────────────────────────
        row2 = tk.Frame(self, bg=BG)
        row2.pack(fill="x", pady=(12,0), **pad)

        tk.Label(row2, text="FFMPEG", font=("Courier New", 9, "bold"),
                 bg=BG, fg=MUTED).pack(anchor="w")

        inner2 = tk.Frame(row2, bg=SURFACE, highlightbackground=BORDER,
                          highlightthickness=1)
        inner2.pack(fill="x", pady=(4,0))

        self.ffmpeg_entry = tk.Entry(
            inner2, textvariable=self.ffmpeg_var,
            font=("Courier New", 11), bg=SURFACE, fg=TEXT,
            insertbackground=ACCENT, relief="flat",
            bd=0, highlightthickness=0
        )
        self.ffmpeg_entry.pack(side="left", fill="x", expand=True, ipady=10, padx=12)

        tk.Button(
            inner2, text="BROWSE", font=("Courier New", 9, "bold"),
            bg=SURFACE, fg=ACCENT, relief="flat", bd=0, cursor="hand2",
            activebackground=BORDER, activeforeground=ACCENT,
            highlightbackground=BORDER, highlightthickness=1,
            command=self._browse_ffmpeg, padx=16, pady=10
        ).pack(side="right")

        # ── Options ──────────────────────────────────────────────
        opt_row = tk.Frame(self, bg=BG)
        opt_row.pack(fill="x", pady=(14,0), **pad)

        self.del_cb = tk.Checkbutton(
            opt_row,
            text="Delete originals after successful conversion",
            variable=self.delete_var,
            font=("Courier New", 10), bg=BG, fg=TEXT,
            selectcolor=SURFACE, activebackground=BG,
            activeforeground=ACCENT,
            relief="flat", bd=0, highlightthickness=0
        )
        self.del_cb.pack(side="left")

        # ── Progress bar ─────────────────────────────────────────
        prog_frame = tk.Frame(self, bg=BG)
        prog_frame.pack(fill="x", pady=(18,0), **pad)

        tk.Label(prog_frame, text="PROGRESS", font=("Courier New", 9, "bold"),
                 bg=BG, fg=MUTED).pack(anchor="w")

        bar_bg = tk.Frame(prog_frame, bg=SURFACE, height=6,
                          highlightbackground=BORDER, highlightthickness=1)
        bar_bg.pack(fill="x", pady=(4,0))
        bar_bg.pack_propagate(False)

        self.bar_fill = tk.Frame(bar_bg, bg=ACCENT, height=6)
        self.bar_fill.place(x=0, y=0, relheight=1, relwidth=0)

        self.prog_label = tk.Label(
            prog_frame, text="0 / 0  files",
            font=("Courier New", 9), bg=BG, fg=MUTED
        )
        self.prog_label.pack(anchor="e", pady=(2,0))

        # ── Log ──────────────────────────────────────────────────
        log_frame = tk.Frame(self, bg=BG)
        log_frame.pack(fill="both", expand=True, pady=(14,0), **pad)

        tk.Label(log_frame, text="LOG", font=("Courier New", 9, "bold"),
                 bg=BG, fg=MUTED).pack(anchor="w")

        self.log = scrolledtext.ScrolledText(
            log_frame,
            font=("Courier New", 10), bg=SURFACE, fg=TEXT,
            insertbackground=ACCENT, relief="flat",
            bd=0, highlightbackground=BORDER, highlightthickness=1,
            wrap="word", state="disabled"
        )
        self.log.pack(fill="both", expand=True, pady=(4,0))

        self.log.tag_config("ok",   foreground=SUCCESS)
        self.log.tag_config("err",  foreground=DANGER)
        self.log.tag_config("warn", foreground=WARN)
        self.log.tag_config("info", foreground=ACCENT)
        self.log.tag_config("dim",  foreground=MUTED)

        # ── Bottom buttons ───────────────────────────────────────
        btn_row = tk.Frame(self, bg=BG)
        btn_row.pack(fill="x", pady=16, **pad)

        self.stop_btn = tk.Button(
            btn_row, text="STOP", font=("Courier New", 10, "bold"),
            bg=SURFACE, fg=DANGER, relief="flat", bd=0, cursor="hand2",
            activebackground=BORDER, activeforeground=DANGER,
            highlightbackground=BORDER, highlightthickness=1,
            command=self._stop, padx=20, pady=10, state="disabled"
        )
        self.stop_btn.pack(side="right", padx=(8,0))

        self.start_btn = tk.Button(
            btn_row, text="START CONVERSION", font=("Courier New", 10, "bold"),
            bg=ACCENT, fg=BG, relief="flat", bd=0, cursor="hand2",
            activebackground=TEXT, activeforeground=BG,
            command=self._start, padx=20, pady=10
        )
        self.start_btn.pack(side="right")

        self.status_lbl = tk.Label(
            btn_row, text="Ready.", font=("Courier New", 10),
            bg=BG, fg=MUTED
        )
        self.status_lbl.pack(side="left")

    # ── helpers ──────────────────────────────────────────────────

    def _browse_ffmpeg(self):
        f = filedialog.askopenfilename(
            title="Select ffmpeg executable",
            filetypes=[("ffmpeg", "ffmpeg ffmpeg.exe"), ("All files", "*.*")]
        )
        if f:
            self.ffmpeg_var.set(f)

    def _browse(self):
        d = filedialog.askdirectory()
        if d:
            self.folder_var.set(d)

    def _log(self, msg, tag=""):
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n", tag)
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, msg, color=MUTED):
        self.status_lbl.configure(text=msg, fg=color)

    def _update_progress(self):
        frac = self.done_files / self.total_files if self.total_files else 0
        self.bar_fill.place(relwidth=frac)
        self.prog_label.configure(
            text=f"{self.done_files} / {self.total_files}  files"
        )

    # ── conversion ───────────────────────────────────────────────

    def _start(self):
        folder = self.folder_var.get().strip()
        if not folder or not os.path.isdir(folder):
            self._log("✖  Please select a valid folder first.", "err")
            return
        if self.running:
            return

        # collect video files (skip files that are already named _sc.mkv)
        videos = [
            p for p in Path(folder).iterdir()
            if p.is_file()
            and p.suffix.lower() in VIDEO_EXTENSIONS
            and not p.stem.endswith("_sc")
        ]

        if not videos:
            self._log("✖  No video files found in the selected folder.", "err")
            return

        self.running    = True
        self.stop_flag  = False
        self.total_files = len(videos)
        self.done_files  = 0
        self._update_progress()

        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.del_cb.configure(state="disabled")
        self._set_status("Running…", ACCENT)

        thread = threading.Thread(target=self._run, args=(videos,), daemon=True)
        thread.start()

    def _stop(self):
        self.stop_flag = True
        self._log("⏹  Stop requested — finishing current file…", "warn")
        self._set_status("Stopping…", WARN)

    def _run(self, videos):
        delete = self.delete_var.get()
        ffmpeg = self.ffmpeg_var.get().strip() or "ffmpeg"
        converted  = []
        failed     = []
        skipped    = []

        self._log(f"▶  Found {len(videos)} video file(s). Starting…", "info")
        self._log(f"   ffmpeg: {ffmpeg}\n", "dim")

        for src in videos:
            if self.stop_flag:
                skipped.append(src)
                self._log(f"⏭  Skipped: {src.name}", "warn")
                continue

            dst = src.with_name(src.stem + "_sc.mkv")

            # if output already exists, skip
            if dst.exists():
                self._log(f"↷  Already exists, skipping: {dst.name}", "dim")
                self.done_files += 1
                self.after(0, self._update_progress)
                skipped.append(src)
                continue

            self._log(f"→  {src.name}", "")
            cmd = [
                ffmpeg, "-y",
                "-i", str(src),
                "-c", "copy",
                "-map", "0",
                str(dst)
            ]

            try:
                result = subprocess.run(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True
                )
                if result.returncode == 0:
                    self._log(f"   ✔  Done → {dst.name}", "ok")
                    converted.append((src, dst))
                else:
                    self._log(f"   ✖  ffmpeg error for {src.name}", "err")
                    # show last few lines of stderr for context
                    stderr_tail = "\n".join(result.stderr.strip().splitlines()[-4:])
                    self._log(f"   {stderr_tail}", "dim")
                    failed.append(src)
                    if dst.exists():
                        dst.unlink()
            except FileNotFoundError:
                self._log("   ✖  ffmpeg not found. Place ffmpeg / ffmpeg.exe next to this script, or install it system-wide.", "err")
                failed.append(src)
                self.stop_flag = True

            self.done_files += 1
            self.after(0, self._update_progress)

        # ── delete originals ─────────────────────────────────────
        if delete and converted:
            self._log("\n🗑  Deleting originals…", "warn")
            for src, dst in converted:
                # safety: only delete if output file exists and is > 0 bytes
                if dst.exists() and dst.stat().st_size > 0:
                    try:
                        src.unlink()
                        self._log(f"   ✔  Deleted: {src.name}", "ok")
                    except Exception as e:
                        self._log(f"   ✖  Could not delete {src.name}: {e}", "err")
                else:
                    self._log(f"   ⚠  Output missing/empty, kept original: {src.name}", "warn")

        # ── summary ──────────────────────────────────────────────
        self._log(
            f"\n{'─'*48}\n"
            f"  Converted : {len(converted)}\n"
            f"  Failed    : {len(failed)}\n"
            f"  Skipped   : {len(skipped)}\n"
            f"{'─'*48}",
            "info"
        )

        finished_color = SUCCESS if not failed else WARN
        self.after(0, lambda: self._set_status(
            f"Done — {len(converted)} converted, {len(failed)} failed",
            finished_color
        ))
        self.after(0, self._reset_buttons)

    def _reset_buttons(self):
        self.running = False
        self.start_btn.configure(state="normal")
        self.stop_btn.configure(state="disabled")
        self.del_cb.configure(state="normal")


if __name__ == "__main__":
    app = App()
    app.mainloop()

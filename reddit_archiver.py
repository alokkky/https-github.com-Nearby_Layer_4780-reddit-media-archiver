"""
Reddit Media Archiver
A GUI application using customtkinter and praw to download media from subreddits.
Requirements: pip install customtkinter praw requests pillow imagehash
"""

import customtkinter as ctk
import threading
import os
import re
import json
import time
import requests
import hashlib
from pathlib import Path
from tkinter import messagebox, filedialog
import tkinter as tk

try:
    import praw
    PRAW_AVAILABLE = True
except ImportError:
    PRAW_AVAILABLE = False

try:
    from PIL import Image
    import imagehash
    IMAGEHASH_AVAILABLE = True
except ImportError:
    IMAGEHASH_AVAILABLE = False

# ─────────────────────────────────────────────
# Theme
# ─────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

REDDIT_ORANGE = "#FF4500"
BG_DARK      = "#0D1117"
CARD_BG      = "#161B22"
BORDER_COLOR = "#30363D"
TEXT_PRIMARY = "#E6EDF3"
TEXT_MUTED   = "#8B949E"
SUCCESS      = "#3FB950"
WARNING      = "#D29922"
ERROR_COLOR  = "#F85149"

SUPPORTED_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp")
SUPPORTED_VIDEO_EXT = (".mp4", ".mov")


# ─────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────

def sanitize_filename(name: str, max_len: int = 80) -> str:
    name = re.sub(r'[\\/*?:"<>|]', "_", name)
    name = name.strip().strip(".")
    return name[:max_len] if name else "untitled"


def load_hash_cache(folder: Path) -> dict:
    cache_file = folder / ".hash_cache.json"
    if cache_file.exists():
        try:
            with open(cache_file, "r") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


def save_hash_cache(folder: Path, cache: dict):
    cache_file = folder / ".hash_cache.json"
    with open(cache_file, "w") as f:
        json.dump(cache, f)


def compute_image_hash(filepath: Path) -> str | None:
    if not IMAGEHASH_AVAILABLE:
        return None
    try:
        img = Image.open(filepath).convert("RGB")
        return str(imagehash.phash(img))
    except Exception:
        return None


def is_duplicate(filepath: Path, cache: dict) -> bool:
    """Return True if the image hash already exists in cache."""
    if not IMAGEHASH_AVAILABLE:
        return False
    h = compute_image_hash(filepath)
    if h and h in cache.values():
        return True
    return False


def add_to_cache(filepath: Path, cache: dict):
    if not IMAGEHASH_AVAILABLE:
        return
    h = compute_image_hash(filepath)
    if h:
        cache[str(filepath.name)] = h


# ─────────────────────────────────────────────
# Downloader core
# ─────────────────────────────────────────────

def download_file(url: str, dest: Path, session: requests.Session) -> bool:
    try:
        r = session.get(url, stream=True, timeout=20,
                        headers={"User-Agent": "RedditArchiver/1.0"})
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)
        return True
    except Exception:
        return False


def get_reddit_video_url(submission) -> str | None:
    """Extract best quality mp4 from reddit-hosted video."""
    try:
        media = submission.media
        if media and "reddit_video" in media:
            return media["reddit_video"].get("fallback_url")
    except Exception:
        pass
    return None


def process_submission(submission, folder: Path, cache: dict,
                        session: requests.Session, log_fn) -> int:
    """
    Download media from a single submission.
    Returns number of files downloaded.
    """
    downloaded = 0
    title = sanitize_filename(submission.title) or submission.id
    url = submission.url

    # ── Reddit Gallery ──────────────────────────────
    if hasattr(submission, "is_gallery") and submission.is_gallery:
        try:
            items = submission.gallery_data.get("items", [])
            media_meta = submission.media_metadata or {}
            for idx, item in enumerate(items):
                media_id = item.get("media_id")
                if not media_id or media_id not in media_meta:
                    continue
                meta = media_meta[media_id]
                status = meta.get("status")
                if status != "valid":
                    continue
                mime = meta.get("m", "image/jpeg")
                ext = "." + mime.split("/")[-1]
                if ext not in SUPPORTED_IMAGE_EXT:
                    ext = ".jpg"
                src = meta.get("s", {})
                img_url = src.get("u") or src.get("gif")
                if not img_url:
                    continue
                img_url = img_url.replace("&amp;", "&")
                dest = folder / f"{title}_{idx+1}{ext}"
                if dest.exists() and is_duplicate(dest, cache):
                    log_fn(f"  ⟳ Skipped (duplicate): {dest.name}", TEXT_MUTED)
                    continue
                if download_file(img_url, dest, session):
                    if is_duplicate(dest, cache):
                        dest.unlink()
                        log_fn(f"  ⟳ Skipped (hash match): {dest.name}", TEXT_MUTED)
                    else:
                        add_to_cache(dest, cache)
                        downloaded += 1
                        log_fn(f"  ✓ {dest.name}", SUCCESS)
        except Exception as e:
            log_fn(f"  ✗ Gallery error: {e}", ERROR_COLOR)
        return downloaded

    # ── Reddit-hosted video ──────────────────────────
    if "v.redd.it" in url or (hasattr(submission, "is_video") and submission.is_video):
        video_url = get_reddit_video_url(submission)
        if video_url:
            dest = folder / f"{title}.mp4"
            if not dest.exists():
                if download_file(video_url, dest, session):
                    downloaded += 1
                    log_fn(f"  ✓ {dest.name}", SUCCESS)
            else:
                log_fn(f"  ⟳ Skipped (exists): {dest.name}", TEXT_MUTED)
        return downloaded

    # ── Direct image/gif ─────────────────────────────
    parsed_ext = Path(url.split("?")[0]).suffix.lower()
    if parsed_ext in SUPPORTED_IMAGE_EXT:
        dest = folder / f"{title}{parsed_ext}"
        if dest.exists() and is_duplicate(dest, cache):
            log_fn(f"  ⟳ Skipped (duplicate): {dest.name}", TEXT_MUTED)
            return downloaded
        if download_file(url, dest, session):
            if is_duplicate(dest, cache):
                dest.unlink()
                log_fn(f"  ⟳ Skipped (hash match): {dest.name}", TEXT_MUTED)
            else:
                add_to_cache(dest, cache)
                downloaded += 1
                log_fn(f"  ✓ {dest.name}", SUCCESS)
        return downloaded

    # ── i.redd.it without extension ──────────────────
    if "i.redd.it" in url:
        for ext in (".jpg", ".png", ".gif"):
            dest = folder / f"{title}{ext}"
            if download_file(url, dest, session):
                if is_duplicate(dest, cache):
                    dest.unlink()
                    log_fn(f"  ⟳ Skipped (hash match): {dest.name}", TEXT_MUTED)
                else:
                    add_to_cache(dest, cache)
                    downloaded += 1
                    log_fn(f"  ✓ {dest.name}", SUCCESS)
                break
        return downloaded

    log_fn(f"  — No media: {submission.id}", TEXT_MUTED)
    return downloaded


# ─────────────────────────────────────────────
# Main App
# ─────────────────────────────────────────────

class RedditArchiverApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Reddit Media Archiver")
        self.geometry("920x780")
        self.minsize(800, 680)
        self.configure(fg_color=BG_DARK)
        self._stop_event = threading.Event()

        self._build_ui()

    # ── UI Construction ───────────────────────

    def _build_ui(self):
        # Header
        header = ctk.CTkFrame(self, fg_color=CARD_BG, corner_radius=0, height=64)
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        logo_lbl = ctk.CTkLabel(
            header, text="⬇  Reddit Media Archiver",
            font=ctk.CTkFont(size=22, weight="bold"),
            text_color=REDDIT_ORANGE
        )
        logo_lbl.pack(side="left", padx=24, pady=14)

        status_frame = ctk.CTkFrame(header, fg_color="transparent")
        status_frame.pack(side="right", padx=24)
        self.status_dot = ctk.CTkLabel(status_frame, text="●", text_color=TEXT_MUTED,
                                        font=ctk.CTkFont(size=14))
        self.status_dot.pack(side="left")
        self.status_lbl = ctk.CTkLabel(status_frame, text="Not connected",
                                        text_color=TEXT_MUTED,
                                        font=ctk.CTkFont(size=12))
        self.status_lbl.pack(side="left", padx=6)

        # Main content
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.pack(fill="both", expand=True, padx=20, pady=16)
        main.columnconfigure(0, weight=1)
        main.columnconfigure(1, weight=1)
        main.rowconfigure(1, weight=1)

        # ── Left panel ───────────────────────
        left = ctk.CTkFrame(main, fg_color=CARD_BG, corner_radius=12)
        left.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 10))

        self._section(left, "🔑  API Credentials")

        self.client_id_var = ctk.StringVar()
        self.client_secret_var = ctk.StringVar()
        self.user_agent_var = ctk.StringVar(value="RedditArchiver/1.0 by u/YourUsername")

        self._labeled_entry(left, "Client ID", self.client_id_var)
        self._labeled_entry(left, "Client Secret", self.client_secret_var, show="*")
        self._labeled_entry(left, "User Agent", self.user_agent_var)

        self.connect_btn = ctk.CTkButton(
            left, text="Connect to Reddit",
            fg_color=REDDIT_ORANGE, hover_color="#CC3700",
            font=ctk.CTkFont(size=13, weight="bold"),
            command=self._connect
        )
        self.connect_btn.pack(padx=16, pady=(4, 16), fill="x")

        ctk.CTkFrame(left, height=1, fg_color=BORDER_COLOR).pack(fill="x", padx=16)

        self._section(left, "📋  Scraping Options")

        self.subreddit_var = ctk.StringVar()
        self._labeled_entry(left, "Subreddit", self.subreddit_var, placeholder="e.g. EarthPorn")

        sort_frame = ctk.CTkFrame(left, fg_color="transparent")
        sort_frame.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(sort_frame, text="Sort by", text_color=TEXT_MUTED,
                     font=ctk.CTkFont(size=12)).pack(anchor="w")
        self.sort_var = ctk.StringVar(value="Hot")
        sort_opts = ctk.CTkSegmentedButton(
            sort_frame, values=["Hot", "New", "Top", "Rising"],
            variable=self.sort_var,
            selected_color=REDDIT_ORANGE,
            selected_hover_color="#CC3700"
        )
        sort_opts.pack(fill="x", pady=4)

        limit_frame = ctk.CTkFrame(left, fg_color="transparent")
        limit_frame.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(limit_frame, text="Post limit", text_color=TEXT_MUTED,
                     font=ctk.CTkFont(size=12)).pack(anchor="w")
        self.limit_var = ctk.IntVar(value=25)
        limit_slider_row = ctk.CTkFrame(limit_frame, fg_color="transparent")
        limit_slider_row.pack(fill="x")
        self.limit_slider = ctk.CTkSlider(
            limit_slider_row, from_=5, to=200, number_of_steps=39,
            variable=self.limit_var,
            button_color=REDDIT_ORANGE, button_hover_color="#CC3700",
            command=lambda v: self.limit_val_lbl.configure(text=str(int(v)))
        )
        self.limit_slider.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.limit_val_lbl = ctk.CTkLabel(limit_slider_row, text="25",
                                           width=36, text_color=TEXT_PRIMARY,
                                           font=ctk.CTkFont(size=13, weight="bold"))
        self.limit_val_lbl.pack(side="right")

        # Output folder
        folder_frame = ctk.CTkFrame(left, fg_color="transparent")
        folder_frame.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(folder_frame, text="Output folder", text_color=TEXT_MUTED,
                     font=ctk.CTkFont(size=12)).pack(anchor="w")
        folder_row = ctk.CTkFrame(folder_frame, fg_color="transparent")
        folder_row.pack(fill="x")
        default_folder = str(Path.home() / "Downloads" / "Reddit")
        self.folder_var = ctk.StringVar(value=default_folder)
        ctk.CTkEntry(folder_row, textvariable=self.folder_var,
                     text_color=TEXT_PRIMARY,
                     fg_color="#0D1117", border_color=BORDER_COLOR).pack(
            side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(folder_row, text="…", width=32,
                      fg_color=BORDER_COLOR, hover_color="#444",
                      command=self._pick_folder).pack(side="right")

        # Options
        opts_frame = ctk.CTkFrame(left, fg_color="transparent")
        opts_frame.pack(fill="x", padx=16, pady=8)
        self.dedup_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opts_frame, text="Perceptual dedup (imagehash)",
                        variable=self.dedup_var,
                        text_color=TEXT_PRIMARY,
                        checkmark_color=TEXT_PRIMARY,
                        fg_color=REDDIT_ORANGE).pack(anchor="w")
        self.skip_existing_var = ctk.BooleanVar(value=True)
        ctk.CTkCheckBox(opts_frame, text="Skip already downloaded",
                        variable=self.skip_existing_var,
                        text_color=TEXT_PRIMARY,
                        checkmark_color=TEXT_PRIMARY,
                        fg_color=REDDIT_ORANGE).pack(anchor="w", pady=4)

        # Buttons
        btn_row = ctk.CTkFrame(left, fg_color="transparent")
        btn_row.pack(fill="x", padx=16, pady=(8, 16))
        self.start_btn = ctk.CTkButton(
            btn_row, text="▶  Start Download",
            fg_color=SUCCESS, hover_color="#2D8F3C",
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled", command=self._start_download
        )
        self.start_btn.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.stop_btn = ctk.CTkButton(
            btn_row, text="■  Stop",
            fg_color=ERROR_COLOR, hover_color="#B03030",
            font=ctk.CTkFont(size=13, weight="bold"),
            state="disabled", command=self._stop_download
        )
        self.stop_btn.pack(side="right", fill="x", expand=True)

        # ── Right panel ──────────────────────
        right = ctk.CTkFrame(main, fg_color=CARD_BG, corner_radius=12)
        right.grid(row=0, column=1, rowspan=2, sticky="nsew")
        right.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)

        # Stats bar
        stats_frame = ctk.CTkFrame(right, fg_color="#0D1117", corner_radius=8)
        stats_frame.grid(row=0, column=0, padx=16, pady=(16, 8), sticky="ew")
        for i in range(4):
            stats_frame.columnconfigure(i, weight=1)

        self._stat_box(stats_frame, "Posts Scanned", "posts_lbl", 0)
        self._stat_box(stats_frame, "Downloaded",    "dl_lbl",    1)
        self._stat_box(stats_frame, "Skipped",       "skip_lbl",  2)
        self._stat_box(stats_frame, "Errors",        "err_lbl",   3)

        # Log area
        self._section(right, "📜  Activity Log", row=False)
        log_frame = ctk.CTkFrame(right, fg_color="#0D1117", corner_radius=8)
        log_frame.grid(row=1, column=0, padx=16, pady=(0, 8), sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)

        self.log_box = ctk.CTkTextbox(
            log_frame, fg_color="#0D1117",
            text_color=TEXT_PRIMARY,
            font=ctk.CTkFont(family="Courier New", size=12),
            wrap="word", state="disabled"
        )
        self.log_box.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)

        # Tag colours
        self.log_box._textbox.tag_configure("success", foreground=SUCCESS)
        self.log_box._textbox.tag_configure("error",   foreground=ERROR_COLOR)
        self.log_box._textbox.tag_configure("warning", foreground=WARNING)
        self.log_box._textbox.tag_configure("muted",   foreground=TEXT_MUTED)
        self.log_box._textbox.tag_configure("orange",  foreground=REDDIT_ORANGE)

        # Clear log button
        ctk.CTkButton(right, text="Clear Log", fg_color=BORDER_COLOR,
                      hover_color="#444", height=28,
                      command=self._clear_log).grid(
            row=2, column=0, padx=16, pady=(0, 4), sticky="e")

        # Progress bar
        prog_frame = ctk.CTkFrame(right, fg_color="transparent")
        prog_frame.grid(row=3, column=0, padx=16, pady=(0, 16), sticky="ew")
        self.progress = ctk.CTkProgressBar(
            prog_frame, fg_color=BORDER_COLOR,
            progress_color=REDDIT_ORANGE, height=12
        )
        self.progress.pack(fill="x")
        self.progress.set(0)
        self.prog_lbl = ctk.CTkLabel(prog_frame, text="Idle",
                                      text_color=TEXT_MUTED,
                                      font=ctk.CTkFont(size=11))
        self.prog_lbl.pack(anchor="e", pady=(2, 0))

        # Internal state
        self.reddit = None
        self._reset_stats()

    # ── Widgets helpers ───────────────────────

    def _section(self, parent, text, row=True):
        lbl = ctk.CTkLabel(parent, text=text,
                            font=ctk.CTkFont(size=13, weight="bold"),
                            text_color=TEXT_PRIMARY)
        if row:
            lbl.pack(anchor="w", padx=16, pady=(16, 4))
        else:
            lbl.grid(row=0, column=0, padx=16, pady=(16, 4), sticky="w")

    def _labeled_entry(self, parent, label, var, show=None, placeholder=""):
        frame = ctk.CTkFrame(parent, fg_color="transparent")
        frame.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(frame, text=label, text_color=TEXT_MUTED,
                     font=ctk.CTkFont(size=12)).pack(anchor="w")
        kw = dict(textvariable=var, fg_color="#0D1117",
                  border_color=BORDER_COLOR, text_color=TEXT_PRIMARY,
                  placeholder_text=placeholder)
        if show:
            kw["show"] = show
        ctk.CTkEntry(frame, **kw).pack(fill="x")

    def _stat_box(self, parent, label, attr_name, col):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.grid(row=0, column=col, padx=8, pady=8, sticky="ew")
        val_lbl = ctk.CTkLabel(box, text="0",
                                font=ctk.CTkFont(size=22, weight="bold"),
                                text_color=REDDIT_ORANGE)
        val_lbl.pack()
        ctk.CTkLabel(box, text=label, text_color=TEXT_MUTED,
                     font=ctk.CTkFont(size=10)).pack()
        setattr(self, attr_name, val_lbl)

    def _pick_folder(self):
        d = filedialog.askdirectory(initialdir=self.folder_var.get())
        if d:
            self.folder_var.set(d)

    # ── Logging ───────────────────────────────

    def _log(self, msg: str, color: str = TEXT_PRIMARY):
        tag = {
            SUCCESS: "success", ERROR_COLOR: "error",
            WARNING: "warning", TEXT_MUTED: "muted",
            REDDIT_ORANGE: "orange"
        }.get(color, "")

        def _insert():
            self.log_box.configure(state="normal")
            if tag:
                self.log_box._textbox.insert("end", msg + "\n", tag)
            else:
                self.log_box.insert("end", msg + "\n")
            self.log_box._textbox.see("end")
            self.log_box.configure(state="disabled")

        self.after(0, _insert)

    def _clear_log(self):
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    # ── Stats ─────────────────────────────────

    def _reset_stats(self):
        self._posts = self._dl = self._skip = self._err = 0
        self._update_stat_labels()

    def _update_stat_labels(self):
        def _u():
            self.posts_lbl.configure(text=str(self._posts))
            self.dl_lbl.configure(text=str(self._dl))
            self.skip_lbl.configure(text=str(self._skip))
            self.err_lbl.configure(text=str(self._err))
        self.after(0, _u)

    def _inc(self, attr, delta=1):
        setattr(self, attr, getattr(self, attr) + delta)
        self._update_stat_labels()

    # ── Connection ────────────────────────────

    def _connect(self):
        if not PRAW_AVAILABLE:
            messagebox.showerror("Missing library",
                                 "praw is not installed.\n\nRun: pip install praw")
            return
        cid     = self.client_id_var.get().strip()
        csecret = self.client_secret_var.get().strip()
        ua      = self.user_agent_var.get().strip()
        if not all([cid, csecret, ua]):
            messagebox.showwarning("Incomplete", "Please fill in all credential fields.")
            return

        self.connect_btn.configure(text="Connecting…", state="disabled")
        threading.Thread(target=self._do_connect,
                         args=(cid, csecret, ua), daemon=True).start()

    def _do_connect(self, cid, csecret, ua):
        try:
            reddit = praw.Reddit(
                client_id=cid,
                client_secret=csecret,
                user_agent=ua
            )
            # Trigger a lightweight API call to validate credentials
            _ = reddit.subreddit("reddit").id
            self.reddit = reddit
            self.after(0, self._on_connected)
        except praw.exceptions.ResponseException as e:
            if "401" in str(e):
                self.after(0, lambda: self._on_connect_fail(
                    "401 Unauthorized – check your client ID and secret."))
            else:
                self.after(0, lambda: self._on_connect_fail(str(e)))
        except Exception as e:
            self.after(0, lambda: self._on_connect_fail(str(e)))

    def _on_connected(self):
        self.status_dot.configure(text_color=SUCCESS)
        self.status_lbl.configure(text="Connected", text_color=SUCCESS)
        self.connect_btn.configure(text="✓ Connected", state="normal",
                                   fg_color=SUCCESS, hover_color="#2D8F3C")
        self.start_btn.configure(state="normal")
        self._log("✓ Successfully connected to Reddit API.", SUCCESS)

    def _on_connect_fail(self, reason: str):
        self.status_dot.configure(text_color=ERROR_COLOR)
        self.status_lbl.configure(text="Error", text_color=ERROR_COLOR)
        self.connect_btn.configure(text="Connect to Reddit", state="normal",
                                   fg_color=REDDIT_ORANGE, hover_color="#CC3700")
        self._log(f"✗ Connection failed: {reason}", ERROR_COLOR)
        messagebox.showerror("Connection Failed", reason)

    # ── Download orchestration ─────────────────

    def _start_download(self):
        if not self.reddit:
            messagebox.showwarning("Not connected", "Please connect first.")
            return
        sub = self.subreddit_var.get().strip()
        if not sub:
            messagebox.showwarning("No subreddit", "Enter a subreddit name.")
            return

        self._stop_event.clear()
        self._reset_stats()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.progress.set(0)
        self.prog_lbl.configure(text="Starting…")

        t = threading.Thread(target=self._download_worker,
                             args=(sub,), daemon=True)
        t.start()

    def _stop_download(self):
        self._stop_event.set()
        self._log("⏹ Stop requested…", WARNING)
        self.stop_btn.configure(state="disabled")

    def _download_worker(self, subreddit_name: str):
        sort     = self.sort_var.get()
        limit    = int(self.limit_var.get())
        base_dir = Path(self.folder_var.get())
        use_dedup = self.dedup_var.get() and IMAGEHASH_AVAILABLE
        skip_ex  = self.skip_existing_var.get()

        folder = base_dir / subreddit_name
        folder.mkdir(parents=True, exist_ok=True)

        cache = load_hash_cache(folder) if use_dedup else {}
        session = requests.Session()

        self._log(f"\n{'─'*50}", TEXT_MUTED)
        self._log(f"▶  r/{subreddit_name}  |  {sort}  |  limit={limit}", REDDIT_ORANGE)
        self._log(f"   Saving to: {folder}", TEXT_MUTED)
        if use_dedup:
            self._log(f"   Perceptual dedup: ON  ({len(cache)} hashes cached)", TEXT_MUTED)
        self._log(f"{'─'*50}", TEXT_MUTED)

        try:
            sr = self.reddit.subreddit(subreddit_name)
            # Fetch listing
            sort_map = {
                "Hot": sr.hot, "New": sr.new,
                "Top": sr.top, "Rising": sr.rising
            }
            listing_fn = sort_map.get(sort, sr.hot)
            kw = {"limit": limit}
            if sort == "Top":
                kw["time_filter"] = "all"
            submissions = list(listing_fn(**kw))

        except praw.exceptions.ResponseException as e:
            code = str(e)
            if "401" in code:
                msg = "401 Unauthorized – credentials rejected."
            elif "404" in code:
                msg = f"404 – r/{subreddit_name} not found or is private/banned."
            else:
                msg = f"Reddit API error: {e}"
            self._log(f"✗ {msg}", ERROR_COLOR)
            self.after(0, lambda: messagebox.showerror("Error", msg))
            self._finish_download(cache, folder, use_dedup)
            return
        except praw.exceptions.PRAWException as e:
            self._log(f"✗ PRAW error: {e}", ERROR_COLOR)
            self._finish_download(cache, folder, use_dedup)
            return
        except Exception as e:
            self._log(f"✗ Unexpected error: {e}", ERROR_COLOR)
            self._finish_download(cache, folder, use_dedup)
            return

        total = len(submissions)
        self._log(f"   Found {total} posts to process.", TEXT_PRIMARY)

        for i, sub in enumerate(submissions):
            if self._stop_event.is_set():
                break

            pct = (i + 1) / max(total, 1)
            self.after(0, lambda p=pct, ii=i: (
                self.progress.set(p),
                self.prog_lbl.configure(
                    text=f"Post {ii+1}/{total}  ({int(p*100)}%)"
                )
            ))

            self._log(f"\n[{i+1}/{total}] {sub.title[:70]}", TEXT_PRIMARY)
            self._inc("_posts")

            try:
                dl = process_submission(sub, folder, cache, session, self._log)
                self._inc("_dl", dl)
                if dl == 0:
                    self._inc("_skip")
            except Exception as e:
                self._log(f"  ✗ Error: {e}", ERROR_COLOR)
                self._inc("_err")

        self._finish_download(cache, folder, use_dedup)

    def _finish_download(self, cache, folder, use_dedup):
        if use_dedup:
            save_hash_cache(folder, cache)

        def _done():
            self.progress.set(1)
            self.prog_lbl.configure(text="Complete")
            self.start_btn.configure(state="normal")
            self.stop_btn.configure(state="disabled")

        self.after(0, _done)
        self._log(
            f"\n{'─'*50}\n"
            f"✓ Done — Downloaded: {self._dl}  |  "
            f"Skipped: {self._skip}  |  Errors: {self._err}\n"
            f"{'─'*50}",
            SUCCESS
        )


# ─────────────────────────────────────────────
# Entry point
# ─────────────────────────────────────────────

def main():
    missing = []
    if not PRAW_AVAILABLE:
        missing.append("praw")
    if not IMAGEHASH_AVAILABLE:
        missing.append("Pillow  imagehash")

    app = RedditArchiverApp()

    if missing:
        app.after(500, lambda: app._log(
            f"⚠ Missing libraries: {', '.join(missing)}\n"
            "  Run: pip install praw pillow imagehash customtkinter requests",
            WARNING
        ))

    app.mainloop()


if __name__ == "__main__":
    main()

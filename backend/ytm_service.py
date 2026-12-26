import hashlib
import io
import json
import os
import re
import shutil
import threading
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, ID3NoHeaderError
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image
from yt_dlp import YoutubeDL
from ytmusicapi import YTMusic

from backend.config import AUDIO_DIR, COVERS_DIR, YTM_AUTH_PATH
from backend.db import (
    detect_mp3_bitrate,
    get_db,
    get_playlist,
    get_setting,
    get_track,
    list_playlists,
    now_iso,
)
from backend.tidal_service import (
    fetch_tidal_playlist_metadata,
    is_tidal_url_or_id,
    parse_tidal_playlist_id,
)

_ffmpeg_ready = False
_ffmpeg_dir: Optional[str] = None
_ffmpeg_lock = threading.Lock()


def ensure_ffmpeg() -> Optional[str]:
    global _ffmpeg_ready, _ffmpeg_dir
    with _ffmpeg_lock:
        if _ffmpeg_ready:
            return _ffmpeg_dir
        existing = shutil.which("ffmpeg")
        if existing:
            _ffmpeg_dir = str(Path(existing).parent)
            _ffmpeg_ready = True
            return _ffmpeg_dir
        try:
            import static_ffmpeg

            static_ffmpeg.add_paths()
            found = shutil.which("ffmpeg")
            if found:
                _ffmpeg_dir = str(Path(found).parent)
        except Exception:
            _ffmpeg_dir = None
        _ffmpeg_ready = True
        return _ffmpeg_dir


# ---------------------------------------------------------------------------
# Sync progress state (in-memory for real-time UI feedback)
# ---------------------------------------------------------------------------

class SyncState:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.running: bool = False
        self.cancel_requested: bool = False
        self.current_playlist_id: Optional[str] = None
        self.current_playlist_name: str = ""
        self.current_track_title: str = ""
        self.completed_tracks: int = 0
        self.total_tracks: int = 0
        self.phase: str = "idle"
        self.message: str = ""
        self.last_finished_at: str = ""

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            pct = 0
            if self.total_tracks > 0:
                pct = min(100, int((self.completed_tracks / self.total_tracks) * 100))
            return {
                "running": self.running,
                "cancel_requested": self.cancel_requested,
                "current_playlist_id": self.current_playlist_id,
                "current_playlist_name": self.current_playlist_name,
                "current_track_title": self.current_track_title,
                "completed_tracks": self.completed_tracks,
                "total_tracks": self.total_tracks,
                "percent": pct,
                "phase": self.phase,
                "message": self.message,
                "last_finished_at": self.last_finished_at,
            }

    def update(self, **kwargs: Any) -> None:
        with self._lock:
            for k, v in kwargs.items():
                setattr(self, k, v)


sync_state = SyncState()
_sync_thread: Optional[threading.Thread] = None
_sync_launch_lock = threading.Lock()


# ---------------------------------------------------------------------------
# YouTube Music account authentication helpers
# ---------------------------------------------------------------------------

def is_ytm_connected() -> bool:
    return YTM_AUTH_PATH.exists() and YTM_AUTH_PATH.stat().st_size > 10


def get_ytm_client(require_auth: bool = False) -> Optional[YTMusic]:
    if is_ytm_connected():
        try:
            return YTMusic(str(YTM_AUTH_PATH))
        except Exception:
            if require_auth:
                raise
            return YTMusic()
    if require_auth:
        return None
    return YTMusic()


def _extract_cookie_and_authuser(raw_text: str) -> Tuple[str, str]:
    text = raw_text.strip()
    if not text:
        raise ValueError("Contenu vide. Colle les en-têtes réseau ou le Cookie depuis music.youtube.com.")

    # 1. If user pasted valid JSON browser auth directly
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
            cookie = parsed.get("cookie") or parsed.get("Cookie")
            if cookie:
                authuser = str(parsed.get("x-goog-authuser") or parsed.get("X-Goog-AuthUser") or "0")
                return cookie.strip(), authuser
        except json.JSONDecodeError:
            pass

    # 2. If user pasted a cURL command (-H 'cookie: ...' or -b '...')
    curl_cookie = re.search(r"""(?:-H|--header)\s+['"]cookie:\s*([^'"]+)['"]""", text, re.IGNORECASE)
    if not curl_cookie:
        curl_cookie = re.search(r"""(?:-b|--cookie)\s+['"]([^'"]+)['"]""", text, re.IGNORECASE)
    if curl_cookie:
        authuser_m = re.search(r"""x-goog-authuser:\s*(\d+)""", text, re.IGNORECASE)
        return curl_cookie.group(1).strip(), (authuser_m.group(1) if authuser_m else "0")

    # 3. If user pasted a JS fetch(...) snippet
    fetch_cookie = re.search(r"""['"]cookie['"]\s*:\s*['"]([^'"]+)['"]""", text, re.IGNORECASE)
    if fetch_cookie:
        authuser_m = re.search(r"""['"]x-goog-authuser['"]\s*:\s*['"](\d+)['"]""", text, re.IGNORECASE)
        return fetch_cookie.group(1).strip(), (authuser_m.group(1) if authuser_m else "0")

    # 4. Raw HTTP headers block (Cookie: ...)
    authuser = "0"
    cookie_val = ""
    for line in text.splitlines():
        line_s = line.strip()
        if line_s.lower().startswith("cookie:"):
            cookie_val = line_s.split(":", 1)[1].strip()
        elif line_s.lower().startswith("x-goog-authuser:"):
            authuser = line_s.split(":", 1)[1].strip() or "0"
    if cookie_val:
        return cookie_val, authuser

    # 5. Raw cookie string directly (contains SAPISID or __Secure-3PAPISID)
    if "SAPISID=" in text or "SID=" in text:
        return text, "0"

    raise ValueError(
        "Impossible de trouver le cookie YouTube Music (SAPISID). "
        "Copie les en-têtes d'une requête 'browse' sur music.youtube.com (ou 'Copier en tant que cURL')."
    )


def save_ytm_auth(raw_input: str) -> Dict[str, Any]:
    cookie, authuser = _extract_cookie_and_authuser(raw_input)
    if "SAPISID" not in cookie and "__Secure-3PAPISID" not in cookie:
        raise ValueError(
            "Le cookie ne contient pas SAPISID. Assure-toi d'être bien connecté à ton compte sur music.youtube.com."
        )

    auth_payload = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "*/*",
        "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        "Content-Type": "application/json",
        "X-Goog-AuthUser": authuser,
        "x-origin": "https://music.youtube.com",
        "Origin": "https://music.youtube.com",
        "Cookie": cookie,
    }

    tmp_path = YTM_AUTH_PATH.with_suffix(".tmp.json")
    tmp_path.write_text(json.dumps(auth_payload, indent=2), encoding="utf-8")
    try:
        ytm = YTMusic(str(tmp_path))
        playlists = ytm.get_library_playlists(limit=5)
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise ValueError(f"Échec de vérification du compte YouTube Music : {exc}") from exc

    tmp_path.replace(YTM_AUTH_PATH)
    return {
        "connected": True,
        "sample_playlist_count": len(playlists or []),
    }


def disconnect_ytm_auth() -> None:
    YTM_AUTH_PATH.unlink(missing_ok=True)


def list_ytm_library_playlists() -> List[Dict[str, Any]]:
    if not is_ytm_connected():
        raise ValueError("Aucun compte YouTube Music connecté.")
    ytm = YTMusic(str(YTM_AUTH_PATH))
    raw_playlists = ytm.get_library_playlists(limit=100) or []
    results: List[Dict[str, Any]] = []
    seen = set()
    for p in raw_playlists:
        pid = p.get("playlistId")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        thumbs = p.get("thumbnails") or []
        cover = thumbs[-1]["url"] if thumbs else ""
        count_raw = p.get("count")
        try:
            count_val = int(re.sub(r"[^\d]", "", str(count_raw))) if count_raw else 0
        except Exception:
            count_val = 0
        results.append(
            {
                "yt_id": pid,
                "name": p.get("title") or "Playlist sans titre",
                "url": f"https://music.youtube.com/playlist?list={pid}",
                "cover_url": cover,
                "track_count": count_val,
                "description": p.get("description") or "",
            }
        )
    return results


# ---------------------------------------------------------------------------
# Playlist parsing & metadata extraction
# ---------------------------------------------------------------------------

def parse_playlist_id(url_or_id: str) -> Tuple[str, str]:
    raw = url_or_id.strip()
    if not raw:
        raise ValueError("URL ou identifiant de playlist vide.")

    if is_tidal_url_or_id(raw):
        return parse_tidal_playlist_id(raw)

    if raw.startswith("http://") or raw.startswith("https://"):
        parsed = urllib.parse.urlparse(raw)
        qs = urllib.parse.parse_qs(parsed.query)
        list_ids = qs.get("list")
        if list_ids and list_ids[0]:
            pid = list_ids[0].strip()
            return pid, f"https://music.youtube.com/playlist?list={pid}"
        raise ValueError("Impossible de trouver le paramètre '?list=...' dans cette URL.")

    if re.match(r"^[A-Za-z0-9_-]{2,}$", raw):
        return raw, f"https://music.youtube.com/playlist?list={raw}"

    raise ValueError("Format d'URL YouTube Music ou Tidal non reconnu.")


def _parse_duration_seconds(track: Dict[str, Any]) -> int:
    if isinstance(track.get("duration_seconds"), (int, float)):
        return int(track["duration_seconds"])
    dur_str = track.get("duration") or ""
    if isinstance(dur_str, (int, float)):
        return int(dur_str)
    parts = [p for p in str(dur_str).split(":") if p.isdigit()]
    if len(parts) == 2:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return 0


def fetch_playlist_metadata(yt_id: str, url: str) -> Dict[str, Any]:
    if yt_id.startswith("tidal:") or "tidal.com" in (url or "").lower():
        return fetch_tidal_playlist_metadata(yt_id, get_ytm_client(require_auth=False))

    max_tracks = int(get_setting("max_tracks_per_playlist", "150") or 150)

    # 1. Try ytmusicapi first (fast, rich metadata, supports private playlists + LM Liked Music)
    ytm_error: Optional[Exception] = None
    try:
        ytm = get_ytm_client(require_auth=False)
        if yt_id == "LM" and is_ytm_connected():
            data = ytm.get_liked_songs(limit=max_tracks)
            title = data.get("title") or "Titres Likés"
        else:
            data = ytm.get_playlist(yt_id, limit=max_tracks)
            title = data.get("title") or f"Playlist {yt_id[:8]}"

        thumbs = data.get("thumbnails") or []
        cover_url = thumbs[-1]["url"] if thumbs else ""
        tracks_out = []
        for item in (data.get("tracks") or [])[:max_tracks]:
            vid = item.get("videoId")
            if not vid:
                continue
            artists = item.get("artists") or []
            artist_name = ", ".join(a.get("name", "") for a in artists if a.get("name")) or "YouTube Music"
            album_obj = item.get("album")
            album_name = (
                album_obj.get("name")
                if isinstance(album_obj, dict) and album_obj.get("name")
                else title
            )
            t_thumbs = item.get("thumbnails") or []
            t_cover = t_thumbs[-1]["url"] if t_thumbs else cover_url
            tracks_out.append(
                {
                    "yt_video_id": vid,
                    "title": item.get("title") or vid,
                    "artist": artist_name,
                    "album": album_name,
                    "duration": _parse_duration_seconds(item),
                    "cover_url": t_cover,
                }
            )
        if tracks_out or title:
            return {
                "yt_id": yt_id,
                "name": title,
                "description": data.get("description") or "",
                "cover_url": cover_url,
                "tracks": tracks_out,
            }
    except Exception as exc:
        ytm_error = exc

    # 2. Fallback to yt-dlp flat playlist extraction (great for regular YouTube playlists)
    try:
        ydl_opts: Dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "playlistend": max_tracks,
            "ignoreerrors": True,
        }
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            raise ValueError("Playlist inaccessible ou vide.")
        title = info.get("title") or f"Playlist {yt_id[:8]}"
        thumbs = info.get("thumbnails") or []
        cover_url = thumbs[-1]["url"] if thumbs else ""
        tracks_out = []
        for entry in (info.get("entries") or [])[:max_tracks]:
            if not entry:
                continue
            vid = entry.get("id")
            if not vid:
                continue
            e_thumbs = entry.get("thumbnails") or []
            e_cover = (
                e_thumbs[-1]["url"]
                if e_thumbs
                else f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            )
            tracks_out.append(
                {
                    "yt_video_id": vid,
                    "title": entry.get("title") or vid,
                    "artist": entry.get("uploader") or entry.get("channel") or "YouTube Music",
                    "album": title,
                    "duration": int(entry.get("duration") or 0),
                    "cover_url": e_cover,
                }
            )
        return {
            "yt_id": yt_id,
            "name": title,
            "description": info.get("description") or "",
            "cover_url": cover_url or (tracks_out[0]["cover_url"] if tracks_out else ""),
            "tracks": tracks_out,
        }
    except Exception as exc:
        raise ValueError(
            f"Impossible de lire cette playlist ({ytm_error or exc}). "
            "Vérifie qu'elle est publique/non répertoriée ou connecte ton compte YouTube Music."
        ) from exc


def add_or_update_playlist(url_or_id: str, source: str = "url", custom_name: Optional[str] = None) -> Dict[str, Any]:
    yt_id, normalized_url = parse_playlist_id(url_or_id)
    if yt_id.startswith("tidal:"):
        source = "tidal"
    meta = fetch_playlist_metadata(yt_id, normalized_url)

    pl_id = hashlib.sha1(yt_id.encode("utf-8")).hexdigest()[:12]
    name = (custom_name or meta["name"]).strip()

    with get_db() as conn:
        existing = conn.execute("SELECT id FROM playlists WHERE yt_id = ?", (yt_id,)).fetchone()
        if existing:
            pl_id = existing["id"]
            conn.execute(
                """
                UPDATE playlists
                SET name = ?, description = ?, cover_url = ?, enabled = 1, last_error = ''
                WHERE id = ?
                """,
                (name, meta.get("description", ""), meta.get("cover_url", ""), pl_id),
            )
        else:
            conn.execute(
                """
                INSERT INTO playlists (id, yt_id, url, name, description, cover_url, source, enabled, track_count, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    pl_id,
                    yt_id,
                    normalized_url,
                    name,
                    meta.get("description", ""),
                    meta.get("cover_url", ""),
                    source,
                    len(meta["tracks"]),
                    now_iso(),
                ),
            )
        _upsert_playlist_tracks(conn, pl_id, meta["tracks"])

    return get_playlist(pl_id) or {"id": pl_id, "name": name}


def _upsert_playlist_tracks(conn, playlist_id: str, tracks: List[Dict[str, Any]]) -> None:
    # Preserve user's per-track included/excluded choices across re-syncs
    prev_rows = conn.execute(
        "SELECT track_id, COALESCE(included, 1) AS included FROM playlist_tracks WHERE playlist_id = ?",
        (playlist_id,),
    ).fetchall()
    prev_included = {r["track_id"]: r["included"] for r in prev_rows}

    conn.execute("DELETE FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,))
    seen_ids = set()
    pos = 0
    for t in tracks:
        vid = t["yt_video_id"]
        if not vid or vid in seen_ids:
            continue
        seen_ids.add(vid)
        track_id = hashlib.sha1(vid.encode("utf-8")).hexdigest()[:12]
        existing = conn.execute("SELECT id, status, audio_path FROM tracks WHERE yt_video_id = ?", (vid,)).fetchone()
        if existing:
            track_id = existing["id"]
            conn.execute(
                """
                UPDATE tracks SET title = ?, artist = ?, album = ?,
                    duration = CASE WHEN ? > 0 THEN ? ELSE duration END,
                    cover_url = CASE WHEN ? != '' THEN ? ELSE cover_url END
                WHERE id = ?
                """,
                (
                    t["title"],
                    t["artist"],
                    t["album"],
                    t["duration"],
                    t["duration"],
                    t.get("cover_url", ""),
                    t.get("cover_url", ""),
                    track_id,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO tracks (id, yt_video_id, title, artist, album, duration, cover_url, status)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    track_id,
                    vid,
                    t["title"],
                    t["artist"],
                    t["album"],
                    int(t.get("duration") or 0),
                    t.get("cover_url", ""),
                ),
            )
        inc = prev_included.get(track_id, 1)
        conn.execute(
            "INSERT OR REPLACE INTO playlist_tracks (playlist_id, track_id, position, included) VALUES (?, ?, ?, ?)",
            (playlist_id, track_id, pos, inc),
        )
        pos += 1
    conn.execute("UPDATE playlists SET track_count = ? WHERE id = ?", (pos, playlist_id))


# ---------------------------------------------------------------------------
# Audio download, cover art & ID3 tagging
# ---------------------------------------------------------------------------

def _download_cover(cover_url: str, track_id: str) -> Optional[Path]:
    if not cover_url:
        return None
    out_path = COVERS_DIR / f"{track_id}.jpg"
    if out_path.exists() and out_path.stat().st_size > 200:
        return out_path
    try:
        with httpx.Client(timeout=12.0, follow_redirects=True) as client:
            resp = client.get(cover_url)
            resp.raise_for_status()
            img = Image.open(io.BytesIO(resp.content)).convert("RGB")
            # Center-crop to square for crisp Garmin watch artwork
            w, h = img.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            img = img.crop((left, top, left + side, top + side))
            img = img.resize((300, 300), Image.Resampling.LANCZOS)
            img.save(out_path, format="JPEG", quality=86, optimize=True)
            return out_path
    except Exception:
        return None


def _tag_mp3(mp3_path: Path, title: str, artist: str, album: str, cover_path: Optional[Path]) -> None:
    try:
        try:
            tags = ID3(str(mp3_path))
        except ID3NoHeaderError:
            tags = ID3()
        tags.delall("TIT2")
        tags.delall("TPE1")
        tags.delall("TALB")
        tags.delall("APIC")
        tags.add(TIT2(encoding=3, text=title))
        tags.add(TPE1(encoding=3, text=artist))
        tags.add(TALB(encoding=3, text=album))
        if cover_path and cover_path.exists():
            tags.add(
                APIC(
                    encoding=3,
                    mime="image/jpeg",
                    type=3,
                    desc="Cover",
                    data=cover_path.read_bytes(),
                )
            )
        # Save as ID3v2.3 for maximum Garmin watch compatibility
        tags.save(str(mp3_path), v2_version=3)
    except Exception:
        pass


def _tag_m4a(m4a_path: Path, title: str, artist: str, album: str, cover_path: Optional[Path]) -> None:
    try:
        mp4 = MP4(str(m4a_path))
        mp4["\xa9nam"] = [title]
        mp4["\xa9ART"] = [artist]
        mp4["\xa9alb"] = [album]
        if cover_path and cover_path.exists():
            mp4["covr"] = [MP4Cover(cover_path.read_bytes(), imageformat=MP4Cover.FORMAT_JPEG)]
        mp4.save()
    except Exception:
        pass


VALID_BITRATES = {"aac", "128", "192", "256", "320"}


def download_track(
    track: Dict[str, Any],
    target_bitrate: Optional[str] = None,
    force_redownload: bool = False,
) -> bool:
    track_id = track["id"]
    vid = track["yt_video_id"]
    mode = str(target_bitrate or get_setting("audio_bitrate", "192") or "192").lower()
    if mode not in VALID_BITRATES:
        mode = "aac"

    is_aac = mode == "aac"
    target_ext = "m4a" if is_aac else "mp3"
    final_path = AUDIO_DIR / f"{track_id}.{target_ext}"
    other_path = AUDIO_DIR / f"{track_id}.{'mp3' if is_aac else 'm4a'}"
    target_kbps = 128 if is_aac else int(mode)

    # Already cached on disk in the requested format
    if not force_redownload and final_path.exists() and final_path.stat().st_size > 10_000:
        detected = int(track.get("bitrate") or 0) or detect_mp3_bitrate(str(final_path)) or target_kbps
        cover_path = _download_cover(track.get("cover_url", ""), track_id)
        with get_db() as conn:
            conn.execute(
                """
                UPDATE tracks
                SET status = 'ready', audio_path = ?, audio_format = ?, cover_path = ?,
                    file_size = ?, bitrate = ?, error = '', downloaded_at = ?
                WHERE id = ?
                """,
                (
                    str(final_path),
                    target_ext,
                    str(cover_path) if cover_path else (track.get("cover_path") or ""),
                    final_path.stat().st_size,
                    detected,
                    now_iso(),
                    track_id,
                ),
            )
        return True

    # Keep existing file in the other format if not forcing a redownload
    if not force_redownload and other_path.exists() and other_path.stat().st_size > 10_000:
        existing_ext = other_path.suffix.lstrip(".").lower()
        detected = int(track.get("bitrate") or 0) or detect_mp3_bitrate(str(other_path)) or target_kbps
        cover_path = _download_cover(track.get("cover_url", ""), track_id)
        with get_db() as conn:
            conn.execute(
                """
                UPDATE tracks
                SET status = 'ready', audio_path = ?, audio_format = ?, cover_path = ?,
                    file_size = ?, bitrate = ?, error = '', downloaded_at = ?
                WHERE id = ?
                """,
                (
                    str(other_path),
                    existing_ext,
                    str(cover_path) if cover_path else (track.get("cover_path") or ""),
                    other_path.stat().st_size,
                    detected,
                    now_iso(),
                    track_id,
                ),
            )
        return True

    ffmpeg_dir = ensure_ffmpeg()
    tmp_prefix = f"{track_id}_qtmp" if force_redownload else track_id
    out_template = str(AUDIO_DIR / f"{tmp_prefix}.%(ext)s")
    expected_out = AUDIO_DIR / f"{tmp_prefix}.{target_ext}"

    if is_aac:
        # Direct native AAC-LC (m4a / mp4a.40.2) from YouTube Music — zero double-compression!
        ydl_opts: Dict[str, Any] = {
            "format": "bestaudio[ext=m4a][acodec^=mp4a.40.2]/bestaudio[ext=m4a]/bestaudio",
            "outtmpl": out_template,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "retries": 3,
            "fragment_retries": 3,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "m4a",
                }
            ],
        }
    else:
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": out_template,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "retries": 3,
            "fragment_retries": 3,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": mode,
                }
            ],
            "postprocessor_args": {
                "extractaudio": ["-ar", "44100", "-ac", "2"],
            },
        }
    if ffmpeg_dir:
        ydl_opts["ffmpeg_location"] = ffmpeg_dir

    # Pass YouTube Music cookie if user connected their account (helps with private/age-gated tracks)
    if is_ytm_connected():
        try:
            auth_data = json.loads(YTM_AUTH_PATH.read_text(encoding="utf-8"))
            if auth_data.get("Cookie"):
                ydl_opts["http_headers"] = {
                    "Cookie": auth_data["Cookie"],
                    "User-Agent": auth_data.get("User-Agent", "Mozilla/5.0"),
                }
        except Exception:
            pass

    video_url = f"https://music.youtube.com/watch?v={vid}"
    try:
        with YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(video_url, download=True)

        if not expected_out.exists():
            matches = [p for p in AUDIO_DIR.glob(f"{tmp_prefix}.*") if p.suffix.lower() in (".m4a", ".mp3")]
            if matches:
                expected_out = matches[0]
            else:
                raise RuntimeError(f"Le fichier {target_ext.upper()} n'a pas été généré (ffmpeg manquant ?).")

        cover_url = track.get("cover_url") or (info.get("thumbnail") if info else "") or ""
        cover_path = _download_cover(cover_url, track_id)
        duration = int((info.get("duration") if info else 0) or track.get("duration") or 0)

        if is_aac:
            _tag_m4a(
                expected_out,
                title=track.get("title") or vid,
                artist=track.get("artist") or "YouTube Music",
                album=track.get("album") or "YouTube Music",
                cover_path=cover_path,
            )
        else:
            _tag_mp3(
                expected_out,
                title=track.get("title") or vid,
                artist=track.get("artist") or "YouTube Music",
                album=track.get("album") or "YouTube Music",
                cover_path=cover_path,
            )

        if expected_out != final_path:
            expected_out.replace(final_path)

        if other_path.exists() and other_path != final_path:
            other_path.unlink(missing_ok=True)

        file_size = final_path.stat().st_size
        actual_kbps = detect_mp3_bitrate(str(final_path)) or target_kbps
        rev_bump = 1 if force_redownload else 0
        with get_db() as conn:
            conn.execute(
                """
                UPDATE tracks
                SET status = 'ready',
                    audio_path = ?,
                    audio_format = ?,
                    cover_path = ?,
                    cover_url = ?,
                    duration = CASE WHEN ? > 0 THEN ? ELSE duration END,
                    file_size = ?,
                    bitrate = ?,
                    quality_rev = COALESCE(quality_rev, 0) + ?,
                    error = '',
                    downloaded_at = ?
                WHERE id = ?
                """,
                (
                    str(final_path),
                    target_ext,
                    str(cover_path) if cover_path else "",
                    cover_url,
                    duration,
                    duration,
                    file_size,
                    actual_kbps,
                    rev_bump,
                    now_iso(),
                    track_id,
                ),
            )
        return True
    except Exception as exc:
        # Clean partial temp files if any
        for p in AUDIO_DIR.glob(f"{tmp_prefix}.*"):
            if p not in (final_path, other_path):
                p.unlink(missing_ok=True)
        err_msg = str(exc)[:260]
        if not force_redownload:
            with get_db() as conn:
                conn.execute(
                    "UPDATE tracks SET status = 'error', error = ? WHERE id = ?",
                    (err_msg, track_id),
                )
        return False


def change_track_quality(track_id: str, bitrate: str) -> Dict[str, Any]:
    mode = str(bitrate).lower()
    if mode not in VALID_BITRATES:
        raise ValueError("Qualité invalide (choisis aac, 128, 192, 256 ou 320).")
    tr = get_track(track_id)
    if not tr:
        raise ValueError("Titre introuvable.")
    ok = download_track(tr, target_bitrate=mode, force_redownload=True)
    if not ok:
        raise RuntimeError("Impossible de convertir ce titre dans cette qualité.")
    return get_track(track_id) or tr


def _playlist_quality_worker(playlist_id: str, bitrate: str) -> None:
    try:
        ensure_ffmpeg()
        pl = get_playlist(playlist_id)
        if not pl:
            sync_state.update(running=False, phase="idle", message="", last_finished_at=now_iso())
            return

        mode = str(bitrate).lower()
        is_aac = mode == "aac"
        label = "AAC direct" if is_aac else f"{mode} kbps"
        target_kbps = 0 if is_aac else int(mode)
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT t.* FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                WHERE pt.playlist_id = ? AND COALESCE(pt.included, 1) = 1
                ORDER BY pt.position ASC
                """,
                (playlist_id,),
            ).fetchall()

        def _needs_update(r) -> bool:
            if r["status"] != "ready":
                return True
            fmt = (r["audio_format"] or "mp3").lower()
            if is_aac:
                return fmt != "m4a"
            return fmt != "mp3" or int(r["bitrate"] or 0) != target_kbps

        targets = [dict(r) for r in rows if _needs_update(r)]
        total = len(targets)
        if total == 0:
            sync_state.update(
                running=False,
                phase="idle",
                message=f"Tous les titres de « {pl['name']} » sont déjà en {label}.",
                last_finished_at=now_iso(),
            )
            return

        sync_state.update(
            phase="downloading",
            current_playlist_id=playlist_id,
            current_playlist_name=pl["name"],
            total_tracks=total,
            completed_tracks=0,
        )
        done = 0
        for tr in targets:
            if sync_state.cancel_requested:
                break
            sync_state.update(
                current_track_title=f"{tr['artist']} — {tr['title']}",
                message=f"Passage en {label} ({done + 1}/{total}) : {tr['title']}",
            )
            download_track(tr, target_bitrate=mode, force_redownload=True)
            done += 1
            sync_state.update(completed_tracks=done)

        sync_state.update(
            running=False,
            cancel_requested=False,
            phase="idle",
            current_playlist_id=None,
            current_playlist_name="",
            current_track_title="",
            message=f"Playlist « {pl['name']} » passée en {label}.",
            last_finished_at=now_iso(),
        )
    except Exception as exc:
        sync_state.update(
            running=False,
            cancel_requested=False,
            phase="error",
            message=f"Erreur changement qualité : {exc}",
            last_finished_at=now_iso(),
        )


def start_playlist_quality_change(playlist_id: str, bitrate: str) -> bool:
    global _sync_thread
    mode = str(bitrate).lower()
    if mode not in VALID_BITRATES:
        raise ValueError("Qualité invalide (choisis aac, 128, 192, 256 ou 320).")
    label = "AAC direct" if mode == "aac" else f"{mode} kbps"
    with _sync_launch_lock:
        if sync_state.running:
            return False
        sync_state.update(
            running=True,
            cancel_requested=False,
            completed_tracks=0,
            total_tracks=0,
            phase="starting",
            message=f"Changement en {label}...",
        )
        _sync_thread = threading.Thread(
            target=_playlist_quality_worker,
            args=(playlist_id, mode),
            daemon=True,
            name="ytm-quality",
        )
        _sync_thread.start()
        return True


# ---------------------------------------------------------------------------
# Background sync orchestrator
# ---------------------------------------------------------------------------

def _sync_worker(playlist_ids: Optional[List[str]] = None) -> None:
    try:
        ensure_ffmpeg()
        if playlist_ids:
            targets = [p for p in list_playlists() if p["id"] in playlist_ids]
        else:
            targets = list_playlists(only_enabled=True)

        if not targets:
            sync_state.update(
                running=False,
                phase="idle",
                message="Aucune playlist active à synchroniser.",
                last_finished_at=now_iso(),
            )
            return

        # Phase 1: refresh metadata from YouTube Music for each target playlist
        sync_state.update(phase="fetching", message="Récupération des playlists YouTube Music...")
        all_tracks_by_pl: List[Tuple[Dict[str, Any], List[Dict[str, Any]]]] = []
        total_to_process = 0

        for pl in targets:
            if sync_state.cancel_requested:
                break
            sync_state.update(
                current_playlist_id=pl["id"],
                current_playlist_name=pl["name"],
                message=f"Analyse de « {pl['name']} »...",
            )
            with get_db() as conn:
                conn.execute(
                    "UPDATE playlists SET status = 'syncing', last_error = '' WHERE id = ?",
                    (pl["id"],),
                )
            try:
                if pl.get("source") == "custom":
                    # Custom playlist: keep user's chosen tracks, only download included ones
                    with get_db() as conn:
                        rows = conn.execute(
                            """
                            SELECT t.* FROM playlist_tracks pt
                            JOIN tracks t ON t.id = pt.track_id
                            WHERE pt.playlist_id = ? AND COALESCE(pt.included, 1) = 1
                            ORDER BY pt.position ASC
                            """,
                            (pl["id"],),
                        ).fetchall()
                        track_rows = [dict(r) for r in rows]
                else:
                    meta = fetch_playlist_metadata(pl["yt_id"], pl["url"])
                    with get_db() as conn:
                        conn.execute(
                            "UPDATE playlists SET name = ?, cover_url = CASE WHEN ? != '' THEN ? ELSE cover_url END WHERE id = ?",
                            (meta["name"], meta.get("cover_url", ""), meta.get("cover_url", ""), pl["id"]),
                        )
                        _upsert_playlist_tracks(conn, pl["id"], meta["tracks"])
                        rows = conn.execute(
                            """
                            SELECT t.* FROM playlist_tracks pt
                            JOIN tracks t ON t.id = pt.track_id
                            WHERE pt.playlist_id = ? AND COALESCE(pt.included, 1) = 1
                            ORDER BY pt.position ASC
                            """,
                            (pl["id"],),
                        ).fetchall()
                        track_rows = [dict(r) for r in rows]
                all_tracks_by_pl.append((pl, track_rows))
                total_to_process += len(track_rows)
            except Exception as exc:
                with get_db() as conn:
                    conn.execute(
                        "UPDATE playlists SET status = 'error', last_error = ? WHERE id = ?",
                        (str(exc)[:260], pl["id"]),
                    )

        # Phase 2: download missing tracks incrementally
        sync_state.update(
            phase="downloading",
            total_tracks=total_to_process,
            completed_tracks=0,
        )
        done = 0
        for pl, track_rows in all_tracks_by_pl:
            if sync_state.cancel_requested:
                with get_db() as conn:
                    conn.execute("UPDATE playlists SET status = 'idle' WHERE id = ?", (pl["id"],))
                break

            sync_state.update(
                current_playlist_id=pl["id"],
                current_playlist_name=pl["name"],
            )
            for tr in track_rows:
                if sync_state.cancel_requested:
                    break
                sync_state.update(
                    current_track_title=f"{tr['artist']} — {tr['title']}",
                    message=f"Téléchargement ({done + 1}/{total_to_process}) : {tr['title']}",
                )
                download_track(tr)
                done += 1
                sync_state.update(completed_tracks=done)

            with get_db() as conn:
                conn.execute(
                    "UPDATE playlists SET status = 'ready', last_synced_at = ? WHERE id = ?",
                    (now_iso(), pl["id"]),
                )

        final_msg = (
            "Synchronisation annulée."
            if sync_state.cancel_requested
            else f"Synchronisation terminée ({done} titres prêts pour la Forerunner 265)."
        )
        sync_state.update(
            running=False,
            cancel_requested=False,
            phase="idle",
            current_playlist_id=None,
            current_playlist_name="",
            current_track_title="",
            message=final_msg,
            last_finished_at=now_iso(),
        )
    except Exception as exc:
        sync_state.update(
            running=False,
            cancel_requested=False,
            phase="error",
            message=f"Erreur de synchronisation : {exc}",
            last_finished_at=now_iso(),
        )


def start_sync(playlist_ids: Optional[List[str]] = None) -> bool:
    global _sync_thread
    with _sync_launch_lock:
        if sync_state.running:
            return False
        sync_state.update(
            running=True,
            cancel_requested=False,
            completed_tracks=0,
            total_tracks=0,
            phase="starting",
            message="Démarrage de la synchronisation...",
        )
        _sync_thread = threading.Thread(
            target=_sync_worker, args=(playlist_ids,), daemon=True, name="ytm-sync"
        )
        _sync_thread.start()
        return True


def cancel_sync() -> None:
    if sync_state.running:
        sync_state.update(cancel_requested=True, message="Arrêt demandé...")


def cleanup_orphan_files() -> Dict[str, int]:
    """Delete cached tracks not referenced by any existing playlist."""
    removed_tracks = 0
    freed_bytes = 0
    with get_db() as conn:
        orphans = conn.execute(
            """
            SELECT id, audio_path, cover_path, file_size FROM tracks
            WHERE id NOT IN (SELECT DISTINCT track_id FROM playlist_tracks)
            """
        ).fetchall()
        for row in orphans:
            for p_str in (row["audio_path"], row["cover_path"]):
                if p_str:
                    p = Path(p_str)
                    if p.exists():
                        freed_bytes += p.stat().st_size
                        p.unlink(missing_ok=True)
            conn.execute("DELETE FROM tracks WHERE id = ?", (row["id"],))
            removed_tracks += 1
    return {"removed_tracks": removed_tracks, "freed_bytes": freed_bytes}

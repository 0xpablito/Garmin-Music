import secrets
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from backend.config import DB_PATH

_lock = threading.RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


@contextmanager
def get_db():
    with _lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS playlists (
                id TEXT PRIMARY KEY,
                yt_id TEXT UNIQUE NOT NULL,
                url TEXT NOT NULL,
                name TEXT NOT NULL,
                description TEXT DEFAULT '',
                cover_url TEXT DEFAULT '',
                source TEXT DEFAULT 'url',
                enabled INTEGER DEFAULT 1,
                track_count INTEGER DEFAULT 0,
                synced_count INTEGER DEFAULT 0,
                status TEXT DEFAULT 'idle',
                last_error TEXT DEFAULT '',
                last_synced_at TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS tracks (
                id TEXT PRIMARY KEY,
                yt_video_id TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                artist TEXT DEFAULT 'Unknown Artist',
                album TEXT DEFAULT 'YouTube Music',
                duration INTEGER DEFAULT 0,
                cover_url TEXT DEFAULT '',
                cover_path TEXT DEFAULT '',
                audio_path TEXT DEFAULT '',
                audio_format TEXT DEFAULT 'mp3',
                file_size INTEGER DEFAULT 0,
                bitrate INTEGER DEFAULT 0,
                quality_rev INTEGER DEFAULT 0,
                status TEXT DEFAULT 'pending',
                error TEXT DEFAULT '',
                downloaded_at TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS playlist_tracks (
                playlist_id TEXT NOT NULL,
                track_id TEXT NOT NULL,
                position INTEGER NOT NULL,
                included INTEGER DEFAULT 1,
                PRIMARY KEY (playlist_id, track_id),
                FOREIGN KEY (playlist_id) REFERENCES playlists(id) ON DELETE CASCADE,
                FOREIGN KEY (track_id) REFERENCES tracks(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS watch_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                client TEXT DEFAULT '',
                detail TEXT DEFAULT '',
                status TEXT DEFAULT 'ok'
            );
            """
        )

        # Safe migrations for existing databases
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(playlist_tracks)").fetchall()}
        if "included" not in cols:
            conn.execute("ALTER TABLE playlist_tracks ADD COLUMN included INTEGER DEFAULT 1")

        t_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tracks)").fetchall()}
        if "bitrate" not in t_cols:
            conn.execute("ALTER TABLE tracks ADD COLUMN bitrate INTEGER DEFAULT 0")
        if "quality_rev" not in t_cols:
            conn.execute("ALTER TABLE tracks ADD COLUMN quality_rev INTEGER DEFAULT 0")
        if "audio_format" not in t_cols:
            conn.execute("ALTER TABLE tracks ADD COLUMN audio_format TEXT DEFAULT 'mp3'")

        defaults = {
            "subsonic_username": "garmin",
            "subsonic_password": secrets.token_urlsafe(9).replace("-", "a").replace("_", "b"),
            "audio_bitrate": "192",
            "auto_sync_enabled": "true",
            "auto_sync_interval_minutes": "360",
            "max_tracks_per_playlist": "150",
            "tunnel_mode": "cloudflare_quick",
            "tunnel_auto_start": "true",
            "cloudflare_token": "",
            "custom_public_url": "",
        }
        for k, v in defaults.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (k, v),
            )


def get_settings() -> Dict[str, str]:
    with get_db() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        return {r["key"]: r["value"] for r in rows}


def get_setting(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def update_settings(updates: Dict[str, Any]) -> Dict[str, str]:
    with get_db() as conn:
        for k, v in updates.items():
            if v is None:
                continue
            val = str(v).lower() if isinstance(v, bool) else str(v)
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (k, val),
            )
    return get_settings()


def log_watch_event(endpoint: str, client: str = "", detail: str = "", status: str = "ok") -> None:
    with get_db() as conn:
        conn.execute(
            "INSERT INTO watch_events (timestamp, endpoint, client, detail, status) VALUES (?, ?, ?, ?, ?)",
            (now_iso(), endpoint, client or "", detail or "", status),
        )
        conn.execute(
            "DELETE FROM watch_events WHERE id NOT IN "
            "(SELECT id FROM watch_events ORDER BY id DESC LIMIT 120)"
        )


def get_watch_events(limit: int = 40) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, timestamp, endpoint, client, detail, status "
            "FROM watch_events ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]


def list_playlists(only_enabled: bool = False) -> List[Dict[str, Any]]:
    with get_db() as conn:
        sql = "SELECT * FROM playlists"
        if only_enabled:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY created_at DESC"
        rows = conn.execute(sql).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            counts = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    SUM(CASE WHEN COALESCE(pt.included, 1) = 1 THEN 1 ELSE 0 END) AS included,
                    SUM(CASE WHEN COALESCE(pt.included, 1) = 1 AND t.status = 'ready' THEN 1 ELSE 0 END) AS ready,
                    SUM(CASE WHEN COALESCE(pt.included, 1) = 1 AND t.status = 'error' THEN 1 ELSE 0 END) AS failed,
                    COALESCE(SUM(CASE WHEN COALESCE(pt.included, 1) = 1 AND t.status = 'ready' THEN t.duration ELSE 0 END), 0) AS total_duration,
                    COALESCE(SUM(CASE WHEN COALESCE(pt.included, 1) = 1 AND t.status = 'ready' THEN t.file_size ELSE 0 END), 0) AS total_size
                FROM playlist_tracks pt
                JOIN tracks t ON t.id = pt.track_id
                WHERE pt.playlist_id = ?
                """,
                (d["id"],),
            ).fetchone()
            d["track_count"] = counts["total"] or 0
            d["included_count"] = counts["included"] or 0
            d["synced_count"] = counts["ready"] or 0
            d["failed_count"] = counts["failed"] or 0
            d["total_duration"] = counts["total_duration"] or 0
            d["total_size"] = counts["total_size"] or 0
            result.append(d)
        return result


def get_playlist(playlist_id: str) -> Optional[Dict[str, Any]]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM playlists WHERE id = ?", (playlist_id,)).fetchone()
        return dict(row) if row else None


def get_playlist_tracks(
    playlist_id: str, only_ready: bool = False, only_included: bool = False
) -> List[Dict[str, Any]]:
    with get_db() as conn:
        sql = """
            SELECT t.*, pt.position, COALESCE(pt.included, 1) AS included
            FROM playlist_tracks pt
            JOIN tracks t ON t.id = pt.track_id
            WHERE pt.playlist_id = ?
        """
        if only_ready:
            sql += " AND t.status = 'ready'"
        if only_included:
            sql += " AND COALESCE(pt.included, 1) = 1"
        sql += " ORDER BY pt.position ASC"
        rows = conn.execute(sql, (playlist_id,)).fetchall()
        return [dict(r) for r in rows]


def list_all_tracks() -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT
                t.*,
                GROUP_CONCAT(DISTINCT p.name) AS playlist_names,
                COUNT(DISTINCT pt.playlist_id) AS playlist_count
            FROM tracks t
            LEFT JOIN playlist_tracks pt ON pt.track_id = t.id
            LEFT JOIN playlists p ON p.id = pt.playlist_id
            GROUP BY t.id
            ORDER BY t.artist COLLATE NOCASE ASC, t.title COLLATE NOCASE ASC
            """
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["playlists"] = [n for n in (d.get("playlist_names") or "").split(",") if n]
            result.append(d)
        return result


def get_track(track_id: str) -> Optional[Dict[str, Any]]:
    # Strip optional Subsonic quality revision suffix (e.g. "abc123_r1" -> "abc123")
    base_id = track_id.split("_r", 1)[0] if "_r" in track_id else track_id
    with get_db() as conn:
        row = conn.execute("SELECT * FROM tracks WHERE id = ?", (base_id,)).fetchone()
        return dict(row) if row else None


def detect_mp3_bitrate(audio_path: str) -> int:
    try:
        from pathlib import Path

        p = Path(audio_path)
        if not p.exists():
            return 0
        if p.suffix.lower() == ".m4a":
            from mutagen.mp4 import MP4

            raw_kbps = int(round((MP4(str(p)).info.bitrate or 0) / 1000))
        else:
            from mutagen.mp3 import MP3

            raw_kbps = int(round((MP3(str(p)).info.bitrate or 0) / 1000))
        if raw_kbps <= 0:
            return 0
        for std in (96, 128, 160, 192, 256, 320):
            if abs(raw_kbps - std) <= 14:
                return std
        return raw_kbps
    except Exception:
        return 0


def backfill_track_bitrates() -> None:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, audio_path FROM tracks WHERE status = 'ready' AND COALESCE(bitrate, 0) = 0 AND audio_path != ''"
        ).fetchall()
        for r in rows:
            kbps = detect_mp3_bitrate(r["audio_path"])
            if kbps > 0:
                conn.execute("UPDATE tracks SET bitrate = ? WHERE id = ?", (kbps, r["id"]))


def get_storage_stats() -> Dict[str, Any]:
    with get_db() as conn:
        row = conn.execute(
            """
            SELECT
                COUNT(*) AS total_tracks,
                SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END) AS ready_tracks,
                COALESCE(SUM(CASE WHEN status = 'ready' THEN file_size ELSE 0 END), 0) AS total_bytes,
                COALESCE(SUM(CASE WHEN status = 'ready' THEN duration ELSE 0 END), 0) AS total_duration
            FROM tracks
            """
        ).fetchone()
        pl_row = conn.execute(
            "SELECT COUNT(*) AS total_playlists, SUM(CASE WHEN enabled = 1 THEN 1 ELSE 0 END) AS enabled_playlists FROM playlists"
        ).fetchone()
        return {
            "total_tracks": row["total_tracks"] or 0,
            "ready_tracks": row["ready_tracks"] or 0,
            "total_bytes": row["total_bytes"] or 0,
            "total_duration": row["total_duration"] or 0,
            "total_playlists": pl_row["total_playlists"] or 0,
            "enabled_playlists": pl_row["enabled_playlists"] or 0,
        }

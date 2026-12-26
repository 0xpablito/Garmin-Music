import datetime
import json
import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import httpx
import tidalapi

from backend.config import TIDAL_AUTH_PATH
from backend.db import get_setting

TIDAL_UUID_RE = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.IGNORECASE,
)

_session_lock = threading.Lock()
_cached_session: Optional[tidalapi.Session] = None

# In-flight OAuth device login state
_oauth_lock = threading.Lock()
_oauth_state: Dict[str, Any] = {
    "status": "idle",  # idle | pending | connected | error
    "verification_url": "",
    "user_code": "",
    "expires_at": 0.0,
    "error": "",
}


def is_tidal_url_or_id(raw: str) -> bool:
    s = (raw or "").strip().lower()
    if "tidal.com" in s:
        return True
    if s.startswith("tidal:"):
        return True
    return bool(re.fullmatch(TIDAL_UUID_RE, s))


def parse_tidal_playlist_id(raw: str) -> Tuple[str, str]:
    text = (raw or "").strip()
    if text.lower().startswith("tidal:"):
        text = text.split(":", 1)[1].strip()
    m = TIDAL_UUID_RE.search(text)
    if not m:
        raise ValueError(
            "URL ou identifiant de playlist Tidal invalide "
            "(ex: https://tidal.com/browse/playlist/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx)."
        )
    uuid = m.group(0).lower()
    return f"tidal:{uuid}", f"https://tidal.com/browse/playlist/{uuid}"


def _save_session(session: tidalapi.Session) -> None:
    expiry_str = None
    if getattr(session, "expiry_time", None):
        exp = session.expiry_time
        expiry_str = exp.isoformat() if isinstance(exp, datetime.datetime) else str(exp)
    payload = {
        "token_type": session.token_type,
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expiry_time": expiry_str,
        "is_pkce": bool(getattr(session, "is_pkce", False)),
    }
    TIDAL_AUTH_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def get_tidal_session() -> Optional[tidalapi.Session]:
    global _cached_session
    with _session_lock:
        if _cached_session is not None:
            try:
                if _cached_session.check_login():
                    return _cached_session
            except Exception:
                _cached_session = None

        if not TIDAL_AUTH_PATH.exists():
            return None

        try:
            data = json.loads(TIDAL_AUTH_PATH.read_text(encoding="utf-8"))
            session = tidalapi.Session()
            expiry = data.get("expiry_time")
            if isinstance(expiry, str) and expiry:
                try:
                    expiry = datetime.datetime.fromisoformat(expiry)
                except Exception:
                    expiry = None
            ok = session.load_oauth_session(
                token_type=data.get("token_type") or "Bearer",
                access_token=data.get("access_token") or "",
                refresh_token=data.get("refresh_token"),
                expiry_time=expiry,
                is_pkce=bool(data.get("is_pkce", False)),
            )
            if ok and session.check_login():
                _save_session(session)
                _cached_session = session
                return session
        except Exception:
            pass
        return None


def is_tidal_connected() -> bool:
    if not TIDAL_AUTH_PATH.exists() or TIDAL_AUTH_PATH.stat().st_size < 20:
        return False
    return get_tidal_session() is not None


def disconnect_tidal() -> None:
    global _cached_session
    with _session_lock:
        _cached_session = None
    TIDAL_AUTH_PATH.unlink(missing_ok=True)
    with _oauth_lock:
        _oauth_state.update(
            status="idle",
            verification_url="",
            user_code="",
            expires_at=0.0,
            error="",
        )


def get_tidal_auth_status() -> Dict[str, Any]:
    connected = is_tidal_connected()
    with _oauth_lock:
        st = dict(_oauth_state)
    if connected:
        st["status"] = "connected"
        st["error"] = ""
    elif st["status"] == "pending" and st["expires_at"] and time.time() > st["expires_at"]:
        st["status"] = "idle"
        st["verification_url"] = ""
        st["user_code"] = ""
    return {
        "connected": connected,
        **st,
    }


def start_tidal_oauth() -> Dict[str, Any]:
    global _cached_session
    session = tidalapi.Session()
    login, future = session.login_oauth()
    verify_url = getattr(login, "verification_uri_complete", "") or ""
    if verify_url and not verify_url.startswith("http"):
        verify_url = f"https://{verify_url}"
    user_code = getattr(login, "user_code", "") or ""
    expires_in = int(getattr(login, "expires_in", 300) or 300)

    with _oauth_lock:
        _oauth_state.update(
            status="pending",
            verification_url=verify_url,
            user_code=user_code,
            expires_at=time.time() + expires_in,
            error="",
        )

    def _wait_login() -> None:
        global _cached_session
        try:
            future.result(timeout=expires_in + 10)
            if session.check_login():
                _save_session(session)
                with _session_lock:
                    _cached_session = session
                with _oauth_lock:
                    _oauth_state.update(
                        status="connected",
                        verification_url="",
                        user_code="",
                        expires_at=0.0,
                        error="",
                    )
            else:
                with _oauth_lock:
                    _oauth_state.update(status="error", error="Connexion Tidal non validée.")
        except Exception as exc:
            with _oauth_lock:
                if _oauth_state.get("status") == "pending":
                    _oauth_state.update(status="error", error=f"Connexion expirée ou annulée ({exc}).")

    threading.Thread(target=_wait_login, daemon=True, name="tidal-oauth").start()
    return get_tidal_auth_status()


def _safe_playlist_image(pl: Any) -> str:
    try:
        return pl.image(480) or ""
    except Exception:
        return ""


def _safe_album_image(album: Any) -> str:
    if not album:
        return ""
    try:
        return album.image(320) or ""
    except Exception:
        return ""


def list_tidal_library_playlists() -> List[Dict[str, Any]]:
    session = get_tidal_session()
    if not session:
        raise ValueError("Aucun compte Tidal connecté.")

    results: List[Dict[str, Any]] = []
    seen = set()

    sources = []
    try:
        sources.extend(session.user.playlists() or [])
    except Exception:
        pass
    try:
        if getattr(session.user, "favorites", None):
            sources.extend(session.user.favorites.playlists() or [])
    except Exception:
        pass

    for pl in sources:
        pid = str(getattr(pl, "id", "") or "").lower()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        results.append(
            {
                "yt_id": f"tidal:{pid}",
                "name": getattr(pl, "name", None) or "Playlist Tidal",
                "url": f"https://tidal.com/browse/playlist/{pid}",
                "cover_url": _safe_playlist_image(pl),
                "track_count": int(getattr(pl, "num_tracks", 0) or 0),
                "description": getattr(pl, "description", "") or "",
            }
        )
    return results


def _fetch_public_tidal_playlist_fallback(uuid: str, max_tracks: int) -> Optional[Dict[str, Any]]:
    """Best-effort metadata scrape for public Tidal playlist URLs when not logged in."""
    try:
        url = f"https://tidal.com/browse/playlist/{uuid}"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "fr-FR,fr;q=0.9,en;q=0.8",
        }
        with httpx.Client(timeout=15.0, follow_redirects=True) as client:
            resp = client.get(url, headers=headers)
            if resp.status_code != 200:
                return None
            html = resp.text

        # Look for JSON-LD MusicPlaylist schema embedded on Tidal browse pages
        ld_matches = re.findall(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html,
            re.DOTALL | re.IGNORECASE,
        )
        for raw_ld in ld_matches:
            try:
                obj = json.loads(raw_ld.strip())
            except Exception:
                continue
            if isinstance(obj, list):
                obj = next((o for o in obj if isinstance(o, dict) and o.get("@type") == "MusicPlaylist"), None)
            if not isinstance(obj, dict) or obj.get("@type") != "MusicPlaylist":
                continue

            name = obj.get("name") or f"Tidal {uuid[:8]}"
            cover = obj.get("image") or ""
            if isinstance(cover, list):
                cover = cover[0] if cover else ""
            raw_tracks = obj.get("track") or []
            tracks_out = []
            for item in raw_tracks[:max_tracks]:
                if not isinstance(item, dict):
                    continue
                t_name = item.get("name") or ""
                by = item.get("byArtist")
                if isinstance(by, list):
                    artist = ", ".join(a.get("name", "") for a in by if isinstance(a, dict) and a.get("name"))
                elif isinstance(by, dict):
                    artist = by.get("name") or ""
                else:
                    artist = ""
                album_obj = item.get("inAlbum")
                album = album_obj.get("name", "") if isinstance(album_obj, dict) else name
                dur_iso = str(item.get("duration") or "")
                dur_s = 0
                m_dur = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", dur_iso)
                if m_dur:
                    dur_s = (
                        int(m_dur.group(1) or 0) * 3600
                        + int(m_dur.group(2) or 0) * 60
                        + int(m_dur.group(3) or 0)
                    )
                if t_name:
                    tracks_out.append(
                        {
                            "title": t_name,
                            "artist": artist or "Tidal",
                            "album": album or name,
                            "duration": dur_s,
                            "cover_url": cover,
                        }
                    )
            if tracks_out:
                return {
                    "yt_id": f"tidal:{uuid}",
                    "name": name,
                    "description": obj.get("description") or "",
                    "cover_url": cover,
                    "raw_tracks": tracks_out,
                }
    except Exception:
        return None
    return None


def _norm_words(text: str) -> set:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return {w for w in cleaned.split() if len(w) > 1}


def _resolve_track_to_ytm(
    ytm_client: Any,
    title: str,
    artist: str,
    album: str,
    duration: int,
    cover_url: str,
) -> Optional[Dict[str, Any]]:
    """Match a Tidal track cleanly to its YouTube Music song videoId for DRM-free audio."""
    query = f"{artist} {title}".strip()
    if not query:
        return None

    target_title_words = _norm_words(title)
    target_artist_words = _norm_words(artist)

    best = None
    best_score = -10_000.0
    try:
        candidates = ytm_client.search(query, filter="songs", limit=5) or []
        if not candidates:
            candidates = ytm_client.search(query, filter="videos", limit=3) or []
        for cand in candidates:
            vid = cand.get("videoId")
            if not vid:
                continue
            c_title = cand.get("title") or ""
            c_artists = ", ".join(a.get("name", "") for a in (cand.get("artists") or []) if a.get("name"))
            c_dur = int(cand.get("duration_seconds") or 0)
            if not c_dur and cand.get("duration"):
                parts = [p for p in str(cand["duration"]).split(":") if p.isdigit()]
                if len(parts) == 2:
                    c_dur = int(parts[0]) * 60 + int(parts[1])
                elif len(parts) == 3:
                    c_dur = int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])

            score = 0.0
            c_t_words = _norm_words(c_title)
            c_a_words = _norm_words(c_artists)
            if target_title_words:
                score += 40.0 * (len(target_title_words & c_t_words) / len(target_title_words))
            if target_artist_words:
                score += 30.0 * (len(target_artist_words & (c_a_words | c_t_words)) / len(target_artist_words))
            if duration > 0 and c_dur > 0:
                diff = abs(duration - c_dur)
                if diff <= 5:
                    score += 30.0
                elif diff <= 15:
                    score += 15.0
                else:
                    score -= min(40.0, diff * 0.5)
            # Slightly penalize live/karaoke/remix unless requested in Tidal title
            low_c = c_title.lower()
            low_t = title.lower()
            for bad in ("karaoke", "instrumental", "cover", "live", "slowed", "sped up"):
                if bad in low_c and bad not in low_t:
                    score -= 25.0

            if score > best_score:
                best_score = score
                c_thumbs = cand.get("thumbnails") or []
                c_cover = c_thumbs[-1]["url"] if c_thumbs else ""
                best = {
                    "yt_video_id": vid,
                    "title": title,
                    "artist": artist or c_artists or "Tidal",
                    "album": album or title,
                    "duration": duration or c_dur,
                    "cover_url": cover_url or c_cover,
                }
    except Exception:
        return None
    return best


def fetch_tidal_playlist_metadata(tidal_yt_id: str, ytm_client: Any) -> Dict[str, Any]:
    uuid = tidal_yt_id.split(":", 1)[1] if ":" in tidal_yt_id else tidal_yt_id
    max_tracks = int(get_setting("max_tracks_per_playlist", "150") or 150)

    raw_meta: Optional[Dict[str, Any]] = None
    session = get_tidal_session()

    if session is not None:
        try:
            pl = session.playlist(uuid)
            name = getattr(pl, "name", None) or f"Playlist Tidal {uuid[:8]}"
            desc = getattr(pl, "description", "") or ""
            cover = _safe_playlist_image(pl)
            raw_tracks = []
            offset = 0
            while len(raw_tracks) < max_tracks:
                batch = pl.tracks(limit=min(100, max_tracks - len(raw_tracks)), offset=offset) or []
                if not batch:
                    break
                for t in batch:
                    t_title = getattr(t, "name", "") or ""
                    if not t_title:
                        continue
                    t_artists = ", ".join(
                        a.name for a in (getattr(t, "artists", None) or []) if getattr(a, "name", None)
                    )
                    if not t_artists and getattr(t, "artist", None):
                        t_artists = getattr(t.artist, "name", "") or ""
                    alb = getattr(t, "album", None)
                    t_album = getattr(alb, "name", "") if alb else name
                    t_cover = _safe_album_image(alb) or cover
                    t_dur = int(getattr(t, "duration", 0) or 0)
                    raw_tracks.append(
                        {
                            "title": t_title,
                            "artist": t_artists or "Tidal",
                            "album": t_album or name,
                            "duration": t_dur,
                            "cover_url": t_cover,
                        }
                    )
                offset += len(batch)
                if len(batch) < 100:
                    break
            raw_meta = {
                "yt_id": f"tidal:{uuid}",
                "name": name,
                "description": desc,
                "cover_url": cover or (raw_tracks[0]["cover_url"] if raw_tracks else ""),
                "raw_tracks": raw_tracks,
            }
        except Exception as exc:
            raise ValueError(f"Impossible de lire cette playlist Tidal : {exc}") from exc
    else:
        raw_meta = _fetch_public_tidal_playlist_fallback(uuid, max_tracks)
        if not raw_meta:
            raise ValueError(
                "Connecte ton compte Tidal en 1 clic (onglet + → Tidal) pour importer cette playlist Tidal."
            )

    # Resolve each Tidal track cleanly to its YouTube Music song videoId
    resolved_tracks: List[Dict[str, Any]] = []
    seen_vids = set()
    for rt in raw_meta["raw_tracks"]:
        matched = _resolve_track_to_ytm(
            ytm_client,
            title=rt["title"],
            artist=rt["artist"],
            album=rt["album"],
            duration=rt["duration"],
            cover_url=rt["cover_url"],
        )
        if matched and matched["yt_video_id"] not in seen_vids:
            seen_vids.add(matched["yt_video_id"])
            resolved_tracks.append(matched)

    return {
        "yt_id": raw_meta["yt_id"],
        "name": raw_meta["name"],
        "description": raw_meta["description"],
        "cover_url": raw_meta["cover_url"],
        "tracks": resolved_tracks,
    }

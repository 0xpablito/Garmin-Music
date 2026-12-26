import asyncio
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from backend.config import COVERS_DIR, DEFAULT_PORT, FRONTEND_DIR, ROOT_DIR
from backend.db import (
    backfill_track_bitrates,
    get_db,
    get_playlist,
    get_playlist_tracks,
    get_setting,
    get_settings,
    get_storage_stats,
    get_track,
    get_watch_events,
    init_db,
    list_all_tracks,
    list_playlists,
    now_iso,
    update_settings,
)
from backend.subsonic_router import router as subsonic_router
from backend.tidal_service import (
    disconnect_tidal,
    get_tidal_auth_status,
    is_tidal_connected,
    list_tidal_library_playlists,
    start_tidal_oauth,
)
from backend.tunnel_manager import tunnel_manager
from backend.ytm_service import (
    add_or_update_playlist,
    cancel_sync,
    change_track_quality,
    cleanup_orphan_files,
    disconnect_ytm_auth,
    ensure_ffmpeg,
    is_ytm_connected,
    list_ytm_library_playlists,
    save_ytm_auth,
    start_playlist_quality_change,
    start_sync,
    sync_state,
)

# ---------------------------------------------------------------------------
# OS Startup auto-launch helper (Windows Startup / macOS LaunchAgent)
# ---------------------------------------------------------------------------

def _startup_entry_path() -> Path:
    if os.name == "nt":
        appdata = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "GarminYTMSync.vbs"
    return Path.home() / "Library" / "LaunchAgents" / "com.garminytm.sync.plist"


def is_windows_startup_enabled() -> bool:
    return _startup_entry_path().exists()


def set_windows_startup(enabled: bool) -> bool:
    target = _startup_entry_path()
    if enabled:
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            launcher = ROOT_DIR / "scripts" / "start-headless.vbs"
            vbs_code = (
                'Set WshShell = CreateObject("WScript.Shell")\n'
                f'WshShell.Run """{launcher}""", 0, False\n'
            )
            target.write_text(vbs_code, encoding="utf-8")
        else:
            py_bin = ROOT_DIR / ".venv" / "bin" / "python"
            run_py = ROOT_DIR / "run.py"
            plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.garminytm.sync</string>
  <key>ProgramArguments</key>
  <array>
    <string>{py_bin}</string>
    <string>{run_py}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>{ROOT_DIR}</string>
  <key>RunAtLoad</key>
  <true/>
</dict>
</plist>
"""
            target.write_text(plist, encoding="utf-8")
    else:
        target.unlink(missing_ok=True)
    return is_windows_startup_enabled()


# ---------------------------------------------------------------------------
# Background periodic auto-sync task
# ---------------------------------------------------------------------------

async def _auto_sync_loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            enabled = get_setting("auto_sync_enabled", "true").lower() == "true"
            interval_min = max(15, int(get_setting("auto_sync_interval_minutes", "360") or 360))
            if enabled and not sync_state.running:
                pls = list_playlists(only_enabled=True)
                if pls:
                    start_sync()
            await asyncio.sleep(interval_min * 60)
        except asyncio.CancelledError:
            break
        except Exception:
            await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    backfill_track_bitrates()
    ensure_ffmpeg()

    # Auto-start HTTPS tunnel in background so the desktop window appears instantly
    if get_setting("tunnel_auto_start", "true").lower() == "true":
        mode = get_setting("tunnel_mode", "cloudflare_quick")
        if mode in ("cloudflare_quick", "tailscale", "cloudflare_named", "custom"):
            import threading

            threading.Thread(
                target=tunnel_manager.start, args=(mode,), daemon=True, name="tunnel-autostart"
            ).start()

    bg_task = asyncio.create_task(_auto_sync_loop())
    try:
        yield
    finally:
        bg_task.cancel()
        tunnel_manager.stop()


app = FastAPI(
    title="GarminYTM Sync",
    version="1.0.0",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:8765", "http://localhost:8765"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def _is_local_request(request) -> bool:
    host = (request.headers.get("host") or "").split(":")[0].lower()
    if host not in ("127.0.0.1", "localhost"):
        return False
    # Any request proxied through Cloudflare Tunnel or Tailscale Funnel carries forwarded headers
    for hdr in ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-forwarded-host", "tailscale-user-login"):
        if request.headers.get(hdr):
            return False
    return True


@app.middleware("http")
async def normalize_and_protect_paths(request, call_next):
    path = request.scope.get("path", "")
    # Fix accidental trailing slash or duplicate /rest in SubMusic Server URL settings
    if "//" in path:
        while "//" in path:
            path = path.replace("//", "/")
        request.scope["path"] = path
    if path.startswith("/rest/rest/"):
        path = path.replace("/rest/rest/", "/rest/", 1)
        request.scope["path"] = path

    # Security: external requests (Tailscale Funnel / Cloudflare Tunnel) may ONLY hit /rest/*
    if not _is_local_request(request):
        if "json.server.php" in path:
            from backend.db import log_watch_event

            log_watch_event(
                "config",
                request.query_params.get("client", "SubMusic"),
                "SubMusic est réglé sur Ampache au lieu de Subsonic ! Change API Type -> Subsonic.",
                status="error",
            )
            return Response(status_code=404)
        if not path.startswith("/rest/"):
            return Response(status_code=404)

    return await call_next(request)


app.include_router(subsonic_router)

if FRONTEND_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR)), name="assets")


# ---------------------------------------------------------------------------
# Pydantic schemas
# ---------------------------------------------------------------------------

class AddPlaylistReq(BaseModel):
    url: str
    name: Optional[str] = None
    source: str = "url"
    sync_now: bool = True


class UpdatePlaylistReq(BaseModel):
    enabled: Optional[bool] = None
    name: Optional[str] = None


class CreateCustomPlaylistReq(BaseModel):
    name: str
    track_ids: List[str] = []


class ToggleTrackReq(BaseModel):
    included: bool


class AddTracksToPlaylistReq(BaseModel):
    track_ids: List[str]


class QualityChangeReq(BaseModel):
    bitrate: str


class SyncReq(BaseModel):
    playlist_ids: Optional[List[str]] = None


class YtmAuthReq(BaseModel):
    raw_headers: str


class TunnelStartReq(BaseModel):
    mode: Optional[str] = None


class SettingsUpdateReq(BaseModel):
    subsonic_username: Optional[str] = None
    subsonic_password: Optional[str] = None
    audio_bitrate: Optional[str] = None
    auto_sync_enabled: Optional[bool] = None
    auto_sync_interval_minutes: Optional[int] = None
    max_tracks_per_playlist: Optional[int] = None
    tunnel_mode: Optional[str] = None
    tunnel_auto_start: Optional[bool] = None
    cloudflare_token: Optional[str] = None
    custom_public_url: Optional[str] = None


class StartupToggleReq(BaseModel):
    enabled: bool


# ---------------------------------------------------------------------------
# Frontend & Dashboard API
# ---------------------------------------------------------------------------

@app.get("/")
async def index():
    idx = FRONTEND_DIR / "index.html"
    if not idx.exists():
        return Response("Frontend not found", status_code=404)
    return FileResponse(str(idx))


@app.get("/api/status")
async def api_status():
    settings = get_settings()
    return {
        "sync": sync_state.snapshot(),
        "tunnel": tunnel_manager.status(),
        "stats": get_storage_stats(),
        "ytm_connected": is_ytm_connected(),
        "tidal_connected": is_tidal_connected(),
        "windows_startup": is_windows_startup_enabled(),
        "ffmpeg_ready": ensure_ffmpeg() is not None,
        "local_url": f"http://127.0.0.1:{DEFAULT_PORT}",
        "settings": {
            "subsonic_username": settings.get("subsonic_username", "garmin"),
            "subsonic_password": settings.get("subsonic_password", ""),
            "audio_bitrate": settings.get("audio_bitrate", "192"),
            "auto_sync_enabled": settings.get("auto_sync_enabled", "true") == "true",
            "auto_sync_interval_minutes": int(settings.get("auto_sync_interval_minutes", "360") or 360),
            "max_tracks_per_playlist": int(settings.get("max_tracks_per_playlist", "150") or 150),
            "tunnel_mode": settings.get("tunnel_mode", "cloudflare_quick"),
            "tunnel_auto_start": settings.get("tunnel_auto_start", "true") == "true",
            "has_cloudflare_token": bool(settings.get("cloudflare_token", "")),
            "custom_public_url": settings.get("custom_public_url", ""),
        },
    }


@app.get("/api/playlists")
async def api_list_playlists():
    return {"playlists": list_playlists()}


@app.get("/api/tracks")
async def api_list_all_tracks():
    return {"tracks": list_all_tracks()}


@app.post("/api/playlists/custom")
async def api_create_custom_playlist(req: CreateCustomPlaylistReq):
    name = req.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Nom de playlist requis.")
    pl_id = f"c_{secrets.token_hex(5)}"
    yt_id = f"custom_{pl_id}"
    cover_url = ""
    with get_db() as conn:
        if req.track_ids:
            first = conn.execute(
                "SELECT cover_url FROM tracks WHERE id = ?", (req.track_ids[0],)
            ).fetchone()
            if first and first["cover_url"]:
                cover_url = first["cover_url"]
        conn.execute(
            """
            INSERT INTO playlists (id, yt_id, url, name, description, cover_url, source, enabled, track_count, status, created_at)
            VALUES (?, ?, '', ?, 'Playlist personnalisée', ?, 'custom', 1, 0, 'ready', ?)
            """,
            (pl_id, yt_id, name, cover_url, now_iso()),
        )
        pos = 0
        for tid in req.track_ids:
            exists = conn.execute("SELECT id FROM tracks WHERE id = ?", (tid,)).fetchone()
            if exists:
                conn.execute(
                    "INSERT OR IGNORE INTO playlist_tracks (playlist_id, track_id, position, included) VALUES (?, ?, ?, 1)",
                    (pl_id, tid, pos),
                )
                pos += 1
        conn.execute("UPDATE playlists SET track_count = ? WHERE id = ?", (pos, pl_id))
    return {"playlist": get_playlist(pl_id)}


@app.patch("/api/playlists/{playlist_id}/tracks/{track_id}")
async def api_toggle_playlist_track(playlist_id: str, track_id: str, req: ToggleTrackReq):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    with get_db() as conn:
        cur = conn.execute(
            "UPDATE playlist_tracks SET included = ? WHERE playlist_id = ? AND track_id = ?",
            (1 if req.included else 0, playlist_id, track_id),
        )
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="Titre introuvable dans cette playlist")
    return {"playlist_id": playlist_id, "track_id": track_id, "included": req.included}


@app.post("/api/playlists/{playlist_id}/tracks")
async def api_add_tracks_to_playlist(playlist_id: str, req: AddTracksToPlaylistReq):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    added = 0
    with get_db() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(position), -1) AS max_pos FROM playlist_tracks WHERE playlist_id = ?",
            (playlist_id,),
        ).fetchone()
        pos = (row["max_pos"] if row else -1) + 1
        first_cover = ""
        for tid in req.track_ids:
            tr = conn.execute("SELECT id, cover_url FROM tracks WHERE id = ?", (tid,)).fetchone()
            if not tr:
                continue
            if not first_cover and tr["cover_url"]:
                first_cover = tr["cover_url"]
            cur = conn.execute(
                "INSERT OR IGNORE INTO playlist_tracks (playlist_id, track_id, position, included) VALUES (?, ?, ?, 1)",
                (playlist_id, tid, pos),
            )
            if cur.rowcount > 0:
                pos += 1
                added += 1
        if first_cover and not pl.get("cover_url"):
            conn.execute("UPDATE playlists SET cover_url = ? WHERE id = ?", (first_cover, playlist_id))
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,)
        ).fetchone()["c"]
        conn.execute("UPDATE playlists SET track_count = ? WHERE id = ?", (total, playlist_id))
    return {"added": added, "playlist": get_playlist(playlist_id)}


@app.delete("/api/playlists/{playlist_id}/tracks/{track_id}")
async def api_remove_track_from_playlist(playlist_id: str, track_id: str):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    with get_db() as conn:
        conn.execute(
            "DELETE FROM playlist_tracks WHERE playlist_id = ? AND track_id = ?",
            (playlist_id, track_id),
        )
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM playlist_tracks WHERE playlist_id = ?", (playlist_id,)
        ).fetchone()["c"]
        conn.execute("UPDATE playlists SET track_count = ? WHERE id = ?", (total, playlist_id))
    return {"removed": True}


@app.post("/api/tracks/{track_id}/quality")
async def api_change_track_quality(track_id: str, req: QualityChangeReq):
    try:
        updated = await asyncio.to_thread(change_track_quality, track_id, req.bitrate)
        return {"track": updated}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/playlists/{playlist_id}/quality")
async def api_change_playlist_quality(playlist_id: str, req: QualityChangeReq):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    try:
        update_settings({"audio_bitrate": str(req.bitrate)})
        started = start_playlist_quality_change(playlist_id, req.bitrate)
        return {"started": started, "bitrate": str(req.bitrate)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/playlists")
async def api_add_playlist(req: AddPlaylistReq):
    try:
        pl = await asyncio.to_thread(add_or_update_playlist, req.url, req.source, req.name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if req.sync_now:
        start_sync([pl["id"]])

    return {"playlist": pl, "sync_started": req.sync_now}


@app.get("/api/playlists/{playlist_id}/tracks")
async def api_playlist_tracks(playlist_id: str):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    tracks = get_playlist_tracks(playlist_id)
    return {"playlist": pl, "tracks": tracks}


@app.patch("/api/playlists/{playlist_id}")
async def api_update_playlist(playlist_id: str, req: UpdatePlaylistReq):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    with get_db() as conn:
        if req.enabled is not None:
            conn.execute(
                "UPDATE playlists SET enabled = ? WHERE id = ?",
                (1 if req.enabled else 0, playlist_id),
            )
        if req.name is not None and req.name.strip():
            conn.execute(
                "UPDATE playlists SET name = ? WHERE id = ?",
                (req.name.strip(), playlist_id),
            )
    return {"playlist": get_playlist(playlist_id)}


@app.delete("/api/playlists/{playlist_id}")
async def api_delete_playlist(playlist_id: str):
    pl = get_playlist(playlist_id)
    if not pl:
        raise HTTPException(status_code=404, detail="Playlist introuvable")
    with get_db() as conn:
        conn.execute("DELETE FROM playlists WHERE id = ?", (playlist_id,))
    cleanup = cleanup_orphan_files()
    return {"deleted": True, "cleanup": cleanup}


@app.post("/api/sync")
async def api_trigger_sync(req: Optional[SyncReq] = None):
    pl_ids = req.playlist_ids if req else None
    started = start_sync(pl_ids)
    return {"started": started, "sync": sync_state.snapshot()}


@app.post("/api/sync/cancel")
async def api_cancel_sync():
    cancel_sync()
    return {"sync": sync_state.snapshot()}


@app.post("/api/cleanup")
async def api_cleanup():
    res = await asyncio.to_thread(cleanup_orphan_files)
    return res


@app.post("/api/ytm/auth")
async def api_ytm_auth(req: YtmAuthReq):
    try:
        res = await asyncio.to_thread(save_ytm_auth, req.raw_headers)
        return res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/ytm/auth")
async def api_ytm_disconnect():
    disconnect_ytm_auth()
    return {"connected": False}


@app.get("/api/ytm/library")
async def api_ytm_library():
    if not is_ytm_connected():
        raise HTTPException(status_code=400, detail="Compte YouTube Music non connecté.")
    try:
        ytm_playlists = await asyncio.to_thread(list_ytm_library_playlists)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Erreur lecture bibliothèque YT Music : {exc}") from exc

    existing_yt_ids = {p["yt_id"] for p in list_playlists()}
    for p in ytm_playlists:
        p["already_added"] = p["yt_id"] in existing_yt_ids
    return {"playlists": ytm_playlists}


@app.post("/api/tidal/auth/start")
async def api_tidal_auth_start():
    try:
        return await asyncio.to_thread(start_tidal_oauth)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Impossible de démarrer la connexion Tidal : {exc}") from exc


@app.get("/api/tidal/auth/status")
async def api_tidal_auth_status():
    return await asyncio.to_thread(get_tidal_auth_status)


@app.delete("/api/tidal/auth")
async def api_tidal_disconnect():
    disconnect_tidal()
    return {"connected": False}


@app.get("/api/tidal/library")
async def api_tidal_library():
    if not is_tidal_connected():
        raise HTTPException(status_code=400, detail="Compte Tidal non connecté.")
    try:
        tidal_playlists = await asyncio.to_thread(list_tidal_library_playlists)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Erreur lecture bibliothèque Tidal : {exc}") from exc

    existing_yt_ids = {p["yt_id"] for p in list_playlists()}
    for p in tidal_playlists:
        p["already_added"] = p["yt_id"] in existing_yt_ids
    return {"playlists": tidal_playlists}


@app.post("/api/tunnel/start")
async def api_tunnel_start(req: Optional[TunnelStartReq] = None):
    mode = req.mode if req else None
    if mode:
        update_settings({"tunnel_mode": mode})
    st = await asyncio.to_thread(tunnel_manager.start, mode)
    return {"tunnel": st}


@app.post("/api/tunnel/stop")
async def api_tunnel_stop():
    st = await asyncio.to_thread(tunnel_manager.stop)
    return {"tunnel": st}


@app.post("/api/subsonic/test")
async def api_test_subsonic():
    settings = get_settings()
    user = settings.get("subsonic_username", "garmin")
    pwd = settings.get("subsonic_password", "")
    t_status = tunnel_manager.status()
    base_url = t_status["public_url"] if t_status["public_url"] else f"http://127.0.0.1:{DEFAULT_PORT}"
    is_https = base_url.startswith("https://")

    params = {"u": user, "p": pwd, "v": "1.10.2", "c": "GarminYTM-SelfTest", "f": "json"}
    try:
        async with httpx.AsyncClient(timeout=12.0) as client:
            ping_resp = await client.get(f"{base_url}/rest/ping", params=params)
            ping_json = ping_resp.json()
            pl_resp = await client.get(f"{base_url}/rest/getPlaylists", params=params)
            pl_json = pl_resp.json()

        ping_ok = ping_json.get("subsonic-response", {}).get("status") == "ok"
        pls = pl_json.get("subsonic-response", {}).get("playlists", {}).get("playlist", [])
        return {
            "ok": ping_ok,
            "tested_url": base_url,
            "https_ready_for_garmin": is_https and ping_ok,
            "playlists_visible_on_watch": len(pls),
            "message": (
                f"Succès ! {len(pls)} playlist(s) visible(s) par SubMusic en HTTPS."
                if (is_https and ping_ok)
                else "API OK en local, mais démarre le tunnel HTTPS pour que la Forerunner 265 puisse se connecter."
            ),
        }
    except Exception as exc:
        return {
            "ok": False,
            "tested_url": base_url,
            "https_ready_for_garmin": False,
            "playlists_visible_on_watch": 0,
            "message": f"Échec du test sur {base_url} : {exc}",
        }


@app.get("/api/events")
async def api_events():
    return {"events": get_watch_events(50)}


@app.put("/api/settings")
async def api_update_settings(req: SettingsUpdateReq):
    updates: Dict[str, Any] = {}
    for field, val in req.model_dump(exclude_none=True).items():
        if field == "subsonic_password" and not val.strip():
            continue
        updates[field] = val
    update_settings(updates)
    return await api_status()


@app.post("/api/settings/regenerate-password")
async def api_regenerate_password():
    new_pw = secrets.token_urlsafe(9).replace("-", "a").replace("_", "b")
    update_settings({"subsonic_password": new_pw})
    return {"subsonic_password": new_pw}


@app.post("/api/windows-startup")
async def api_windows_startup(req: StartupToggleReq):
    enabled = set_windows_startup(req.enabled)
    return {"windows_startup": enabled}


@app.get("/api/covers/{track_id}")
async def api_local_cover(track_id: str):
    t = get_track(track_id)
    if t and t.get("cover_path"):
        p = Path(t["cover_path"])
        if p.exists():
            return FileResponse(str(p), media_type="image/jpeg")
    p2 = COVERS_DIR / f"{track_id}.jpg"
    if p2.exists():
        return FileResponse(str(p2), media_type="image/jpeg")
    return Response(status_code=404)

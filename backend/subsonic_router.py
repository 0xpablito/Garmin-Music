import base64
import hashlib
import io
from pathlib import Path
from typing import Any, Dict, Optional
from xml.etree import ElementTree as ET

from fastapi import APIRouter, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from PIL import Image, ImageDraw

from backend.config import SUBSONIC_API_VERSION
from backend.db import (
    get_playlist,
    get_playlist_tracks,
    get_setting,
    get_track,
    list_playlists,
    log_watch_event,
)

router = APIRouter(prefix="/rest", tags=["subsonic"])


def _check_auth(request: Request) -> bool:
    expected_user = get_setting("subsonic_username", "garmin")
    expected_pass = get_setting("subsonic_password", "")

    # 1. HTTP Basic Auth (supported by SubMusic when api_aut == HTTP_BASIC)
    auth_header = request.headers.get("authorization") or ""
    if auth_header.lower().startswith("basic "):
        try:
            decoded = base64.b64decode(auth_header.split(" ", 1)[1]).decode("utf-8")
            u, p = decoded.split(":", 1)
            if u == expected_user and p == expected_pass:
                return True
        except Exception:
            pass

    # 2. Subsonic query parameters (u + p OR u + t + s)
    qp = request.query_params
    u = qp.get("u", "")
    if u != expected_user:
        return False

    p = qp.get("p")
    if p is not None:
        if p.startswith("enc:"):
            try:
                p = bytes.fromhex(p[4:]).decode("utf-8")
            except Exception:
                return False
        return p == expected_pass

    t = qp.get("t")
    s = qp.get("s")
    if t and s:
        expected_token = hashlib.md5((expected_pass + s).encode("utf-8")).hexdigest()
        return t.lower() == expected_token.lower()

    return False


def _wants_json(request: Request) -> bool:
    fmt = (request.query_params.get("f") or "xml").lower()
    return fmt in ("json", "jsonp")


def _dict_to_xml(tag: str, data: Any) -> ET.Element:
    elem = ET.Element(tag)
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list):
                for item in v:
                    elem.append(_dict_to_xml(k, item))
            elif isinstance(v, dict):
                elem.append(_dict_to_xml(k, v))
            elif v is not None:
                elem.set(k, "true" if v is True else ("false" if v is False else str(v)))
    return elem


def _subsonic_ok(request: Request, payload: Optional[Dict[str, Any]] = None) -> Response:
    body: Dict[str, Any] = {
        "status": "ok",
        "version": SUBSONIC_API_VERSION,
        "type": "GarminYTMSync",
        "serverVersion": "1.0.0",
        "openSubsonic": True,
    }
    if payload:
        body.update(payload)

    if _wants_json(request):
        return JSONResponse({"subsonic-response": body}, status_code=200)

    root = _dict_to_xml("subsonic-response", body)
    root.set("xmlns", "http://subsonic.org/restapi")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return Response(content=xml_bytes, media_type="application/xml; charset=utf-8", status_code=200)


def _subsonic_error(request: Request, code: int, message: str) -> Response:
    body = {
        "status": "failed",
        "version": SUBSONIC_API_VERSION,
        "error": {"code": code, "message": message},
    }
    if _wants_json(request):
        return JSONResponse({"subsonic-response": body}, status_code=200)

    root = _dict_to_xml("subsonic-response", body)
    root.set("xmlns", "http://subsonic.org/restapi")
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    return Response(content=xml_bytes, media_type="application/xml; charset=utf-8", status_code=200)


def _placeholder_cover(size: int = 100) -> bytes:
    side = max(48, min(size, 512))
    img = Image.new("RGB", (side, side), (15, 23, 42))
    draw = ImageDraw.Draw(img)
    pad = side // 5
    draw.ellipse((pad, pad, side - pad, side - pad), outline=(0, 194, 255), width=max(2, side // 25))
    inner = side // 3
    draw.polygon(
        [
            (inner + side // 18, inner),
            (side - inner + side // 24, side // 2),
            (inner + side // 18, side - inner),
        ],
        fill=(0, 194, 255),
    )
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _resize_cover(path: Path, size: int) -> bytes:
    side = max(48, min(size, 512))
    img = Image.open(path).convert("RGB")
    if img.size != (side, side):
        img = img.resize((side, side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=82, optimize=True)
    return buf.getvalue()


def _subsonic_track_id(t: Dict[str, Any]) -> str:
    rev = int(t.get("quality_rev") or 0)
    return f"{t['id']}_r{rev}" if rev > 0 else t["id"]


def _track_mime_and_suffix(t: Dict[str, Any]) -> tuple[str, str]:
    fmt = (t.get("audio_format") or "").lower()
    path = (t.get("audio_path") or "").lower()
    if fmt == "m4a" or path.endswith(".m4a"):
        return "audio/mp4", "m4a"
    return "audio/mpeg", "mp3"


@router.api_route("/{endpoint}", methods=["GET", "POST"])
async def handle_subsonic(endpoint: str, request: Request) -> Response:
    ep = endpoint[:-5] if endpoint.endswith(".view") else endpoint
    client = request.query_params.get("c", "unknown")

    if not _check_auth(request):
        log_watch_event(ep, client, "Identifiants refusés", status="error")
        return _subsonic_error(request, 40, "Wrong username or password.")

    if ep == "ping":
        log_watch_event("ping", client, "Connexion vérifiée", status="ok")
        return _subsonic_ok(request)

    if ep == "getLicense":
        return _subsonic_ok(request, {"license": {"valid": True}})

    if ep == "getOpenSubsonicExtensions":
        return _subsonic_ok(request, {"openSubsonicExtensions": []})

    if ep == "getPlaylists":
        owner = get_setting("subsonic_username", "garmin")
        playlists = [
            p for p in list_playlists(only_enabled=True) if p.get("synced_count", 0) > 0
        ]
        pl_items = [
            {
                "id": p["id"],
                "name": p["name"],
                "songCount": p["synced_count"],
                "duration": p.get("total_duration", 0),
                "public": False,
                "owner": owner,
            }
            for p in playlists
        ]
        log_watch_event("getPlaylists", client, f"{len(pl_items)} playlist(s) envoyée(s)", status="ok")
        return _subsonic_ok(request, {"playlists": {"playlist": pl_items}})

    if ep == "getPlaylist":
        pl_id = request.query_params.get("id", "")
        pl = get_playlist(pl_id)
        if not pl or not pl.get("enabled"):
            return _subsonic_error(request, 70, "Playlist not found.")

        ready_tracks = get_playlist_tracks(pl_id, only_ready=True, only_included=True)
        # Keep JSON entries ultra-compact for Garmin watch RAM limits
        entries = []
        total_dur = 0
        for t in ready_tracks:
            dur = int(t.get("duration") or 0)
            total_dur += dur
            mime, suffix = _track_mime_and_suffix(t)
            entries.append(
                {
                    "id": _subsonic_track_id(t),
                    "title": (t["title"] or "")[:90],
                    "artist": (t["artist"] or "YouTube Music")[:70],
                    "album": (t["album"] or pl["name"])[:70],
                    "duration": dur,
                    "contentType": mime,
                    "suffix": suffix,
                    "bitRate": int(t.get("bitrate") or (128 if suffix == "m4a" else 192)),
                    "size": int(t.get("file_size") or 0),
                    "coverArt": t["id"],
                }
            )
        log_watch_event(
            "getPlaylist",
            client,
            f"« {pl['name']} » ({len(entries)} titres)",
            status="ok",
        )
        return _subsonic_ok(
            request,
            {
                "playlist": {
                    "id": pl["id"],
                    "name": pl["name"],
                    "songCount": len(entries),
                    "duration": total_dur,
                    "entry": entries,
                }
            },
        )

    if ep == "getSong":
        track_id = request.query_params.get("id", "")
        t = get_track(track_id)
        if not t or t.get("status") != "ready":
            return _subsonic_error(request, 70, "Song not found.")
        mime, suffix = _track_mime_and_suffix(t)
        return _subsonic_ok(
            request,
            {
                "song": {
                    "id": _subsonic_track_id(t),
                    "title": t["title"],
                    "artist": t["artist"],
                    "album": t["album"],
                    "duration": int(t.get("duration") or 0),
                    "contentType": mime,
                    "suffix": suffix,
                    "bitRate": int(t.get("bitrate") or (128 if suffix == "m4a" else 192)),
                    "size": int(t.get("file_size") or 0),
                    "coverArt": t["id"],
                }
            },
        )

    if ep == "getPodcasts":
        return _subsonic_ok(request, {"podcasts": {"channel": []}})

    if ep in ("stream", "download"):
        track_id = request.query_params.get("id", "")
        t = get_track(track_id)
        if not t or not t.get("audio_path"):
            log_watch_event(ep, client, f"Piste introuvable ({track_id})", status="error")
            return _subsonic_error(request, 70, "Audio track not found.")
        audio_path = Path(t["audio_path"])
        if not audio_path.exists():
            log_watch_event(ep, client, f"Fichier absent ({t['title']})", status="error")
            return _subsonic_error(request, 70, "Audio file missing on disk.")

        log_watch_event(
            ep,
            client,
            f"Envoi : {t['artist']} — {t['title']}",
            status="ok",
        )
        mime, suffix = _track_mime_and_suffix(t)
        return FileResponse(
            path=str(audio_path),
            media_type=mime,
            filename=f"{track_id}.{suffix}",
        )

    if ep == "getCoverArt":
        art_id = request.query_params.get("id", "")
        size_raw = request.query_params.get("size", "100")
        try:
            size = int(size_raw)
        except ValueError:
            size = 100

        t = get_track(art_id)
        if t and t.get("cover_path"):
            cover_path = Path(t["cover_path"])
            if cover_path.exists():
                try:
                    data = _resize_cover(cover_path, size)
                    return Response(content=data, media_type="image/jpeg")
                except Exception:
                    pass

        return Response(content=_placeholder_cover(size), media_type="image/jpeg")

    if ep == "scrobble":
        track_id = request.query_params.get("id", "")
        t = get_track(track_id)
        label = f"{t['artist']} — {t['title']}" if t else track_id
        log_watch_event("scrobble", client, f"Écouté sur montre : {label}", status="ok")
        return _subsonic_ok(request)

    return _subsonic_error(request, 0, f"Unsupported Subsonic endpoint: {ep}")

let appState = null;
let playlistsCache = [];
let pooledTracksCache = [];
let selectedPoolIds = new Set();
let pendingCustomTargetId = null;
let activeView = 'playlist'; // 'playlist' | 'library' | 'watch' | 'settings'
let selectedPlaylistId = null;
let currentTracksSignature = '';
let currentPlaylistTracksCache = [];
let changingTrackIds = new Set();
let showPassword = false;
let settingsInitialized = false;
let healthVerifiedOnce = false;
let healthVerifiedOk = false;

const CHECK_SVG = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;
const BIG_CHECK_SVG = `<svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;
const ERR_SVG = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;
const BIG_ERR_SVG = `<svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;

function toast(msg) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 2600);
}

function escapeHtml(s) {
  return String(s || '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function formatDuration(sec) {
  sec = Number(sec || 0);
  if (!sec) return '—';
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${m}:${String(s).padStart(2, '0')}`;
}

function formatTotalDuration(sec) {
  sec = Number(sec || 0);
  if (!sec) return '0 min';
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  return h > 0 ? `${h} h ${m} min` : `${m} min`;
}

function formatBytes(bytes) {
  bytes = Number(bytes || 0);
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} Ko`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} Mo`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} Go`;
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Erreur ${res.status}`);
  return data;
}

// ---------------- NAVIGATION ----------------

function openView(view) {
  activeView = view;
  document.getElementById('view-playlist').style.display = view === 'playlist' ? 'block' : 'none';
  document.getElementById('view-library').style.display = view === 'library' ? 'block' : 'none';
  document.getElementById('view-watch').style.display = view === 'watch' ? 'block' : 'none';
  document.getElementById('view-settings').style.display = view === 'settings' ? 'block' : 'none';

  document.getElementById('nav-watch').classList.toggle('active', view === 'watch');
  document.getElementById('nav-settings').classList.toggle('active', view === 'settings');
  renderSidebarPlaylists();

  if (view === 'watch') loadEvents();
  if (view === 'library') loadPooledTracks();
}

function openLibraryView(targetCustomPlaylistId = null) {
  pendingCustomTargetId = targetCustomPlaylistId;
  selectedPoolIds.clear();
  openView('library');
}

function selectPlaylist(id) {
  selectedPlaylistId = id;
  currentTracksSignature = '';
  openView('playlist');
  renderPlaylistDetail();
  loadSelectedPlaylistTracks();
}

// ---------------- POLLING & STATE ----------------

async function refreshAll() {
  try {
    const [st, pls] = await Promise.all([api('/api/status'), api('/api/playlists')]);
    appState = st;
    playlistsCache = pls.playlists || [];

    // Auto-select first playlist if none selected
    if (!selectedPlaylistId && playlistsCache.length) {
      selectedPlaylistId = playlistsCache[0].id;
    } else if (selectedPlaylistId && !playlistsCache.some(p => p.id === selectedPlaylistId)) {
      selectedPlaylistId = playlistsCache.length ? playlistsCache[0].id : null;
    }

    renderHealth(st);
    renderSyncBar(st.sync);
    renderSidebarPlaylists();
    renderWatchView(st);
    renderSettingsView(st);

    if (activeView === 'playlist') {
      renderPlaylistDetail();
      await loadSelectedPlaylistTracks();
    } else if (activeView === 'library') {
      await loadPooledTracks();
    } else if (activeView === 'watch') {
      loadEvents();
    }

    // Silent automatic self-check once Tailscale Funnel becomes active
    if (st.tunnel.status === 'running' && st.tunnel.public_url && !healthVerifiedOnce) {
      healthVerifiedOnce = true;
      runSilentVerify();
    }
    if (st.tunnel.status !== 'running') {
      healthVerifiedOnce = false;
      healthVerifiedOk = false;
    }
  } catch (e) {
    console.error(e);
  }
}

async function runSilentVerify() {
  try {
    const res = await api('/api/subsonic/test', { method: 'POST' });
    healthVerifiedOk = Boolean(res.https_ready_for_garmin);
    if (appState) {
      renderHealth(appState);
      renderWatchView(appState);
    }
  } catch {}
}

// ---------------- HEALTH INDICATOR (Loading -> Simple Green Check) ----------------

function renderHealth(st) {
  const icon = document.getElementById('healthIcon');
  const title = document.getElementById('healthTitle');
  const sub = document.getElementById('healthSub');
  const tun = st.tunnel;

  if (tun.status === 'running' && tun.public_url) {
    icon.className = 'health-icon ready';
    icon.innerHTML = CHECK_SVG;
    title.textContent = 'Prêt à synchroniser';
    sub.textContent = healthVerifiedOk ? 'Forerunner 265 · HTTPS vérifié' : 'Tunnel HTTPS actif';
  } else if (tun.status === 'starting') {
    icon.className = 'health-icon loading';
    icon.innerHTML = '<div class="spinner"></div>';
    title.textContent = 'Connexion...';
    sub.textContent = tun.mode === 'tailscale' ? 'Lancement de Tailscale' : 'Ouverture du tunnel';
  } else if (tun.status === 'error') {
    icon.className = 'health-icon error';
    icon.innerHTML = ERR_SVG;
    title.textContent = 'Hors ligne';
    sub.textContent = 'Cliquer pour vérifier';
  } else {
    icon.className = 'health-icon loading';
    icon.innerHTML = '<div class="spinner"></div>';
    title.textContent = 'En veille';
    sub.textContent = 'Tunnel arrêté';
  }
}

function renderSyncBar(sync) {
  const bar = document.getElementById('topSyncBar');
  const btn = document.getElementById('syncPlaylistBtn');
  if (sync.running) {
    bar.classList.add('active');
    document.getElementById('topSyncMsg').textContent = sync.message || 'Synchronisation...';
    document.getElementById('topSyncFill').style.width = `${sync.percent || 5}%`;
    if (btn) {
      btn.disabled = true;
      btn.innerHTML = `<div class="spinner sm" style="border-color:rgba(0,0,0,0.2);border-top-color:#000;"></div> ${sync.percent || 0}%`;
    }
  } else {
    bar.classList.remove('active');
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/><path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/><path d="M16 16h5v5"/></svg> Sync`;
    }
  }
}

// ---------------- SIDEBAR PLAYLISTS ----------------

function renderSidebarPlaylists() {
  const list = document.getElementById('sidebarPlaylists');
  const totalUnique = appState?.stats?.total_tracks || 0;
  const libraryRow = `
    <button class="lib-item ${activeView === 'library' ? 'active' : ''}" onclick="openLibraryView()">
      <div class="lib-thumb pooled-thumb">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">
          <path d="M9 18V5l12-2v13"/>
          <circle cx="6" cy="18" r="3"/>
          <circle cx="18" cy="16" r="3"/>
        </svg>
      </div>
      <div class="lib-meta">
        <div class="lib-title">Tous les titres</div>
        <div class="lib-sub"><span>${totalUnique} titre${totalUnique > 1 ? 's' : ''}</span></div>
      </div>
    </button>`;

  if (!playlistsCache.length) {
    list.innerHTML = libraryRow + `<div class="muted" style="padding:12px 8px;font-size:12.5px;">Aucune playlist</div>`;
    return;
  }

  list.innerHTML = libraryRow + playlistsCache.map(pl => {
    const isActive = activeView === 'playlist' && pl.id === selectedPlaylistId;
    const thumb = pl.cover_url
      ? `<img class="lib-thumb" src="${escapeHtml(pl.cover_url)}" alt="" />`
      : `<div class="lib-thumb">♪</div>`;
    const inc = pl.included_count ?? pl.track_count ?? 0;
    const srcTag = pl.source === 'custom' ? ' · Perso' : (pl.source === 'tidal' ? ' · Tidal' : '');
    const subText = `${pl.synced_count || 0}/${inc} titres${srcTag}`;
    return `
      <button class="lib-item ${isActive ? 'active' : ''}" onclick="selectPlaylist('${pl.id}')">
        ${thumb}
        <div class="lib-meta">
          <div class="lib-title">${escapeHtml(pl.name)}</div>
          <div class="lib-sub">
            <span class="lib-dot ${pl.enabled ? '' : 'off'}"></span>
            <span>${subText}</span>
          </div>
        </div>
      </button>`;
  }).join('');
}

// ---------------- PLAYLIST DETAIL VIEW ----------------

function renderPlaylistDetail() {
  const empty = document.getElementById('emptyState');
  const detail = document.getElementById('playlistDetail');
  const pl = playlistsCache.find(p => p.id === selectedPlaylistId);

  if (!pl) {
    empty.style.display = 'flex';
    detail.style.display = 'none';
    return;
  }

  empty.style.display = 'none';
  detail.style.display = 'block';

  document.getElementById('heroCoverWrap').innerHTML = pl.cover_url
    ? `<img class="hero-cover" src="${escapeHtml(pl.cover_url)}" alt="" />`
    : `<div class="hero-cover">♪</div>`;
  document.getElementById('heroTitle').textContent = pl.name;
  const inc = pl.included_count ?? pl.track_count ?? 0;
  const skipped = Math.max(0, (pl.track_count || 0) - inc);
  const skipLabel = skipped > 0 ? ` · ${skipped} exclu${skipped > 1 ? 's' : ''}` : '';
  const badgeHtml = pl.source === 'custom'
    ? `<span class="custom-badge">Perso</span>`
    : (pl.source === 'tidal' ? `<span class="custom-badge">Tidal</span>` : '');
  document.getElementById('heroMeta').innerHTML =
    `<span>${pl.synced_count || 0} sur ${inc} sélectionnés prêts${skipLabel} · ${formatTotalDuration(pl.total_duration)} · ${formatBytes(pl.total_size)}</span>` +
    badgeHtml;
  document.getElementById('playlistEnabledToggle').checked = Boolean(pl.enabled);
  document.getElementById('addTracksToCustomBtn').style.display = pl.source === 'custom' ? 'inline-flex' : 'none';
}

async function loadSelectedPlaylistTracks() {
  if (!selectedPlaylistId) return;
  const pl = playlistsCache.find(p => p.id === selectedPlaylistId);
  const isCustom = pl?.source === 'custom';
  try {
    const data = await api(`/api/playlists/${selectedPlaylistId}/tracks`);
    const tracks = data.tracks || [];
    currentPlaylistTracksCache = tracks;
    updatePlaylistQualityButton(tracks);

    const sig = selectedPlaylistId + ':' + tracks.map(t => `${t.id}:${t.status}:${t.included}:${t.audio_format}:${t.bitrate}:${t.duration}:${changingTrackIds.has(t.id)}`).join('|');
    if (sig === currentTracksSignature) return;
    currentTracksSignature = sig;

    const list = document.getElementById('trackList');
    if (!tracks.length) {
      list.innerHTML = isCustom
        ? `<div class="muted" style="padding:28px 12px;">Playlist vide — clique sur <strong>+ Ajouter des titres</strong> pour piocher dans ta bibliothèque mutualisée.</div>`
        : `<div class="muted" style="padding:24px 12px;">Aucun titre dans cette playlist.</div>`;
      return;
    }

    list.innerHTML = tracks.map((t, i) => {
      const included = t.included !== 0;
      const cover = t.cover_url
        ? `<img class="track-cover" src="${escapeHtml(t.cover_url)}" loading="lazy" alt="" />`
        : `<div class="track-cover"></div>`;

      let stateHtml = `<span class="check-wait" title="En attente">•</span>`;
      if (!included) {
        stateHtml = `<span class="check-wait" title="Exclu de la synchro">—</span>`;
      } else if (t.status === 'ready') {
        stateHtml = `<span class="check-ok" title="MP3 prêt">${CHECK_SVG}</span>`;
      } else if (t.status === 'error') {
        stateHtml = `<span class="check-err" title="${escapeHtml(t.error || 'Erreur')}">${ERR_SVG}</span>`;
      }

      const rightCell = isCustom
        ? `<div class="track-state" style="display:flex;align-items:center;gap:2px;">${stateHtml}<button class="row-remove-btn" title="Retirer de la playlist" onclick="removeTrackFromCustom('${t.id}')">✕</button></div>`
        : `<div class="track-state">${stateHtml}</div>`;

      const qualityCell = renderTrackQualityPill(t, included);

      return `
        <div class="track-row ${included ? '' : 'excluded'}">
          <button
            class="track-check-btn ${included ? 'checked' : ''}"
            title="${included ? 'Décocher pour ne pas synchroniser' : 'Cocher pour inclure dans la synchro'}"
            onclick="toggleTrackIncluded('${t.id}', ${included ? 'false' : 'true'})"
          >${included ? CHECK_SVG : ''}</button>
          <span class="track-idx">${i + 1}</span>
          <div class="track-info">
            ${cover}
            <div class="track-text">
              <div class="track-name">${escapeHtml(t.title)}</div>
              <div class="track-artist">${escapeHtml(t.artist)}</div>
            </div>
          </div>
          <div style="text-align:center;">${qualityCell}</div>
          <span class="track-dur">${formatDuration(t.duration)}</span>
          ${rightCell}
        </div>`;
    }).join('');
  } catch {}
}

function trackQualityKey(t) {
  const fmt = (t.audio_format || 'mp3').toLowerCase();
  if (fmt === 'm4a' || (t.audio_path || '').toLowerCase().endsWith('.m4a')) return 'aac';
  return String(t.bitrate || appState?.settings?.audio_bitrate || 192);
}

function renderTrackQualityPill(t, included = true) {
  if (changingTrackIds.has(t.id)) {
    return `<span class="q-pill"><div class="spinner sm" style="width:10px;height:10px;"></div></span>`;
  }
  if (t.status !== 'ready') {
    return `<span class="muted" style="font-size:11px;">—</span>`;
  }
  const key = trackQualityKey(t);
  if (key === 'aac') {
    const kbps = Number(t.bitrate || 128);
    return `<button class="q-pill hi" title="AAC direct (M4A ${kbps} kbps natif, sans réencodage) — cliquer pour changer" onclick="event.stopPropagation(); openTrackQualityMenu(event, '${t.id}', 'aac')">AAC</button>`;
  }
  const kbps = Number(key || 192);
  const hiClass = kbps >= 256 ? 'hi' : '';
  return `<button class="q-pill ${hiClass}" title="MP3 ${kbps} kbps — cliquer pour changer" onclick="event.stopPropagation(); openTrackQualityMenu(event, '${t.id}', '${kbps}')">${kbps}k</button>`;
}

function updatePlaylistQualityButton(tracks) {
  const btn = document.getElementById('playlistQualityBtn');
  if (!btn) return;
  const ready = tracks.filter(t => t.included !== 0 && t.status === 'ready');
  const def = String(appState?.settings?.audio_bitrate || '192').toLowerCase();
  if (!ready.length) {
    btn.textContent = def === 'aac' ? 'AAC ▾' : `${def}k ▾`;
    btn.classList.toggle('hi', def === 'aac' || Number(def) >= 256);
    return;
  }
  const keys = new Set(ready.map(t => trackQualityKey(t)));
  if (keys.size === 1) {
    const val = [...keys][0];
    btn.textContent = val === 'aac' ? 'AAC ▾' : `${val}k ▾`;
    btn.classList.toggle('hi', val === 'aac' || Number(val) >= 256);
  } else {
    btn.textContent = `Mixte ▾`;
    btn.classList.remove('hi');
  }
}

const QUALITY_OPTIONS = [
  { val: 'aac', label: 'AAC direct', sub: 'Natif · Recommandé' },
  { val: '128', label: 'MP3 128k', sub: 'Léger' },
  { val: '192', label: 'MP3 192k', sub: 'Équilibré' },
  { val: '256', label: 'MP3 256k', sub: 'Haute' },
  { val: '320', label: 'MP3 320k', sub: 'Max' },
];

function openQualityPopover(anchorEl, headerText, currentVal, onSelect) {
  const pop = document.getElementById('qualityPopover');
  pop.innerHTML =
    `<div class="q-popover-head">${escapeHtml(headerText)}</div>` +
    QUALITY_OPTIONS.map(o => {
      const isCur = String(currentVal) === o.val;
      return `
        <button class="q-opt ${isCur ? 'active' : ''}" data-q="${o.val}">
          <span>${o.label} <span class="q-opt-sub">· ${o.sub}</span></span>
          <span>${isCur ? CHECK_SVG : ''}</span>
        </button>`;
    }).join('');

  pop.querySelectorAll('.q-opt').forEach(btn => {
    btn.onclick = e => {
      e.stopPropagation();
      closeQualityPopover();
      onSelect(btn.dataset.q);
    };
  });

  pop.classList.add('open');
  const rect = anchorEl.getBoundingClientRect();
  const popW = pop.offsetWidth || 180;
  const popH = pop.offsetHeight || 170;
  let left = rect.left;
  if (left + popW > window.innerWidth - 12) left = window.innerWidth - popW - 12;
  if (left < 12) left = 12;
  let top = rect.bottom + 6;
  if (top + popH > window.innerHeight - 12) top = rect.top - popH - 6;
  pop.style.left = `${left}px`;
  pop.style.top = `${top}px`;
}

function closeQualityPopover() {
  const pop = document.getElementById('qualityPopover');
  if (pop) pop.classList.remove('open');
}

document.addEventListener('click', () => closeQualityPopover());

function openTrackQualityMenu(event, trackId, currentKey) {
  openQualityPopover(event.currentTarget, 'Qualité du titre', currentKey, async newBitrate => {
    if (String(currentKey) === String(newBitrate)) return;
    changingTrackIds.add(trackId);
    currentTracksSignature = '';
    if (activeView === 'playlist') loadSelectedPlaylistTracks();
    if (activeView === 'library') renderPooledTracks();
    try {
      await api(`/api/tracks/${trackId}/quality`, {
        method: 'POST',
        body: JSON.stringify({ bitrate: newBitrate }),
      });
      const label = newBitrate === 'aac' ? 'AAC direct' : `${newBitrate} kbps`;
      toast(`Passé en ${label} · relance Sync sur la montre`);
    } catch (e) {
      toast(`Erreur : ${e.message}`);
    } finally {
      changingTrackIds.delete(trackId);
      currentTracksSignature = '';
      await refreshAll();
    }
  });
}

function openPlaylistQualityMenu(event) {
  event.stopPropagation();
  if (!selectedPlaylistId) return;
  const ready = currentPlaylistTracksCache.filter(t => t.included !== 0 && t.status === 'ready');
  const keys = new Set(ready.map(t => trackQualityKey(t)));
  const cur = keys.size === 1 ? [...keys][0] : '';
  openQualityPopover(event.currentTarget, 'Qualité de la playlist', cur, async newBitrate => {
    try {
      const res = await api(`/api/playlists/${selectedPlaylistId}/quality`, {
        method: 'POST',
        body: JSON.stringify({ bitrate: newBitrate }),
      });
      const label = newBitrate === 'aac' ? 'AAC direct' : `${newBitrate} kbps`;
      toast(res.started ? `Conversion en ${label} lancée` : 'Une synchro est déjà en cours');
      settingsInitialized = false;
      refreshAll();
    } catch (e) {
      toast(e.message);
    }
  });
}

async function toggleTrackIncluded(trackId, included) {
  if (!selectedPlaylistId) return;
  try {
    await api(`/api/playlists/${selectedPlaylistId}/tracks/${trackId}`, {
      method: 'PATCH',
      body: JSON.stringify({ included }),
    });
    currentTracksSignature = '';
    await refreshAll();
  } catch (e) {
    toast(e.message);
  }
}

async function removeTrackFromCustom(trackId) {
  if (!selectedPlaylistId) return;
  try {
    await api(`/api/playlists/${selectedPlaylistId}/tracks/${trackId}`, { method: 'DELETE' });
    currentTracksSignature = '';
    toast('Titre retiré');
    await refreshAll();
  } catch (e) {
    toast(e.message);
  }
}

function openPickerForCurrentPlaylist() {
  if (!selectedPlaylistId) return;
  openLibraryView(selectedPlaylistId);
}

// ---------------- POOLED LIBRARY ("TOUS LES TITRES") ----------------

async function loadPooledTracks() {
  try {
    const data = await api('/api/tracks');
    pooledTracksCache = data.tracks || [];
    renderPooledTracks();
  } catch {}
}

function renderPooledTracks() {
  const q = (document.getElementById('librarySearchInput')?.value || '').trim().toLowerCase();
  const filtered = pooledTracksCache.filter(t => {
    if (!q) return true;
    return (
      (t.title || '').toLowerCase().includes(q) ||
      (t.artist || '').toLowerCase().includes(q) ||
      (t.playlist_names || '').toLowerCase().includes(q)
    );
  });

  const readyCount = pooledTracksCache.filter(t => t.status === 'ready').length;
  document.getElementById('libraryHeroMeta').textContent =
    `${pooledTracksCache.length} titre${pooledTracksCache.length > 1 ? 's' : ''} uniques (${readyCount} déjà en MP3) — coche des morceaux pour composer tes playlists`;

  // Update toolbar buttons for selection & existing custom playlists
  const n = selectedPoolIds.size;
  const createBtn = document.getElementById('createFromSelectionBtn');
  createBtn.textContent = n > 0 ? `+ Nouvelle playlist (${n})` : '+ Nouvelle playlist';

  const customPls = playlistsCache.filter(p => p.source === 'custom');
  const selEl = document.getElementById('targetCustomSelect');
  const addBtn = document.getElementById('addSelectionToCustomBtn');
  if (customPls.length && n > 0) {
    const currentVal = pendingCustomTargetId || selEl.value || customPls[0].id;
    selEl.innerHTML = customPls.map(p => `<option value="${p.id}">${escapeHtml(p.name)}</option>`).join('');
    if (customPls.some(p => p.id === currentVal)) selEl.value = currentVal;
    selEl.style.display = 'inline-block';
    addBtn.style.display = 'inline-flex';
    addBtn.textContent = `+ Ajouter (${n})`;
  } else {
    selEl.style.display = 'none';
    addBtn.style.display = 'none';
  }

  const list = document.getElementById('pooledTrackList');
  if (!filtered.length) {
    list.innerHTML = `<div class="muted" style="padding:28px 12px;">Aucun titre trouvé.</div>`;
    return;
  }

  list.innerHTML = filtered.map((t, i) => {
    const checked = selectedPoolIds.has(t.id);
    const cover = t.cover_url
      ? `<img class="track-cover" src="${escapeHtml(t.cover_url)}" loading="lazy" alt="" />`
      : `<div class="track-cover"></div>`;
    const subParts = [t.artist];
    if (t.playlists && t.playlists.length) subParts.push(t.playlists.join(', '));
    const stateHtml = t.status === 'ready'
      ? `<span class="check-ok" title="MP3 déjà en cache">${CHECK_SVG}</span>`
      : `<span class="check-wait" title="Sera téléchargé lors du Sync">•</span>`;

    const qualityCell = renderTrackQualityPill(t, true);

    return `
      <div class="track-row" style="cursor:pointer;" onclick="togglePoolSelection('${t.id}')">
        <button class="track-check-btn ${checked ? 'checked' : ''}" onclick="event.stopPropagation(); togglePoolSelection('${t.id}')">
          ${checked ? CHECK_SVG : ''}
        </button>
        <span class="track-idx">${i + 1}</span>
        <div class="track-info">
          ${cover}
          <div class="track-text">
            <div class="track-name">${escapeHtml(t.title)}</div>
            <div class="track-artist">${escapeHtml(subParts.join(' · '))}</div>
          </div>
        </div>
        <div style="text-align:center;">${qualityCell}</div>
        <span class="track-dur">${formatDuration(t.duration)}</span>
        <div class="track-state">${stateHtml}</div>
      </div>`;
  }).join('');
}

function togglePoolSelection(trackId) {
  if (selectedPoolIds.has(trackId)) {
    selectedPoolIds.delete(trackId);
  } else {
    selectedPoolIds.add(trackId);
  }
  renderPooledTracks();
}

async function addSelectedToExistingCustom() {
  const targetId = document.getElementById('targetCustomSelect').value;
  if (!targetId || !selectedPoolIds.size) return;
  try {
    const res = await api(`/api/playlists/${targetId}/tracks`, {
      method: 'POST',
      body: JSON.stringify({ track_ids: Array.from(selectedPoolIds) }),
    });
    selectedPoolIds.clear();
    pendingCustomTargetId = null;
    toast(`${res.added} titre(s) ajouté(s)`);
    selectPlaylist(targetId);
    refreshAll();
  } catch (e) {
    toast(e.message);
  }
}

function openCreateCustomFromSelection() {
  openAddModal('custom');
}

// ---------------- PLAYLIST ACTIONS ----------------

async function syncCurrentPlaylist() {
  if (!selectedPlaylistId) return;
  const res = await api('/api/sync', {
    method: 'POST',
    body: JSON.stringify({ playlist_ids: [selectedPlaylistId] }),
  });
  toast(res.started ? 'Synchronisation lancée' : 'Déjà en cours');
  refreshAll();
}

async function triggerSyncAll() {
  const res = await api('/api/sync', { method: 'POST', body: JSON.stringify({}) });
  toast(res.started ? 'Synchronisation globale lancée' : 'Déjà en cours');
  refreshAll();
}

async function cancelSync() {
  await api('/api/sync/cancel', { method: 'POST' });
  toast('Arrêt demandé');
  refreshAll();
}

async function toggleCurrentPlaylist(enabled) {
  if (!selectedPlaylistId) return;
  await api(`/api/playlists/${selectedPlaylistId}`, {
    method: 'PATCH',
    body: JSON.stringify({ enabled }),
  });
  toast(enabled ? 'Visible sur la montre' : 'Masquée de la montre');
  refreshAll();
}

async function deleteCurrentPlaylist() {
  const pl = playlistsCache.find(p => p.id === selectedPlaylistId);
  if (!pl) return;
  if (!confirm(`Supprimer « ${pl.name} » ?`)) return;
  await api(`/api/playlists/${pl.id}`, { method: 'DELETE' });
  selectedPlaylistId = null;
  toast('Playlist supprimée');
  refreshAll();
}

// ---------------- WATCH VIEW ----------------

function renderWatchView(st) {
  const tun = st.tunnel;
  const badge = document.getElementById('watchBigBadge');
  const title = document.getElementById('watchBigTitle');
  const sub = document.getElementById('watchBigSub');

  if (tun.status === 'running' && tun.public_url) {
    badge.className = 'big-badge ready';
    badge.innerHTML = BIG_CHECK_SVG;
    title.textContent = 'Tout est prêt';
    sub.textContent = `Lance Sync sur ta Forerunner 265 en Wi-Fi (${st.stats.enabled_playlists} playlist${st.stats.enabled_playlists > 1 ? 's' : ''})`;
  } else if (tun.status === 'starting') {
    badge.className = 'big-badge loading';
    badge.innerHTML = '<div class="spinner" style="width:22px;height:22px;"></div>';
    title.textContent = 'Connexion en cours...';
    sub.textContent = 'Démarrage de Tailscale et du tunnel HTTPS';
  } else {
    badge.className = 'big-badge error';
    badge.innerHTML = BIG_ERR_SVG;
    title.textContent = 'Tunnel arrêté';
    sub.textContent = tun.error || 'Ouvre les options avancées pour relancer';
  }

  document.getElementById('credUrl').textContent = tun.public_url || 'En attente...';
  document.getElementById('credUser').textContent = st.settings.subsonic_username;
  document.getElementById('credPass').textContent = showPassword
    ? st.settings.subsonic_password
    : '•'.repeat(Math.max(8, (st.settings.subsonic_password || '').length));

  const errLine = document.getElementById('tunnelErrorLine');
  if (tun.error) {
    errLine.style.display = 'block';
    errLine.textContent = tun.error;
  } else {
    errLine.style.display = 'none';
  }

  if (!settingsInitialized) {
    document.getElementById('tunnelModeSelect').value = st.settings.tunnel_mode || 'tailscale';
    onTunnelModeChange(st.settings.tunnel_mode || 'tailscale');
  }
}

async function verifyWatchConnection() {
  const btn = document.getElementById('verifyWatchBtn');
  btn.disabled = true;
  btn.textContent = 'Test...';
  try {
    const res = await api('/api/subsonic/test', { method: 'POST' });
    healthVerifiedOk = Boolean(res.https_ready_for_garmin);
    toast(res.https_ready_for_garmin ? 'Tout fonctionne parfaitement ✓' : res.message);
    if (appState) {
      renderHealth(appState);
      renderWatchView(appState);
    }
    loadEvents();
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Vérifier';
  }
}

async function loadEvents() {
  try {
    const data = await api('/api/events');
    const el = document.getElementById('eventsList');
    if (!data.events.length) {
      el.innerHTML = `<span class="muted">En attente d'une synchronisation depuis la montre.</span>`;
      return;
    }
    el.innerHTML = data.events.slice(0, 15).map(ev => {
      const t = new Date(ev.timestamp).toLocaleTimeString('fr-FR', { hour: '2-digit', minute: '2-digit' });
      const col = ev.status === 'ok' ? 'var(--text)' : 'var(--danger)';
      return `
        <div class="activity-row">
          <span style="color:${col};white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${escapeHtml(ev.detail)}</span>
          <span style="font-size:11.5px;color:var(--text-dim);flex-shrink:0;">${t}</span>
        </div>`;
    }).join('');
  } catch {}
}

function onTunnelModeChange(mode) {
  document.getElementById('extraNamedBox').style.display = mode === 'cloudflare_named' ? 'flex' : 'none';
  document.getElementById('extraCustomBox').style.display = mode === 'custom' ? 'flex' : 'none';
}

async function startTunnel() {
  const mode = document.getElementById('tunnelModeSelect').value;
  toast('Démarrage...');
  await api('/api/tunnel/start', { method: 'POST', body: JSON.stringify({ mode }) });
  refreshAll();
}

async function stopTunnel() {
  await api('/api/tunnel/stop', { method: 'POST' });
  toast('Tunnel coupé');
  refreshAll();
}

async function saveTunnelExtra() {
  const mode = document.getElementById('tunnelModeSelect').value;
  const payload = { tunnel_mode: mode };
  if (mode === 'cloudflare_named') {
    const tok = document.getElementById('cfTokenInput').value.trim();
    const url = document.getElementById('cfPublicUrlInput').value.trim();
    if (tok) payload.cloudflare_token = tok;
    if (url) payload.custom_public_url = url;
  } else if (mode === 'custom') {
    payload.custom_public_url = document.getElementById('customPublicUrlInput').value.trim();
  }
  await api('/api/settings', { method: 'PUT', body: JSON.stringify(payload) });
  await startTunnel();
}

function togglePassVis() {
  showPassword = !showPassword;
  if (appState) renderWatchView(appState);
}

function copyText(id) {
  navigator.clipboard.writeText(document.getElementById(id).textContent);
  toast('Copié');
}

function copyPassword() {
  if (!appState) return;
  navigator.clipboard.writeText(appState.settings.subsonic_password);
  toast('Mot de passe copié');
}

// ---------------- SETTINGS VIEW ----------------

function renderSettingsView(st) {
  document.getElementById('storageSummary').textContent =
    `${st.stats.ready_tracks} titres · ${formatBytes(st.stats.total_bytes)}`;

  if (!settingsInitialized) {
    document.getElementById('bitrateSelect').value = String(st.settings.audio_bitrate);
    document.getElementById('maxTracksInput').value = String(st.settings.max_tracks_per_playlist);
    document.getElementById('autoSyncToggle').checked = st.settings.auto_sync_enabled;
    document.getElementById('winStartupToggle').checked = st.windows_startup;
    document.getElementById('subsonicUserInput').value = st.settings.subsonic_username;
    document.getElementById('subsonicPassInput').value = st.settings.subsonic_password;
    document.getElementById('customPublicUrlInput').value = st.settings.custom_public_url || '';
    document.getElementById('cfPublicUrlInput').value = st.settings.custom_public_url || '';
    settingsInitialized = true;
  }
}

async function toggleWindowsStartup(enabled) {
  await api('/api/windows-startup', { method: 'POST', body: JSON.stringify({ enabled }) });
  toast(enabled ? 'Démarrage auto activé' : 'Démarrage auto désactivé');
}

async function regeneratePassword() {
  const res = await api('/api/settings/regenerate-password', { method: 'POST' });
  document.getElementById('subsonicPassInput').value = res.subsonic_password;
  toast('Nouveau mot de passe généré');
  refreshAll();
}

async function saveSettings() {
  await api('/api/settings', {
    method: 'PUT',
    body: JSON.stringify({
      audio_bitrate: document.getElementById('bitrateSelect').value,
      max_tracks_per_playlist: Number(document.getElementById('maxTracksInput').value),
      auto_sync_enabled: document.getElementById('autoSyncToggle').checked,
      subsonic_username: document.getElementById('subsonicUserInput').value.trim() || 'garmin',
      subsonic_password: document.getElementById('subsonicPassInput').value.trim(),
    }),
  });
  settingsInitialized = false;
  toast('Préférences enregistrées');
  refreshAll();
}

async function cleanupOrphans() {
  const res = await api('/api/cleanup', { method: 'POST' });
  toast(`${res.removed_tracks} fichier(s) nettoyé(s) (${formatBytes(res.freed_bytes)})`);
  refreshAll();
}

// ---------------- ADD PLAYLIST MODAL ----------------

function openAddModal(defaultTab = 'url') {
  document.getElementById('addModal').classList.add('open');
  switchModalTab(defaultTab);
  setTimeout(() => {
    const el = defaultTab === 'custom'
      ? document.getElementById('customPlaylistNameInput')
      : document.getElementById('playlistUrlInput');
    if (el) el.focus();
  }, 50);
}

function closeAddModal() {
  document.getElementById('addModal').classList.remove('open');
}

function switchModalTab(tab) {
  document.getElementById('seg-url').classList.toggle('active', tab === 'url');
  document.getElementById('seg-account').classList.toggle('active', tab === 'account');
  document.getElementById('seg-tidal').classList.toggle('active', tab === 'tidal');
  document.getElementById('seg-custom').classList.toggle('active', tab === 'custom');
  document.getElementById('modal-url').style.display = tab === 'url' ? 'block' : 'none';
  document.getElementById('modal-account').style.display = tab === 'account' ? 'block' : 'none';
  document.getElementById('modal-tidal').style.display = tab === 'tidal' ? 'block' : 'none';
  document.getElementById('modal-custom').style.display = tab === 'custom' ? 'block' : 'none';

  if (tab === 'custom') {
    const n = selectedPoolIds.size;
    document.getElementById('customModalHint').textContent = n > 0
      ? `Cette nouvelle playlist contiendra les ${n} titre(s) sélectionné(s) dans Tous les titres.`
      : 'Crée une playlist personnalisée puis pioche tes titres dans Tous les titres.';
  }

  if (tab === 'account' && appState) {
    document.getElementById('ytmDisconnectedBox').style.display = appState.ytm_connected ? 'none' : 'block';
    document.getElementById('ytmConnectedBox').style.display = appState.ytm_connected ? 'block' : 'none';
    if (appState.ytm_connected) loadYtmLibrary();
  }

  if (tab === 'tidal' && appState) {
    document.getElementById('tidalDisconnectedBox').style.display = appState.tidal_connected ? 'none' : 'block';
    document.getElementById('tidalConnectedBox').style.display = appState.tidal_connected ? 'block' : 'none';
    if (appState.tidal_connected) {
      loadTidalLibrary();
    } else {
      pollTidalOauthOnce();
    }
  }
}

let tidalPollTimer = null;

async function startTidalLogin() {
  const btn = document.getElementById('connectTidalBtn');
  btn.disabled = true;
  btn.textContent = 'Préparation...';
  try {
    const res = await api('/api/tidal/auth/start', { method: 'POST' });
    showTidalOauthState(res);
    if (res.verification_url) {
      window.open(res.verification_url, '_blank');
    }
    clearInterval(tidalPollTimer);
    tidalPollTimer = setInterval(pollTidalOauthOnce, 2000);
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Connecter Tidal';
  }
}

function showTidalOauthState(st) {
  const box = document.getElementById('tidalOauthBox');
  if (st.status === 'pending' && st.verification_url) {
    box.style.display = 'block';
    const link = document.getElementById('tidalVerifyLink');
    link.href = st.verification_url;
    link.textContent = st.verification_url;
    document.getElementById('tidalCodeHint').textContent = st.user_code
      ? `Code : ${st.user_code} — la connexion sera détectée automatiquement.`
      : 'La connexion sera détectée automatiquement.';
  } else {
    box.style.display = 'none';
  }
}

async function pollTidalOauthOnce() {
  try {
    const st = await api('/api/tidal/auth/status');
    showTidalOauthState(st);
    if (st.connected) {
      clearInterval(tidalPollTimer);
      toast('Compte Tidal connecté !');
      await refreshAll();
      if (document.getElementById('modal-tidal').style.display === 'block') {
        document.getElementById('tidalDisconnectedBox').style.display = 'none';
        document.getElementById('tidalConnectedBox').style.display = 'block';
        loadTidalLibrary();
      }
    } else if (st.status === 'error' && st.error) {
      clearInterval(tidalPollTimer);
      toast(st.error);
    }
  } catch {}
}

async function disconnectTidalAccount() {
  clearInterval(tidalPollTimer);
  await api('/api/tidal/auth', { method: 'DELETE' });
  toast('Compte Tidal déconnecté');
  await refreshAll();
  switchModalTab('tidal');
}

async function loadTidalLibrary() {
  const list = document.getElementById('tidalLibraryList');
  list.innerHTML = `<div class="muted" style="padding:12px 0;">Chargement de tes playlists Tidal...</div>`;
  try {
    const data = await api('/api/tidal/library');
    const pls = data.playlists || [];
    if (!pls.length) {
      list.innerHTML = `<div class="muted">Aucune playlist trouvée sur ton compte Tidal.</div>`;
      return;
    }
    list.innerHTML = pls.map(p => `
      <div class="ytm-row">
        <div class="ytm-row-left">
          ${p.cover_url ? `<img class="lib-thumb" style="width:38px;height:38px;" src="${escapeHtml(p.cover_url)}" />` : `<div class="lib-thumb" style="width:38px;height:38px;">♪</div>`}
          <div style="min-width:0;">
            <div class="lib-title">${escapeHtml(p.name)}</div>
            <div class="lib-sub">${p.track_count ? `${p.track_count} titres` : 'Tidal'}</div>
          </div>
        </div>
        ${p.already_added
          ? `<span class="check-ok" title="Déjà ajoutée">${CHECK_SVG}</span>`
          : `<button class="btn-ghost btn-sm" onclick="importTidalPlaylist('${escapeHtml(p.yt_id)}', '${escapeHtml(p.name).replace(/'/g, "\\'")}', this)">Ajouter</button>`}
      </div>`).join('');
  } catch (e) {
    list.innerHTML = `<div style="color:var(--danger);font-size:13px;">${escapeHtml(e.message)}</div>`;
  }
}

async function importTidalPlaylist(tidalId, name, btn) {
  btn.disabled = true;
  btn.textContent = 'Analyse...';
  try {
    const res = await api('/api/playlists', {
      method: 'POST',
      body: JSON.stringify({ url: tidalId, name, source: 'tidal', sync_now: true }),
    });
    selectedPlaylistId = res.playlist?.id || selectedPlaylistId;
    toast(`« ${name} » importée depuis Tidal`);
    await refreshAll();
    loadTidalLibrary();
  } catch (e) {
    toast(e.message);
    btn.disabled = false;
    btn.textContent = 'Ajouter';
  }
}

async function createCustomPlaylist() {
  const input = document.getElementById('customPlaylistNameInput');
  const name = input.value.trim();
  if (!name) return;
  const btn = document.getElementById('createCustomBtn');
  btn.disabled = true;
  try {
    const trackIds = Array.from(selectedPoolIds);
    const res = await api('/api/playlists/custom', {
      method: 'POST',
      body: JSON.stringify({ name, track_ids: trackIds }),
    });
    input.value = '';
    selectedPoolIds.clear();
    closeAddModal();
    const newId = res.playlist?.id;
    toast(`Playlist « ${name} » créée`);
    await refreshAll();
    if (newId) selectPlaylist(newId);
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
  }
}

async function addPlaylistFromUrl() {
  const input = document.getElementById('playlistUrlInput');
  const url = input.value.trim();
  if (!url) return;
  const btn = document.getElementById('addUrlBtn');
  btn.disabled = true;
  btn.textContent = '...';
  try {
    const res = await api('/api/playlists', {
      method: 'POST',
      body: JSON.stringify({ url, source: 'url', sync_now: true }),
    });
    input.value = '';
    closeAddModal();
    selectedPlaylistId = res.playlist?.id || selectedPlaylistId;
    openView('playlist');
    toast('Playlist ajoutée');
    await refreshAll();
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Ajouter';
  }
}

async function connectYtmAccount() {
  const raw = document.getElementById('ytmHeadersInput').value.trim();
  if (!raw) return toast('Colle d\'abord le cURL');
  const btn = document.getElementById('connectYtmBtn');
  btn.disabled = true;
  btn.textContent = 'Connexion...';
  try {
    await api('/api/ytm/auth', { method: 'POST', body: JSON.stringify({ raw_headers: raw }) });
    document.getElementById('ytmHeadersInput').value = '';
    toast('Compte YouTube Music connecté');
    await refreshAll();
    switchModalTab('account');
  } catch (e) {
    toast(e.message);
  } finally {
    btn.disabled = false;
    btn.textContent = 'Connecter';
  }
}

async function disconnectYtmAccount() {
  await api('/api/ytm/auth', { method: 'DELETE' });
  toast('Compte déconnecté');
  await refreshAll();
  switchModalTab('account');
}

async function loadYtmLibrary() {
  const list = document.getElementById('ytmLibraryList');
  list.innerHTML = `<div class="muted" style="padding:12px 0;">Chargement...</div>`;
  try {
    const data = await api('/api/ytm/library');
    const pls = data.playlists || [];
    if (!pls.length) {
      list.innerHTML = `<div class="muted">Aucune playlist trouvée.</div>`;
      return;
    }
    list.innerHTML = pls.map(p => `
      <div class="ytm-row">
        <div class="ytm-row-left">
          ${p.cover_url ? `<img class="lib-thumb" style="width:38px;height:38px;" src="${escapeHtml(p.cover_url)}" />` : `<div class="lib-thumb" style="width:38px;height:38px;">♪</div>`}
          <div style="min-width:0;">
            <div class="lib-title">${escapeHtml(p.name)}</div>
            <div class="lib-sub">${p.track_count ? `${p.track_count} titres` : 'YouTube Music'}</div>
          </div>
        </div>
        ${p.already_added
          ? `<span class="check-ok" title="Déjà ajoutée">${CHECK_SVG}</span>`
          : `<button class="btn-ghost btn-sm" onclick="importYtmPlaylist('${escapeHtml(p.yt_id)}', '${escapeHtml(p.name).replace(/'/g, "\\'")}', this)">Ajouter</button>`}
      </div>`).join('');
  } catch (e) {
    list.innerHTML = `<div style="color:var(--danger);font-size:13px;">${escapeHtml(e.message)}</div>`;
  }
}

async function importYtmPlaylist(ytId, name, btn) {
  btn.disabled = true;
  btn.textContent = '...';
  try {
    const res = await api('/api/playlists', {
      method: 'POST',
      body: JSON.stringify({ url: ytId, name, source: 'account', sync_now: true }),
    });
    selectedPlaylistId = res.playlist?.id || selectedPlaylistId;
    toast(`« ${name} » ajoutée`);
    await refreshAll();
    loadYtmLibrary();
  } catch (e) {
    toast(e.message);
    btn.disabled = false;
    btn.textContent = 'Ajouter';
  }
}

// Boot
refreshAll();
setInterval(refreshAll, 2200);

# GarminYTM Sync

Application desktop Windows pour synchroniser des playlists **YouTube Music** et **Tidal** directement en **Wi-Fi (sans câble)** vers une montre **Garmin** compatible musique via l'application gratuite **SubMusic** (Garmin Connect IQ Store).

## Fonctionnalités

* **YouTube Music & Tidal** :
  * Import par **lien de playlist** (YouTube Music, YouTube, Tidal),
  * Connexion au compte **YouTube Music** (playlists privées & *Titres Likés*),
  * Connexion au compte **Tidal** en 1 clic (OAuth via `link.tidal.com`).
* **Bibliothèque mutualisée & playlists personnalisées** :
  * Vue **Tous les titres** regroupant tous les morceaux uniques sans doublon sur le disque,
  * Création de playlists personnalisées directement dans l'application,
  * **Cocher / décocher titre par titre** pour choisir exactement quels morceaux sont synchronisés sur la montre.
* **Qualité audio au choix (par titre ou par playlist)** :
  * **AAC direct (`.m4a` natif)** : zéro double compression, fichiers ~33 % plus légers, supporté nativement par SubMusic (`Media.ENCODING_M4A`) et Garmin,
  * **MP3** : `128`, `192`, `256` ou `320 kbps` avec tags ID3v2.3 et pochettes 100×100 optimisées.
* **100 % sans câble & auto-géré** :
  * API **Subsonic** sur-mesure à payloads JSON ultra-compacts pour ménager la mémoire de la montre,
  * **Cloudflare Quick Tunnel** inclus par défaut (aucun compte ni installation supplémentaire requis),
  * **Tailscale Funnel** intégré (recommandé : URL HTTPS fixe gratuite à vie, ouverture et fermeture automatiques avec l'application),
  * Support également de **Cloudflare Named Tunnel** et d'une **URL HTTPS personnalisée**.
* **Sécurité & confidentialité** :
  * Toutes les données (fichiers audio, base SQLite, tokens) restent **100 % en local** dans `data/`.
  * Depuis l'URL HTTPS publique, l'interface web (`/`) et `/api/*` sont **bloqués (`404`)** : seule l'API `/rest/*` protégée par identifiant + mot de passe répond, et uniquement tant que la fenêtre est ouverte.

## Installation rapide (Windows)

### Prérequis
* **Windows 10 / 11**
* **Python 3.10+** — https://python.org (cocher *Add Python to PATH* à l'installation)

### Étapes
1. Télécharge le dépôt :
   * **Option simple :** clique sur **Code → Download ZIP** puis extrais l'archive, **ou**
   * **Avec Git :**
     ```bash
     git clone https://github.com/0xpablito/Garmin-Music.git
     cd Garmin-Music
     ```
2. Double-clique sur **`install.bat`** (crée l'environnement Python, installe les dépendances et place le raccourci **GarminYTM Sync** sur le Bureau).
3. Double-clique sur **`GarminYTM Sync`** sur le Bureau pour lancer l'application.

> `ffmpeg` et `cloudflared` sont téléchargés automatiquement au premier lancement : aucune installation manuelle supplémentaire n'est nécessaire.

## Choix du tunnel HTTPS (sans câble)

Les montres Garmin exigent une adresse **`https://`** valide pour télécharger la musique en Wi-Fi. Deux options principales sont intégrées :

| Mode | Installation | Avantage | Inconvénient |
| --- | --- | --- | --- |
| **Tailscale Funnel *(Recommandé)*** | Compte gratuit [Tailscale](https://tailscale.com/download/windows) | **URL HTTPS fixe à vie** : la montre est configurée **une seule fois**. Tailscale s'ouvre et se ferme automatiquement avec l'application. | Nécessite 2 minutes de configuration initiale. |
| **Cloudflare Quick *(Par défaut)*** | Aucune (téléchargé automatiquement) | Fonctionne immédiatement sans compte ni logiciel tiers. | L'URL change à chaque redémarrage de l'app (à remettre dans SubMusic). |

### Activer Tailscale Funnel (recommandé)
1. Installe [Tailscale pour Windows](https://tailscale.com/download/windows) et connecte-toi.
2. Dans la [console admin Tailscale → DNS](https://login.tailscale.com/admin/dns), active **MagicDNS**, **HTTPS Certificates** et **Funnel**.
3. Dans **GarminYTM Sync → Ma montre → Options avancées du tunnel**, sélectionne **Tailscale Funnel** puis clique sur **Relancer**.
4. Une fois activé, l'application reconnecte automatiquement Tailscale à l'ouverture et coupe tout (`funnel reset` + `down`) à la fermeture de la fenêtre.

## Configuration sur la montre Garmin (1 seule fois)

1. Installe l'application gratuite **SubMusic** depuis le **Garmin Connect IQ Store** sur ton téléphone.
2. Dans **GarminYTM Sync → Ma montre**, copie les 3 informations (`Server Address`, `Username`, `API key`) dans les paramètres de **SubMusic** sur ton téléphone, avec **API backend : `Subsonic API`**.
3. Sur la montre : **Musique → Fournisseurs → SubMusic → Playlists → Sync** (en Wi-Fi, sans câble).

## Structure du projet

```text
Garmin-Music/
├── backend/                  # Serveur FastAPI, API Subsonic, YouTube Music, Tidal & tunnels
│   ├── app.py                # Endpoints locaux & verrouillage de sécurité externe
│   ├── config.py             # Chemins et constantes
│   ├── db.py                 # Base SQLite (playlists, titres, qualités, réglages)
│   ├── subsonic_router.py    # API REST Subsonic optimisée pour SubMusic
│   ├── tidal_service.py      # OAuth & import de playlists Tidal
│   ├── tunnel_manager.py     # Gestion Cloudflare Tunnel & Tailscale Funnel
│   └── ytm_service.py        # Import YouTube Music & téléchargement AAC/MP3
├── frontend/                 # Interface web desktop (HTML / CSS / JS)
├── scripts/
│   ├── start.vbs             # Lanceur silencieux de l'interface desktop
│   ├── start-headless.vbs    # Lanceur en arrière-plan (démarrage Windows)
│   └── stop.bat              # Arrêt propre du serveur et des tunnels
├── assets/
│   └── app.ico               # Icône de l'application
├── desktop_app.py            # Point d'entrée fenêtre desktop (pywebview)
├── run.py                    # Point d'entrée serveur headless / CLI
├── install.bat               # Installateur Windows en 1 clic
├── requirements.txt          # Dépendances Python
└── LICENSE                   # Licence MIT
```

## Licence

MIT — voir [LICENSE](LICENSE).

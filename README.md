# GarminYTM Sync

Application desktop Windows (style Spotify épuré) pour synchroniser tes playlists **YouTube Music** et **Tidal** directement en **Wi-Fi (sans câble)** vers ta montre **Garmin** compatible musique (ex. *Forerunner 265*) via l'application gratuite **SubMusic** (Garmin Connect IQ Store).

## Fonctionnalités

* **YouTube Music & Tidal** :
  * Import par **lien de playlist** (YouTube Music, YouTube, Tidal),
  * Connexion à ton compte **YouTube Music** (playlists privées & *Titres Likés*),
  * Connexion à ton compte **Tidal** en 1 clic (OAuth `link.tidal.com`).
* **Bibliothèque mutualisée & playlists personnalisées** :
  * Vue **Tous les titres** regroupant tous tes morceaux uniques sans doublon sur le disque,
  * Création de playlists perso directement dans l'app,
  * **Cocher / décocher titre par titre** pour choisir exactement quels morceaux partent sur la montre.
* **Qualité audio au choix (par titre ou par playlist)** :
  * **AAC direct (`.m4a` natif)** : zéro double compression, fichiers ~33 % plus légers, supporté nativement par SubMusic (`Media.ENCODING_M4A`) et Garmin,
  * **MP3** : `128`, `192`, `256` ou `320 kbps` avec tags ID3v2.3 et pochettes 100×100 optimisées.
* **100 % sans câble & auto-géré** :
  * API **Subsonic** sur-mesure à payloads JSON ultra-compacts pour ménager la RAM de la montre,
  * **Tailscale Funnel** intégré (URL HTTPS fixe gratuite à vie) avec **démarrage automatique à l'ouverture** de la fenêtre et **fermeture automatique** (`tailscale funnel reset` + `tailscale down`) quand tu cliques sur `✕`,
  * Support aussi de **Cloudflare Quick Tunnel** (zéro compte pour tester immédiatement) et **Cloudflare Named Tunnel**.
* **Sécurité & confidentialité** :
  * Toutes tes données (MP3/M4A, base SQLite, tokens) restent **100 % en local** dans `data/`.
  * Depuis l'URL HTTPS publique, l'interface web (`/`) et `/api/*` sont **bloqués (`404`)** : seule l'API `/rest/*` protégée par identifiant + mot de passe répond, et uniquement tant que la fenêtre est ouverte.

## Installation (Windows)

1. Installe **Python 3.10+** (https://python.org) si ce n'est pas déjà fait.
2. Clone ce dépôt puis double-clique sur **`install.bat`** :
   ```bash
   git clone https://github.com/0xpablito/Garmin-Music.git
   cd Garmin-Music
   install.bat
   ```
3. Double-clique sur le raccourci **`GarminYTM Sync`** créé sur ton Bureau.

## Configuration sur ta montre Garmin (1 seule fois)

1. Installe l'app gratuite **SubMusic** depuis le **Garmin Connect IQ Store** sur ton téléphone.
2. *(Recommandé long terme)* Installe [Tailscale](https://tailscale.com/download/windows), active **MagicDNS**, **HTTPS Certificates** et **Funnel** dans ta console Tailscale → ton PC obtient une URL HTTPS fixe gratuite (`https://<pc>.<tailnet>.ts.net`).
3. Dans **GarminYTM Sync → Ma montre**, copie les 3 infos (`Server Address`, `Username`, `API key`) dans les paramètres de **SubMusic** (avec **API backend : Subsonic API**).
4. Sur ta montre : **Musique → Fournisseurs → SubMusic → Playlists → Sync** (en Wi-Fi, sans câble).

## Licence

MIT — voir [LICENSE](LICENSE).

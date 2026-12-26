# GarminYTM Sync

Application desktop **Windows & macOS** pour synchroniser des playlists **YouTube Music** et **Tidal** directement en **Wi-Fi (sans câble)** vers une montre **Garmin** compatible musique via l'application gratuite **SubMusic** (Garmin Connect IQ Store).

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

## Installation rapide

### Prérequis
* **Windows 10 / 11** ou **macOS 12+** (Apple Silicon & Intel)
* **Python 3.10+** — https://python.org (sur Windows, cocher *Add Python to PATH* ; sur macOS, aussi possible via `brew install python`)

### Windows
1. Télécharge le dépôt :
   * **Option simple :** clique sur **Code → Download ZIP** puis extrais l'archive, **ou**
   * **Avec Git :**
     ```bash
     git clone https://github.com/0xpablito/Garmin-Music.git
     cd Garmin-Music
     ```
2. Double-clique sur **`install.bat`** (crée l'environnement Python, installe les dépendances et place le raccourci **GarminYTM Sync** sur le Bureau).
3. Double-clique sur **`GarminYTM Sync`** sur le Bureau pour lancer l'application.

### macOS
1. Télécharge le dépôt (**Code → Download ZIP** puis extrais, ou `git clone https://github.com/0xpablito/Garmin-Music.git`).
2. Ouvre le Terminal dans le dossier du projet et lance :
   ```bash
   chmod +x install.sh && ./install.sh
   ```
3. Double-clique sur **`GarminYTM Sync.app`** créé sur ton Bureau pour lancer l'application *(si macOS affiche un avertissement la première fois : clic droit → **Ouvrir**)*.

> `ffmpeg` et `cloudflared` sont téléchargés automatiquement au premier lancement sur Windows et macOS (Apple Silicon & Intel) : aucune installation manuelle supplémentaire n'est nécessaire.

## Choix du tunnel HTTPS (sans câble)

Les montres Garmin exigent une adresse **`https://`** valide pour télécharger la musique en Wi-Fi. Deux options principales sont intégrées :

| Mode | Installation | Avantage | Inconvénient |
| --- | --- | --- | --- |
| **Tailscale Funnel *(Recommandé)*** | Compte gratuit [Tailscale](https://tailscale.com/download) | **URL HTTPS fixe à vie** : la montre est configurée **une seule fois**. Tailscale s'ouvre et se ferme automatiquement avec l'application. | Nécessite 2 minutes de configuration initiale. |
| **Cloudflare Quick *(Par défaut)*** | Aucune (téléchargé automatiquement) | Fonctionne immédiatement sans compte ni logiciel tiers. | L'URL change à chaque redémarrage de l'app (à remettre dans SubMusic). |

### Activer Tailscale Funnel (recommandé)
1. Installe [Tailscale](https://tailscale.com/download) (Windows ou macOS) et connecte-toi.
2. Dans la [console admin Tailscale → DNS](https://login.tailscale.com/admin/dns), active **MagicDNS**, **HTTPS Certificates** et **Funnel**.
3. Dans **GarminYTM Sync → Ma montre → Options avancées du tunnel**, sélectionne **Tailscale Funnel** puis clique sur **Relancer**.
4. Une fois activé, l'application reconnecte automatiquement Tailscale à l'ouverture et coupe tout (`funnel reset` + `down`) à la fermeture de la fenêtre.

## Configuration sur la montre Garmin (1 seule fois)

1. Installe l'application gratuite **SubMusic** depuis le **Garmin Connect IQ Store** sur ton téléphone.
2. Dans **GarminYTM Sync → Ma montre**, copie les 3 informations (`Server Address`, `Username`, `API key`) dans les paramètres de **SubMusic** sur ton téléphone, avec **API backend : `Subsonic API`**.
3. Sur la montre : **Musique → Fournisseurs → SubMusic → Playlists → Sync** (en Wi-Fi, sans câble).


## Licence

MIT — voir [LICENSE](LICENSE).

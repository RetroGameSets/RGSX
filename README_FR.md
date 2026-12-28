# 🎮 Retro Game Sets Xtra (RGSX)

**[Support Discord](https://discord.gg/Vph9jwg3VV)** • **[Installation](#-installation)** • **[Documentation anglaise](https://github.com/RetroGameSets/RGSX/blob/main/README.md)** • **[Documentation turque](https://github.com/RetroGameSets/RGSX/blob/main/README_TR.md)** • **[Dépannage / Erreurs courantes](https://github.com/RetroGameSets/RGSX/blob/main/README_FR.md#%EF%B8%8F-d%C3%A9pannage)** •

Un téléchargeur de ROMs gratuit et simple d'utilisation pour Batocera, Knulli et RetroBat, avec support multi-sources.

<p align="center">
  <img width="49%" alt="Liste des plateformes RGSX Web" src="screenshots/platforms-web.png" />
  <img width="49%" alt="Grille des plateformes de l'application RGSX" src="screenshots/platforms-app.png" />
</p>
<p align="center">
  <img width="49%" alt="Recherche globale de jeux dans RGSX" src="screenshots/global-search.png" />
  <img width="49%" alt="Aide des commandes manette RGSX" src="screenshots/controls-help.png" />
</p>
<p align="center">
  <img width="49%" alt="Paramètres de grille RGSX" src="screenshots/grid-layout.png" />
  <img width="49%" alt="Navigateur de dossiers ROMs RGSX" src="screenshots/folder-browser.png" />
</p>
<p align="center">
  <img width="49%" alt="Historique des téléchargements RGSX" src="screenshots/downloads-history.png" />
  <img width="49%" alt="Paramètres de RGSX Web" src="screenshots/settings-web.png" />
</p>
<p align="center">
  <img width="49%" alt="Choix de la source de téléchargement dans RGSX" src="screenshots/source-choice.png" />
  <img width="49%" alt="Détails ScreenScraper d'un jeu dans RGSX" src="screenshots/game-info.png" />
</p>


---

## 🚀 Installation

### Installation rapide (Batocera / Knulli / dArkOS)

**Accès SSH ou Terminal requis :**
```bash
curl -L bit.ly/rgsx-install | sh
```

Après installation :
1. Mettez à jour les listes de jeux : `Menu > Paramètres des jeux > Mettre à jour la liste des jeux`
2. Trouvez RGSX dans **PORTS** ou **Homebrew and ports**

Sur dArkOS, la même commande lance l'installateur dArkOS et EmulationStation redémarre tout seul : voir [dArkOS](#darkos--darkosre--darkosen-r36s-et-clones) plus bas.

### Installation manuelle (Tous systèmes)
1. **Télécharger** : [RGSX_full_latest.zip](https://github.com/RetroGameSets/RGSX/releases/latest/download/RGSX_full_latest.zip)
2. **Extraire** :
   - **Batocera/Knulli** : extraire le dossier `ports` dans `/roms/`
   - **RetroBat** : extraire les dossiers `ports` et `windows` dans `/roms/`
3. **Rafraîchir** : `Menu > Paramètres des jeux > Mettre à jour la liste des jeux`

### dArkOS / dArkOSRE / dArkOSen (R36S et clones)
**Script d'installation (recommandé) :** [tools/install_darkos.sh](tools/install_darkos.sh) télécharge la dernière version, installe RGSX dans `/roms/ports` (ou `/roms2/ports` avec une deuxième carte SD), ajoute RGSX au `gamelist.xml` sans toucher à vos autres ports (une sauvegarde est enregistrée dans `gamelist.xml.rgsx-backup`), puis redémarre EmulationStation. Relancez-le de la même façon pour mettre à jour.
- Par SSH (`ssh ark@ADRESSEIP`, mot de passe `ark` ; activez SSH avec `Options > Enable Remote Services`) :
  ```bash
  curl -L bit.ly/rgsx-install | sh
  ```
  Sans curl : `wget -qO- bit.ly/rgsx-install | sh`
- Depuis le menu : copiez `install_darkos.sh` dans `/roms/tools/`, puis lancez-le depuis `Options` dans EmulationStation.
- Un zip ou un dossier local fonctionne aussi : `bash install_darkos.sh /chemin/RGSX_full_latest.zip`

**Installation manuelle :** copiez `ports/RGSX` depuis [RGSX_full_latest.zip](https://github.com/RetroGameSets/RGSX/releases/latest/download/RGSX_full_latest.zip) dans `/roms/ports/`, et `RGSX.png` / `RGSX.mp4` dans `/roms/ports/images/` et `/roms/ports/videos/`. Fusionnez les dossiers, ne les remplacez jamais : ils contiennent aussi vos autres ports. Ne copiez pas un `gamelist.xml` par-dessus le vôtre. dArkOS ne liste que les lanceurs placés directement dans `ports/`, créez donc aussi `/roms/ports/RGSX.sh` :
```bash
printf '#!/bin/bash\nexec "$(dirname "$0")/RGSX/RGSX.sh" "$@"\n' > /roms/ports/RGSX.sh
```
Redémarrez ensuite EmulationStation.

Remarques :
- La R36S n'a pas de WiFi intégré. Branchez un dongle WiFi USB sur le port OTG et connectez-vous depuis `Options > Wifi`. RGSX affiche un avertissement au démarrage si aucun adaptateur ou aucune connexion n'est trouvé.
- pygame et requests ne font pas partie de dArkOS. Ils sont fournis dans `ports/RGSX/vendor_darkos` (créé avec `tools/build_darkos_vendor.sh` à partir des paquets Debian trixie, lié au SDL2 du système).
- Les paramètres et la base de données locale sont stockés dans `/home/ark/.config/rgsx` (ext4), pas sur la carte ROM exFAT. Les jaquettes du Media Manager pouvant prendre beaucoup de place, elles sont enregistrées sur la carte ROM : `/roms/rgsx/media` (ou `/roms2/rgsx/media`).
- Si des jeux ont été ajoutés pendant la session, EmulationStation redémarre automatiquement après avoir quitté RGSX pour qu'ils apparaissent.
- L'inversion des boutons A/B (option « SWITCH A/B BUTTONS IN EMULATIONSTATION » d'EmulationStation ou outil Button Mapper de dArkOSen) est appliquée automatiquement au démarrage de RGSX.
- Les téléchargements torrent ne sont pas encore disponibles sur les appareils ARM.

### Mise à jour manuelle (si la mise à jour automatique a échoué)
Télécharger et extraire la dernière release : [RGSX_full_latest.zip](https://github.com/RetroGameSets/RGSX/releases/latest/download/RGSX_full_latest.zip)

**Chemins installés :**
- `/roms/ports/RGSX` (tous systèmes)
- `/roms/windows/RGSX` (RetroBat uniquement)

---

## 🎮 Utilisation

### Premier lancement

- Synchronise le catalogue des systèmes et des jeux dans sa base SQLite locale
- Télécharge les images nécessaires à l'interface
- Configure automatiquement les contrôles si votre manette est reconnue
- **Contrôles cassés ?** Supprimez `/saves/ports/rgsx/controls.json` puis redémarrez

**Retrobat / premier lancement Windows**

- Il est recommandé de lancer une première fois `RGSX Retrobat.bat` manuellement, hors interface Retrobat, pour valider l’environnement.
- Autorisez les demandes Windows de pare-feu quand elles apparaissent, surtout pour qBittorrent au premier lancement.
- Retrobat masque certaines fenêtres système par défaut : un premier lancement manuel évite de manquer une invite importante.
- Le lanceur configure ensuite une règle locale pour le binaire qBittorrent intégré et pour la WebUI TCP `18572`.

**Mode clavier** : lorsqu'aucune manette n'est détectée, les contrôles s'affichent sous forme de `[Touche]` au lieu d'icônes.

### Structure du menu pause

**Menu racine** — Clés API, Jeux, Langue, Contrôles, Affichage, Scrap, Paramètres, Support et Quitter.

- **Jeux** : actualiser le catalogue, scanner les ROMs déjà présentes, ouvrir l'historique, afficher/masquer les systèmes non supportés, choisir les plateformes visibles et ouvrir **Importer/Exporter**. L'export écrit la liste des jeux téléchargés depuis la base locale dans `rgsx_downloaded_games_export.json`, dans le dossier de sauvegarde RGSX. Copiez ce fichier dans le même dossier sur un autre appareil, puis utilisez Importer pour mettre en file les jeux correspondants au catalogue local. Les jeux déjà téléchargés ou en attente, ainsi que ceux absents ou ambigus dans le catalogue local, sont ignorés.
- **Contrôles** : consulter l'aide des commandes actuellement assignées ou remapper clavier/manette.
- **Affichage** : choisir parmi huit grilles (3×3, 3×4, 4×3, 4×4, 5×4, 6×4, 6×6 ou 8×6), régler séparément la taille de police de l'interface et du pied de page, choisir la police (Pixel, Bell Centennial ou DejaVu Sans), le thème d'arrière-plan et le mode léger. Le choix du moniteur n'apparaît que si plusieurs écrans sont détectés ; le mode fenêtre/plein écran est réservé à Windows. Le menu permet aussi de masquer l'avertissement d'extension inconnue.
- **Scrap** : modifier les identifiants ScreenScraper, ouvrir le Gestionnaire de médias et activer ou désactiver ScreenScraper (**Activer ScreenScraper** / **Désactiver ScreenScraper**). Quand il est désactivé, le Gestionnaire de médias est bloqué, les téléchargements en cours sont annulés et le panneau d'aperçu est masqué. Le choix est enregistré dans `screenscraper_disabled` de `rgsx_settings.json`.
- **Paramètres** : musique, comportement des liens symboliques, extraction automatique, dossier ROMs, nombre maximal de téléchargements simultanés, statut des clés API, connexion au compte Archive.org, état des connexions et réinitialisation des paramètres par défaut. Le service Web au démarrage et le DNS personnalisé sont proposés sous Linux/Batocera.
- **Support** : outils de diagnostic et génération d'une archive de support.
- **Quitter** : quitter ou redémarrer RGSX. La langue se choisit directement depuis le menu racine.

### ScreenScraper et Gestionnaire de médias

Dans la liste des jeux, la pochette locale d'un jeu sélectionné s'affiche immédiatement si elle existe. Lorsque ScreenScraper est désactivé, le panneau d'aperçu est masqué et la liste des jeux ne déclenche plus de récupération automatique. Après le délai configuré (deux secondes par défaut : `SCREENSCRAPER_PREVIEW_DELAY_SEC` dans `config.py`, ou variable d'environnement `RGSX_SCREENSCRAPER_PREVIEW_DELAY`) sur le même jeu, RGSX affiche son résumé ScreenScraper dans le panneau d'aperçu : il est lu dans la base locale s'il y est déjà enregistré (les jeux absents de ScreenScraper y sont aussi conservés, pour ne pas les interroger à nouveau), sinon il est récupéré puis enregistré. La pochette n'est téléchargée que si elle manque en local et que ScreenScraper en possède une ; si ScreenScraper n'en a pas, elle n'est plus redemandée. Le résumé apparaît une fois chargé. Si aucune information n'est disponible, un placeholder l'indique. L'ID ScreenScraper prioritaire est stocké par plateforme dans le catalogue RGSX en ligne et modifiable dans RGSX Sources Manager. S'il n'est pas renseigné, RGSX utilise la liste des systèmes ScreenScraper mise en cache dans SQLite et actualisée périodiquement, puis les alias intégrés. Un appui d'une seconde sur **Valider** ouvre la page de détails du jeu avec la pochette, la capture d'écran et le résumé. Ces éléments sont d'abord lus dans le dossier local `media` et dans la base ; ScreenScraper n'est interrogé que pour ce qui manque en local.

Dans **Pause > Scrap**, l'identifiant et le mot de passe ScreenScraper se modifient sur la même page : le clavier virtuel apparaît uniquement si une manette est détectée ; sinon, saisissez directement au clavier et utilisez Tab pour changer de champ puis **ENTRÉE** pour confirmer. Un message indiquera le quota restant. 
Le compte est dans le fichier dédié `saves/ports/rgsx/screenscraper_account.json` et peut aussi être modifié depuis l'interface Web.

Le Gestionnaire de médias permet les téléchargements en lot. Ses profils sont **Pochette** (`default`) et **Pochette + Capture + Résumé** (`max`). Le nombre de jeux traités simultanément correspond à `ssuser.maxthreads`, vérifié auprès de `ssuserInfos.php` pour le compte enregistré ; le lancement attend cette vérification et ne démarre pas si la limite est absente ou invalide. Cette limite est distincte du quota de requêtes par minute, appliqué séparément. L'estimation compte une requête API par jeu, sans compter les téléchargements directs des images. Les plateformes affichent le nombre de jeux avec au moins une image locale. La liste des jeux signale également ces médias par une petite icône d'image. Les fichiers et résumés déjà présents en local ne sont pas redemandés : seuls les jeux ou types de médias manquants sont traités. Les réponses « non trouvé » sont mises en cache pour éviter des requêtes répétées. La file persistante peut être reprise après une annulation ou une limite de quota. Le raccourci de contrôle **Historique** lance, reprend ou annule le travail sans remonter à la première ligne.

Dans l'interface Web, chaque plateforme propose les vues **Liste** et **Grille**. Les cartes de la grille montrent la Box2D, le nom du jeu, le badge de taille et les boutons texte **Télécharger** et **File** sur une ligne, puis un extrait du résumé. Cliquer sur la Box2D ouvre le détail avec l'image agrandie et le résumé côte à côte ; les médias manquants peuvent être recherchés depuis cette fenêtre. En vue Liste, la taille et les actions **Télécharger/File** restent sur la ligne du jeu, tandis que Box2D et Résumé occupent une colonne distincte à l'extrémité de la ligne. La vue choisie et le tri sont mémorisés dans un cookie du navigateur ; la grille est utilisée par défaut. Une recherche ScreenScraper peut être relancée même après une réponse négative en cache. Les résultats utilisent le même cache local et la même base SQLite que l'application, et le verrou partagé évite les conflits avec le Gestionnaire de médias.
En vue Liste, la date précède le groupe taille/télécharger/file, qui reste sur une ligne même sur mobile ; ces contrôles ont la même hauteur que ceux de Box2D et Résumé.

### Base de données locale et migration

Le catalogue des systèmes/jeux, l'historique des téléchargements, les ROMs détectées comme déjà possédées, les résumés ScreenScraper (y compris les réponses « non trouvé ») et l'état local associé sont enregistrés dans `/saves/ports/rgsx/rgsx.sqlite3`. La première synchronisation télécharge un snapshot complet ; les suivantes appliquent les changements de façon incrémentale. Lorsqu'une source ou une plateforme est masquée ou réactivée, RGSX compare la liste des plateformes visibles et ne transfère les jeux que pour celles qui réapparaissent. **Jeux > Actualiser le catalogue** relance la synchronisation. Les préférences générales restent dans `rgsx_settings.json` et les commandes personnalisées dans `controls.json`.

Lors du premier lancement après la migration depuis l'ancien stockage JSON, RGSX importe l'historique, les jeux détectés comme possédés et le cache torrent lorsqu'ils sont présents. Les anciens fichiers de cache/données trouvés sont déplacés dans `/saves/ports/rgsx/backup_old_rgsx/<date>/`. Ne supprimez pas la base SQLite pendant que RGSX fonctionne : elle contient le catalogue et les données utilisateur persistantes. SQLite peut créer des fichiers temporaires `-wal` et `-shm` à côté de la base.

---

## ✨ Fonctionnalités

- 🎯 **Détection intelligente des systèmes** – Détecte automatiquement les systèmes supportés depuis `es_systems.cfg`
- 📦 **Gestion intelligente des archives** – Extrait automatiquement les archives quand un système ne supporte pas les ZIP
- 🔑 **Déblocage premium** – API 1Fichier + fallback AllDebrid/Debrid-Link/Real-Debrid/Premiumize/TorBox pour des téléchargements illimités
- 🎨 **Personnalisation complète** – Huit layouts jusqu'à 8×6, polices Pixel/Bell Centennial/DejaVu Sans, tailles de police (UI + footer), langues (EN/FR/DE/ES/IT/PT/TR)
- 🎮 **Pensé manette avant tout** – Auto-mapping pour les manettes populaires + remapping personnalisé
- 🔍 **Filtrage avancé** – Recherche par nom, afficher/masquer les systèmes non supportés, filtre de plateformes ; avec une manette, le clavier virtuel de recherche reprend la disposition de celui de ScreenScraper
- 📊 **Gestion des téléchargements** – File d'attente, historique, notifications de progression
- 🖼️ **Médias ScreenScraper** (désactivables dans Pause > Scrap) – Téléchargement différé des pochettes, détails des jeux, captures d'écran et gestionnaire de médias
- ♿ **Accessibilité** – Échelle de police séparée pour l'UI et le footer, support du mode clavier uniquement ; le texte est réduit avant d'être tronqué, pour rester dans son cadre

> ### 🔑 Configuration des clés API
> Pour des téléchargements 1Fichier illimités, ajoutez vos clés API dans `/saves/ports/rgsx/` :
> - `1FichierAPI.txt` – clé API 1Fichier (recommandé)
> - `AllDebridAPI.txt` – fallback AllDebrid (optionnel)
> - `DebridLinkAPI.txt` – fallback Debrid-Link (optionnel)
> - `RealDebridAPI.txt` – fallback Real-Debrid (optionnel)
> - `PremiumizeAPI.txt` – fallback Premiumize (optionnel)
> - `TorBoxAPI.txt` – TorBox (optionnel) : fallback 1Fichier ; si présente, les téléchargements archive.org/HTTP et torrent passent par TorBox puis son CDN (retour au direct/qBittorrent si TorBox échoue)
> 
> **Chaque fichier doit contenir UNIQUEMENT la clé, sans texte supplémentaire.**

### Accès à Archive.org

Connectez-vous depuis **Pause > Paramètres > Compte Archive.org** ou **Interface Web > Paramètres**. RGSX utilise l'API HTTPS d'Archive.org et enregistre uniquement les cookies de session reçus, jamais le mot de passe. Ces deux interfaces permettent aussi de coller un en-tête `Cookie` actuel du navigateur dans `ArchiveOrgCookie.txt`, dans le dossier de sauvegarde RGSX à côté des clés API. Le cookie n'est jamais renvoyé au navigateur : gardez le fichier privé. Si l'ancien fichier `roms/ports/RGSX/assets/ArchiveOrgCookie.txt` est encore présent, RGSX le migre au démarrage vers le dossier de sauvegarde.

### Télécharger des jeux

1. Parcourez les plateformes → Sélectionnez un jeu
2. **Téléchargement direct** : appuyez sur `Confirmer`
3. **File d'attente** : appuyez sur `X` (bouton Ouest)
4. Suivez la progression dans le menu **Historique** ou via les notifications popup

## Torrent via qBittorrent intégré

Les téléchargements torrent passent maintenant par un binaire qBittorrent intégré dans RGSX, sur Windows comme sur Linux/Batocera.

- WebUI de debug LAN : `http://IP_DE_VOTRE_MACHINE:18572`
- Identifiants par défaut : `admin` / `RGSXqbt`
- Depuis l’interface web RGSX, un bouton `qBittorrent` ouvre directement cette WebUI.

Notes utiles :
- Cette WebUI sert au debug et au suivi avancé des torrents depuis un téléphone ou un autre PC du réseau local.
- Si l’accès LAN à la WebUI ne fonctionne pas, vérifiez d’abord le pare-feu local Windows.
- N’ouvrez pas directement le port `18572` sur Internet : c’est le port d’administration WebUI, pas le port BitTorrent de performance.
- En cas de souci de connectivité torrent, préférez l’UPnP ou l’ouverture du port d’écoute BitTorrent configuré dans qBittorrent.

## 🌐 Interface Web (Batocera/Knulli uniquement)

RGSX inclut une interface web qui se lance automatiquement quand vous utilisez RGSX, pour parcourir et télécharger des jeux à distance depuis n'importe quel appareil de votre réseau.

### Accéder à l'interface web

1. **Trouvez l'IP de votre Batocera** :
   - Vérifiez dans le menu Batocera : `Paramètres réseau`
   - Ou depuis un terminal : `ip addr show`

2. **Ouvrez dans un navigateur** : `http://[IP_BATOCERA]:5000` ou `http://BATOCERA:5000`
   - Exemple : `http://192.168.1.100:5000`

3. **Disponible depuis n'importe quel appareil** : téléphone, tablette, PC sur le même réseau

### Fonctionnalités de l'interface web

- 📱 **Compatible mobile** – Design responsive sur tous les formats d'écran
- 🔍 **Parcourir tous les systèmes** – Voir toutes les plateformes et jeux
- ⬇️ **Téléchargements à distance** – Ajouter des téléchargements directement vers Batocera
- 📊 **Statut en temps réel** – Voir les téléchargements actifs et l'historique
- 🖼️ **Scrap ScreenScraper** – Sélectionner des plateformes, reprendre la file, suivre l'avancement et respecter la limite de threads du compte ; les médias déjà présents sont réutilisés
- 🎮 **Même liste de jeux** – Utilise les mêmes sources que l'application principale


### Activer/Désactiver le service web au démarrage, sans lancer RGSX

**Depuis le menu RGSX**
1. Ouvrez le **menu pause** (Start/ALTGr)
2. Allez dans **Paramètres > Service Web**
3. Activez/Désactivez **Activer au démarrage**
4. Redémarrez votre appareil


**Configuration du port** : le service web utilise le port `5000` par défaut. Assurez-vous que ce port n'est pas bloqué par votre pare-feu.

---

## 📁 Structure des fichiers

```
/roms/
├── ports/
│   ├── RGSX/
│   │   ├── __main__.py                # Point d'entrée
│   │   ├── config.py                  # Chemins et configuration de l'application
│   │   ├── database.py                # Stockage SQLite local
│   │   ├── catalog_sync.py            # Synchronisation du catalogue en ligne
│   │   ├── controls.py                # Navigation, entrées et actions
│   │   ├── controls_mapper.py         # Profils et remappage des commandes
│   │   ├── display.py                 # Interface et menus Pygame
│   │   ├── game_info.py               # Récupération des détails ScreenScraper
│   │   ├── media_manager.py           # Téléchargements groupés des médias
│   │   ├── network.py                 # Téléchargements
│   │   ├── preview.py                 # Aperçu des pochettes et téléchargement différé
│   │   ├── rgsx_settings.py           # Préférences utilisateur
│   │   ├── screenscraper.py           # Client de l'API ScreenScraper
│   │   ├── rgsx_web.py                # Interface et serveur Web
│   │   ├── assets/                    # Profils, images, polices, musique et outils
│   │   ├── languages/                 # Traductions (EN/FR/DE/ES/IT/PT/TR)
│   │   ├── static/                    # CSS et JavaScript de l'interface Web
│   │   └── logs/                      # RGSX.log et rgsx_web.log
│   ├── gamelist.xml
│   ├── images/
│   └── videos/
└── windows/
    ├── RGSX Retrobat.bat              # Lanceur Windows uniquement (utilisable même sans RetroBat)
    ├── gamelist.xml
    ├── images/
    └── videos/

/saves/ports/rgsx/
├── rgsx_settings.json        # Préférences utilisateur
├── controls.json             # Mapping des contrôles
├── rgsx.sqlite3 # Catalogue, historique, résumés ScreenScraper et état utilisateur persistant
├── images/                   # Images des systèmes
├── media/                    # Cache des pochettes et captures d'écran des jeux
├── screenscraper_account.json # Compte ScreenScraper facultatif
├── ArchiveOrgCookie.txt      # Cookie de session Archive.org (privé)
├── backup_old_rgsx/          # Anciennes données archivées lors de la migration (si présentes)
├── 1FichierAPI.txt           # Clé API 1Fichier
├── AllDebridAPI.txt          # Clé API AllDebrid
├── DebridLinkAPI.txt         # Clé API Debrid-Link
├── RealDebridAPI.txt         # Clé API Real-Debrid
├── PremiumizeAPI.txt         # Clé API Premiumize
└── TorBoxAPI.txt              # Clé API TorBox
```

Les fichiers `-wal` et `-shm` éventuellement visibles à côté de `rgsx.sqlite3` sont des fichiers temporaires SQLite, utilisés pendant l'exécution.

---

## 🛠️ Dépannage

| Problème | Solution |
|----------|----------|
| Les contrôles ne fonctionnent pas | Supprimez `/saves/ports/rgsx/controls.json` puis redémarrez, vous pouvez aussi supprimer `/roms/ports/RGSX/assets/controls/xx.json` |
| Aucun jeu ou catalogue vide ? | Ouvrez **Jeux > Actualiser le catalogue**, puis vérifiez **Jeux > Filtrer les plateformes** et l'option d'affichage des systèmes non supportés. Dans **Paramètres**, vérifiez aussi que le dossier ROMs configuré est le bon. Consultez le statut de connexion si la synchronisation échoue. |
| Des systèmes manquent dans la liste ? | RGSX détecte les systèmes de la configuration de l'émulateur. Activez l'affichage des systèmes non supportés dans **Jeux** et vérifiez le filtre des plateformes. |
| Échec de synchronisation ou erreur d'écriture de la base | Vérifiez l'espace disque et les droits d'écriture dans `/saves/ports/rgsx/`, puis consultez les journaux. Ne supprimez pas `rgsx.sqlite3` sans en avoir fait une copie : elle contient aussi l'historique et les jeux détectés comme possédés. |
| Archive.org demande une connexion ou le téléchargement échoue | Connectez-vous dans **Pause > Paramètres > Compte Archive.org** ou **Interface Web > Paramètres**, ou mettez à jour `ArchiveOrgCookie.txt` avec un en-tête `Cookie` actuel du navigateur. Les cookies expirent ; gardez ce fichier privé. |
| L'application crash | Vérifiez `/roms/ports/RGSX/logs/RGSX.log` (et `rgsx_web.log` pour le serveur Web). |
| Changement de layout non appliqué | Redémarrez RGSX après modification du layout |
| Erreur ScreenScraper : compte requis, 403 ou quota atteint | Saisissez votre propre identifiant ScreenScraper dans **Pause > Scrap**. Les identifiants développeur sont récupérés une fois par session auprès du service d'identifiants RGSX et gardés uniquement en mémoire. Une erreur 403 signifie que les identifiants ont été refusés ; une erreur de quota signifie que la limite journalière de votre compte est atteinte. |
| Pochettes absentes de la liste des jeux | Si ScreenScraper est désactivé, le panneau d'aperçu (pochette et résumé) est masqué. Réactivez-le dans **Pause > Scrap**. |
| Problème de téléchargement de certains jeux ? | Ouvrez Menu Pause > Paramètres > Statut de connexion. Si un ou plusieurs sites requis sont en rouge, activez DNS personnalisé dans Paramètres et redémarrez. Vérifiez aussi les protections ISP/routeur (notamment ASUS web threat blocking). |

**Besoin d'aide ?** Partagez les logs de `/roms/ports/RGSX/logs/` sur [Discord](https://discord.gg/Vph9jwg3VV).

---

## 🤝 Contribution

- **Rapports de bugs** : ouvrez une issue GitHub avec les logs, ou postez sur Discord
- **Demandes de fonctionnalités** : discutez d'abord sur Discord, puis ouvrez une issue
- **Contributions code** : 
  ```bash
  git checkout -b feature/your-feature
  # Tester sur Batocera/RetroBat
  # Soumettre une Pull Request
  ```

---

## 📝 Licence

Logiciel gratuit et open-source. Utilisation, modification et distribution libres.

## Merci à tous les contributeurs et suiveurs du projet

**Si vous voulez soutenir mon projet, vous pouvez m'offrir une bière : https://bit.ly/donate-to-rgsx**
<a href="https://github.com/RetroGameSets/RGSX/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=RetroGameSets/RGSX" />
</a>

## Star History
<a href="https://www.star-history.com/?repos=retrogamesets%2Frgsx&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=retrogamesets/rgsx&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=retrogamesets/rgsx&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=retrogamesets/rgsx&type=date&legend=top-left" />
 </picture>
</a>


**Développé avec ❤️ pour la communauté retrogaming.**

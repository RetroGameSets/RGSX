
import os
import json
import logging
import platform
import socket
import sys
import urllib.request
from typing import Optional
from dataclasses import dataclass

@dataclass(slots=True)
class Game:
    name: str
    url: Optional[str]
    size: Optional[str]
    display_name: str # name withou file extension or platform prefix
    regions: Optional[list[str]] = None
    is_non_release: Optional[bool] = None
    base_name: Optional[str] = None
    updated_at: Optional[str] = None

# Headless mode for CLI: set env RGSX_HEADLESS=1 to avoid pygame and noisy prints
HEADLESS = os.environ.get("RGSX_HEADLESS") == "1"
try:
    # The graphical entry point imports pygame before config. Keep that module
    # available even if the CLI environment variable was inherited by mistake.
    if not HEADLESS or "pygame" in sys.modules:
        import pygame  # type: ignore
    else:
        pygame = None  # type: ignore
except Exception:
    pygame = None  # type: ignore

# Version actuelle de l'application
app_version = "2.7.2.3"

# Nombre de jours avant de proposer la mise à jour de la liste des jeux
GAMELIST_UPDATE_DAYS = 1


def get_application_root():
    """Détermine le dossier de l'application (PORTS)"""
    try:
        # Obtenir le chemin absolu du fichier config.py
        current_file = os.path.abspath(__file__)
        # Remonter au dossier parent de config.py (par exemple, dossier de l'application)
        app_root = os.path.dirname(os.path.dirname(current_file))
        return app_root
    except NameError:
        # Si __file__ n'est pas défini (par exemple, exécution dans un REPL)
        return os.path.abspath(os.getcwd())


def _has_expected_installation_layout(app_folder: str) -> bool:
    path_parts = [
        part.casefold()
        for part in os.path.normpath(app_folder).replace("\\", "/").split("/")
        if part
    ]
    # dArkOS mounts a second SD card at /roms2.
    roms_dirs = ("roms", "roms2")
    roms_ports_count = sum(
        path_parts[index] in roms_dirs and path_parts[index + 1] == "ports"
        for index in range(len(path_parts) - 1)
    )
    return (
        len(path_parts) >= 3
        and path_parts[-3] in roms_dirs
        and path_parts[-2:] == ["ports", "rgsx"]
        and roms_ports_count == 1
    )


def _detect_darkos() -> bool:
    """Detect the dArkOS family (dArkOS, dArkOSRE, dArkOSen) the same way PortMaster does."""
    if not sys.platform.startswith("linux"):
        return False
    if os.path.exists("/etc/darkos_version"):
        return True
    try:
        with open("/usr/share/plymouth/themes/text.plymouth", encoding="utf-8", errors="ignore") as plymouth:
            return "darkos" in plymouth.read().lower()
    except OSError:
        return False


IS_DARKOS = _detect_darkos()


### CONSTANTES DES CHEMINS DE BASE


# Check for Docker mode environment variables
_docker_app_dir = os.environ.get("RGSX_APP_DIR", "").strip()
_docker_config_dir = os.environ.get("RGSX_CONFIG_DIR", "").strip()
_docker_data_dir = os.environ.get("RGSX_DATA_DIR", "").strip()

# Determine if we're running in Docker mode
_is_docker_mode = bool(_docker_config_dir or _docker_data_dir)

if _is_docker_mode:
    # ===== DOCKER MODE =====

    # App code location (can be overridden, defaults to file location)
    if _docker_app_dir:
        APP_FOLDER = os.path.join(_docker_app_dir, "RGSX")
    else:
        APP_FOLDER = os.path.join(get_application_root(), "RGSX")

    # Config directory: where rgsx_settings.json and metadata live
    if _docker_config_dir:
        CONFIG_FOLDER = _docker_config_dir
        SAVE_FOLDER = _docker_config_dir
    else:
        # Fallback: derive from traditional structure
        USERDATA_FOLDER = os.path.dirname(os.path.dirname(os.path.dirname(APP_FOLDER)))
        CONFIG_FOLDER = os.path.join(USERDATA_FOLDER, "saves", "ports", "rgsx")
        SAVE_FOLDER = CONFIG_FOLDER

    # Data directory: where ROMs live
    # If not set, fallback to CONFIG_FOLDER (single volume mode)
    if _docker_data_dir:
        DATA_FOLDER = _docker_data_dir
    elif _docker_config_dir:
        DATA_FOLDER = _docker_config_dir
    else:
        USERDATA_FOLDER = os.path.dirname(os.path.dirname(os.path.dirname(APP_FOLDER)))
        DATA_FOLDER = USERDATA_FOLDER

    # For backwards compatibility with code that references USERDATA_FOLDER
    USERDATA_FOLDER = DATA_FOLDER

else:
    # ===== TRADITIONAL MODE =====
    # Derive all paths from app location using original logic

    APP_FOLDER = os.path.join(get_application_root(), "RGSX")

    # Go up 3 directories from APP_FOLDER to find USERDATA
    # Example: /userdata/roms/ports/RGSX -> /userdata
    USERDATA_FOLDER = os.path.dirname(os.path.dirname(os.path.dirname(APP_FOLDER)))

    # Config and data are both under USERDATA in traditional mode
    CONFIG_FOLDER = os.path.join(USERDATA_FOLDER, "saves", "ports", "rgsx")
    SAVE_FOLDER = CONFIG_FOLDER
    DATA_FOLDER = USERDATA_FOLDER

    if IS_DARKOS:
        # dArkOS: /roms[2]/ports/RGSX, the ROM card is mounted at /roms[2] and BIOS lives in /roms[2]/bios.
        # Config and SQLite stay on the ext4 rootfs: the exFAT ROM card has no journal.
        USERDATA_FOLDER = os.path.dirname(os.path.dirname(APP_FOLDER))
        CONFIG_FOLDER = os.path.join(os.path.expanduser("~"), ".config", "rgsx")
        SAVE_FOLDER = CONFIG_FOLDER
        DATA_FOLDER = USERDATA_FOLDER

INSTALLATION_PATH_WARNING = not _is_docker_mode and not _has_expected_installation_layout(APP_FOLDER)

# ROMS_FOLDER - Can be customized via rgsx_settings.json

# Default ROM location
if IS_DARKOS and not _is_docker_mode:
    _default_roms_folder = USERDATA_FOLDER
else:
    _default_roms_folder = os.path.join(DATA_FOLDER if _is_docker_mode else USERDATA_FOLDER, "roms")

try:
    # Try to load custom roms_folder from settings
    _settings_path = os.path.join(SAVE_FOLDER, "rgsx_settings.json")
    if os.path.exists(_settings_path):
        import json
        with open(_settings_path, 'r', encoding='utf-8') as _f:
            _settings = json.load(_f)
            _custom_roms = _settings.get("roms_folder", "").strip()

            if _custom_roms:
                # Check if it's an absolute path
                if os.path.isabs(_custom_roms):
                    # Absolute path: use as-is if directory exists
                    if os.path.isdir(_custom_roms):
                        ROMS_FOLDER = _custom_roms
                    else:
                        ROMS_FOLDER = _default_roms_folder
                else:
                    # Relative path: resolve relative to DATA_FOLDER (docker) or USERDATA_FOLDER (traditional)
                    _base = DATA_FOLDER if _is_docker_mode else USERDATA_FOLDER
                    _resolved = os.path.join(_base, _custom_roms)
                    if os.path.isdir(_resolved):
                        ROMS_FOLDER = _resolved
                    else:
                        ROMS_FOLDER = _default_roms_folder
            else:
                # Empty: use default
                ROMS_FOLDER = _default_roms_folder
    else:
        # Settings file doesn't exist yet: use default
        ROMS_FOLDER = _default_roms_folder
except Exception as _e:
    ROMS_FOLDER = _default_roms_folder
    logging.getLogger(__name__).debug(f"Impossible de charger roms_folder depuis settings: {_e}")


# Configuration du logging
logger = logging.getLogger(__name__)

# File d'attente de téléchargements (jobs en attente)
download_queue = []  # Liste de dicts: {url, platform, game_name, ...}
pending_download_is_queue = False  # Indique si pending_download doit être ajouté à la queue
# Indique si un téléchargement est en cours (True quand active_download_count > 0)
download_active = False
# Nombre de téléchargements actuellement actifs (mis à jour par controls.py et network.py)
active_download_count = 0
# Limite de téléchargements simultanés (chargée depuis rgsx_settings au démarrage, défaut 5)
max_simultaneous_downloads = 5

# Cache status de connexion (menu pause > settings)
connection_status = {}
connection_status_timestamp = 0.0
connection_status_in_progress = False
connection_status_progress = {"done": 0, "total": 0}

# Log directory
# Docker mode: /config/logs (persisted in config volume)
# Traditional mode: /app/RGSX/logs (current behavior)
if _is_docker_mode:
    log_dir = os.path.join(CONFIG_FOLDER, "logs")
else:
    log_dir = os.path.join(APP_FOLDER, "logs")

log_file = os.path.join(log_dir, "RGSX.log")
log_file_web = os.path.join(log_dir, 'rgsx_web.log')

# Dans le Dossier de l'APP : /roms/ports/rgsx
UPDATE_FOLDER = os.path.join(APP_FOLDER, "update")
LANGUAGES_FOLDER = os.path.join(APP_FOLDER, "languages")
MUSIC_FOLDER = os.path.join(APP_FOLDER, "assets", "music")
GAMELISTXML = os.path.join(ROMS_FOLDER, "ports","gamelist.xml")
GAMELISTXML_WINDOWS = os.path.join(ROMS_FOLDER, "windows","gamelist.xml")

# Dans le Dossier de sauvegarde : /saves/ports/rgsx (traditional) or /config (Docker)
IMAGES_FOLDER = os.path.join(SAVE_FOLDER, "images")
# Game preview images (Media Manager): media/{platform_folder}/{game}.jpg
MEDIA_FOLDER = os.path.join(SAVE_FOLDER, "media")
if IS_DARKOS and not _is_docker_mode:
    # Covers can take a lot of space: keep them on the ROM card (/roms[2]/rgsx/media), not on the small rootfs,
    # and outside ports/RGSX, which the dArkOS installer replaces on update.
    MEDIA_FOLDER = os.path.join(USERDATA_FOLDER, "rgsx", "media")
MEDIA_QUEUE_PATH = os.path.join(SAVE_FOLDER, "rgsx_media_queue.json")


# Local SQLite cache for the HTTPS catalog and user-specific state.
DB_PATH = os.path.join(SAVE_FOLDER, "rgsx.sqlite3")
DOWNLOADED_GAMES_EXPORT_PATH = os.path.join(SAVE_FOLDER, "rgsx_downloaded_games_export.json")

# Public read-only catalog API.
CATALOG_SYNC_URL = os.environ.get(
    "RGSX_CATALOG_SYNC_URL",
    "https://retrogamesets.fr/rgsx/manager/rgsx_catalog_api.php",
).strip()
CATALOG_SYNC_TIMEOUT_SEC = int(os.environ.get("RGSX_CATALOG_SYNC_TIMEOUT", "30"))




# Delay before auto scrap on game list
SCREENSCRAPER_PREVIEW_DELAY_SEC = float(os.environ.get("RGSX_SCREENSCRAPER_PREVIEW_DELAY", "1.0"))
# ScreenScraper user account (Media Manager).
SCREENSCRAPER_ACCOUNT_PATH = os.path.join(SAVE_FOLDER, "screenscraper_account.json")
ARCHIVE_ORG_COOKIE_PATH = os.path.join(SAVE_FOLDER, "ArchiveOrgCookie.txt")
THEROMDEPOT_SESSION_PATH = os.path.join(SAVE_FOLDER, "theromdepot_session.json")
archive_org_auth_in_progress = False
archive_org_input_username = ""
archive_org_input_password = ""
archive_org_input_field = "username"
archive_org_input_selected_key = (0, 0)
archive_org_input_shift = False
archive_org_input_return_state = "pause_api_keys_status"
theromdepot_auth_in_progress = False
theromdepot_input_username = ""
theromdepot_input_password = ""
theromdepot_input_field = "username"
theromdepot_input_selected_key = (0, 0)
theromdepot_input_shift = False
theromdepot_input_return_state = "pause_api_keys_status"
api_key_input_provider = ""
api_key_input_value = ""
api_key_input_selected_key = (0, 0)
api_key_input_shift = False
api_key_input_return_state = "pause_api_keys_status"
api_keys_status_selection = 0
api_credential_presence = {}
screenscraper_account_username = ""
api_credential_validation_status = {}
api_credential_validation_generations = {}
# Endpoint returning the developer credentials, kept in memory for the session only.
SCREENSCRAPER_CREDENTIALS_API_URL = os.environ.get(
    "RGSX_SCREENSCRAPER_CREDENTIALS_URL",
    "https://retrogamesets.fr/rgsx/manager/rgsx_screenscraper_credentials_api.php",
).strip()



PRECONF_CONTROLS_PATH = os.path.join(APP_FOLDER, "assets", "controls")
CONTROLS_CONFIG_PATH = os.path.join(SAVE_FOLDER, "controls.json")
HISTORY_PATH = os.path.join(SAVE_FOLDER, "history.json")
DOWNLOADED_GAMES_PATH = os.path.join(SAVE_FOLDER, "downloaded_games.json")
PENDING_TORRENT_REFRESH_MARKER_PATH = os.path.join(SAVE_FOLDER, "pending_torrent_refresh.marker")
RGSX_SETTINGS_PATH = os.path.join(SAVE_FOLDER, "rgsx_settings.json")
API_KEY_1FICHIER_PATH = os.path.join(SAVE_FOLDER, "1FichierAPI.txt")
API_KEY_ALLDEBRID_PATH = os.path.join(SAVE_FOLDER, "AllDebridAPI.txt")
API_KEY_DEBRIDLINK_PATH = os.path.join(SAVE_FOLDER, "DebridLinkAPI.txt")
API_KEY_REALDEBRID_PATH = os.path.join(SAVE_FOLDER, "RealDebridAPI.txt")
API_KEY_PREMIUMIZE_PATH = os.path.join(SAVE_FOLDER, "PremiumizeAPI.txt")
API_KEY_TORBOX_PATH = os.path.join(SAVE_FOLDER, "TorBoxAPI.txt")



# URL - GitHub Releases
GITHUB_REPO = "RetroGameSets/RGSX"
GITHUB_RELEASES_URL = f"https://github.com/{GITHUB_REPO}/releases"

# URLs pour les mises à jour OTA (Over-The-Air)
# Utilise le fichier RGSX_latest.zip qui pointe toujours vers la dernière version
OTA_UPDATE_ZIP = f"{GITHUB_RELEASES_URL}/latest/download/RGSX_update_latest.zip"
OTA_UPDATE_WINDOWS_ZIP = f"{GITHUB_RELEASES_URL}/latest/download/RGSX_update_windows_latest.zip"
OTA_VERSION_ENDPOINT = "https://raw.githubusercontent.com/RetroGameSets/RGSX/refs/heads/main/version.json"  # Endpoint pour vérifier la version disponible

# Sites testés dans le menu pause_connection_status.
# Pour personnaliser: modifier cette liste (ajouter/supprimer/changer URL, label, catégorie).
# Catégories conseillées: "updates" et "sources".
CONNECTION_STATUS_TARGETS = [
    {
        "key": "retrogamesets",
        "label": "RetroGameSets",
        "url": "https://retrogamesets.fr",
        "category": "updates",
    },
    {
        "key": "github",
        "label": "GitHub",
        "url": "https://github.com",
        "category": "updates",
    },
    {
        "key": "archive",
        "label": "Archive.org",
        "url": "https://archive.org",
        "category": "sources",
    },
    {
        "key": "1fichier",
        "label": "1fichier",
        "url": "https://1fichier.com",
        "category": "sources",
    },
    {
        "key": "lolroms",
        "label": "LolRoms",
        "url": "https://lolroms.com",
        "category": "sources",
    },
    {
        "key": "vimms",
        "label": "Vimms Lair",
        "url": "https://vimm.net/",
        "category": "sources",
    },
    {
        "key": "edgeemu",
        "label": "EdgeEmu",
        "url": "https://edgeemu.net",
        "category": "sources",
    },
]

#CHEMINS DES EXECUTABLES
UNRAR_EXE = os.path.join(APP_FOLDER,"assets","progs","unrar.exe")
XISO_EXE = os.path.join(APP_FOLDER,"assets", "progs", "extract-xiso_win.exe")
XISO_LINUX = os.path.join(APP_FOLDER,"assets", "progs", "extract-xiso_linux")
PS3DEC_EXE = os.path.join(APP_FOLDER,"assets", "progs", "ps3dec_win.exe")
PS3DEC_LINUX = os.path.join(APP_FOLDER,"assets", "progs", "ps3dec_linux")
SEVEN_Z_LINUX = os.path.join(APP_FOLDER,"assets", "progs", "7zz")
SEVEN_Z_EXE = os.path.join(APP_FOLDER,"assets", "progs", "7z.exe")
TORRENT_QBITTORRENT_WEBUI_PASSWORD = "RGSXqbt"

# Détection du système d'exploitation (une seule fois au démarrage)
OPERATING_SYSTEM = platform.system()

# Informations système (Batocera)
SYSTEM_INFO = {
    "model": "",
    "system": "",
    "architecture": "",
    "cpu_model": "",
    "cpu_cores": "",
    "cpu_max_frequency": "",
    "cpu_features": "",
    "temperature": "",
    "available_memory": "",
    "total_memory": "",
    "display_resolution": "",
    "display_refresh_rate": "",
    "data_partition_format": "",
    "data_partition_space": "",
    "network_ip": ""
}

def get_batocera_system_info():
    """Récupère les informations système via la commande batocera-info."""
    global SYSTEM_INFO

    def get_local_network_ip():
        try:
            udp_socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                udp_socket.connect(("8.8.8.8", 80))
                local_ip = udp_socket.getsockname()[0]
                if local_ip and not local_ip.startswith("127."):
                    return local_ip
            finally:
                udp_socket.close()
        except Exception:
            pass

        try:
            hostname = socket.gethostname()
            local_ip = socket.gethostbyname(hostname)
            if local_ip and not local_ip.startswith("127."):
                return local_ip
        except Exception:
            pass

        return ""

    try:
        import subprocess
        result = subprocess.run(['batocera-info'], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            lines = result.stdout.strip().split('\n')
            for line in lines:
                if ':' in line:
                    key, value = line.split(':', 1)
                    key = key.strip()
                    value = value.strip()
                    
                    if key == "Model":
                        SYSTEM_INFO["model"] = value
                    elif key == "System":
                        SYSTEM_INFO["system"] = value
                    elif key == "Architecture":
                        SYSTEM_INFO["architecture"] = value
                    elif key == "CPU Model":
                        SYSTEM_INFO["cpu_model"] = value
                    elif key == "CPU Cores":
                        SYSTEM_INFO["cpu_cores"] = value
                    elif key == "CPU Max Frequency":
                        SYSTEM_INFO["cpu_max_frequency"] = value
                    elif key == "CPU Features":
                        SYSTEM_INFO["cpu_features"] = value
                    elif key == "Temperature":
                        SYSTEM_INFO["temperature"] = value
                    elif key == "Available Memory":
                        SYSTEM_INFO["available_memory"] = value.split('/')[0].strip() if '/' in value else value
                        SYSTEM_INFO["total_memory"] = value.split('/')[1].strip() if '/' in value else ""
                    elif key == "Display Resolution":
                        SYSTEM_INFO["display_resolution"] = value
                    elif key == "Display Refresh Rate":
                        SYSTEM_INFO["display_refresh_rate"] = value
                    elif key == "Data Partition Format":
                        SYSTEM_INFO["data_partition_format"] = value
                    elif key == "Data Partition Available Space":
                        SYSTEM_INFO["data_partition_space"] = value
                    elif key == "Network IP Address":
                        SYSTEM_INFO["network_ip"] = value
            
            logger.debug(f"Informations système Batocera récupérées: {SYSTEM_INFO}")      
            print(f"SYSTEM_INFO: {SYSTEM_INFO}")
            return True
    except FileNotFoundError:
        logger.debug("Commande batocera-info non disponible (système non-Batocera)")
    except subprocess.TimeoutExpired:
        logger.warning("Timeout lors de l'exécution de batocera-info")
    except Exception as e:
        logger.debug(f"Erreur lors de la récupération des infos système: {e}")
    
    # Fallback: informations basiques avec platform
    SYSTEM_INFO["system"] = f"{platform.system()} {platform.release()}"
    SYSTEM_INFO["architecture"] = platform.machine()
    SYSTEM_INFO["cpu_model"] = platform.processor() or "Unknown"
    SYSTEM_INFO["network_ip"] = get_local_network_ip()
    
    return False

if not HEADLESS:
    # Print des chemins pour debug
    print(f"OPERATING_SYSTEM: {OPERATING_SYSTEM}")
    print(f"APP_FOLDER: {APP_FOLDER}")
    print(f"USERDATA_FOLDER: {USERDATA_FOLDER}")
    print(f"ROMS_FOLDER: {ROMS_FOLDER}")
    print(f"SAVE_FOLDER: {SAVE_FOLDER}")
    print(f"RGSX LOGS_FOLDER: {log_dir}")
    print(f"RGSX SETTINGS PATH: {RGSX_SETTINGS_PATH}")
    print(f"IMAGES_FOLDER: {IMAGES_FOLDER}")

# Récupérer les informations système au démarrage
get_batocera_system_info()

### Variables d'état par défaut

# Résolution de l'écran fallback
SCREEN_WIDTH = 800  # Largeur de l'écran en pixels.
SCREEN_HEIGHT = 600  # Hauteur de l'écran en pixels.

# Polices
FONT = None  # Police par défaut pour l'affichage, initialisée via init_font().
progress_font = None  # Police pour l'affichage de la progression
title_font = None  # Police pour les titres
search_font = None  # Police pour la recherche
small_font = None  # Police pour les petits textes
tiny_font = None  # Police pour le footer (contrôles/version)
FONT_FAMILIES = [
    "pixel",          # police rétro Pixel-UniCode.ttf
    "bell_centennial",# police élégante Bell-centennial.otf
    "dejavu"          # police plus standard lisible petites tailles
]
current_font_family_index = 0  # 0=pixel par défaut

# Constantes pour la répétition automatique et le debounce
REPEAT_DELAY = 350  # Délai initial avant répétition (ms) - augmenté pour éviter les doubles actions
REPEAT_INTERVAL = 120  # Intervalle entre répétitions (ms) - ajusté pour une navigation plus contrôlée
REPEAT_ACTION_DEBOUNCE = 150  # Délai anti-rebond pour répétitions (ms) - augmenté pour éviter les doubles actions
repeat_action = None  # Action en cours de répétition automatique
repeat_start_time = 0  # Timestamp de début de la répétition
repeat_last_action = 0  # Timestamp de la dernière action répétée
repeat_key = None  # Touche ou bouton en cours de répétition
last_state_change_time = 0  # Temps du dernier changement d'état pour debounce
debounce_delay = 200  # Délai de debounce en millisecondes

# gestion des entrées et détection des joystick/clavier/controller
joystick = False
keyboard = False  # Indicateur si un clavier est détecté
controller_device_name = ""  # Nom exact du joystick détecté (pour auto-préréglages)

# Affichage des plateformes
GRID_COLS = 3  # Number of columns in the platform grid
GRID_ROWS = 4  # Number of rows in the platform grid
platforms = []  # Liste des plateformes disponibles
current_platform = 0  # Index de la plateforme actuelle sélectionnée
platform_names = {}  # {platform_id: platform_name}
games_count = {}  # Dictionnaire comptant le nombre de jeux par plateforme
games_count_log_verbose = False  # Log détaillé par fichier (sinon résumé compact)
platform_dicts = []  # Liste des dictionnaires de plateformes
platform_sources = {}  # mapping clé interne de plateforme -> source séparée
platform_groups = []  # Systèmes regroupés par nom d'affichage, avec leurs plateformes par source
platform_group_index = {}  # nom interne de plateforme -> index de groupe affiché
platform_source_group_index = 0  # Groupe ouvert dans le sélecteur de source
platform_source_selected = 0  # Source sélectionnée dans le sélecteur

# Filtre plateformes
selected_filter_index = 0  # index dans la liste visible triée
filter_platforms_scroll_offset = 0  # défilement si liste longue
filter_platforms_dirty = False  # indique si modifications non sauvegardées
filter_platforms_selection = []  # copie de travail: list[(platform_name, is_hidden)]
filter_platforms_source_map = {}  # mapping source -> liste des plateformes associées
filter_platforms_expanded_sources = []  # sources ouvertes dans la vue collapsible

# Affichage des jeux et sélection
games: list[Game] = []  # Liste des jeux pour la plateforme actuelle
fbneo_games = {}
current_game = 0  # Index du jeu actuellement sélectionné
menu_state = "loading"  # État actuel de l'interface menu
scroll_offset = 0  # Offset de défilement pour la liste des jeux
visible_games = 15  # Nombre de jeux visibles en même temps par défaut

# Options d'affichage
accessibility_mode = False  # Mode accessibilité pour les polices agrandies
accessibility_settings = {"font_scale": 1.0, "footer_font_scale": 1.0}  # Paramètres d'accessibilité (échelle de police)
font_scale_options = [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2.0]  # Options disponibles pour l'échelle de police
current_font_scale_index = 3  # Index pour 1.0
footer_font_scale_options = [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2.0, 2.1, 2.2, 2.3, 2.4, 2.5]  # Options pour l'échelle de police du footer
current_footer_font_scale_index = 3  # Index pour 1.0
popup_start_time = 0  # Timestamp de début d'affichage du popup
last_progress_update = 0  # Timestamp de la dernière mise à jour de progression
transition_state = "idle"  # État de la transition d'écran
transition_progress = 0.0  # Progression de la transition (0.0 à 1.0)
transition_duration = 18  # Durée de la transition en frames
music_enabled = True  # Par défaut la musique est activée
selected_language_index = 0  # Index de la langue sélectionnée dans la liste


# Recherche et filtres
filtered_games: list[Game] = []  # Liste des jeux filtrés par recherche ou filtre
search_mode = False  # Indicateur si le mode recherche est actif
search_query = ""  # Chaîne de recherche saisie par l'utilisateur
filter_active = False  # Indicateur si un filtre est appliqué
global_search_index = []  # Index de recherche global {platform, jeu} construit a l'ouverture
global_search_results = []  # Resultats de la recherche globale inter-plateformes
global_search_query = ""  # Texte saisi pour la recherche globale
global_search_source_items = []
global_search_source_signature = None
global_search_applied_query = ""
global_search_applied_signature = None
global_search_selected = 0  # Index du resultat global selectionne
global_search_scroll_offset = 0  # Offset de defilement des resultats globaux
global_search_editing = False  # True si le clavier virtuel est actif pour la recherche globale
global_search_allow_empty = False  # True pour afficher tous les resultats sans requete (filtre/tri globaux)
global_search_title_override = ""  # Titre alternatif pour la vue globale
global_search_return_state = "platform"  # Etat de retour depuis la vue globale
global_sort_option = "name_asc"  # Tri global courant

# Variables pour le filtrage avancé
selected_filter_choice = 0  # Index dans le menu de choix de filtrage (recherche / avancé)
selected_filter_option = 0  # Index dans le menu de filtrage avancé
game_filter_obj = None  # Objet GameFilters pour le filtrage avancé
filter_menu_context = "platform"  # Contexte d'ouverture du menu filtre unifie
filter_menu_entries = []  # Entrees du menu filtre unifie
filter_menu_return_state = "platform"  # Etat de retour depuis le menu filtre unifie
filter_target_scope = "local"  # Portee du filtrage avance (local/global)
global_sort_selected = 0  # Index selectionne dans le menu de tri global

# Gestion des états du menu
needs_redraw = False  # Indicateur si l'écran doit être redessiné
selected_option = 0  # Index de l'option sélectionnée dans le menu
pause_games_transfer_selection = 0
previous_menu_state = None  # État précédent du menu pour navigation
loading_progress = 0.0  # Progression du chargement initial (0.0 à 1.0)
current_loading_system = ""  # Nom du système en cours de chargement

# Gestion des téléchargements et de l'historique
history = []  # Liste des entrées d'historique avec platform, game_name, status, url, progress, message, timestamp
pending_download = None  # Objet de téléchargement en attente
download_progress = {}  # Dictionnaire de progression des téléchargements actifs
download_tasks = {}  # Dictionnaire pour les tâches de téléchargement
history_write_ok = True  # Etat courant de l'ecriture de history.json
history_write_error = ""  # Message explicite si l'ecriture de history.json echoue
history_write_failure_count = 0  # Nombre d'echecs consecutifs d'ecriture
history_write_last_failure_ts = 0.0  # Timestamp du dernier echec d'ecriture
history_write_last_toast_at = 0.0  # Anti-spam pour les toasts d'erreur d'ecriture
download_result_message = ""  # Message de résultat du dernier téléchargement
download_result_error = False  # Indicateur d'erreur pour le résultat de téléchargement
download_result_start_time = 0  # Timestamp de début du résultat affiché
current_history_item = 0  # Index de l'élément d'historique affiché
history_scroll_offset = 0  # Offset pour le défilement de l'historique
visible_history_items = 15  # Nombre d'éléments d'historique visibles (ajusté dynamiquement)
confirm_clear_selection = 0  # confirmation clear historique
confirm_cancel_selection = 0  # confirmation annulation téléchargement

# Tracking des jeux téléchargés
downloaded_games = {}  # Dict {platform_name: {game_name: {"timestamp": "...", "size": "..."}}}

# ScreenScraper game details
game_info_cover_surface = None
game_info_screenshot_surface = None
game_info_game_name = ""
game_info_platform_name = ""
game_info_summary = ""
game_info_loading = False
game_info_error_message = ""
game_info_request_id = 0
game_info_return_state = "game"

# CLES API / PREMIUM HOSTS
API_KEY_1FICHIER = ""
API_KEY_ALLDEBRID = ""
API_KEY_DEBRIDLINK = ""
API_KEY_REALDEBRID = ""
API_KEY_TORBOX = ""
PREMIUM_HOST_MARKERS = [
    "1Fichier"
]
hide_premium_systems = False  # Indicateur pour masquer les systèmes premium

# Variables diverses
update_checked = False
pending_update_version = ""
startup_update_confirmed = False
text_file_mode = ""
loading_detail_lines = []
extension_confirm_selection = 0  # Index de sélection pour confirmation d'extension
controls_config = {}  # Configuration des contrôles personnalisés
selected_key = (0, 0)  # Position du curseur dans le clavier virtuel
popup_message = ""  # Message à afficher dans les popups
popup_timer = 0  # Temps restant pour le popup en millisecondes (0 = inactif)
last_frame_time = pygame.time.get_ticks() if pygame is not None else 0  # Timestamp de la dernière frame rendue
current_music_name = None  # Nom de la piste musicale actuelle
music_popup_start_time = 0  # Timestamp de début du popup musique
error_message = ""  # Message d'erreur à afficher

# Détection d'appui long sur confirm (menu game)
confirm_press_start_time = 0  # Timestamp du début de l'appui sur confirm
confirm_long_press_threshold = 1000  # Durée en ms pour déclencher l'appui long (1 seconde)
confirm_long_press_triggered = False  # Flag pour éviter de déclencher plusieurs fois

# Détection d'appui long sur confirm (menu platform - pour config dossier)
platform_confirm_press_start_time = 0  # Timestamp du début de l'appui sur confirm dans le menu platform
platform_confirm_long_press_triggered = False  # Flag pour éviter de déclencher plusieurs fois

# Configuration dossier personnalisé par plateforme
platform_config_name = ""  # Nom de la plateforme en cours de configuration
platform_folder_selection = 0  # Index de sélection dans le menu de config dossier (0=Current, 1=Browse, 2=Reset, 3=Cancel)

# Navigateur de dossiers intégré (folder browser)
folder_browser_path = ""  # Chemin actuel dans le navigateur
folder_browser_items = []  # Liste des éléments (dossiers) dans le répertoire actuel
folder_browser_selection = 0  # Index de l'élément sélectionné
folder_browser_scroll_offset = 0  # Offset de défilement
folder_browser_visible_items = 10  # Nombre d'éléments visibles
folder_browser_mode = "platform"  # "platform" pour dossier plateforme, "roms_root" pour dossier ROMs principal

# Tenter la récupération de la famille de police sauvegardée
try:
    from rgsx_settings import get_font_family  # import tardif pour éviter dépendances circulaires lors de l'exécution initiale
    saved_family = get_font_family()
    if saved_family in FONT_FAMILIES:
        current_font_family_index = FONT_FAMILIES.index(saved_family)
except Exception as e:
    logging.getLogger(__name__).debug(f"Impossible de charger la famille de police sauvegardée: {e}")

def _resolve_font_family(family_id):
    """Bell-centennial.otf n'a pas ğ Ğ İ ş Ş : on bascule sur DejaVu pour le turc."""
    if family_id == "bell_centennial":
        import language  # import tardif : language importe config
        if language.current_language == "tr":
            return "dejavu"
    return family_id

def init_font():
    """Initialise les polices après pygame.init() en fonction de la famille choisie."""
    global font, progress_font, title_font, search_font, small_font
    font_scale = accessibility_settings.get("font_scale", 1.0)

    # Déterminer la famille sélectionnée
    family_id = FONT_FAMILIES[current_font_family_index] if 0 <= current_font_family_index < len(FONT_FAMILIES) else "pixel"
    family_id = _resolve_font_family(family_id)


    def load_family(fam: str):
        """Retourne un tuple (font, title_font, search_font, progress_font, small_font)."""
        base_size = 36
        title_size = 48
        search_size = 48
        small_size = 28
        if fam == "pixel":
            path = os.path.join(APP_FOLDER, "assets", "fonts", "Pixel-UniCode.ttf")
            f = pygame.font.Font(path, int(base_size * font_scale))
            t = pygame.font.Font(path, int(title_size * font_scale))
            s = pygame.font.Font(path, int(search_size * font_scale))
            p = pygame.font.Font(path, int(base_size * font_scale))
            sm = pygame.font.Font(path, int(small_size * font_scale))
            return f, t, s, p, sm
        elif fam == "bell_centennial":
            path = os.path.join(APP_FOLDER, "assets", "fonts", "Bell-centennial.otf")
            f = pygame.font.Font(path, int(base_size * font_scale))
            t = pygame.font.Font(path, int(title_size * font_scale))
            s = pygame.font.Font(path, int(search_size * font_scale))
            p = pygame.font.Font(path, int(base_size * font_scale))
            sm = pygame.font.Font(path, int(small_size * font_scale))
            return f, t, s, p, sm
        elif fam == "dejavu":
            try:
                f = pygame.font.SysFont("dejavusans", int(base_size * font_scale))
                t = pygame.font.SysFont("dejavusans", int(title_size * font_scale))
                s = pygame.font.SysFont("dejavusans", int(search_size * font_scale))
                p = pygame.font.SysFont("dejavusans", int(base_size * font_scale))
                sm = pygame.font.SysFont("dejavusans", int(small_size * font_scale))
            except Exception:
                f = pygame.font.SysFont("dejavu sans", int(base_size * font_scale))
                t = pygame.font.SysFont("dejavu sans", int(title_size * font_scale))
                s = pygame.font.SysFont("dejavu sans", int(search_size * font_scale))
                p = pygame.font.SysFont("dejavu sans", int(base_size * font_scale))
                sm = pygame.font.SysFont("dejavu sans", int(small_size * font_scale))
            return f, t, s, p, sm
        

    try:
        font, title_font, search_font, progress_font, small_font = load_family(family_id)
        logger.debug(f"Polices initialisées (famille={family_id}, scale={font_scale})")
    except Exception as e:
        logger.error(f"Erreur chargement famille {family_id}: {e}, fallback dejavu")
        try:
            font, title_font, search_font, progress_font, small_font = load_family("dejavu")
        except Exception as e2:
            logger.error(f"Erreur fallback dejavu: {e2}")
            font = title_font = search_font = progress_font = small_font = None


def init_footer_font():
    """Initialise uniquement la police du footer (tiny_font) en fonction de l'échelle séparée."""
    global tiny_font
    footer_font_scale = accessibility_settings.get("footer_font_scale", 1.0)
    
    # Déterminer la famille sélectionnée
    family_id = FONT_FAMILIES[current_font_family_index] if 0 <= current_font_family_index < len(FONT_FAMILIES) else "pixel"
    family_id = _resolve_font_family(family_id)
    
    footer_base_size = 20  # Taille de base pour le footer
    
    try:
        if family_id == "pixel":
            path = os.path.join(APP_FOLDER, "assets", "fonts", "Pixel-UniCode.ttf")
            tiny_font = pygame.font.Font(path, int(footer_base_size * footer_font_scale))
        elif family_id == "bell_centennial":
            path = os.path.join(APP_FOLDER, "assets", "fonts", "Bell-centennial.otf")
            tiny_font = pygame.font.Font(path, int(footer_base_size * footer_font_scale))
        elif family_id == "dejavu":
            try:
                tiny_font = pygame.font.SysFont("dejavusans", int(footer_base_size * footer_font_scale))
            except Exception:
                tiny_font = pygame.font.SysFont("dejavu sans", int(footer_base_size * footer_font_scale))
        logger.debug(f"Police footer initialisée (famille={family_id}, scale={footer_font_scale})")
    except Exception as e:
        logger.error(f"Erreur chargement police footer: {e}")
        tiny_font = None


def validate_resolution():
    """Valide la résolution de l'écran par rapport aux capacités de l'écran."""
    if pygame is None:
        return SCREEN_WIDTH, SCREEN_HEIGHT
    display_info = pygame.display.Info()
    if SCREEN_WIDTH > display_info.current_w or SCREEN_HEIGHT > display_info.current_h:
        logger.warning(f"Résolution {SCREEN_WIDTH}x{SCREEN_HEIGHT} dépasse les limites de l'écran")
        return display_info.current_w, display_info.current_h
    return SCREEN_WIDTH, SCREEN_HEIGHT
    
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import urllib.parse
import urllib.request
import os
import sys
import logging
import time
import io
import threading
import asyncio
import shutil
import tempfile
import socket
import argparse
import copy
import hashlib
import mimetypes
import queue
import signal
from datetime import datetime, timezone
from email.utils import formatdate, parsedate_to_datetime
import config
from archive_org import (
    ArchiveOrgAuthenticationError,
    authenticate_archive_org_account,
    has_archive_org_auth_cookies,
    load_archive_org_cookie,
    save_archive_org_cookie,
)
from history import load_history, save_history, clear_history, history_lock, reload_history
from language import load_language
from network import download_rom, download_from_1fichier, progress_queues, shutdown_downloads
from utils import queue_interrupted_downloads, load_sources, load_games, get_clean_display_name, format_game_size, parse_torrent_download_url, request_torrent_manifest_refresh, _resolve_platform_image_path, get_platform_image_payload
from pathlib import Path
from rgsx_settings import get_language
from config import Game

try:
    from watchdog.observers import Observer  # type: ignore
    from watchdog.events import FileSystemEventHandler  # type: ignore
    WATCHDOG_AVAILABLE = True
except ImportError:  # pragma: no cover - optional dependency
    WATCHDOG_AVAILABLE = False

# Ajouter le dossier parent au path pour imports
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Charger les traductions au démarrage du serveur
def load_translations():
    """Charge les traductions depuis le fichier de langue configuré"""
    language = get_language()  # Lit depuis rgsx_settings.json
    lang_file = os.path.join(os.path.dirname(__file__), 'languages', f'{language}.json')
    
    try:
        with open(lang_file, 'r', encoding='utf-8') as f:
            translations = json.load(f)
            logging.info(f"Traductions chargées : {language} ({len(translations)} clés)")
            return translations
    except FileNotFoundError:
        logging.warning(f"Fichier de langue non trouvé : {lang_file}, utilisation de l'anglais par défaut")
        # Fallback sur l'anglais
        fallback_file = os.path.join(os.path.dirname(__file__), 'languages', 'en.json')
        with open(fallback_file, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        logging.error(f"Erreur lors du chargement des traductions : {e}")
        return {}

# Charger les traductions globalement
TRANSLATIONS = load_translations()
load_language(get_language())

# Cache configuration
CACHE_TTL_SECONDS = 60  # seconds

cache_lock = threading.RLock()

source_cache = {
    'data': None,
    'timestamp': 0.0,
    'etag': None,
    'last_modified': None,
}

games_cache = {}

watchdog_observer = None
watchdog_started = False


class _TerminationRequested(BaseException):
    """Sort de serve_forever même au milieu d'une requête (BaseException : handle_error ne l'attrape pas)."""


def _handle_sigterm(_signum, _frame):
    raise _TerminationRequested()


def _now_utc() -> datetime:
    """Return timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def _httpdate(dt: datetime | None) -> str | None:
    """Convert datetime to an HTTP-date string."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return formatdate(dt.timestamp(), usegmt=True)


def generate_etag(payload: object) -> str:
    """Generate a stable ETag for JSON-serialisable payloads."""
    try:
        serialized = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)
    except TypeError:
        serialized = repr(payload)
    return hashlib.md5(serialized.encode('utf-8')).hexdigest()


def _ensure_datetime(value: datetime | str | None) -> datetime | None:
    """Return a timezone-aware datetime from mixed input."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        dt = parsedate_to_datetime(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (TypeError, ValueError):
        return None


def invalidate_all_caches(reason: str | None = None) -> None:
    """Drop all cached datasets."""
    with cache_lock:
        source_cache.update({'data': None, 'timestamp': 0.0, 'etag': None, 'last_modified': None})
        games_cache.clear()
    if reason and 'logger' in globals():
        logger.debug(f"Caches invalidated ({reason})")


def invalidate_games_cache(platform: str | None = None, reason: str | None = None) -> None:
    """Invalidate either a specific platform cache or all game caches."""
    with cache_lock:
        if platform is None:
            games_cache.clear()
        else:
            games_cache.pop(platform, None)
    if reason and 'logger' in globals():
        logger.debug(f"Games cache invalidated for {platform or 'ALL'} ({reason})")


def get_cached_sources() -> tuple[list[dict], str, datetime]:
    """Return cached platforms data with ETag and last modified timestamp."""
    now = time.time()
    with cache_lock:
        entry_data = source_cache['data']
        if entry_data is not None and now - source_cache['timestamp'] <= CACHE_TTL_SECONDS:
            return copy.deepcopy(entry_data), source_cache['etag'], source_cache['last_modified']

    platforms = load_sources()
    last_modified = _now_utc()
    etag = generate_etag(platforms)

    with cache_lock:
        source_cache.update({
            'data': copy.deepcopy(platforms),
            'timestamp': now,
            'etag': etag,
            'last_modified': last_modified,
        })

    return copy.deepcopy(platforms), etag, last_modified


def get_cached_games(platform: str) -> tuple[list[Game], str, datetime]:
    """Return cached games list for platform with metadata."""
    now = time.time()
    with cache_lock:
        entry = games_cache.get(platform)
        if entry and now - entry['timestamp'] <= CACHE_TTL_SECONDS:
            return copy.deepcopy(entry['data']), entry['etag'], entry['last_modified']

    games = load_games(platform)
    last_modified = _now_utc()
    etag = generate_etag(games)

    with cache_lock:
        games_cache[platform] = {
            'data': copy.deepcopy(games),
            'names': frozenset(game.name for game in games),
            'timestamp': now,
            'etag': etag,
            'last_modified': last_modified,
        }

    return copy.deepcopy(games), etag, last_modified


if WATCHDOG_AVAILABLE:

    class _CacheInvalidationHandler(FileSystemEventHandler):
        """Watchdog handler to invalidate caches when files change."""

        def on_any_event(self, event):  # type: ignore[override]
            if event.is_directory:
                return
            invalidate_all_caches(reason=f"filesystem event: {getattr(event, 'src_path', '')}")

else:

    class _CacheInvalidationHandler:  # pragma: no cover - fallback stub
        def __init__(self, *_, **__):
            pass


def start_cache_invalidation_watchdog() -> None:
    """Start filesystem watcher to keep caches in sync."""
    global watchdog_observer, watchdog_started

    if watchdog_started:
        return
    if not WATCHDOG_AVAILABLE:
        logger.info("watchdog package not available; relying on TTL cache invalidation")
        return

    observer = Observer()
    watched_paths = {
        config.ROMS_FOLDER,
        os.path.dirname(config.DB_PATH),
    }

    handler = _CacheInvalidationHandler()

    scheduled = False

    for path in watched_paths:
        if path and os.path.isdir(path):
            observer.schedule(handler, path=path, recursive=True)
            scheduled = True

    if scheduled:
        observer.daemon = True
        observer.start()
        watchdog_observer = observer
        watchdog_started = True
        logger.info("Cache invalidation watchdog started")
    else:
        logger.debug("No valid paths for cache watchdog; skipping watcher startup")

# Fonction d'aide pour obtenir une traduction
def get_translation(key, default=None):
    """Obtient une traduction depuis le dictionnaire global TRANSLATIONS"""
    if key in TRANSLATIONS:
        return TRANSLATIONS[key]
    if default is not None:
        return default
    return key

# Fonction pour normaliser les tailles de fichier
def normalize_size(size_str):
    return format_game_size(size_str) or None


# Configuration logging - Enregistrer dans rgsx_web.log
os.makedirs(config.log_dir, exist_ok=True)


# Supprimer les handlers existants pour éviter les doublons
for handler in logging.root.handlers[:]:
    logging.root.removeHandler(handler)

# Créer le handler de fichier avec mode 'a' (append) et force flush
file_handler = logging.FileHandler(config.log_file_web, mode='a', encoding='utf-8')
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

# IMPORTANT: Forcer le flush après chaque log
class FlushFileHandler(logging.FileHandler):
    def emit(self, record):
        super().emit(record)
        self.flush()

# Recréer le handler avec la classe qui flush automatiquement
file_handler = FlushFileHandler(config.log_file_web, mode='a', encoding='utf-8')
file_handler.setLevel(logging.DEBUG)
file_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

# Créer le handler console
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setLevel(logging.INFO)
console_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

# Configurer le logger racine
logging.root.setLevel(logging.DEBUG)
logging.root.addHandler(file_handler)
logging.root.addHandler(console_handler)

logger = logging.getLogger(__name__)

logger.info("=" * 60)
logger.info("RGSX Web Server - Démarrage du logging")
logger.info(f"Fichier de log: {config.log_file_web}")
logger.info(f"Répertoire de log: {config.log_dir}")
logger.info(f"Python version: {sys.version}")
logger.info(f"Plateforme: {sys.platform}")
logger.info(f"Répertoire de travail: {os.getcwd()}")
logger.info(f"Script: {__file__}")
logger.info("=" * 60)

# Force flush pour être sûr que ces logs sont écrits
for handler in logging.root.handlers:
    handler.flush()

# Test d'écriture pour vérifier que le fichier fonctionne
try:
    with open(config.log_file_web, 'a', encoding='utf-8') as test_file:
        test_file.write(f"\n{'='*60}\n")
        test_file.write(f"Test d'écriture directe - {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        test_file.write(f"{'='*60}\n")
        test_file.flush()
    logger.info("Test d'écriture dans le fichier de log réussi")
except Exception as e:
    logger.error(f"Erreur lors du test d'écriture : {e}")
    print(f"ERREUR: Impossible d'ecrire dans {config.log_file_web}: {e}", file=sys.stderr)

# Initialiser les données au démarrage
logger.info("Chargement initial des données...")
try:
    initial_sources = load_sources()  # Initialise config.games_count
    logger.info(f"{len(getattr(config, 'platforms', []))} plateformes chargées")
    
    # Initialiser filter_platforms_selection depuis les settings (pour filtrer les plateformes)
    from rgsx_settings import load_rgsx_settings
    settings = load_rgsx_settings()
    hidden = set(settings.get("hidden_platforms", [])) if isinstance(settings, dict) else set()
    
    if initial_sources is not None:
        with cache_lock:
            source_cache.update({
                'data': copy.deepcopy(initial_sources),
                'timestamp': time.time(),
                'etag': generate_etag(initial_sources),
                'last_modified': _now_utc(),
            })

    if not hasattr(config, 'filter_platforms_selection') or not config.filter_platforms_selection:
        all_platform_names = []
        for platform_entry in getattr(config, 'platforms', []):
            if isinstance(platform_entry, str):
                name = platform_entry
            elif isinstance(platform_entry, dict):
                name = platform_entry.get("platform_name", "")
            else:
                name = str(platform_entry)
            name = name.strip()
            if name:
                all_platform_names.append(name)
        all_platform_names = sorted(set(all_platform_names))
        config.filter_platforms_selection = [(name, name in hidden) for name in all_platform_names]
        logger.info(f"Filter platforms initialisé: {len(hidden)} plateformes cachées sur {len(all_platform_names)}")
    
    # Force flush
    for handler in logging.root.handlers:
        handler.flush()
except Exception as e:
    logger.error(f"Erreur lors du chargement initial: {e}")
    # Force flush
    for handler in logging.root.handlers:
        handler.flush()

# Lancer le watcher de cache si disponible
try:
    start_cache_invalidation_watchdog()
except Exception as watcher_error:  # pragma: no cover - watcher errors shouldn't crash server
    logger.warning(f"Cache watchdog startup failed: {watcher_error}")
    watchdog_started = False


_web_media_manager = None
_web_media_manager_lock = threading.Lock()
_web_game_media_queue = queue.Queue(maxsize=100)
_web_game_media_jobs = {}
_web_game_media_jobs_lock = threading.Lock()
_web_game_media_worker_thread = None


def _get_web_media_manager():
    global _web_media_manager
    with _web_media_manager_lock:
        if _web_media_manager is None:
            from media_manager import MediaManager
            _web_media_manager = MediaManager()
            _web_media_manager.open()
        return _web_media_manager


def _media_manager_payload(manager):
    import media_manager as media
    from rgsx_settings import is_screenscraper_disabled

    queue = media.load_queue()
    with manager._platforms_lock:
        platforms = [dict(group) for group in manager.platforms]
    status = None
    if manager.status:
        status = {"key": manager.status[0], "args": list(manager.status[1])}
    games, requests, capacity = manager.estimate()
    busy_elsewhere = not manager.running and media.media_job_running_elsewhere()
    return {
        "success": True,
        "running": manager.running,
        "busy_elsewhere": busy_elsewhere,
        "account_configured": manager.account_configured,
        "screenscraper_enabled": not is_screenscraper_disabled(),
        "thread_limit_ready": manager.thread_limit_ready.is_set(),
        "max_threads": manager.max_threads,
        "allowance": list(manager.allowance) if manager.allowance else None,
        "profile": manager.profile,
        "selected": sorted(manager.selected),
        "progress": dict(manager.progress),
        "pending": len(queue.get("items", [])),
        "not_found": len(queue.get("not_found", [])),
        "estimate": {"games": games, "requests": requests, "capacity": capacity},
        "media_counts_ready": manager.media_counts_ready,
        "platforms": [
            {
                "folder": group["folder"],
                "label": group["label"],
                "count": group["count"],
                "supported": bool(group.get("platform_id")),
                "scraped_count": group.get("scraped_count", 0),
                "missing_count": group.get("missing_count", group["count"]),
                "not_found_count": group.get("not_found_count", 0),
            }
            for group in platforms
        ],
        "status": status,
    }


def _resolve_game_media_target(platform_name, rom_filename):
    if not isinstance(platform_name, str) or not isinstance(rom_filename, str):
        return None
    platform_info = (getattr(config, 'platform_dict_by_name', {}) or {}).get(platform_name)
    if not isinstance(platform_info, dict):
        return None
    folder = str(platform_info.get('folder') or '')
    if not folder:
        return None

    now = time.time()
    with cache_lock:
        entry = games_cache.get(platform_name)
        if entry and now - entry['timestamp'] <= CACHE_TTL_SECONDS:
            names = entry.get('names')
            if names is None:
                names = frozenset(game.name for game in entry['data'])
                entry['names'] = names
            return (folder, rom_filename) if rom_filename in names else None

    games, _, _ = get_cached_games(platform_name)
    if not any(game.name == rom_filename for game in games):
        return None
    return folder, rom_filename


def _game_media_job_key(platform_name, folder, rom_filename, kind):
    return platform_name, folder, rom_filename, kind


def _update_game_media_job(key, status, error=None):
    with _web_game_media_jobs_lock:
        job = dict(_web_game_media_jobs.get(key, {}))
        job['status'] = status
        job['updated_at'] = time.time()
        if error:
            job['error'] = str(error)
        else:
            job.pop('error', None)
        _web_game_media_jobs[key] = job
        return dict(job)


def _game_media_payload(platform_name, rom_filename):
    target = _resolve_game_media_target(platform_name, rom_filename)
    if target is None:
        return None

    import screenscraper
    from media_manager import find_media
    from rgsx_settings import is_screenscraper_disabled

    folder, rom_filename = target
    system_id = screenscraper.get_system_id(platform_name)
    record = screenscraper.cached_game_info(rom_filename, system_id) if system_id else None
    box_path = find_media(folder, rom_filename, 'box')
    account_username, account_password = screenscraper.load_account()
    account_configured = bool(account_username and account_password)
    screenscraper_enabled = not is_screenscraper_disabled()
    game_not_found = bool(record and not record['found'])
    supported = system_id is not None

    if box_path:
        box_status = 'available'
    elif game_not_found:
        box_status = 'not_found'
    elif not supported:
        box_status = 'unsupported'
    elif record and record['cover_checked']:
        box_status = 'unavailable'
    else:
        box_status = 'missing'

    summary = str(record['summary'] or '') if record and record['found'] else ''
    if summary:
        summary_status = 'available'
    elif game_not_found:
        summary_status = 'not_found'
    elif not supported:
        summary_status = 'unsupported'
    elif record:
        summary_status = 'unavailable'
    else:
        summary_status = 'missing'

    box_key = _game_media_job_key(platform_name, folder, rom_filename, 'box')
    summary_key = _game_media_job_key(platform_name, folder, rom_filename, 'summary')
    with _web_game_media_jobs_lock:
        box_job = dict(_web_game_media_jobs[box_key]) if box_key in _web_game_media_jobs else None
        summary_job = dict(_web_game_media_jobs[summary_key]) if summary_key in _web_game_media_jobs else None

    image_query = urllib.parse.urlencode({
        'platform': platform_name,
        'game': rom_filename,
        'kind': 'box',
    })
    return {
        'success': True,
        'platform': platform_name,
        'game': rom_filename,
        'account_configured': account_configured,
        'screenscraper_enabled': screenscraper_enabled,
        'supported': supported,
        'box': {
            'status': box_status,
            'available': bool(box_path),
            'url': f'/api/game-media/image?{image_query}' if box_path else None,
            'can_download': box_status in ('missing', 'unsupported') and account_configured and screenscraper_enabled,
            'can_search': account_configured and screenscraper_enabled,
            'checked': bool(record and record['cover_checked']),
            'job': box_job,
        },
        'summary': {
            'status': summary_status,
            'available': bool(summary),
            'text': summary,
            'can_download': summary_status in ('missing', 'unsupported') and account_configured and screenscraper_enabled,
            'can_search': account_configured and screenscraper_enabled,
            'checked': record is not None,
            'job': summary_job,
        },
    }


def _game_media_catalog_payload(platform_name):
    platform_info = (getattr(config, 'platform_dict_by_name', {}) or {}).get(platform_name)
    if not isinstance(platform_info, dict) or not platform_info.get('folder'):
        return None

    games, _, _ = get_cached_games(platform_name)
    names = [game.name for game in games]
    folder = str(platform_info['folder'])

    import database
    import screenscraper
    from media_manager import local_media_names

    boxes = local_media_names(folder, names, 'box')
    system_id = screenscraper.get_system_id(platform_name)
    summaries = database.load_game_summaries(system_id, names, config.DB_PATH) if system_id else {}
    entries = {}
    for name in names:
        record = summaries.get(os.path.basename(name))
        has_box = name in boxes
        if not has_box and record is None:
            continue
        entries[name] = {
            'box2d': has_box,
            'summary': str(record['summary'] or '')[:240] if record and record['found'] else '',
            'summary_checked': record is not None,
            'summary_found': bool(record and record['found']),
        }
    return {'success': True, 'platform': platform_name, 'entries': entries}


def _enqueue_game_media_download(platform_name, folder, rom_filename, kind, force_search=False):
    global _web_game_media_worker_thread
    key = _game_media_job_key(platform_name, folder, rom_filename, kind)
    with _web_game_media_jobs_lock:
        existing = _web_game_media_jobs.get(key)
        if existing and existing.get('status') in ('queued', 'running'):
            return dict(existing)
        if _web_game_media_queue.full():
            raise queue.Full
        job = {'status': 'queued', 'updated_at': time.time()}
        _web_game_media_jobs[key] = job
        _web_game_media_queue.put_nowait((key, platform_name, folder, rom_filename, kind, force_search))
        if _web_game_media_worker_thread is None or not _web_game_media_worker_thread.is_alive():
            _web_game_media_worker_thread = threading.Thread(
                target=_run_game_media_downloads,
                daemon=True,
                name='RGSX-Web-Game-Media',
            )
            _web_game_media_worker_thread.start()
        return dict(job)


def _download_game_media_job(job):
    key, platform_name, folder, rom_filename, kind, force_search = job
    lock_handle = None
    import screenscraper
    import media_manager as media
    from rgsx_settings import is_screenscraper_disabled

    try:
        if is_screenscraper_disabled():
            raise screenscraper.ScreenScraperError('disabled', 'ScreenScraper is disabled')
        username, password = screenscraper.load_account()
        if not (username and password):
            raise screenscraper.ScreenScraperError('account_required', 'ScreenScraper account required')

        payload = _game_media_payload(platform_name, rom_filename)
        if payload is None:
            raise screenscraper.ScreenScraperError('game_not_found', 'Game is not in the local catalog')
        current = payload['box' if kind == 'box' else 'summary']
        if current['available']:
            _update_game_media_job(key, 'completed')
            return
        if not force_search and current['status'] in ('unavailable', 'not_found'):
            _update_game_media_job(key, current['status'])
            return

        while lock_handle is None:
            if is_screenscraper_disabled():
                raise screenscraper.ScreenScraperError('disabled', 'ScreenScraper is disabled')
            lock_handle = media.acquire_media_job_lock()
            if lock_handle is None:
                time.sleep(1)

        _update_game_media_job(key, 'running')
        payload = _game_media_payload(platform_name, rom_filename)
        if payload is None:
            raise screenscraper.ScreenScraperError('game_not_found', 'Game is not in the local catalog')
        current = payload['box' if kind == 'box' else 'summary']
        if current['available']:
            _update_game_media_job(key, 'completed')
            return
        if not force_search and current['status'] in ('unavailable', 'not_found'):
            _update_game_media_job(key, current['status'])
            return

        configured_id = screenscraper.get_configured_system_id(platform_name)
        system_id = screenscraper.resolve_system_id(platform_name, configured_id)
        kinds = ('box',) if kind == 'box' else ()
        result = screenscraper.fetch_game_info(
            rom_filename,
            system_id,
            origin='web game media',
            kinds=kinds,
        )
        if result is None:
            _update_game_media_job(key, 'not_found')
            return

        if kind == 'box':
            media_payload = result['media'].get('box')
            if media_payload and not media.find_media(folder, rom_filename, 'box'):
                media.save_media(folder, rom_filename, 'box', media_payload)
            status = 'completed' if media.find_media(folder, rom_filename, 'box') else 'unavailable'
        else:
            status = 'completed' if result['summary'] else 'unavailable'
        _update_game_media_job(key, status)
    except screenscraper.ScreenScraperError as exc:
        logger.warning("Web game media download failed for %s (%s): %s", rom_filename, kind, exc.kind)
        _update_game_media_job(key, 'failed', exc.kind)
    except OSError as exc:
        logger.exception("Could not save Web game media for %s (%s)", rom_filename, kind)
        _update_game_media_job(key, 'failed', 'storage')
    except Exception:
        logger.exception("Unexpected Web game media failure for %s (%s)", rom_filename, kind)
        _update_game_media_job(key, 'failed', 'media_fetch_failed')
    finally:
        if lock_handle is not None:
            lock_handle.close()


def _run_game_media_downloads():
    while True:
        job = _web_game_media_queue.get()
        try:
            _download_game_media_job(job)
        except Exception:
            logger.exception("Unexpected failure in Web game media worker")
            _update_game_media_job(job[0], 'failed', 'media_fetch_failed')
        finally:
            _web_game_media_queue.task_done()

class _ClientWriter(io.BufferedIOBase):
    """Envoie par morceaux : sendall() applique le délai à toute la réponse, ce qui couperait les clients lents."""
    
    def __init__(self, connection):
        self._connection = connection
    
    def writable(self):
        return True
    
    def write(self, data):
        view = memoryview(data)
        try:
            for start in range(0, len(view), 65536):
                self._connection.sendall(view[start:start + 65536])
        except socket.timeout:
            # Le message d'erreur qui suit ne doit pas attendre à son tour ce client arrêté
            self._connection.shutdown(socket.SHUT_RDWR)
            raise
        return len(view)


# Les routes partagent l'état de l'application : une seule à la fois. Lire le corps et envoyer la réponse se fait hors du verrou.
_routes_lock = threading.Lock()


class RGSXHandler(BaseHTTPRequestHandler):
    """Handler HTTP pour les requêtes RGSX"""
    
    # Libère le thread d'un client muet ou arrêté en route
    timeout = 10
    
    def setup(self):
        super().setup()
        self.wfile = _ClientWriter(self.connection)
    
    def _one_at_a_time(self, handle_route, body_length=0):
        # La route ne doit jamais attendre le client en tenant le verrou
        self.rfile = io.BytesIO(self.rfile.read(body_length) if body_length > 0 else b'')
        client = self.wfile
        self.wfile = io.BytesIO()
        try:
            with _routes_lock:
                handle_route()
        finally:
            response, self.wfile = self.wfile.getvalue(), client
            self.wfile.write(response)
    
    def do_GET(self):
        self._one_at_a_time(self._handle_get)
    
    def do_POST(self):
        try:
            length = int(self.headers.get('Content-Length', 0))
        except ValueError:
            length = 0
        self._one_at_a_time(self._handle_post, length)
    
    def log_message(self, format, *args):
        """Override pour logger proprement (désactivé pour réduire verbosité)"""
        pass  # Logs désactivés pour éviter la pollution des logs
    
    def _set_headers(self, content_type='application/json', status=200, etag=None, last_modified=None, extra_headers=None):
        """Définit les headers de réponse"""
        self.send_response(status)
        self.send_header('Content-type', content_type)
        self.send_header('Access-Control-Allow-Origin', '*')  # CORS pour dev
        if etag:
            self.send_header('ETag', etag)
        if last_modified:
            http_date = _httpdate(_ensure_datetime(last_modified)) if not isinstance(last_modified, str) else last_modified
            if http_date:
                self.send_header('Last-Modified', http_date)
        if extra_headers:
            for header, value in extra_headers.items():
                self.send_header(header, value)
        self.end_headers()
    
    def _send_json(self, data, status=200, etag=None, last_modified=None):
        """Envoie une réponse JSON"""
        cached_dt = _ensure_datetime(last_modified)
        client_etag = self.headers.get('If-None-Match') if etag else None
        client_ims = self.headers.get('If-Modified-Since') if cached_dt else None

        if etag and client_etag == etag:
            self._set_headers('application/json', status=304, etag=etag, last_modified=cached_dt)
            return

        if cached_dt and client_ims:
            try:
                client_dt = parsedate_to_datetime(client_ims)
                if client_dt.tzinfo is None:
                    client_dt = client_dt.replace(tzinfo=timezone.utc)
                if client_dt >= cached_dt:
                    self._set_headers('application/json', status=304, etag=etag, last_modified=cached_dt)
                    return
            except (TypeError, ValueError):
                pass

        try:
            self._set_headers('application/json', status, etag=etag, last_modified=cached_dt)
            self.wfile.write(json.dumps(data, ensure_ascii=False).encode('utf-8'))
        except (ConnectionAbortedError, BrokenPipeError) as e:
            logger.debug(f"Connexion fermée par le client pendant l'envoi JSON: {e}")
            return
    
    def _send_html(self, html, status=200, etag=None, last_modified=None):
        """Envoie une réponse HTML"""
        try:
            self._set_headers('text/html; charset=utf-8', status, etag=etag, last_modified=last_modified)
            self.wfile.write(html.encode('utf-8'))
        except (ConnectionAbortedError, BrokenPipeError) as e:
            # La connexion a été fermée par le client, ce n'est pas une erreur critique
            logger.debug(f"Connexion fermée par le client pendant l'envoi HTML: {e}")
            pass

    def _send_not_found(self):
        """Répond avec un 404 générique."""
        self._set_headers('text/plain; charset=utf-8', status=404)
        self.wfile.write(b'Not found')
    
    def _get_language_from_cookies(self):
        """Récupère la langue depuis les cookies ou retourne 'en' par défaut"""
        cookie_header = self.headers.get('Cookie', '')
        if cookie_header:
            # Parser les cookies
            cookies = {}
            for cookie in cookie_header.split(';'):
                cookie = cookie.strip()
                if '=' in cookie:
                    key, value = cookie.split('=', 1)
                    cookies[key] = value
            return cookies.get('language', 'en')
        return 'en'

    def _asset_version(self, relative_path: str) -> str:
        """Retourne un identifiant de version basé sur la date de modification du fichier statique."""
        static_root = Path(__file__).resolve().parent / 'static'
        asset_path = static_root / relative_path
        try:
            return str(int(asset_path.stat().st_mtime))
        except OSError:
            return str(int(time.time()))

    def _serve_static_file(self, path: str) -> None:
        """Servez un fichier statique avec gestion du cache HTTP."""
        if not path.startswith('/static/'):
            self._send_not_found()
            return

        relative_path = path[len('/static/'):]
        safe_relative = os.path.normpath(relative_path).replace('\\', '/')

        if safe_relative.startswith('../') or safe_relative.startswith('..') or safe_relative.startswith('/'):
            self._send_not_found()
            return

        static_root = Path(__file__).resolve().parent / 'static'
        asset_path = static_root / safe_relative

        if not asset_path.is_file():
            self._send_not_found()
            return

        mime_type, _ = mimetypes.guess_type(str(asset_path))
        if not mime_type:
            mime_type = 'application/octet-stream'

        stat_result = asset_path.stat()
        last_modified = datetime.fromtimestamp(stat_result.st_mtime, timezone.utc)
        etag = f'W/"{stat_result.st_mtime_ns}-{stat_result.st_size}"'

        cache_headers = {'Cache-Control': 'public, max-age=86400'}

        client_etag = self.headers.get('If-None-Match')
        if client_etag == etag:
            self._set_headers(mime_type, status=304, etag=etag, last_modified=last_modified, extra_headers=cache_headers)
            return

        client_ims = self.headers.get('If-Modified-Since')
        if client_ims:
            try:
                client_dt = parsedate_to_datetime(client_ims)
                if client_dt.tzinfo is None:
                    client_dt = client_dt.replace(tzinfo=timezone.utc)
                if client_dt >= last_modified:
                    self._set_headers(mime_type, status=304, etag=etag, last_modified=last_modified, extra_headers=cache_headers)
                    return
            except (TypeError, ValueError):
                pass

        data = asset_path.read_bytes()
        payload_headers = {
            'Cache-Control': 'public, max-age=86400',
            'Content-Length': str(len(data)),
        }
        self._set_headers(mime_type, status=200, etag=etag, last_modified=last_modified, extra_headers=payload_headers)
        self.wfile.write(data)

    def _serve_game_media_image(self, platform_name, rom_filename):
        target = _resolve_game_media_target(platform_name, rom_filename)
        if target is None:
            self._send_not_found()
            return

        from media_manager import find_media

        folder, rom_filename = target
        image_path = find_media(folder, rom_filename, 'box')
        if image_path is None:
            self._send_not_found()
            return

        asset_path = Path(image_path)
        try:
            stat_result = asset_path.stat()
            data = asset_path.read_bytes()
        except FileNotFoundError:
            self._send_not_found()
            return

        mime_type, _ = mimetypes.guess_type(str(asset_path))
        if not mime_type:
            mime_type = 'application/octet-stream'
        last_modified = datetime.fromtimestamp(stat_result.st_mtime, timezone.utc)
        etag = f'W/"{stat_result.st_mtime_ns}-{stat_result.st_size}"'
        cache_headers = {
            'Cache-Control': 'private, max-age=3600',
            'Content-Length': str(len(data)),
        }
        if self.headers.get('If-None-Match') == etag:
            self._set_headers(
                mime_type,
                status=304,
                etag=etag,
                last_modified=last_modified,
                extra_headers={'Cache-Control': 'private, max-age=3600'},
            )
            return
        self._set_headers(mime_type, status=200, etag=etag, last_modified=last_modified, extra_headers=cache_headers)
        self.wfile.write(data)
    
    def _handle_get(self):
        """Traite les requêtes GET"""
        # Parser l'URL
        parsed_path = urllib.parse.urlparse(self.path)
        path = parsed_path.path
        
        # Logs de requêtes désactivés pour réduire verbosité
        # print(f"[DEBUG] Requête: {path}", flush=True)
        # logger.info(f"GET {path}")
        
        try:
            if path.startswith('/static/'):
                self._serve_static_file(path)
                return

            # Route: Page d'accueil (avec ou sans paramètres pour navigation)
            if path == '/' or path == '/index.html' or path.startswith('/platform/') or path in ['/downloads', '/queue', '/history', '/settings', '/scrap']:
                self._send_html(self._get_index_html())
            
            # Route: API - Liste des plateformes
            elif path == '/api/platforms':
                platforms, _, source_last_modified = get_cached_sources()
                # Ajouter le nombre de jeux depuis config.games_count
                games_count_dict = getattr(config, 'games_count', {})

                # Filtrer les plateformes cachées selon config.filter_platforms_selection
                hidden_platforms = set()
                if hasattr(config, 'filter_platforms_selection') and config.filter_platforms_selection:
                    hidden_platforms = {name for name, is_hidden in config.filter_platforms_selection if is_hidden}

                # Ajouter aussi les plateformes sans dossier ROM (si show_unsupported_platforms = False)
                from rgsx_settings import load_rgsx_settings, get_show_unsupported_platforms
                settings = load_rgsx_settings()
                show_unsupported = get_show_unsupported_platforms(settings)
                # L'app sur l'appareil enregistre ses choix dans les settings : c'est un autre processus
                hidden_platforms.update(settings.get('hidden_platforms', []))

                if not show_unsupported:
                    # Masquer les plateformes dont le dossier ROM n'existe pas
                    for platform in platforms:
                        platform_name = platform.get('platform_name', '')
                        folder = platform.get('folder', '')
                        # Garder BIOS même sans dossier
                        if platform_name and folder and platform_name not in ["- BIOS by TMCTV -", "- BIOS"]:
                            expected_dir = os.path.join(config.ROMS_FOLDER, folder)
                            if not os.path.isdir(expected_dir):
                                hidden_platforms.add(platform_name)

                filtered_platforms = []
                for platform in platforms:
                    platform_name = platform.get('platform_name', '')
                    if platform_name in hidden_platforms:
                        continue
                    platform_copy = dict(platform)
                    platform_copy['games_count'] = games_count_dict.get(platform_name, 0)
                    filtered_platforms.append(platform_copy)

                response_payload = {
                    'success': True,
                    'count': len(filtered_platforms),
                    'platforms': filtered_platforms
                }
                response_etag = generate_etag(response_payload)

                self._send_json(response_payload, etag=response_etag, last_modified=source_last_modified)
            
            # Route: API - Recherche universelle (systèmes + jeux)
            elif path == '/api/search':
                try:
                    query_params = urllib.parse.parse_qs(parsed_path.query)
                    search_term = query_params.get('q', [''])[0].lower().strip()
                    search_words = [w for w in search_term.split() if w]
                    
                    if not search_term:
                        self._send_json({
                            'success': True,
                            'search_term': '',
                            'results': {'platforms': [], 'games': []}
                        })
                        return
                    
                    # Charger toutes les plateformes (avec cache)
                    platforms, _, source_last_modified = get_cached_sources()
                    games_count_dict = getattr(config, 'games_count', {})
                    
                    # Filtrer les plateformes cachées selon config.filter_platforms_selection
                    hidden_platforms = set()
                    if hasattr(config, 'filter_platforms_selection') and config.filter_platforms_selection:
                        hidden_platforms = {name for name, is_hidden in config.filter_platforms_selection if is_hidden}
                    
                    # Ajouter aussi les plateformes sans dossier ROM (si show_unsupported_platforms = False)
                    from rgsx_settings import load_rgsx_settings, get_show_unsupported_platforms
                    settings = load_rgsx_settings()
                    show_unsupported = get_show_unsupported_platforms(settings)
                    hidden_platforms.update(settings.get('hidden_platforms', []))
                    
                    if not show_unsupported:
                        # Masquer les plateformes dont le dossier ROM n'existe pas
                        for platform in platforms:
                            platform_name = platform.get('platform_name', '')
                            folder = platform.get('folder', '')
                            # Garder BIOS même sans dossier
                            if platform_name and folder and platform_name not in ["- BIOS by TMCTV -", "- BIOS"]:
                                expected_dir = os.path.join(config.ROMS_FOLDER, folder)
                                if not os.path.isdir(expected_dir):
                                    hidden_platforms.add(platform_name)
                    
                    matching_platforms = []
                    matching_games = []
                    latest_modified = source_last_modified
                    
                    # Rechercher dans les plateformes et leurs jeux
                    for platform in platforms:
                        platform_name = platform.get('platform_name', '')
                        
                        # Exclure les plateformes cachées
                        if platform_name in hidden_platforms:
                            continue
                        
                        platform_name_lower = platform_name.lower()
                        
                        # Vérifier si le système correspond
                        platform_matches = search_term in platform_name_lower
                        
                        if platform_matches:
                            matching_platforms.append({
                                'platform_name': platform_name,
                                'platform_display_name': platform.get('platform_display_name') or platform_name,
                                'folder': platform.get('folder', ''),
                                'platform_image': platform.get('platform_image', ''),
                                'source': platform.get('source', ''),
                                'games_count': games_count_dict.get(platform_name, 0)
                            })
                        
                        # Rechercher dans les jeux de cette plateforme
                        try:
                            games, _, games_last_modified = get_cached_games(platform_name)
                            if games_last_modified and latest_modified:
                                latest_modified = max(latest_modified, games_last_modified)
                            elif games_last_modified:
                                latest_modified = games_last_modified
                            for game in games:
                                game_name = game.name
                                game_name_lower = game_name.lower()
                                if all(word in game_name_lower for word in search_words):
                                    matching_games.append({
                                        'game_name': game_name,
                                        'platform': platform_name,
                                        'url': game.url,
                                        'size': normalize_size(game.size)
                                    })
                        except Exception as e:
                            logger.debug(f"Erreur lors de la recherche dans {platform_name}: {e}")
                            continue
                    
                    response_payload = {
                        'success': True,
                        'search_term': search_term,
                        'results': {
                            'platforms': matching_platforms,
                            'games': matching_games
                        }
                    }
                    response_etag = generate_etag(response_payload)

                    self._send_json(response_payload, etag=response_etag, last_modified=latest_modified)
                    
                except Exception as e:
                    logger.error(f"Erreur lors de la recherche: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: API - Traductions
            elif path == '/api/translations':
                # Ajouter le code de langue dans les traductions pour que JS puisse l'utiliser
                translations_with_lang = TRANSLATIONS.copy()
                translations_with_lang['_language'] = get_language()
                self._send_json({
                    'success': True,
                    'language': get_language(),
                    'translations': translations_with_lang
                })
            
            # Route: API - Liste des jeux d'une plateforme
            elif path.startswith('/api/games/'):
                platform_name = path.split('/api/games/')[-1]
                platform_name = urllib.parse.unquote(platform_name)
                
                # Récupérer la langue depuis les cookies ou utiliser 'en' par défaut
                games, _, games_last_modified = get_cached_games(platform_name)
                games_formatted = [
                    {
                        'name': g.name,
                        'url': g.url,
                        'size': normalize_size(g.size),
                        'updated_at': g.updated_at
                    }
                    for g in games
                ]
                platform_info = (getattr(config, 'platform_dict_by_name', {}) or {}).get(platform_name, {})
                
                response_payload = {
                    'success': True,
                    'platform': platform_name,
                    'platform_display_name': platform_info.get('platform_display_name') or platform_name,
                    'source': platform_info.get('source', ''),
                    'count': len(games_formatted),
                    'games': games_formatted
                }
                response_etag = generate_etag(response_payload)

                self._send_json(response_payload, etag=response_etag, last_modified=games_last_modified)

            elif path == '/api/game-media/catalog':
                query = urllib.parse.parse_qs(parsed_path.query)
                platform_name = query.get('platform', [''])[0]
                payload = _game_media_catalog_payload(platform_name)
                if payload is None:
                    self._send_json({'success': False, 'error': 'platform_not_found'}, status=404)
                else:
                    self._send_json(payload)

            elif path == '/api/game-media':
                query = urllib.parse.parse_qs(parsed_path.query)
                platform_name = query.get('platform', [''])[0]
                rom_filename = query.get('game', [''])[0]
                payload = _game_media_payload(platform_name, rom_filename)
                if payload is None:
                    self._send_json({'success': False, 'error': 'game_not_found'}, status=404)
                else:
                    self._send_json(payload)

            elif path == '/api/game-media/image':
                query = urllib.parse.parse_qs(parsed_path.query)
                if query.get('kind', ['box'])[0] != 'box':
                    self._send_not_found()
                else:
                    self._serve_game_media_image(
                        query.get('platform', [''])[0],
                        query.get('game', [''])[0],
                    )
            
            # Route: API - Progression des téléchargements (en cours seulement)
            elif path == '/api/progress':
                # Lire depuis history.json - filtrer seulement les téléchargements en cours
                history = load_history() or []
                
                print(f"\n[DEBUG PROGRESS] history.json charge avec {len(history)} entrees totales")
                
                # Filtrer les entrées avec status "Downloading", "Téléchargement", "Connecting", "Try X/Y"
                in_progress_statuses = ["Downloading", "Téléchargement", "Downloading", "Connecting", "Extracting"]
                
                downloads = {}
                for entry in history:
                    status = entry.get('status', '')
                    # Inclure aussi les status qui commencent par "Try" (ex: "Try 1/4")
                    if status in in_progress_statuses or status.startswith('Try '):
                        url = entry.get('url', '')
                        if url:
                            downloads[url] = {
                                'downloaded_size': entry.get('downloaded_size', 0),
                                'total_size': entry.get('total_size', 0),
                                'status': status,
                                'progress_percent': entry.get('progress', 0),
                                'speed': entry.get('speed', 0),
                                'seeds': entry.get('seeds', 0),
                                'connections': entry.get('connections', 0),
                                'game_name': entry.get('game_name', ''),
                                'platform': entry.get('platform', ''),
                                'timestamp': entry.get('timestamp', '')
                            }
                    else:
                        # Debug: afficher les premiers status qui ne matchent pas
                        if len(downloads) < 3:
                            print(f"  [DEBUG] Ignore - Status: '{status}', Game: {entry.get('game_name', '')[:50]}")
                
                print(f"[DEBUG PROGRESS] {len(downloads)} telechargements en cours trouves")
                if downloads:
                    for url, data in list(downloads.items())[:2]:
                        print(f"  - URL: {url[:80]}...")
                        print(f"    Status: {data.get('status')}, Progress: {data.get('progress_percent')}%")
                
                self._send_json({
                    'success': True,
                    'downloads': downloads
                })

            elif path == '/api/media/status':
                self._send_json(_media_manager_payload(_get_web_media_manager()))
            
            # Route: API - Historique (téléchargements terminés ET en queue/cours)
            elif path == '/api/history':
                # Lire depuis history.json - filtrer pour inclure en cours ET terminés
                history = load_history() or []
                
                # print(f"\n[DEBUG HISTORY] history.json chargé avec {len(history)} entrées totales")
                
                # Inclure: statuts terminés + en queue + en cours
                included_statuses = [
                    "Download_OK", "Completed", "Erreur", "Error", "error", "Canceled", "Already_Present",  # Terminés
                    "Queued", "Downloading", "Téléchargement", "Downloading", "Connecting", "Extracting", "Converting", "Seeding",  # En cours
                ]
                # Inclure aussi les statuts "Try X/Y" (tentatives)
                visible_history = [
                    entry for entry in history
                    if entry.get('status', '') in included_statuses or 
                       str(entry.get('status', '')).startswith('Try ')
                ]
                
                # print(f"[DEBUG HISTORY] {len(visible_history)} téléchargements (terminés + en queue + en cours) trouvés")
                # if visible_history:
                #     print(f"  Premier: {visible_history[0].get('game_name', '')[:50]} - Status: {visible_history[0].get('status')}")
                
                # Trier par timestamp (plus récent en premier)
                visible_history.sort(
                    key=lambda x: x.get('timestamp', ''),
                    reverse=True
                )
                
                self._send_json({
                    'success': True,
                    'count': len(visible_history),
                    'history': visible_history
                })
            
            # Route: API - Queue (lecture)
            elif path == '/api/queue':
                try:
                    queue_status = {
                        'success': True,
                        'active': config.download_active,
                        'queue': config.download_queue,
                        'queue_size': len(config.download_queue)
                    }
                    self._send_json(queue_status)
                except Exception as e:
                    logger.error(f"Erreur lors de la récupération de la queue: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: API - Settings (lecture)
            elif path == '/api/settings':
                try:
                    from rgsx_settings import load_rgsx_settings, get_auto_extract
                    from utils import check_web_service_status, check_custom_dns_status, load_api_keys
                    settings = load_rgsx_settings()
                    
                    # Ajouter les options dynamiques
                    settings['auto_extract'] = get_auto_extract()
                    
                    # Options Linux/Batocera
                    if config.OPERATING_SYSTEM == "Linux":
                        settings['web_service_at_boot'] = check_web_service_status()
                        # Custom DNS is a Batocera service; dArkOS DNS is managed by NetworkManager.
                        if config.IS_DARKOS:
                            settings.pop('custom_dns_at_boot', None)
                        else:
                            settings['custom_dns_at_boot'] = check_custom_dns_status()
                    
                    # API Keys (filtrer la clé 'reloaded' qui n'est pas utile pour l'UI)
                    api_keys_data = load_api_keys()
                    settings['api_keys'] = {
                        '1fichier': api_keys_data.get('1fichier', ''),
                        'alldebrid': api_keys_data.get('alldebrid', ''),
                        'debridlink': api_keys_data.get('debridlink', ''),
                        'realdebrid': api_keys_data.get('realdebrid', ''),
                        'premiumize': api_keys_data.get('premiumize', ''),
                        'torbox': api_keys_data.get('torbox', '')
                    }

                    # ScreenScraper account: the password is never sent to the browser, only whether it is set
                    from screenscraper import load_account
                    ss_username, ss_password = load_account()
                    settings['screenscraper'] = {'username': ss_username, 'has_password': bool(ss_password)}

                    settings['archive_org'] = {
                        'cookie_configured': has_archive_org_auth_cookies(load_archive_org_cookie())
                    }
                    
                    self._send_json({
                        'success': True,
                        'settings': settings,
                        'system_info': {
                            'system': config.OPERATING_SYSTEM,
                            'roms_folder': config.ROMS_FOLDER,
                            'platforms_count': len(config.platforms) if hasattr(config, 'platforms') else 0
                        }
                    })
                except Exception as e:
                    logger.error(f"Erreur lors de la lecture des settings: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: API - System Info (informations système Batocera)
            elif path == '/api/system_info':
                try:
                    # Rafraîchir les informations système avant de les renvoyer
                    config.get_batocera_system_info()
                    
                    self._send_json({
                        'success': True,
                        'system_info': config.SYSTEM_INFO
                    })
                except Exception as e:
                    logger.error(f"Erreur lors de la récupération des infos système: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: API - Update games list (clear cache)
            elif path == '/api/update-cache':
                try:
                    invalidate_all_caches(reason='SQLite catalog refresh')
                    request_torrent_manifest_refresh()
                    refreshed_sources = load_sources(allow_torrent_manifest_fetch=True)
                    with cache_lock:
                        source_cache.update({
                            'data': copy.deepcopy(refreshed_sources),
                            'timestamp': time.time(),
                            'etag': generate_etag(refreshed_sources),
                            'last_modified': _now_utc(),
                        })
                    platforms_count = len(getattr(config, 'platforms', []))
                    logger.info(f"SQLite catalog refreshed: {platforms_count} platforms loaded")
                    deleted = [f'loaded: {platforms_count} platforms from SQLite']
                    
                    if deleted:
                        self._send_json({
                            'success': True,
                            'message': 'Cache cleared and data reloaded successfully.',
                            'deleted': deleted
                        })
                    else:
                        self._send_json({
                            'success': True,
                            'message': 'No cache found.',
                            'deleted': []
                        })
                
                except Exception as e:
                    logger.error(f"❌ Erreur lors du nettoyage du cache: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Images des plateformes
            elif path.startswith('/api/image/'):
                platform_name = path.split('/api/image/')[-1]
                platform_name = urllib.parse.unquote(platform_name)
                self._serve_platform_image(platform_name)
            
            # Route: Favicon
            elif path == '/api/favicon':
                self._serve_favicon()
            
            # Route: Browse directories
            elif path == '/api/browse-directories':
                parsed_qs = urllib.parse.parse_qs(parsed_path.query)
                current_path = parsed_qs.get('path', [''])[0]
                self._list_directories(current_path)
            
            # Route inconnue
            else:
                self._send_json({
                    'success': False,
                    'error': 'Route non trouvée',
                    'path': path
                }, status=404)
        
        except Exception as e:
            print(f"[ERROR] Exception: {e}", flush=True)  # DEBUG
            logger.error(f"Erreur lors du traitement de {path}: {e}", exc_info=True)
            try:
                self._send_json({
                    'success': False,
                    'error': str(e)
                }, status=500)
            except:
                pass  # Éviter le crash si la réponse échoue
    
    def _process_queued_download(self, queue_item):
        """Traite un élément de la queue de téléchargement"""
        game_url = queue_item['url']
        platform = queue_item['platform']
        game_name = queue_item['game_name']
        is_zip_non_supported = queue_item['is_zip_non_supported']
        is_1fichier = queue_item['is_1fichier']
        task_id = queue_item['task_id']
        
        config.active_download_count = getattr(config, 'active_download_count', 0) + 1
        config.download_active = True
        
        # Mettre à jour l'historique: queued -> Downloading
        with history_lock:
            reload_history(progress_queues)
            for entry in config.history:
                if entry.get('task_id') == task_id and entry.get('status') == 'Queued':
                    entry['status'] = 'Downloading'
                    entry['message'] = get_translation('download_in_progress')
                    save_history(config.history)
                    logger.info(f"📋 Statut mis à jour de 'queued' à 'Downloading' pour {game_name} (task_id={task_id})")
                    break
        
        if is_1fichier:
            download_func = download_from_1fichier
            logger.info(f"🔗 Queue: download_from_1fichier() pour {game_name}, extraction={is_zip_non_supported}")
        else:
            download_func = download_rom
            logger.info(f"📦 Queue: Téléchargement {game_name}, extraction={is_zip_non_supported}")
        
        def run_download():
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    download_func(game_url, platform, game_name, is_zip_non_supported, task_id)
                )
            finally:
                loop.close()
                # Après le téléchargement, traiter la queue selon les slots disponibles.
                config.download_active = getattr(config, 'active_download_count', 0) > 0
                max_dl = getattr(config, 'max_simultaneous_downloads', 5)
                active_now = getattr(config, 'active_download_count', 0)
                if active_now < max_dl and config.download_queue:
                    next_item = config.download_queue.pop(0)
                    logger.info(f"📋 Traitement du prochain élément de la queue: {next_item['game_name']}")
                    # Relancer de manière asynchrone
                    threading.Thread(target=lambda: self._process_queued_download(next_item), daemon=True).start()
        
        thread = threading.Thread(target=run_download, daemon=True)
        thread.start()
    
    def _handle_post(self):
        """Traite les requêtes POST"""
        parsed_path = urllib.parse.urlparse(self.path)
        path = parsed_path.path
        
        print(f"[DEBUG] POST Requête: {path}", flush=True)
        logger.info(f"POST {path}")
        
        try:
            # Lire le corps de la requête
            content_length = int(self.headers.get('Content-Length', 0))
            post_data = self.rfile.read(content_length)
            data = json.loads(post_data.decode('utf-8')) if content_length > 0 else {}

            if path in ('/api/archive-org/login', '/api/archive-org/cookie'):
                if not isinstance(data, dict):
                    self._send_json({'success': False, 'error': get_translation('web_archive_org_cookie_invalid')}, status=400)
                    return

                if path == '/api/archive-org/login':
                    email = data.get('email')
                    password = data.get('password')
                    if not isinstance(email, str) or not isinstance(password, str) or not email.strip() or not password:
                        self._send_json({
                            'success': False,
                            'error': get_translation('archive_org_account_required'),
                        }, status=400)
                        return
                    if getattr(config, 'archive_org_auth_in_progress', False):
                        self._send_json({
                            'success': False,
                            'error': get_translation('archive_org_login_pending'),
                        }, status=409)
                        return

                    config.archive_org_auth_in_progress = True
                    try:
                        authenticate_archive_org_account(email, password)
                    except ArchiveOrgAuthenticationError as exc:
                        logger.warning("Archive.org web authentication failed (%s)", exc.kind)
                        message_keys = {
                            'missing_credentials': 'archive_org_account_required',
                            'invalid_credentials': 'archive_org_login_failed',
                            'authentication_rejected': 'archive_org_login_failed',
                            'network': 'archive_org_network_error',
                            'invalid_response': 'archive_org_response_error',
                            'storage': 'archive_org_storage_error',
                        }
                        status = 401 if exc.kind in ('invalid_credentials', 'authentication_rejected') else 502
                        if exc.kind == 'storage':
                            status = 500
                        self._send_json({
                            'success': False,
                            'error': get_translation(message_keys.get(exc.kind, 'archive_org_login_failed')),
                        }, status=status)
                    else:
                        self._send_json({
                            'success': True,
                            'message': get_translation('archive_org_login_success'),
                            'archive_org': {'cookie_configured': True},
                        })
                    finally:
                        config.archive_org_auth_in_progress = False
                    return

                cookie = data.get('cookie')
                if not isinstance(cookie, str) or not has_archive_org_auth_cookies(cookie):
                    self._send_json({
                        'success': False,
                        'error': get_translation('web_archive_org_cookie_invalid'),
                    }, status=400)
                    return
                try:
                    save_archive_org_cookie(cookie)
                except OSError as exc:
                    logger.error("Could not save Archive.org cookie from web settings (%s)", type(exc).__name__)
                    self._send_json({
                        'success': False,
                        'error': get_translation('archive_org_storage_error'),
                    }, status=500)
                    return
                except ValueError:
                    self._send_json({
                        'success': False,
                        'error': get_translation('web_archive_org_cookie_invalid'),
                    }, status=400)
                    return
                self._send_json({
                    'success': True,
                    'message': get_translation('web_archive_org_cookie_saved'),
                    'archive_org': {'cookie_configured': True},
                })
                return

            if path == '/api/game-media/download':
                if not isinstance(data, dict):
                    self._send_json({'success': False, 'error': 'invalid_game'}, status=400)
                    return
                platform_name = data.get('platform')
                rom_filename = data.get('game')
                kind = data.get('kind')
                force_search = data.get('force_search', False)
                if not all(isinstance(value, str) and value for value in (platform_name, rom_filename)):
                    self._send_json({'success': False, 'error': 'invalid_game'}, status=400)
                    return
                if kind not in ('box', 'summary'):
                    self._send_json({'success': False, 'error': 'invalid_media_kind'}, status=400)
                    return
                if not isinstance(force_search, bool):
                    self._send_json({'success': False, 'error': 'invalid_force_search'}, status=400)
                    return
                target = _resolve_game_media_target(platform_name, rom_filename)
                if target is None:
                    self._send_json({'success': False, 'error': 'game_not_found'}, status=404)
                    return

                payload = _game_media_payload(platform_name, rom_filename)
                media_state = payload[kind]
                if media_state['available']:
                    self._send_json({'success': True, 'status': 'completed'})
                    return
                if not payload['screenscraper_enabled']:
                    self._send_json({'success': False, 'error': 'media_scraper_disabled'}, status=403)
                    return
                if not payload['account_configured']:
                    self._send_json({'success': False, 'error': 'media_account_required'}, status=400)
                    return
                if not force_search and media_state['status'] not in ('missing', 'unsupported'):
                    self._send_json({'success': False, 'error': 'media_unavailable'}, status=409)
                    return

                try:
                    job = _enqueue_game_media_download(
                        platform_name,
                        target[0],
                        rom_filename,
                        kind,
                        force_search=force_search,
                    )
                except queue.Full:
                    self._send_json({'success': False, 'error': 'media_queue_full'}, status=429)
                    return
                self._send_json({'success': True, 'job': job}, status=202)
                return

            if path == '/api/media/toggle':
                import media_manager as media
                from rgsx_settings import set_screenscraper_disabled
                manager = _get_web_media_manager()
                enabled = data.get('enabled')
                if not isinstance(enabled, bool):
                    self._send_json({'success': False, 'error': 'invalid_enabled_option'}, status=400)
                    return
                if not enabled and (manager.running or media.media_job_running_elsewhere()):
                    self._send_json({'success': False, 'error': 'media_job_busy'}, status=409)
                    return
                disabled = set_screenscraper_disabled(not enabled)
                self._send_json({'success': True, 'screenscraper_enabled': not disabled})
                return

            if path == '/api/media/start':
                import media_manager as media
                from rgsx_settings import is_screenscraper_disabled
                manager = _get_web_media_manager()
                profile = data.get('profile', 'default')
                folders = data.get('folders', [])
                resume = data.get('resume', False)
                if not isinstance(profile, str) or profile not in media.PROFILES:
                    self._send_json({'success': False, 'error': 'invalid_profile'}, status=400)
                    return
                if not isinstance(folders, list) or any(not isinstance(folder, str) for folder in folders):
                    self._send_json({'success': False, 'error': 'invalid_platform_selection'}, status=400)
                    return
                if not isinstance(resume, bool):
                    self._send_json({'success': False, 'error': 'invalid_resume_option'}, status=400)
                    return
                if manager.running:
                    self._send_json({'success': False, 'error': 'media_job_busy'}, status=409)
                    return
                if is_screenscraper_disabled():
                    self._send_json({'success': False, 'error': 'media_scraper_disabled'}, status=403)
                    return
                if media.media_job_running_elsewhere():
                    self._send_json({'success': False, 'error': 'media_job_busy'}, status=409)
                    return
                if manager.thread_limit_ready.is_set():
                    manager.open()
                if not manager.account_configured:
                    self._send_json({'success': False, 'error': 'media_account_required'}, status=400)
                    return
                if resume:
                    if not manager.pending:
                        self._send_json({'success': False, 'error': 'media_queue_empty'}, status=400)
                        return
                else:
                    supported = {
                        group['folder']
                        for group in manager.platforms
                        if group.get('platform_id')
                    }
                    selected = set(folders)
                    if not selected or not selected <= supported:
                        self._send_json({'success': False, 'error': 'invalid_platform_selection'}, status=400)
                        return
                    manager.selected = selected
                    manager.profile = profile
                manager.start(resume=resume)
                self._send_json(_media_manager_payload(manager), status=202)
                return

            if path == '/api/media/cancel':
                import media_manager as media
                manager = _get_web_media_manager()
                if not manager.running and media.media_job_running_elsewhere():
                    self._send_json({'success': False, 'error': 'media_job_busy'}, status=409)
                    return
                if not manager.running:
                    self._send_json({'success': False, 'error': 'media_job_not_running'}, status=409)
                    return
                manager.cancel()
                self._send_json(_media_manager_payload(manager), status=202)
                return
            
            # Route: Lancer un téléchargement
            if path == '/api/download':
                platform = data.get('platform')
                game_index = data.get('game_index')
                game_name_param = data.get('game_name')  # Nouveau: chercher par nom
                mode = data.get('mode', 'now')  # 'now' ou 'queue'
                
                if not platform or (game_index is None and not game_name_param):
                    self._send_json({
                        'success': False,
                        'error': 'Paramètres manquants: platform et (game_index ou game_name) requis'
                    }, status=400)
                    return
                
                # Charger les jeux de la plateforme (cache)
                games, _, _ = get_cached_games(platform)
                
                # Si game_name est fourni, chercher l'index correspondant
                # La liste peut avoir changé d'ordre depuis l'affichage de la page, et deux lignes peuvent porter le même nom
                if game_name_param:
                    game_index = None
                    for idx, game in enumerate(games):
                        current_game_name = game.name
                        if current_game_name == game_name_param and data.get('game_url', game.url) == game.url:
                            game_index = idx
                            break
                    
                    if game_index is None:
                        self._send_json({
                            'success': False,
                            'error': f'Jeu non trouvé: {game_name_param}'
                        }, status=400)
                        return
                
                # Vérifier que game_index est valide (après recherche ou direct)
                if game_index is None or game_index < 0 or game_index >= len(games):
                    self._send_json({
                        'success': False,
                        'error': f'Index de jeu invalide: {game_index}'
                    }, status=400)
                    return
                
                game = games[game_index]
                game_name = game.name
                game_url = game.url
                
                if not game_url:
                    torrent_message = TRANSLATIONS.get('popup_torrent_in_maintenance', 'torrent in maintence')
                    self._send_json({
                        'success': False,
                        'error': torrent_message
                    }, status=400)
                    return

                # Suppression du blocage torrent : on laisse passer les URLs rgsx+torrent
                
                # Vérifier l'extension et déterminer si extraction nécessaire
                from utils import check_extension_before_download
                check_result = check_extension_before_download(game_url, platform, game_name)
                
                if not check_result:
                    self._send_json({
                        'success': False,
                        'error': 'Extension non supportée ou erreur de vérification'
                    }, status=400)
                    return
                
                # check_result est un tuple: (url, platform, game_name, is_zip_non_supported)
                is_zip_non_supported = check_result[3] if len(check_result) > 3 else False
                
                # Détecter si c'est un lien 1fichier et utiliser la fonction appropriée
                is_1fichier = "1fichier.com" in game_url
                
                task_id = f"web_{int(time.time() * 1000)}"
                
                # save_history réécrit toute la table depuis cette liste : ce processus ne l'a jamais chargée
                # au démarrage, et l'app peut y avoir ajouté des lignes depuis.
                reload_history(progress_queues)
                
                # Déterminer si on doit ajouter à la queue selon le mode et les slots disponibles.
                max_dl = getattr(config, 'max_simultaneous_downloads', 5)
                active_count = getattr(config, 'active_download_count', 0)
                queue_full = active_count >= max_dl
                should_queue = (mode == 'queue' and config.download_active) or queue_full
                
                if mode == 'now':
                    # mode='now' lance immédiatement uniquement si un slot est disponible.
                    if queue_full:
                        queue_item = {
                            'url': game_url,
                            'platform': platform,
                            'game_name': game_name,
                            'is_zip_non_supported': is_zip_non_supported,
                            'is_1fichier': is_1fichier,
                            'task_id': task_id,
                            'status': 'Queued'
                        }
                        config.download_queue.append(queue_item)
                        import datetime
                        queue_history_entry = {
                            'platform': platform,
                            'game_name': game_name,
                            'display_name': get_clean_display_name(game_name, platform),
                            'status': 'Queued',
                            'url': game_url,
                            'progress': 0,
                            'message': get_translation('download_queued'),
                            'timestamp': datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            'downloaded_size': 0,
                            'total_size': 0,
                            'task_id': task_id
                        }
                        with history_lock:
                            config.history.append(queue_history_entry)
                            save_history(config.history)
                        self._send_json({
                            'success': True,
                            'message': f"{game_name} ajouté à la file d'attente",
                            'task_id': task_id,
                            'game_name': game_name,
                            'platform': platform,
                            'queued': True,
                            'queue_position': len(config.download_queue)
                        })
                        return

                    logger.info(f"⚡ Téléchargement immédiat lancé en parallèle (mode=now): {game_name}")
                    
                    if is_1fichier:
                        download_func = download_from_1fichier
                        logger.info(f"🔗 Détection 1fichier, utilisation de download_from_1fichier() pour {game_name}, extraction={is_zip_non_supported}")
                    else:
                        download_func = download_rom
                        logger.info(f"📦 Téléchargement {game_name}, extraction={is_zip_non_supported}")
                    
                    def run_download_now():
                        loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(loop)
                        try:
                            loop.run_until_complete(
                                download_func(game_url, platform, game_name, is_zip_non_supported, task_id)
                            )
                        finally:
                            loop.close()
                            config.download_active = getattr(config, 'active_download_count', 0) > 0
                            max_dl_now = getattr(config, 'max_simultaneous_downloads', 5)
                            active_now = getattr(config, 'active_download_count', 0)
                            if active_now < max_dl_now and config.download_queue:
                                next_item = config.download_queue.pop(0)
                                threading.Thread(target=lambda: self._process_queued_download(next_item), daemon=True).start()

                    config.active_download_count = getattr(config, 'active_download_count', 0) + 1
                    config.download_active = True
                    
                    thread = threading.Thread(target=run_download_now, daemon=True)
                    thread.start()
                    
                    self._send_json({
                        'success': True,
                        'message': f'Téléchargement de {game_name} lancé',
                        'task_id': task_id,
                        'game_name': game_name,
                        'platform': platform,
                        'is_1fichier': is_1fichier
                    })
                    
                elif should_queue:
                    # mode='queue' ET un téléchargement est actif -> ajouter à la queue
                    queue_item = {
                        'url': game_url,
                        'platform': platform,
                        'game_name': game_name,
                        'is_zip_non_supported': is_zip_non_supported,
                        'is_1fichier': is_1fichier,
                        'task_id': task_id,
                        'status': 'Queued'
                    }
                    config.download_queue.append(queue_item)
                    
                    # Ajouter une entrée à l'historique avec status "queued"
                    import datetime
                    queue_history_entry = {
                        'platform': platform,
                        'game_name': game_name,
                        'display_name': get_clean_display_name(game_name, platform),
                        'status': 'Queued',
                        'url': game_url,
                        'progress': 0,
                        'message': get_translation('download_queued'),
                        'timestamp': datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        'downloaded_size': 0,
                        'total_size': 0,
                        'task_id': task_id
                    }
                    # Sauvegarder l'historique
                    with history_lock:
                        config.history.append(queue_history_entry)
                        save_history(config.history)
                    
                    logger.info(f"📋 {game_name} ajouté à la file d'attente (mode=queue, active={active_count}/{max_dl})")
                    
                    self._send_json({
                        'success': True,
                        'message': f'{game_name} ajouté à la file d\'attente',
                        'task_id': task_id,
                        'game_name': game_name,
                        'platform': platform,
                        'queued': True,
                        'queue_position': len(config.download_queue)
                    })
                else:
                    # mode='queue' MAIS pas de téléchargement actif -> lancer immédiatement (premier élément)
                    config.active_download_count = getattr(config, 'active_download_count', 0) + 1
                    config.download_active = True
                    logger.info(f"🚀 Lancement du premier élément de la queue: {game_name}")
                    
                    # Ajouter une entrée à l'historique avec status "Downloading"
                    # (pas "queued" car on lance immédiatement)
                    import datetime
                    download_history_entry = {
                        'platform': platform,
                        'game_name': game_name,
                        'display_name': get_clean_display_name(game_name, platform),
                        'status': 'Downloading',
                        'url': game_url,
                        'progress': 0,
                        'message': get_translation('download_in_progress'),
                        'timestamp': datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        'downloaded_size': 0,
                        'total_size': 0,
                        'task_id': task_id
                    }
                    with history_lock:
                        config.history.append(download_history_entry)
                        save_history(config.history)
                    
                    if is_1fichier:
                        download_func = download_from_1fichier
                        logger.info(f"🔗 Détection 1fichier, utilisation de download_from_1fichier() pour {game_name}, extraction={is_zip_non_supported}")
                    else:
                        download_func = download_rom
                        logger.info(f"📦 Téléchargement {game_name}, extraction={is_zip_non_supported}")
                    
                    def run_download_queue():
                        loop = asyncio.new_event_loop()
                        asyncio.set_event_loop(loop)
                        try:
                            loop.run_until_complete(
                                download_func(game_url, platform, game_name, is_zip_non_supported, task_id)
                            )
                        finally:
                            loop.close()
                            # Mode queue: traiter le suivant uniquement si un slot est libre.
                            config.download_active = getattr(config, 'active_download_count', 0) > 0
                            max_dl_queue = getattr(config, 'max_simultaneous_downloads', 5)
                            active_now = getattr(config, 'active_download_count', 0)
                            if active_now < max_dl_queue and config.download_queue:
                                next_item = config.download_queue.pop(0)
                                logger.info(f"📋 Traitement du prochain élément de la queue: {next_item['game_name']}")
                                # Relancer de manière asynchrone
                                threading.Thread(target=lambda: self._process_queued_download(next_item), daemon=True).start()
                    
                    thread = threading.Thread(target=run_download_queue, daemon=True)
                    thread.start()
                    
                    self._send_json({
                        'success': True,
                        'message': f'Téléchargement de {game_name} lancé',
                        'task_id': task_id,
                        'game_name': game_name,
                        'platform': platform,
                        'is_1fichier': is_1fichier
                    })
            
            # Route: Annuler un téléchargement
            elif path == '/api/cancel':
                url = data.get('url')
                
                if not url:
                    self._send_json({
                        'success': False,
                        'error': 'Paramètre manquant: url requis'
                    }, status=400)
                    return
                
                try:
                    from network import request_cancel, cancel_events
                    
                    # Trouver le task_id correspondant à l'URL dans l'historique
                    history = load_history() or []
                    task_id = None
                    cancel_success = False
                    refusal = 'web_cancel_not_running'
                    
                    for entry in history:
                        if entry.get('url') == url and entry.get('status') in ['Downloading', 'Téléchargement', 'Downloading', 'Connecting', 'Extracting']:
                            row_task_id = entry.get('task_id')
                            running_here = row_task_id in cancel_events
                            # L'app de l'appareil est un autre processus : ses cancel_events ne sont pas accessibles d'ici.
                            # Sous dArkOS, le service web est headless mais l'app peut tourner à côté
                            if not running_here and (not config.HEADLESS or config.IS_DARKOS) and not str(row_task_id).startswith('web_'):
                                refusal = 'web_cancel_on_device'
                            # L'extraction ne s'interrompt pas : le jeu finirait installé sous le statut "Canceled"
                            elif running_here and entry.get('status') == 'Extracting':
                                refusal = 'web_cancel_unpacking'
                            else:
                                refusal = None
                                # Mettre à jour le statut dans l'historique
                                entry['status'] = 'Canceled'
                                entry['progress'] = 0
                                entry['message'] = get_translation('web_download_canceled')
                                
                                # Récupérer le task_id depuis l'entrée (il a été sauvegardé lors du démarrage du téléchargement)
                                task_id = row_task_id
                            break
                    
                    if refusal:
                        logger.warning(f"Annulation refusée pour {url}: {refusal}")
                        self._send_json({
                            'success': False,
                            'error': get_translation(refusal)
                        }, status=409)
                        return
                    
                    if task_id:
                        # Le thread écrit son statut final depuis config.history : sans ceci, "Canceled" devient "Erreur"
                        for live_entry in config.history:
                            if live_entry.get('task_id') == task_id:
                                live_entry.update(status='Canceled', progress=0, message=get_translation('web_download_canceled'))
                        
                        # Tenter d'annuler le téléchargement
                        cancel_success = request_cancel(task_id)
                        logger.info(f"Annulation demandée pour task_id={task_id}, success={cancel_success}")
                    else:
                        logger.warning(f"Impossible de trouver task_id pour l'URL: {url}")
                    
                    # Sauvegarder l'historique modifié
                    save_history(history)
                    
                    # Réinitialiser le flag de téléchargement actif et lancer le prochain
                    config.download_active = getattr(config, 'active_download_count', 0) > 0
                    # Le thread annulé ou un autre encore en cours lance lui-même le suivant en se terminant
                    if config.download_queue and not cancel_success and not config.download_active:
                        next_item = config.download_queue.pop(0)
                        logger.info(f"📋 Traitement du prochain élément de la queue après annulation: {next_item['game_name']}")
                        # Relancer de manière asynchrone
                        # Créer une référence à self pour utiliser dans la lambda
                        handler = self
                        threading.Thread(target=lambda: handler._process_queued_download(next_item), daemon=True).start()
                    
                    self._send_json({
                        'success': True,
                        'message': 'Téléchargement annulé',
                        'url': url,
                        'task_id': task_id
                    })
                    
                except Exception as e:
                    logger.error(f"Erreur lors de l\\'annulation du téléchargement: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Obtenir l'état de la queue
            elif path == '/api/queue':
                try:
                    queue_status = {
                        'success': True,
                        'active': config.download_active,
                        'queue': config.download_queue,
                        'queue_size': len(config.download_queue)
                    }
                    self._send_json(queue_status)
                except Exception as e:
                    logger.error(f"Erreur lors de la récupération de la queue: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Vider la queue (sauf le premier élément en cours)
            elif path == '/api/queue/clear':
                try:
                    cleared_count = len(config.download_queue)
                    config.download_queue.clear()
                    
                    # Mettre à jour l'historique pour annuler les téléchargements en statut "Queued"
                    # Le téléchargement en cours réécrit config.history en se terminant
                    with history_lock:
                        reload_history(progress_queues)
                        history = config.history
                        for entry in history:
                            if entry.get("status") == "Queued":
                                entry["status"] = "Canceled"
                                entry["message"] = get_translation('download_canceled')
                                logger.info(f"Téléchargement en attente annulé : {entry.get('game_name', '?')}")
                        save_history(history)
                    
                    logger.info(f"📋 Queue vidée ({cleared_count} éléments supprimés)")
                    self._send_json({
                        'success': True,
                        'message': f'{cleared_count} éléments supprimés de la queue',
                        'cleared_count': cleared_count
                    })
                except Exception as e:
                    logger.error(f"Erreur lors du nettoyage de la queue: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Supprimer un élément de la queue
            elif path == '/api/queue/remove':
                try:
                    task_id = data.get('task_id')
                    if not task_id:
                        self._send_json({
                            'success': False,
                            'error': 'Paramètre manquant: task_id requis'
                        }, status=400)
                        return
                    
                    # Chercher et supprimer l'élément
                    found = False
                    for idx, item in enumerate(config.download_queue):
                        if item.get('task_id') == task_id:
                            removed_item = config.download_queue.pop(idx)
                            logger.info(f"📋 {removed_item['game_name']} supprimé de la queue")
                            found = True
                            
                            # Mettre à jour l'historique pour cet élément
                            # Le téléchargement en cours réécrit config.history en se terminant
                            with history_lock:
                                reload_history(progress_queues)
                                history = config.history
                                for entry in history:
                                    if entry.get('task_id') == task_id and entry.get('status') == 'Queued':
                                        entry['status'] = 'Canceled'
                                        entry['message'] = get_translation('download_canceled')
                                        logger.info(f"Téléchargement en attente annulé dans l'historique : {entry.get('game_name', '?')}")
                                        break
                                save_history(history)
                            break
                    
                    if found:
                        self._send_json({
                            'success': True,
                            'message': f'Élément supprimé de la queue',
                            'task_id': task_id
                        })
                    else:
                        self._send_json({
                            'success': False,
                            'error': f'Élément non trouvé: {task_id}'
                        }, status=404)
                except Exception as e:
                    logger.error(f"Erreur lors de la suppression d'un élément de la queue: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Sauvegarder les settings
            elif path == '/api/settings':
                try:
                    from rgsx_settings import load_rgsx_settings, save_rgsx_settings, set_auto_extract
                    from utils import toggle_web_service_at_boot, toggle_custom_dns_at_boot, save_api_keys
                    
                    settings = data.get('settings')
                    if not settings:
                        self._send_json({
                            'success': False,
                            'error': 'Paramètre "settings" manquant'
                        }, status=400)
                        return
                    
                    # Gérer auto_extract séparément
                    if 'auto_extract' in settings:
                        set_auto_extract(settings['auto_extract'])
                        del settings['auto_extract']  # Ne pas sauvegarder dans le fichier principal
                    
                    # Gérer web_service_at_boot (Linux only)
                    if 'web_service_at_boot' in settings:
                        if config.OPERATING_SYSTEM == "Linux":
                            try:
                                toggle_web_service_at_boot(settings['web_service_at_boot'])
                            except Exception as e:
                                logger.error(f"Erreur toggle web service: {e}")
                        del settings['web_service_at_boot']
                    
                    # Gérer custom_dns_at_boot (Linux only)
                    if 'custom_dns_at_boot' in settings:
                        if config.OPERATING_SYSTEM == "Linux" and not config.IS_DARKOS:
                            try:
                                toggle_custom_dns_at_boot(settings['custom_dns_at_boot'])
                            except Exception as e:
                                logger.error(f"Erreur toggle custom DNS: {e}")
                        del settings['custom_dns_at_boot']
                    
                    # Gérer API keys séparément
                    failed_api_keys = []
                    if 'api_keys' in settings:
                        try:
                            failed_api_keys = save_api_keys(settings['api_keys'])
                        except Exception as e:
                            logger.error(f"Erreur sauvegarde API keys: {e}")
                            failed_api_keys = list(settings['api_keys'])
                        del settings['api_keys']

                    # ScreenScraper account: stored in its own file; an empty password keeps the saved one,
                    # an empty username removes the account. A changed account is checked against the API.
                    ss_check = None
                    if 'screenscraper' in settings:
                        try:
                            import screenscraper
                            previous = screenscraper.load_account()
                            ss_data = settings['screenscraper'] or {}
                            ss_username = str(ss_data.get('username') or '').strip()
                            ss_password = (str(ss_data.get('password') or '').strip() or previous[1]) if ss_username else ''
                            if (ss_username, ss_password) != previous:
                                screenscraper.save_account(ss_username, ss_password)
                                if ss_username and ss_password:
                                    try:
                                        remaining, max_per_day = screenscraper.get_user_info() or ('?', '?')
                                        ss_check = {'status': 'ok', 'remaining': remaining, 'max_per_day': max_per_day}
                                    except screenscraper.ScreenScraperError as e:
                                        logger.warning(f"ScreenScraper login check failed: {e.kind} ({e})")
                                        ss_check = {'status': e.kind}
                        except Exception as e:
                            logger.error(f"Erreur sauvegarde compte ScreenScraper: {e}")
                            ss_check = {'status': 'save_error'}
                        del settings['screenscraper']
                    
                    # La page n'envoie que ses champs : le reste du fichier (plateformes masquées, dossiers
                    # personnalisés, limite de téléchargements...) doit survivre à la sauvegarde.
                    current_settings = load_rgsx_settings()
                    for key, value in settings.items():
                        if isinstance(value, dict) and isinstance(current_settings.get(key), dict):
                            current_settings[key].update(value)
                        else:
                            current_settings[key] = value
                    if not save_rgsx_settings(current_settings):
                        self._send_json({
                            'success': False,
                            'error': get_translation('web_settings_not_saved')
                        }, status=500)
                        return
                    
                    if failed_api_keys:
                        self._send_json({
                            'success': False,
                            'error': get_translation('web_api_keys_not_saved').format(', '.join(failed_api_keys))
                        }, status=500)
                        return
                    
                    self._send_json({
                        'success': True,
                        'message': 'Paramètres sauvegardés avec succès',
                        'screenscraper': ss_check
                    })
                    
                except Exception as e:
                    logger.error(f"Erreur lors de la sauvegarde des settings: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Sauvegarder seulement les filtres (sauvegarde rapide)
            elif path == '/api/save_filters':
                try:
                    from rgsx_settings import load_rgsx_settings, save_rgsx_settings
                    
                    # Charger les settings actuels
                    current_settings = load_rgsx_settings()
                    
                    # Mettre à jour seulement les filtres
                    if 'game_filters' not in current_settings:
                        current_settings['game_filters'] = {}
                    
                    current_settings['game_filters']['region_filters'] = data.get('region_filters', {})
                    current_settings['game_filters']['hide_non_release'] = data.get('hide_non_release', False)
                    current_settings['game_filters']['one_rom_per_game'] = data.get('one_rom_per_game', False)
                    current_settings['game_filters']['regex_mode'] = data.get('regex_mode', False)
                    current_settings['game_filters']['region_priority'] = data.get('region_priority', ['USA', 'Canada', 'World', 'Europe', 'Japan', 'Other'])
                    
                    # Sauvegarder
                    if not save_rgsx_settings(current_settings):
                        self._send_json({
                            'success': False,
                            'error': get_translation('web_settings_not_saved')
                        }, status=500)
                        return
                    
                    # Mettre à jour config.game_filter_obj
                    if getattr(config, 'game_filter_obj', None) is not None:
                        config.game_filter_obj.region_filters = data.get('region_filters', {})
                        config.game_filter_obj.hide_non_release = data.get('hide_non_release', False)
                        config.game_filter_obj.one_rom_per_game = data.get('one_rom_per_game', False)
                        config.game_filter_obj.regex_mode = data.get('regex_mode', False)
                        config.game_filter_obj.region_priority = data.get('region_priority', ['USA', 'Canada', 'World', 'Europe', 'Japan', 'Other'])
                    
                    self._send_json({
                        'success': True,
                        'message': 'Filtres sauvegardés'
                    })
                    
                except Exception as e:
                    logger.error(f"Erreur lors de la sauvegarde des filtres: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Vider l'historique
            elif path == '/api/clear-history':
                try:
                    with history_lock:
                        clear_history()
                        reload_history(progress_queues)  # Garder les téléchargements en cours en mémoire
                    
                    self._send_json({
                        'success': True,
                        'message': 'Historique vidé avec succès'
                    })
                    
                except Exception as e:
                    logger.error(f"Erreur lors du vidage de l\\'historique: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Redémarrer l'application
            elif path == '/api/restart':
                try:
                    logger.info("Demande de redémarrage via l'interface web")
                    
                    # Importer restart_application depuis utils
                    from utils import restart_application
                    
                    # Envoyer la réponse avant de redémarrer
                    self._send_json({
                        'success': True,
                        'message': 'Redémarrage en cours...'
                    })
                    
                    # Flush les logs
                    for handler in logging.root.handlers:
                        handler.flush()
                    
                    # Programmer le redémarrage dans 2 secondes
                    logger.info("Redémarrage programmé dans 2 secondes")
                    def delayed_restart():
                        time.sleep(2)
                        logger.info("Lancement du redémarrage...")
                        restart_application(0)
                    
                    restart_thread = threading.Thread(target=delayed_restart, daemon=True)
                    restart_thread.start()
                    
                except Exception as e:
                    logger.error(f"Erreur lors du redémarrage: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route: Générer un fichier ZIP de support
            elif path == '/api/support':
                try:
                    import zipfile
                    import tempfile
                    from datetime import datetime
                    
                    logger.info("Génération d'un fichier de support")
                    
                    # Créer un fichier ZIP temporaire
                    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
                    zip_filename = f"rgsx_support_{timestamp}.zip"
                    zip_path = os.path.join(tempfile.gettempdir(), zip_filename)
                    
                    # Liste des fichiers à inclure
                    files_to_include = []
                    
                    # Ajouter les fichiers de configuration
                    if hasattr(config, 'CONTROLS_CONFIG_PATH') and os.path.exists(config.CONTROLS_CONFIG_PATH):
                        files_to_include.append(('controls.json', config.CONTROLS_CONFIG_PATH))
                    
                    if hasattr(config, 'HISTORY_PATH') and os.path.exists(config.HISTORY_PATH):
                        files_to_include.append(('history.json', config.HISTORY_PATH))
                    
                    if hasattr(config, 'RGSX_SETTINGS_PATH') and os.path.exists(config.RGSX_SETTINGS_PATH):
                        files_to_include.append(('rgsx_settings.json', config.RGSX_SETTINGS_PATH))
                    
                    # Ajouter les fichiers de log
                    if hasattr(config, 'log_file') and os.path.exists(config.log_file):
                        files_to_include.append(('RGSX.log', config.log_file))
                    
                    # Log du serveur web
                    web_log = os.path.join(config.log_dir, 'rgsx_web.log')
                    if os.path.exists(web_log):
                        files_to_include.append(('rgsx_web.log', web_log))
                    
                    # Log de démarrage du serveur web
                    web_startup_log = os.path.join(config.log_dir, 'rgsx_web_startup.log')
                    if os.path.exists(web_startup_log):
                        files_to_include.append(('rgsx_web_startup.log', web_startup_log))
                    
                    # Créer le fichier ZIP
                    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
                        for archive_name, file_path in files_to_include:
                            try:
                                zipf.write(file_path, archive_name)
                                logger.debug(f"Ajouté au ZIP: {archive_name}")
                            except Exception as e:
                                logger.warning(f"Impossible d'ajouter {archive_name}: {e}")
                        
                        # Ajouter un fichier README avec des informations système
                        readme_content = f"""RGSX Support Package
Generated: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

System Information:
- OS: {config.OPERATING_SYSTEM}
- Python: {sys.version}
- Platform: {sys.platform}

Included Files:
"""
                        for archive_name, _ in files_to_include:
                            readme_content += f"- {archive_name}\n"
                        
                        readme_content += """
Instructions:
1. Join RGSX Discord server
2. Describe your issue in the support channel
3. Upload this ZIP file to help the team diagnose your problem

DO NOT share this file publicly as it may contain sensitive information.
"""
                        zipf.writestr('README.txt', readme_content)
                    
                    # Lire le fichier ZIP pour l'envoyer
                    with open(zip_path, 'rb') as f:
                        zip_data = f.read()
                    
                    # Supprimer le fichier temporaire
                    os.remove(zip_path)
                    
                    # Envoyer le fichier ZIP
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/zip')
                    self.send_header('Content-Disposition', f'attachment; filename="{zip_filename}"')
                    self.send_header('Content-Length', str(len(zip_data)))
                    self.end_headers()
                    self.wfile.write(zip_data)
                    
                    logger.info(f"Fichier de support généré: {zip_filename} ({len(zip_data)} bytes)")
                    
                except Exception as e:
                    logger.error(f"Erreur lors de la génération du fichier de support: {e}")
                    self._send_json({
                        'success': False,
                        'error': str(e)
                    }, status=500)
            
            # Route inconnue
            else:
                self._send_json({
                    'success': False,
                    'error': 'Route non trouvée',
                    'path': path
                }, status=404)
        
        except Exception as e:
            print(f"[ERROR] POST Exception: {e}", flush=True)
            logger.error(f"Erreur POST {path}: {e}", exc_info=True)
            self._send_json({
                'success': False,
                'error': str(e)
            }, status=500)
    
    def _serve_platform_image(self, platform_name):
        """Sert l'image d'une plateforme en utilisant le mapping SQLite."""
        print(f"[DEBUG] Image demandée pour: {platform_name}", flush=True)  # DEBUG
        try:
            # Trouver la plateforme dans platform_dicts pour obtenir le platform_image
            platform_dict = None
            for pd in config.platform_dicts:
                if pd.get('platform_name') == platform_name:
                    platform_dict = pd
                    break
            
            payload_platform = platform_dict or {'platform_name': platform_name}
            image_data, content_type = get_platform_image_payload(payload_platform, include_source_badge=False)
            if image_data:
                self.send_response(200)
                self.send_header('Content-type', content_type or 'image/png')
                self.send_header('Cache-Control', 'private, max-age=3600')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(image_data)
                return

            image_path = _resolve_platform_image_path(payload_platform)

            if image_path and os.path.exists(image_path):
                ext = os.path.splitext(image_path)[1].lower()
                mime_types = {
                    '.png': 'image/png',
                    '.jpg': 'image/jpeg',
                    '.jpeg': 'image/jpeg',
                    '.gif': 'image/gif',
                    '.webp': 'image/webp',
                }
                content_type = mime_types.get(ext, 'image/png')
                with open(image_path, 'rb') as f:
                    image_data = f.read()

                # Ajouter les headers de cache (1 heure)
                self.send_response(200)
                self.send_header('Content-type', content_type)
                self.send_header('Cache-Control', 'private, max-age=3600')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(image_data)
            else:
                # Image par défaut (pixel transparent)
                logger.warning(f"Aucune image trouvée pour {platform_name}, envoi PNG transparent")
                self.send_response(404)
                self.send_header('Content-type', 'image/png')
                self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
                self.send_header('Pragma', 'no-cache')
                self.send_header('Expires', '0')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                # PNG transparent 1x1 pixel
                transparent_png = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
                self.wfile.write(transparent_png)
                
        except Exception as e:
            logger.error(f"Erreur lors du chargement de l'image {platform_name}: {e}", exc_info=True)
            self.send_response(500)
            self.send_header('Content-type', 'image/png')
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.end_headers()
            # PNG transparent en cas d'erreur
            transparent_png = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82'
            self.wfile.write(transparent_png)
    
    def _serve_favicon(self):
        """Sert le favicon de l'application"""
        try:
            favicon_path = os.path.join(config.APP_FOLDER, 'assets', 'images', 'favicon_rgsx.ico')
            
            if os.path.exists(favicon_path):
                with open(favicon_path, 'rb') as f:
                    favicon_data = f.read()
                
                self.send_response(200)
                self.send_header('Content-type', 'image/x-icon')
                self.send_header('Cache-Control', 'public, max-age=86400')  # Cache 24h
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(favicon_data)
            else:
                logger.warning(f"Favicon non trouvé: {favicon_path}")
                self.send_response(404)
                self.end_headers()
        except Exception as e:
            logger.error(f"Erreur lors du chargement du favicon: {e}", exc_info=True)
            self.send_response(500)
            self.end_headers()
    
    def _list_directories(self, path: str):
        """Liste les répertoires pour le navigateur de fichiers"""
        try:
            # Si le chemin est vide, lister les lecteurs sur Windows ou / sur Linux
            if not path:
                if os.name == 'nt':
                    # Windows: lister les lecteurs
                    import string
                    drives = []
                    for letter in string.ascii_uppercase:
                        drive = f"{letter}:\\"
                        if os.path.exists(drive):
                            drives.append({
                                'name': drive,
                                'path': drive,
                                'is_drive': True
                            })
                    self._send_json({
                        'success': True,
                        'current_path': '',
                        'parent_path': None,
                        'directories': drives
                    })
                    return  # Important: arrêter ici pour Windows
                else:
                    # Linux/Mac: partir de la racine
                    path = '/'
            
            # Vérifier que le chemin existe
            if not os.path.isdir(path):
                self._send_json({
                    'success': False,
                    'error': 'Le chemin spécifié n\'existe pas'
                }, status=400)
                return
            
            # Lister les sous-répertoires
            directories = []
            try:
                for entry in os.listdir(path):
                    entry_path = os.path.join(path, entry)
                    if os.path.isdir(entry_path):
                        directories.append({
                            'name': entry,
                            'path': entry_path,
                            'is_drive': False
                        })
            except PermissionError:
                logger.warning(f"Accès refusé au répertoire: {path}")
            
            # Trier par nom
            directories.sort(key=lambda x: x['name'].lower())
            
            # Déterminer le chemin parent
            parent_path = None
            if path and path != '/':
                if os.name == 'nt':
                    # Sur Windows, si on est à la racine d'un lecteur (C:\), parent = ''
                    if len(path) == 3 and path[1] == ':' and path[2] == '\\':
                        parent_path = ''
                    else:
                        parent_path = os.path.dirname(path)
                else:
                    parent_path = os.path.dirname(path)
                    if not parent_path:
                        parent_path = '/'
            
            self._send_json({
                'success': True,
                'current_path': path,
                'parent_path': parent_path,
                'directories': directories
            })
            
        except Exception as e:
            logger.error(f"Erreur lors du listage des répertoires: {e}", exc_info=True)
            self._send_json({
                'success': False,
                'error': str(e)
            }, status=500)
    
    def _get_index_html(self):
        """Retourne la page HTML d'accueil"""
        css_version = self._asset_version('css/app.css')
        js_version = self._asset_version('js/app.js')
        html = '''
<!DOCTYPE html>
<html lang="fr">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="theme-color" content="#667eea">
    <meta name="color-scheme" content="light dark">
    <title>🎮 RGSX Web Interface</title>
    <link rel="icon" type="image/x-icon" href="/api/favicon">
    <script>
        try {
            document.documentElement.dataset.theme = localStorage.getItem('rgsxWebTheme') === 'legacy' ? 'legacy' : 'modern';
        } catch (error) {
            document.documentElement.dataset.theme = 'modern';
        }
    </script>
    <link rel="stylesheet" href="/static/css/theme.css?v=__CSS_VERSION__">
    <link rel="stylesheet" href="/static/css/app.css?v=__CSS_VERSION__">
    <link rel="stylesheet" href="/static/css/theme-modern.css?v=__CSS_VERSION__">
    <link rel="stylesheet" href="/static/css/accessibility.css?v=__CSS_VERSION__">
</head>
<body>
    <!-- Skip to main content link for keyboard users -->
    <a href="#main-content" class="skip-to-main">Skip to main content</a>
    
    <!-- Live region for screen reader announcements -->
    <div id="sr-announcements" role="status" aria-live="polite" aria-atomic="true" class="sr-only"></div>
    
    <div class="container" role="application" aria-label="RGSX Game Manager">
        <header role="banner">
            <h1 data-translate="web_title">RGSX Web Interface</h1>
            <p style="font-size: 0.85em; opacity: 0.8; margin-top: 5px;">v{version}</p>
            <label class="theme-switcher" for="web-theme-select">
                <span aria-hidden="true">🎨</span>
                <span data-translate="display_theme">Theme</span>
                <select id="web-theme-select">
                    <option value="modern" data-translate="web_theme_modern">Modern</option>
                    <option value="legacy" data-translate="web_theme_legacy">Legacy</option>
                </select>
            </label>
            
            
            <!-- Navigation mobile avec icônes uniquement -->
            <nav class="mobile-tabs" role="navigation" aria-label="Main navigation (mobile)">
                <button class="mobile-tab active" data-tab="platforms" onclick="showTab('platforms')" data-translate-title="web_tooltip_platforms" title="Platforms list" aria-current="page">🎮</button>
                <button class="mobile-tab" data-tab="downloads" onclick="showTab('downloads')" data-translate-title="web_tooltip_downloads" title="Downloads">⬇️</button>
                <button class="mobile-tab" data-tab="queue" onclick="showTab('queue')" data-translate-title="web_tooltip_queue" title="Queue">📋</button>
                <button class="mobile-tab" data-tab="scrap" onclick="showTab('scrap')" data-translate-title="web_tooltip_scrap" title="Scrap">🖼️</button>
                <button class="mobile-tab" data-tab="history" onclick="showTab('history')" data-translate-title="web_tooltip_history" title="History">📜</button>
                <button class="mobile-tab" data-tab="settings" onclick="showTab('settings')" data-translate-title="web_tooltip_settings" title="Settings">⚙️</button>
                <button class="mobile-tab" onclick="openQbittorrentWebUi()" title="Open qBittorrent WebUI">🌐</button>
                <button class="mobile-tab" onclick="generateSupportZip()" data-translate-title="web_support" title="Support">🆘</button>
            </nav>
        </header>
        
        <nav class="tabs" role="navigation" aria-label="Main navigation (desktop)">
            <button class="tab active" data-tab="platforms" onclick="showTab('platforms')" aria-current="page">🎮 <span data-translate="web_tab_platforms">Platforms List</span></button>
            <button class="tab" data-tab="downloads" onclick="showTab('downloads')">⬇️ <span data-translate="web_tab_downloads">Downloads</span></button>
            <button class="tab" data-tab="queue" onclick="showTab('queue')">📋 <span data-translate="web_tab_queue">Queue</span></button>
            <button class="tab" data-tab="scrap" onclick="showTab('scrap')">🖼️ <span data-translate="web_tab_scrap">Scrap</span></button>
            <button class="tab" data-tab="history" onclick="showTab('history')">📜 <span data-translate="web_tab_history">History</span></button>
            <button class="tab" data-tab="settings" onclick="showTab('settings')">⚙️ <span data-translate="web_tab_settings">Settings</span></button>
            <button class="tab" onclick="openQbittorrentWebUi()">🌐 <span>qBittorrent</span></button>
            <button class="tab" onclick="generateSupportZip()">🆘 <span data-translate="web_support">Support</span></button>
        </nav>
        
        <main class="content" id="main-content" role="main">
            <div id="platforms-content" role="region" aria-label="Platforms section"></div>
            <div id="downloads-content" style="display:none;" role="region" aria-label="Downloads section"></div>
            <div id="queue-content" style="display:none;" role="region" aria-label="Queue section"></div>
            <div id="scrap-content" style="display:none;" role="region" aria-label="Media scraping section"></div>
            <div id="history-content" style="display:none;" role="region" aria-label="History section"></div>
            <div id="settings-content" style="display:none;" role="region" aria-label="Settings section"></div>
        </main>
    </div>
    
    <script src="/static/js/accessibility.js?v=__JS_VERSION__" defer></script>
    <script src="/static/js/app.js?v=__JS_VERSION__" defer></script>
    
    <!-- Region Priority Configuration Modal -->
    <div id="region-priority-modal" style="display: none; position: fixed; top: 0; left: 0; width: 100%; height: 100%; background: rgba(0,0,0,0.5); z-index: 10000; justify-content: center; align-items: center;">
        <div style="background: white; padding: 20px; border-radius: 8px; max-width: 500px; width: 90%; max-height: 80vh; overflow-y: auto;">
            <h3 style="margin-top: 0;">Region Priority Configuration</h3>
            <p style="color: #666; font-size: 0.9em; margin-bottom: 15px;">
                Configure the priority order for "One ROM Per Game" filter. 
                Higher priority regions will be selected first when multiple versions exist.
            </p>
            <div id="region-priority-config"></div>
        </div>
    </div>
</body>
</html>
        '''
        return (html
                .replace('__CSS_VERSION__', css_version)
                .replace('__JS_VERSION__', js_version)
                .replace('{version}', config.app_version))


def run_server(host='0.0.0.0', port=5000):
    """Démarre le serveur HTTP"""
    server_address = (host, port)
    
    # Créer une classe HTTPServer personnalisée qui réutilise le port
    class ReuseAddrHTTPServer(ThreadingHTTPServer):
        allow_reuse_address = True
    
    # Tuer les processus existants utilisant le port (plateforme spécifique)
    try:
        import subprocess
        # Windows: utiliser netstat + taskkill
        if os.name == 'nt' or getattr(config, 'OPERATING_SYSTEM', '').lower() == 'windows':
            try:
                netstat = subprocess.run(['netstat', '-ano'], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=3)
                lines = netstat.stdout.splitlines()
                pids = set()
                for line in lines:
                    parts = line.split()
                    if len(parts) >= 5:
                        local = parts[1]
                        pid = parts[-1]
                        if local.endswith(f':{port}'):
                            pids.add(pid)
                for pid in pids:
                    # Safer: ignore PID 0 and non-numeric entries (system / header lines)
                    if not pid or not pid.isdigit():
                        continue
                    pid_int = int(pid)
                    if pid_int <= 0:
                        continue
                    try:
                        subprocess.run(['taskkill', '/PID', pid, '/F'], timeout=3)
                        logger.info(f"Processus {pid} tué (port {port} libéré) [Windows]")
                    except Exception as e:
                        logger.warning(f"Impossible de tuer le processus {pid}: {e}")
            except Exception as e:
                logger.debug(f"Windows port release check failed: {e}")
        else:
            # Unix-like: utiliser lsof + kill
            result = subprocess.run(['lsof', '-ti', f':{port}'], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=2)
            pids = result.stdout.strip().split('\n')
            for pid in pids:
                if pid:
                    try:
                        subprocess.run(['kill', '-9', pid], timeout=2)
                        logger.info(f"Processus {pid} tué (port {port} libéré)")
                    except Exception as e:
                        logger.warning(f"Impossible de tuer le processus {pid}: {e}")
    except Exception as e:
        logger.warning(f"Impossible de libérer le port {port}: {e}")
    
    # Attendre un peu pour que le port se libère
    time.sleep(1)
    
    httpd = ReuseAddrHTTPServer(server_address, RGSXHandler)
    
    logger.info("=" * 60)
    logger.info("RGSX Web Server démarré !")
    logger.info("=" * 60)
    logger.info(f"Accès local: http://localhost:{port}")
    
    # Force flush
    for handler in logging.root.handlers:
        handler.flush()
    
    # Afficher l'IP locale pour accès réseau (éviter les cartes virtuelles)
    try:
        # Méthode 1: Créer une connexion UDP pour trouver l'IP réelle (sans envoyer de données)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        logger.info(f"Accès réseau: http://{local_ip}:{port}")
    except Exception as e:
        # Fallback: méthode classique
        try:
            hostname = socket.gethostname()
            local_ip = socket.gethostbyname(hostname)
            logger.info(f"🌍 Accès réseau: http://{local_ip}:{port}")
        except:
            logger.warning("⚠️ Impossible de déterminer l'IP locale")
    
    logger.info("=" * 60)
    logger.info("Appuyez sur Ctrl+C pour arrêter le serveur")
    logger.info("=" * 60)
    
    # Force flush final avant de commencer à servir
    for handler in logging.root.handlers:
        handler.flush()
    
    # docker stop envoie SIGTERM : sans handler, un processus PID 1 l'ignore et se fait tuer après le délai
    signal.signal(signal.SIGTERM, _handle_sigterm)
    try:
        httpd.serve_forever()
    except (KeyboardInterrupt, _TerminationRequested):
        logger.info("\n🛑 Arrêt du serveur...")
        for handler in logging.root.handlers:
            handler.flush()
        shutdown_downloads()
        httpd.server_close()
        logger.info("✅ Serveur arrêté proprement")
        for handler in logging.root.handlers:
            handler.flush()


if __name__ == '__main__':
    print("="*60, flush=True)
    print("Demarrage du serveur RGSX Web...", flush=True)
    print(f"Fichier de log prevu: {config.log_file_web}", flush=True)
    print("="*60, flush=True)
    
    parser = argparse.ArgumentParser(description='RGSX Web Server')
    parser.add_argument('--host', default='0.0.0.0', help='Adresse IP (défaut: 0.0.0.0)')
    parser.add_argument('--port', type=int, default=5000, help='Port (défaut: 5000)')
    
    args = parser.parse_args()

    # Lancé à côté de l'application, ce serveur ne possède pas ses téléchargements : seul le mode Docker les reprend
    if config.HEADLESS and queue_interrupted_downloads():
        while config.download_queue and getattr(config, 'active_download_count', 0) < getattr(config, 'max_simultaneous_downloads', 5):
            RGSXHandler.__new__(RGSXHandler)._process_queued_download(config.download_queue.pop(0))
    
    print(f"Lancement sur {args.host}:{args.port}...", flush=True)
    run_server(host=args.host, port=args.port)

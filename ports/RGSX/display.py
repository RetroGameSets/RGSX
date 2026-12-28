 

import pygame  # type: ignore
import os
import io
import platform
import random
import shutil
from datetime import datetime
import config
from api_key_validation import API_KEY_PROVIDERS
from utils import (truncate_text_middle, wrap_text, load_system_image, truncate_text_end,
                   check_web_service_status, check_custom_dns_status, load_api_keys,
                   _get_dest_folder_name, find_file_with_or_without_extension, find_matching_files,
                   get_connection_status_targets, get_connection_status_snapshot,
                   get_clean_display_name, get_existing_history_matches, remember_history_local_match,
                   sort_games_list, get_platform_source_badge_key, get_platform_source_badge_surface,
                   get_disk_usage, preload_platform_images, format_game_size, format_game_date,
                   fit_font, make_font)
import logging
import math
import re
from history import load_history, is_game_downloaded  
from language import _, get_size_units, get_speed_unit, get_available_languages, get_language_name
from rgsx_settings import (load_rgsx_settings, get_light_mode, get_show_unsupported_platforms,
                            get_allow_unknown_extensions, get_display_monitor, get_display_fullscreen,
                            get_available_monitors, get_font_family, get_symlink_option,
                            get_display_background_theme, normalize_display_theme, DISPLAY_GRID_LAYOUTS, is_screenscraper_disabled,
                            get_cover_preview)
from game_filters import GameFilters  

import json
from pathlib import Path
from typing import Dict, Any
import urllib.request


def _get_windows_monitor_physical_sizes() -> list[tuple[int, int]]:
    """Return physical monitor resolutions from Win32, bypassing DPI-scaled SDL values."""
    if platform.system() != "Windows":
        return []

    try:
        import ctypes
        from ctypes import wintypes

        CCHDEVICENAME = 32
        ENUM_CURRENT_SETTINGS = -1

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * CCHDEVICENAME),
            ]

        class DEVMODEW(ctypes.Structure):
            _fields_ = [
                ("dmDeviceName", wintypes.WCHAR * CCHDEVICENAME),
                ("dmSpecVersion", wintypes.WORD),
                ("dmDriverVersion", wintypes.WORD),
                ("dmSize", wintypes.WORD),
                ("dmDriverExtra", wintypes.WORD),
                ("dmFields", wintypes.DWORD),
                ("dmPositionX", wintypes.LONG),
                ("dmPositionY", wintypes.LONG),
                ("dmDisplayOrientation", wintypes.DWORD),
                ("dmDisplayFixedOutput", wintypes.DWORD),
                ("dmColor", wintypes.SHORT),
                ("dmDuplex", wintypes.SHORT),
                ("dmYResolution", wintypes.SHORT),
                ("dmTTOption", wintypes.SHORT),
                ("dmCollate", wintypes.SHORT),
                ("dmFormName", wintypes.WCHAR * 32),
                ("dmLogPixels", wintypes.WORD),
                ("dmBitsPerPel", wintypes.DWORD),
                ("dmPelsWidth", wintypes.DWORD),
                ("dmPelsHeight", wintypes.DWORD),
                ("dmDisplayFlags", wintypes.DWORD),
                ("dmDisplayFrequency", wintypes.DWORD),
                ("dmICMMethod", wintypes.DWORD),
                ("dmICMIntent", wintypes.DWORD),
                ("dmMediaType", wintypes.DWORD),
                ("dmDitherType", wintypes.DWORD),
                ("dmReserved1", wintypes.DWORD),
                ("dmReserved2", wintypes.DWORD),
                ("dmPanningWidth", wintypes.DWORD),
                ("dmPanningHeight", wintypes.DWORD),
            ]

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        monitors: list[tuple[int, int]] = []

        monitor_enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(wintypes.RECT),
            wintypes.LPARAM,
        )

        def _callback(hmonitor, hdc, lprect, lparam):
            monitor_info = MONITORINFOEXW()
            monitor_info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(monitor_info)):
                devmode = DEVMODEW()
                devmode.dmSize = ctypes.sizeof(DEVMODEW)
                if user32.EnumDisplaySettingsW(monitor_info.szDevice, ENUM_CURRENT_SETTINGS, ctypes.byref(devmode)):
                    width = int(devmode.dmPelsWidth or 0)
                    height = int(devmode.dmPelsHeight or 0)
                    if width > 0 and height > 0:
                        monitors.append((width, height))
                        return True
            return True

        user32.EnumDisplayMonitors(0, 0, monitor_enum_proc(_callback), 0)
        return monitors
    except Exception as e:
        logger.debug(f"Résolution physique Win32 indisponible: {e}")
        return []

logger = logging.getLogger(__name__)

OVERLAY = None  # Initialisé dans init_display()


def sync_display_metrics(screen=None):
    """Synchronise les dimensions globales et l'overlay avec la fenêtre courante."""
    global OVERLAY

    if screen is None:
        screen = pygame.display.get_surface()
    if screen is None:
        return None

    screen_width, screen_height = screen.get_size()
    config.screen_width = screen_width
    config.screen_height = screen_height

    OVERLAY = pygame.Surface((screen_width, screen_height), pygame.SRCALPHA)
    OVERLAY.fill((5, 10, 20, 160))
    return screen

# --- Helpers: SVG icons for controls (local cache, optional cairosvg) ---
_HELP_ICON_CACHE = {}

def clear_help_icon_cache():
    """Vide le cache des surfaces d'icônes d'aide pour forcer leur rechargement.
    Appeler cette fonction après un changement de mapping d'icônes (ex: inversion ABXY).
    """
    try:
        _HELP_ICON_CACHE.clear()
        logger.debug("Help icon cache cleared")
    except Exception:
        pass
def _images_base_dir():
    try:
        base_dir = os.path.join(os.path.dirname(__file__), "assets", "images")
    except Exception:
        base_dir = "assets/images"
    return base_dir

def _action_icon_filename(action_name: str):
    is_nintendo = getattr(config, 'nintendo_layout', False)
    if is_nintendo:
        mapping = {
            "up": "dpad_up.svg",
            "down": "dpad_down.svg",
            "left": "dpad_left.svg",
            "right": "dpad_right.svg",
            "confirm": "buttons_east.svg",      
            "cancel": "buttons_south.svg",                
            "clear_history": "buttons_west.svg",  
            "history": "buttons_north.svg",       
            "start": "button_start.svg",
            "filter": "button_select.svg",
            "delete": "button_l.svg",
            "space": "button_r.svg",
            "page_up": "button_lt.svg",
            "page_down": "button_rt.svg",
        }
    else:
        mapping = {
            "up": "dpad_up.svg",
            "down": "dpad_down.svg",
            "left": "dpad_left.svg",
            "right": "dpad_right.svg",
            "confirm": "buttons_south.svg",  
            "cancel": "buttons_east.svg",               
            "clear_history": "buttons_north.svg", 
            "history": "buttons_west.svg",        
            "start": "button_start.svg",
            "filter": "button_select.svg",
            "delete": "button_l.svg",
            "space": "button_r.svg",
            "page_up": "button_lt.svg",
            "page_down": "button_rt.svg",
        }
    return mapping.get(action_name)

def _load_svg_icon_surface(svg_path: str, size: int):
    try:
        # Prefer cairosvg if available for crisp rasterization
        try:
            import cairosvg  # type: ignore
        except Exception:
            cairosvg = None  # type: ignore
        if cairosvg is not None:
            with open(svg_path, "rb") as f:
                svg_bytes = f.read()
            png_bytes = cairosvg.svg2png(bytestring=svg_bytes, output_width=size, output_height=size)
            return pygame.image.load(io.BytesIO(png_bytes), "icon.png").convert_alpha()
        # Fallback: try direct load (works if SDL_image has SVG support)
        surf = pygame.image.load(svg_path)
        w, h = surf.get_size()
        if w != size or h != size:
            scale = min(size / max(w, 1), size / max(h, 1))
            new_w = max(1, int(w * scale))
            new_h = max(1, int(h * scale))
            surf = pygame.transform.smoothscale(surf, (new_w, new_h))
        return surf.convert_alpha()
    except Exception as e:
        try:
            logger.debug(f"Help icon load failed for {svg_path}: {e}")
        except Exception:
            pass
        return None

def get_help_icon_surface(action_name: str, size: int):
    key = (action_name, size)
    if key in _HELP_ICON_CACHE:
        return _HELP_ICON_CACHE[key]
    filename = _action_icon_filename(action_name)
    if not filename:
        _HELP_ICON_CACHE[key] = None
        return None
    full_path = os.path.join(_images_base_dir(), filename)
    if not os.path.exists(full_path):
        _HELP_ICON_CACHE[key] = None
        return None
    surf = _load_svg_icon_surface(full_path, size)
    _HELP_ICON_CACHE[key] = surf
    return surf

def _render_icons_line(actions, text, target_col_width, font, text_color, icon_size=28, icon_gap=8, icon_text_gap=12):
    """Compose une ligne avec une rangée d'icônes (actions) et un texte à droite.
    Renvoie un pygame.Surface prêt à être blité, limité à target_col_width.
    Si aucun joystick n'est détecté, affiche les touches clavier entre [ ] au lieu des icônes.
    """
    # Si aucun joystick détecté, afficher les touches clavier entre crochets au lieu des icônes
    if not getattr(config, 'joystick', True):
        # Mode clavier : afficher [Touche] : Description
        action_labels = []
        for a in actions:
            label = get_control_display(a, a.upper())
            action_labels.append(f"[{label}]")
        
        # Combiner les labels avec le texte
        full_text = " ".join(action_labels) + " : " + text
        
        try:
            lines = wrap_text(full_text, font, target_col_width)
        except Exception:
            lines = [full_text]
        line_surfs = [font.render(l, True, text_color) for l in lines]
        width = max((s.get_width() for s in line_surfs), default=1)
        height = sum(s.get_height() for s in line_surfs) + max(0, (len(line_surfs) - 1)) * 4
        surf = pygame.Surface((width, height), pygame.SRCALPHA)
        y = 0
        for s in line_surfs:
            surf.blit(s, (0, y))
            y += s.get_height() + 4
        return surf
    
    # Mode joystick : afficher les icônes normalement
    # Charger icônes (ignorer celles manquantes)
    icon_surfs = []
    for a in actions:
        surf = get_help_icon_surface(a, icon_size)
        if surf is not None:
            icon_surfs.append(surf)
    # Si aucune icône, rendre simplement le texte (le layout appelant ajoutera les espacements)
    if not icon_surfs:
        try:
            lines = wrap_text(text, font, target_col_width)
        except Exception:
            lines = [text]
        line_surfs = [font.render(l, True, text_color) for l in lines]
        width = max((s.get_width() for s in line_surfs), default=1)
        height = sum(s.get_height() for s in line_surfs) + max(0, (len(line_surfs) - 1)) * 4
        surf = pygame.Surface((width, height), pygame.SRCALPHA)
        y = 0
        for s in line_surfs:
            surf.blit(s, (0, y))
            y += s.get_height() + 4
        return surf

    # Calcul largeur totale des icônes
    icons_width = sum(s.get_width() for s in icon_surfs) + (len(icon_surfs) - 1) * icon_gap
    if icons_width + icon_text_gap > target_col_width:
        scale = (target_col_width - icon_text_gap) / max(1, icons_width)
        scale = max(0.6, min(1.0, scale))
        new_icon_surfs = []
        for s in icon_surfs:
            new_size = (max(1, int(s.get_width() * scale)), max(1, int(s.get_height() * scale)))
            new_icon_surfs.append(pygame.transform.smoothscale(s, new_size))
        icon_surfs = new_icon_surfs
        icons_width = sum(s.get_width() for s in icon_surfs) + (len(icon_surfs) - 1) * icon_gap

    text_area_width = max(60, target_col_width - icons_width - icon_text_gap)
    try:
        lines = wrap_text(text, font, text_area_width)
    except Exception:
        lines = [text]
    line_surfs = [font.render(l, True, text_color) for l in lines]
    text_block_width = max((s.get_width() for s in line_surfs), default=1)
    text_block_height = sum(s.get_height() for s in line_surfs) + max(0, (len(line_surfs) - 1)) * 4

    total_width = min(target_col_width, icons_width + icon_text_gap + text_block_width)
    total_height = max(max((s.get_height() for s in icon_surfs), default=0), text_block_height)
    surf = pygame.Surface((total_width, total_height), pygame.SRCALPHA)

    x = 0
    icon_y_center = total_height // 2
    for idx, s in enumerate(icon_surfs):
        r = s.get_rect()
        y = icon_y_center - r.height // 2
        surf.blit(s, (x, y))
        x += r.width + (icon_gap if idx < len(icon_surfs) - 1 else 0)

    text_x = x + icon_text_gap
    y = (total_height - text_block_height) // 2
    for ls in line_surfs:
        surf.blit(ls, (text_x, y))
        y += ls.get_height() + 4
    return surf


def _render_icons_line_singleline(actions, text, target_col_width, font, text_color, icon_size=28, icon_gap=8, icon_text_gap=12):
    """Version mono-ligne pour le footer: réduit d'abord, tronque ensuite, sans retour à la ligne."""
    if not getattr(config, 'joystick', True):
        action_labels = []
        for action_name in actions:
            base_action, _sep, hold = action_name.partition("@")
            label = get_control_display(base_action, base_action.upper())
            if hold:
                label = f"{label} ({hold})"
            action_labels.append(f"[{label}]")
        full_text = " ".join(action_labels) + " : " + text
        fitted_text = truncate_text_end(full_text, font, target_col_width)
        text_surface = font.render(fitted_text, True, text_color)
        surf = pygame.Surface(text_surface.get_size(), pygame.SRCALPHA)
        surf.blit(text_surface, (0, 0))
        return surf

    hold_text = next((a.partition("@")[2] for a in actions if "@" in a), "")
    if hold_text:
        text = f"({hold_text}) {text}"
    icon_surfs = []
    for action_name in actions:
        surf = get_help_icon_surface(action_name.partition("@")[0], icon_size)
        if surf is not None:
            icon_surfs.append(surf)

    if not icon_surfs:
        fitted_text = truncate_text_end(text, font, target_col_width)
        text_surface = font.render(fitted_text, True, text_color)
        surf = pygame.Surface(text_surface.get_size(), pygame.SRCALPHA)
        surf.blit(text_surface, (0, 0))
        return surf

    icons_width = sum(s.get_width() for s in icon_surfs) + (len(icon_surfs) - 1) * icon_gap
    if icons_width + icon_text_gap > target_col_width:
        scale = (target_col_width - icon_text_gap) / max(1, icons_width)
        scale = max(0.5, min(1.0, scale))
        resized_surfs = []
        for surf in icon_surfs:
            new_size = (max(1, int(surf.get_width() * scale)), max(1, int(surf.get_height() * scale)))
            resized_surfs.append(pygame.transform.smoothscale(surf, new_size))
        icon_surfs = resized_surfs
        icons_width = sum(s.get_width() for s in icon_surfs) + (len(icon_surfs) - 1) * icon_gap

    text_area_width = max(24, target_col_width - icons_width - icon_text_gap)
    fitted_text = truncate_text_end(text, font, text_area_width)
    text_surface = font.render(fitted_text, True, text_color)

    total_width = min(target_col_width, icons_width + icon_text_gap + text_surface.get_width())
    total_height = max(max((s.get_height() for s in icon_surfs), default=0), text_surface.get_height())
    surf = pygame.Surface((total_width, total_height), pygame.SRCALPHA)

    x = 0
    icon_y_center = total_height // 2
    for idx, icon_surf in enumerate(icon_surfs):
        rect = icon_surf.get_rect()
        y = icon_y_center - rect.height // 2
        surf.blit(icon_surf, (x, y))
        x += rect.width + (icon_gap if idx < len(icon_surfs) - 1 else 0)

    text_x = x + icon_text_gap
    text_y = (total_height - text_surface.get_height()) // 2
    surf.blit(text_surface, (text_x, text_y))
    return surf


def _render_combined_footer_controls(all_controls, max_width, text_color):
    footer_scale = config.accessibility_settings.get("footer_font_scale", 1.0)
    nominal_size = max(10, int(20 * footer_scale))
    candidate_sizes = []
    for size in range(nominal_size, 9, -2):
        if size not in candidate_sizes:
            candidate_sizes.append(size)
    if 10 not in candidate_sizes:
        candidate_sizes.append(10)

    for font_size in candidate_sizes:
        font = _get_badge_font(font_size)
        ratio = font_size / max(1, nominal_size)
        icon_size = max(12, int(20 * footer_scale * ratio))
        icon_gap = max(2, int(6 * ratio))
        icon_text_gap = max(4, int(10 * ratio))
        control_gap = max(8, int(20 * ratio))

        rendered_controls = []
        total_width = 0
        for _, actions, label in all_controls:
            surf = _render_icons_line_singleline(
                actions,
                label,
                max_width,
                font,
                text_color,
                icon_size=icon_size,
                icon_gap=icon_gap,
                icon_text_gap=icon_text_gap,
            )
            rendered_controls.append(surf)
            total_width += surf.get_width()

        total_width += max(0, len(rendered_controls) - 1) * control_gap
        if total_width <= max_width:
            total_height = max((surf.get_height() for surf in rendered_controls), default=1)
            combined = pygame.Surface((total_width, total_height), pygame.SRCALPHA)
            x_pos = 0
            for idx, surf in enumerate(rendered_controls):
                combined.blit(surf, (x_pos, (total_height - surf.get_height()) // 2))
                x_pos += surf.get_width() + (control_gap if idx < len(rendered_controls) - 1 else 0)
            return combined

    font = _get_badge_font(candidate_sizes[-1])
    icon_size = 12
    icon_gap = 2
    icon_text_gap = 4
    control_gap = 8
    remaining_width = max_width
    rendered_controls = []
    for idx, (_, actions, label) in enumerate(all_controls):
        controls_left = len(all_controls) - idx
        target_width = max(40, remaining_width // max(1, controls_left))
        surf = _render_icons_line_singleline(
            actions,
            label,
            target_width,
            font,
            text_color,
            icon_size=icon_size,
            icon_gap=icon_gap,
            icon_text_gap=icon_text_gap,
        )
        rendered_controls.append(surf)
        remaining_width -= surf.get_width() + control_gap

    total_width = min(max_width, sum(surf.get_width() for surf in rendered_controls) + max(0, len(rendered_controls) - 1) * control_gap)
    total_height = max((surf.get_height() for surf in rendered_controls), default=1)
    combined = pygame.Surface((total_width, total_height), pygame.SRCALPHA)
    x_pos = 0
    for idx, surf in enumerate(rendered_controls):
        if x_pos + surf.get_width() > total_width:
            break
        combined.blit(surf, (x_pos, (total_height - surf.get_height()) // 2))
        x_pos += surf.get_width() + (control_gap if idx < len(rendered_controls) - 1 else 0)
    return combined

# Couleurs modernes pour le thème
THEME_COLORS = {
    # Fond des lignes sélectionnées
    "fond_lignes": (0, 255, 0),  # vert
    # Fond par défaut des images de grille des systèmes
    "fond_image": (50, 50, 70),  # Bleu sombre métal
    # Néon image grille des systèmes
    "neon": (0, 134, 179),  # bleu
    # Dégradé sombre pour le fond
    "background_top": (20, 25, 35),  
    "background_bottom": (45, 55, 75), # noir vers bleu foncé
    # Fond des cadres
    "button_idle": (45, 50, 65, 180),  # Bleu sombre métal avec plus d'opacité
    # Fond des boutons sélectionnés
    "button_selected": (70, 80, 110, 220),  # Bleu plus clair
    # Fond des boutons hover dans les popups ou menu
    "button_hover": (255, 0, 255, 240),  # Rose vif
    # Générique
    "text": (255, 255, 255),  # blanc
    # Texte sélectionné (alias pour compatibilité)
    "text_selected": (0, 255, 0),  # utilise le même vert que fond_lignes
    # Erreur
    "error_text": (255, 60, 60),  # rouge vif
    # Succès
    "success_text": (0, 255, 150),  # vert cyan
    # Avertissement
    "warning_text": (255, 150, 0),  # orange vif
    # Titres 
    "title_text": (220, 220, 230), # gris très clair
    # Bordures
    "border": (100, 120, 150),  # Bordures bleutées
    "border_selected": (0, 255, 150),  # Bordure verte cyan pour sélection
    # Couleurs pour filtres
    "green": (0, 255, 0),  # vert
    "red": (255, 0, 0),  # rouge
    # Nouvelles couleurs pour effets modernes
    "shadow": (0, 0, 0, 100),  # Ombre portée
    "glow": (100, 180, 255, 40),  # Effet glow bleu doux
    "highlight": (255, 255, 255, 20),  # Reflet subtil
    "accent_gradient_start": (80, 120, 200),  # Début dégradé accent
    "accent_gradient_end": (120, 80, 200),  # Fin dégradé accent
}

DISPLAY_THEME_PRESETS = {
    "blue": {
        "label_key": "background_theme_blue",
        "colors": {
            "background_top": (20, 25, 35),
            "background_bottom": (45, 55, 75),
            "fond_lignes": (0, 255, 0),
            "text_selected": (0, 255, 0),
            "neon": (0, 134, 179),
            "border": (100, 120, 150),
            "border_selected": (0, 255, 150),
            "button_idle": (45, 50, 65, 180),
            "button_selected": (70, 80, 110, 220),
            "button_hover": (255, 0, 255, 240),
            "fond_image": (50, 50, 70),
            "glow": (100, 180, 255, 40),
            "text": (255, 255, 255),
            "title_text": (220, 220, 230),
        },
    },
    "green": {
        "label_key": "background_theme_green",
        "colors": {
            "background_top": (18, 36, 32),
            "background_bottom": (50, 88, 72),
            "fond_lignes": (120, 240, 160),
            "text_selected": (120, 240, 160),
            "neon": (60, 180, 120),
            "border": (90, 130, 110),
            "border_selected": (120, 240, 160),
            "button_idle": (30, 58, 50, 180),
            "button_selected": (50, 95, 80, 220),
            "button_hover": (40, 150, 95, 240),
            "fond_image": (32, 60, 52),
            "glow": (120, 240, 160, 40),
            "text": (255, 255, 255),
            "title_text": (220, 235, 225),
        },
    },
    "sunset": {
        "label_key": "background_theme_sunset",
        "colors": {
            "background_top": (52, 24, 44),
            "background_bottom": (173, 82, 56),
            "fond_lignes": (255, 200, 80),
            "text_selected": (255, 200, 80),
            "neon": (240, 120, 60),
            "border": (170, 110, 90),
            "border_selected": (255, 200, 80),
            "button_idle": (70, 35, 45, 180),
            "button_selected": (120, 55, 55, 220),
            "button_hover": (230, 90, 50, 240),
            "fond_image": (80, 40, 50),
            "glow": (255, 180, 90, 40),
            "text": (255, 255, 255),
            "title_text": (250, 230, 215),
        },
    },
    "midnight": {
        "label_key": "background_theme_midnight",
        "colors": {
            "background_top": (8, 13, 26),
            "background_bottom": (27, 43, 79),
            "fond_lignes": (130, 190, 255),
            "text_selected": (130, 190, 255),
            "neon": (70, 130, 230),
            "border": (80, 105, 160),
            "border_selected": (130, 190, 255),
            "button_idle": (15, 22, 42, 180),
            "button_selected": (35, 55, 100, 220),
            "button_hover": (50, 100, 210, 240),
            "fond_image": (20, 30, 58),
            "glow": (130, 190, 255, 40),
            "text": (255, 255, 255),
            "title_text": (215, 225, 245),
        },
    },
    "high_contrast": {
        "label_key": "background_theme_high_contrast",
        "selected_border_width": 4,
        "colors": {
            "background_top": (0, 0, 0),
            "background_bottom": (0, 0, 0),
            "fond_lignes": (255, 255, 0),
            "text_selected": (255, 255, 0),
            "neon": (255, 255, 0),
            "border": (255, 255, 255),
            "border_selected": (255, 255, 0),
            "button_idle": (0, 0, 0, 255),
            "button_selected": (40, 40, 40, 255),
            "button_hover": (60, 60, 60, 255),
            "fond_image": (0, 0, 0),
            "glow": (255, 255, 0, 40),
            "text": (200, 200, 200),
            "title_text": (255, 255, 255),
        },
    },
}


def apply_display_theme(theme_key=None):
    """Applique le thème d'affichage en mettant à jour THEME_COLORS sur place."""
    key = get_display_background_theme() if theme_key is None else normalize_display_theme(theme_key)
    preset = DISPLAY_THEME_PRESETS[key]
    THEME_COLORS.update(preset["colors"])
    THEME_COLORS["selected_border_width"] = preset.get("selected_border_width", 2)
    return key


def get_background_theme_colors():
    return THEME_COLORS["background_top"], THEME_COLORS["background_bottom"]


def get_background_theme_label(theme_key=None):
    key = get_display_background_theme() if theme_key is None else normalize_display_theme(theme_key)
    label_key = DISPLAY_THEME_PRESETS[key]["label_key"]
    translated = _(label_key) if _ else label_key
    return translated if translated != label_key else key


def draw_app_background(screen, light_mode=None):
    top_color, bottom_color = get_background_theme_colors()
    draw_gradient(screen, top_color, bottom_color, light_mode=light_mode)


# Général, résolution, overlay
def init_display():
    """Initialise l'écran et les ressources globales.
    Supporte la sélection de moniteur en plein écran.
    Compatible Windows et Linux (Batocera).
    """
    global OVERLAY
    
    
    # Charger les paramètres d'affichage
    settings = load_rgsx_settings()
    logger.debug(f"Settings chargés: display={settings.get('display', {})}")
    apply_display_theme(settings.get("display", {}).get("background_theme"))
    target_monitor = settings.get("display", {}).get("monitor", 0)
    is_fullscreen = get_display_fullscreen(settings)
    
    
    # Vérifier les variables d'environnement (priorité sur les settings)
    env_display = os.environ.get("RGSX_DISPLAY")
    if env_display is not None:
        try:
            target_monitor = int(env_display)
            logger.debug(f"Override par RGSX_DISPLAY: monitor={target_monitor}")
        except ValueError:
            pass
    
    
    # Configurer SDL pour utiliser le bon moniteur
    # Cette variable d'environnement doit être définie AVANT la création de la fenêtre
    os.environ["SDL_VIDEO_FULLSCREEN_HEAD"] = str(target_monitor)
    
    # Obtenir les informations d'affichage
    num_displays = 1
    try:
        num_displays = pygame.display.get_num_displays()
    except Exception:
        pass
    
    # S'assurer que le moniteur cible existe
    if target_monitor >= num_displays:
        logger.warning(f"Monitor {target_monitor} not available, using monitor 0")
        target_monitor = 0
    
    # Obtenir la résolution du moniteur cible
    try:
        win32_sizes = _get_windows_monitor_physical_sizes()
        if target_monitor < len(win32_sizes):
            screen_width, screen_height = win32_sizes[target_monitor]
            logger.debug(f"Résolution moniteur via Win32: {screen_width}x{screen_height} (monitor={target_monitor})")
        elif hasattr(pygame.display, 'get_desktop_sizes') and num_displays > 1:
            desktop_sizes = pygame.display.get_desktop_sizes()
            if target_monitor < len(desktop_sizes):
                screen_width, screen_height = desktop_sizes[target_monitor]
            else:
                display_info = pygame.display.Info()
                screen_width = display_info.current_w
                screen_height = display_info.current_h
        else:
            display_info = pygame.display.Info()
            screen_width = display_info.current_w
            screen_height = display_info.current_h
    except Exception as e:
        logger.error(f"Error getting display info: {e}")
        display_info = pygame.display.Info()
        screen_width = display_info.current_w
        screen_height = display_info.current_h
    
    # Créer la fenêtre selon le mode d'affichage configuré.
    if is_fullscreen:
        flags = pygame.FULLSCREEN
        # Sur Linux/Batocera, utiliser SCALED pour respecter la résolution forcée d'EmulationStation
        if platform.system() == "Linux":
            flags |= pygame.SCALED
        # Sur certains systèmes Windows, NOFRAME aide pour le multi-écran
        elif platform.system() == "Windows":
            flags |= pygame.NOFRAME
    else:
        flags = pygame.RESIZABLE
        if platform.system() == "Windows":
            os.environ["SDL_VIDEO_CENTERED"] = "1"

        desktop_width = screen_width
        desktop_height = screen_height
        screen_width = min(desktop_width, max(960, int(desktop_width * 0.9)))
        screen_height = min(desktop_height, max(540, int(desktop_height * 0.9)))
    
    try:
        screen = pygame.display.set_mode((screen_width, screen_height), flags, display=target_monitor)
    except TypeError:
        # Anciennes versions de pygame ne supportent pas le paramètre display=
        screen = pygame.display.set_mode((screen_width, screen_height), flags)
    except Exception as e:
        logger.error(f"Error creating display on monitor {target_monitor}: {e}")
        screen = pygame.display.set_mode((screen_width, screen_height), flags)

    screen = sync_display_metrics(screen)
    screen_width, screen_height = screen.get_size()

    config.current_monitor = target_monitor

    logger.debug(
        f"Écran initialisé: {screen_width}x{screen_height} sur moniteur {target_monitor} "
        f"({'fullscreen' if is_fullscreen else 'windowed'})"
    )
    return screen

# Fond d'écran dégradé
def draw_gradient(screen, top_color, bottom_color, light_mode=None):
    """Dessine un fond dégradé vertical avec des couleurs vibrantes et texture de grain.
    En mode light, utilise une couleur unie pour de meilleures performances."""
    if light_mode is None:
        light_mode = get_light_mode()
    
    height = screen.get_height()
    width = screen.get_width()
    
    if light_mode:
        # Mode light: couleur unie (moyenne des deux couleurs)
        avg_color = (
            (top_color[0] + bottom_color[0]) // 2,
            (top_color[1] + bottom_color[1]) // 2,
            (top_color[2] + bottom_color[2]) // 2
        )
        screen.fill(avg_color)
        return
    
    top_color = pygame.Color(*top_color)
    bottom_color = pygame.Color(*bottom_color)
    
    # Dégradé principal
    for y in range(height):
        ratio = y / height
        color = top_color.lerp(bottom_color, ratio)
        pygame.draw.line(screen, color, (0, y), (width, y))
    
    # Ajouter une texture de grain subtile pour plus de profondeur
    grain_surface = pygame.Surface((width, height), pygame.SRCALPHA)
    random.seed(42)  # Seed fixe pour cohérence
    for _ in range(width * height // 200):  # Réduire la densité pour performance
        x = random.randint(0, width - 1)
        y = random.randint(0, height - 1)
        alpha = random.randint(5, 20)
        grain_surface.set_at((x, y), (255, 255, 255, alpha))
    screen.blit(grain_surface, (0, 0))


def draw_shadow(surface, rect, offset=6, alpha=120, light_mode=None):
    """Dessine une ombre portée pour un rectangle. Désactivé en mode light."""
    if light_mode is None:
        light_mode = get_light_mode()
    if light_mode:
        return None  # Pas d'ombre en mode light
    shadow = pygame.Surface((rect.width + offset, rect.height + offset), pygame.SRCALPHA)
    pygame.draw.rect(shadow, (0, 0, 0, alpha), (0, 0, rect.width + offset, rect.height + offset), border_radius=15)
    return shadow


def draw_glow_effect(screen, rect, color, intensity=80, size=10, light_mode=None):
    """Dessine un effet de glow autour d'un rectangle. Désactivé en mode light."""
    if light_mode is None:
        light_mode = get_light_mode()
    if light_mode:
        return  # Pas de glow en mode light
    glow = pygame.Surface((rect.width + size * 2, rect.height + size * 2), pygame.SRCALPHA)
    for i in range(size):
        alpha = int(intensity * (1 - i / size))
        pygame.draw.rect(glow, (*color[:3], alpha), 
                        (i, i, rect.width + (size - i) * 2, rect.height + (size - i) * 2), 
                        border_radius=15)
    screen.blit(glow, (rect.x - size, rect.y - size))

# Nouvelle fonction pour dessiner un bouton stylisé
def draw_stylized_button(screen, text, x, y, width, height, selected=False, light_mode=None):
    """Dessine un bouton moderne avec effet de survol, ombre et bordure arrondie.
    En mode light, utilise un style simplifié pour de meilleures performances."""
    if light_mode is None:
        light_mode = get_light_mode()
    
    button_color = THEME_COLORS["button_hover"] if selected else THEME_COLORS["button_idle"]
    
    if light_mode:
        # Mode light: bouton simple sans effets
        pygame.draw.rect(screen, button_color[:3], (x, y, width, height), border_radius=8)
        if selected:
            # Bordure simple pour indiquer la sélection
            pygame.draw.rect(screen, THEME_COLORS["neon"], (x, y, width, height), width=2, border_radius=8)
    else:
        # Mode normal avec tous les effets
        # Ombre portée subtile
        shadow_surf = pygame.Surface((width + 6, height + 6), pygame.SRCALPHA)
        pygame.draw.rect(shadow_surf, THEME_COLORS["shadow"], (3, 3, width, height), border_radius=12)
        screen.blit(shadow_surf, (x - 3, y - 3))
        
        button_surface = pygame.Surface((width, height), pygame.SRCALPHA)
        
        # Fond avec dégradé subtil pour bouton sélectionné
        if selected:
            # Créer le dégradé
            for i in range(height):
                ratio = i / height
                brightness = 1 + 0.2 * ratio
                r = min(255, int(button_color[0] * brightness))
                g = min(255, int(button_color[1] * brightness))
                b = min(255, int(button_color[2] * brightness))
                alpha = button_color[3] if len(button_color) > 3 else 255
                rect = pygame.Rect(0, i, width, 1)
                pygame.draw.rect(button_surface, (r, g, b, alpha), rect)
            
            # Appliquer les coins arrondis avec un masque
            mask_surface = pygame.Surface((width, height), pygame.SRCALPHA)
            pygame.draw.rect(mask_surface, (255, 255, 255, 255), (0, 0, width, height), border_radius=12)
            button_surface.blit(mask_surface, (0, 0), special_flags=pygame.BLEND_RGBA_MIN)
        else:
            pygame.draw.rect(button_surface, button_color, (0, 0, width, height), border_radius=12)
        
        # Reflet en haut
        highlight = pygame.Surface((width - 4, height // 3), pygame.SRCALPHA)
        highlight.fill(THEME_COLORS["highlight"])
        button_surface.blit(highlight, (2, 2))
        
        # Bordure
        pygame.draw.rect(button_surface, THEME_COLORS["border"], (0, 0, width, height), 2, border_radius=12)
        
        if selected:
            # Effet glow doux pour sélection
            glow_surface = pygame.Surface((width + 16, height + 16), pygame.SRCALPHA)
            for i in range(6):
                alpha = int(40 * (1 - i / 6))
                pygame.draw.rect(glow_surface, (*THEME_COLORS["glow"][:3], alpha), 
                               (i, i, width + 16 - i*2, height + 16 - i*2), border_radius=15)
            screen.blit(glow_surface, (x - 8, y - 8))
        
        screen.blit(button_surface, (x, y))
    
    # Réduire la police si le texte dépasse la largeur disponible, troncature en dernier recours
    available_width = width - 20  # Marge de 10px de chaque côté
    button_font, display_text = fit_font(text, 36, available_width)
    text_surface = button_font.render(display_text, True, THEME_COLORS["text"])
    
    text_rect = text_surface.get_rect(center=(x + width // 2, y + height // 2))
    screen.blit(text_surface, text_rect)

# Transition d'image lors de la sélection d'un système
def draw_validation_transition(screen, platform_index):
    """Affiche une animation de transition fluide pour la sélection d’une plateforme.
    Utilise le mapping par nom pour éviter les décalages d'image si l'ordre d'affichage
    diffère de l'ordre de stockage."""
    # Récupérer le nom affiché correspondant à l'index trié
    if platform_index < 0 or platform_index >= len(config.platforms):
        return
    platform_name = config.platforms[platform_index]
    platform_dict = getattr(config, 'platform_dict_by_name', {}).get(platform_name)
    if not platform_dict:
        # Fallback index direct si mapping absent
        try:
            platform_dict = config.platform_dicts[platform_index]
        except Exception:
            return
    image = load_system_image(platform_dict)
    if not image:
        return

    # Dimensions originales et calcul du ratio pour préserver les proportions
    orig_width, orig_height = image.get_width(), image.get_height()
    base_size = int(config.screen_width * 0.0781)  # ~150px pour 1920p
    ratio = min(base_size / orig_width, base_size / orig_height)  # Maintenir les proportions
    base_width = int(orig_width * ratio)
    base_height = int(orig_height * ratio)

    # Paramètres de l'animation
    start_time = pygame.time.get_ticks()
    duration = 1000  # Durée augmentée à 1 seconde
    fps = 60
    frame_time = 1000 / fps  # Temps par frame en ms

    while pygame.time.get_ticks() - start_time < duration:
        # Fond dégradé
        draw_app_background(screen)

        # Calcul de l'échelle avec une courbe sinusoïdale pour une transition fluide
        elapsed = pygame.time.get_ticks() - start_time
        progress = elapsed / duration
        # Courbe sinusoïdale pour une montée/descente douce
        scale = 1.5 + 1.0 * math.sin(math.pi * progress)  # Échelle de 1.5 à 2.5
        new_width = int(base_width * scale)
        new_height = int(base_height * scale)

        # Redimensionner l'image en préservant les proportions
        scaled_image = pygame.transform.smoothscale(image, (new_width, new_height))
        image_rect = scaled_image.get_rect(center=(config.screen_width // 2, config.screen_height // 2))

        # Effet de fondu (opacité de 50% à 100% puis retour à 50%)
        alpha = int(128 + 127 * math.cos(math.pi * progress))  # Opacité entre 128 et 255
        scaled_image.set_alpha(alpha)

        # Effet de glow néon pour l'image sélectionnée
        neon_color = THEME_COLORS["neon"]  # Cyan vif
        padding = 24
        neon_surface = pygame.Surface((new_width + 2 * padding, new_height + 2 * padding), pygame.SRCALPHA)
        pygame.draw.rect(neon_surface, neon_color + (40,), neon_surface.get_rect(), border_radius=24)
        pygame.draw.rect(neon_surface, neon_color + (100,), neon_surface.get_rect().inflate(-10, -10), border_radius=18)
        screen.blit(neon_surface, (image_rect.left - padding, image_rect.top - padding), special_flags=pygame.BLEND_RGBA_ADD)

        # Afficher l'image
        screen.blit(scaled_image, image_rect)
        pygame.display.flip()

        # Contrôler la fréquence de rendu
        pygame.time.wait(int(frame_time))

    # Afficher l'image finale sans effet pour une transition propre
    draw_app_background(screen)
    final_image = pygame.transform.smoothscale(image, (base_width, base_height))
    final_image.set_alpha(255)  # Opacité complète
    final_rect = final_image.get_rect(center=(config.screen_width // 2, config.screen_height // 2))
    screen.blit(final_image, final_rect)
    pygame.display.flip()

# Écran de chargement
def draw_loading_screen(screen):
    """Affiche l’écran de chargement avec un style moderne."""
    disclaimer_lines = [
        _("welcome_message"),
        _("disclaimer_line1"),
        _("disclaimer_line2"),
        _("disclaimer_line3"),
        _("disclaimer_line4"),
        _("disclaimer_line5"),
    ]

    margin_horizontal = int(config.screen_width * 0.025)
    padding_vertical = int(config.screen_height * 0.0185)
    padding_between = int(config.screen_height * 0.0074)
    border_radius = 16
    border_width = 3
    shadow_offset = 6

    line_height = config.small_font.get_height() + padding_between
    total_height = line_height * len(disclaimer_lines) - padding_between
    rect_width = config.screen_width - 2 * margin_horizontal
    rect_height = total_height + 2 * padding_vertical
    rect_x = margin_horizontal
    rect_y = int(config.screen_height * 0.0185)

    shadow_rect = pygame.Rect(rect_x + shadow_offset, rect_y + shadow_offset, rect_width, rect_height)
    shadow_surface = pygame.Surface((rect_width, rect_height), pygame.SRCALPHA)
    pygame.draw.rect(shadow_surface, (0, 0, 0, 100), shadow_surface.get_rect(), border_radius=border_radius)
    screen.blit(shadow_surface, shadow_rect.topleft)

    disclaimer_rect = pygame.Rect(rect_x, rect_y, rect_width, rect_height)
    disclaimer_surface = pygame.Surface((rect_width, rect_height), pygame.SRCALPHA)
    pygame.draw.rect(disclaimer_surface, THEME_COLORS["button_idle"], disclaimer_surface.get_rect(), border_radius=border_radius)
    screen.blit(disclaimer_surface, disclaimer_rect.topleft)

    pygame.draw.rect(screen, THEME_COLORS["border"], disclaimer_rect, border_width, border_radius=border_radius)

    max_text_width = rect_width - 2 * padding_vertical
    for i, line in enumerate(disclaimer_lines):
        wrapped_lines = wrap_text(line, config.small_font, max_text_width)
        for j, wrapped_line in enumerate(wrapped_lines):
            text_surface = config.small_font.render(wrapped_line, True, THEME_COLORS["title_text"])
            text_rect = text_surface.get_rect(center=(
                config.screen_width // 2,
                rect_y + padding_vertical + (i * len(wrapped_lines) + j + 0.5) * line_height - padding_between // 2
            ))
            screen.blit(text_surface, text_rect)

    loading_y = rect_y + rect_height + int(config.screen_height * 0.0926)
    text = config.small_font.render(
        truncate_text_middle(f"{config.current_loading_system}", config.small_font, config.screen_width - 2 * margin_horizontal, is_filename=False),
        True,
        THEME_COLORS["text"]
    )
    text_rect = text.get_rect(center=(config.screen_width // 2, loading_y))
    screen.blit(text, text_rect)

    progress_text = config.small_font.render(_("loading_progress").format(int(config.loading_progress)), True, THEME_COLORS["text"])
    progress_rect = progress_text.get_rect(center=(config.screen_width // 2, loading_y + int(config.screen_height * 0.0463)))
    screen.blit(progress_text, progress_rect)

    bar_width = int(config.screen_width * 0.2083)
    bar_height = int(config.screen_height * 0.037)
    bar_y = loading_y + int(config.screen_height * 0.0926)
    progress_width = (bar_width * config.loading_progress) / 100
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (config.screen_width // 2 - bar_width // 2, bar_y, bar_width, bar_height), border_radius=8)
    pygame.draw.rect(screen, THEME_COLORS["fond_lignes"], (config.screen_width // 2 - bar_width // 2, bar_y, progress_width, bar_height), border_radius=8)

    detail_lines = getattr(config, 'loading_detail_lines', []) or []
    detail_y = bar_y + bar_height + 14
    max_detail_width = config.screen_width - 2 * margin_horizontal
    rendered_lines = []
    for detail_line in detail_lines:
        if not detail_line:
            continue
        rendered_lines.append(truncate_text_middle(str(detail_line), config.small_font, max_detail_width, is_filename=False))

    for index, detail_line in enumerate(rendered_lines[:3]):
        detail_surface = config.small_font.render(detail_line, True, THEME_COLORS["title_text"])
        detail_rect = detail_surface.get_rect(center=(config.screen_width // 2, detail_y + index * (config.small_font.get_height() + 4)))
        screen.blit(detail_surface, detail_rect)

# Écran d'erreur
def draw_error_screen(screen):
    """Affiche l’écran d’erreur avec un style moderne."""
    wrapped_message = wrap_text(config.error_message, config.small_font, config.screen_width - 80)
    line_height = config.small_font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 80
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    screen.blit(OVERLAY, (0, 0))
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    for i, line in enumerate(wrapped_message):
        text = config.small_font.render(line, True, THEME_COLORS["error_text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    draw_stylized_button(screen, _("button_OK"), rect_x + rect_width // 2 - 80, rect_y + text_height + margin_top_bottom, 160, button_height, selected=True)

# Récupérer les noms d'affichage des contrôles
def get_control_display(action, default):
    """Récupère le nom d'affichage d'une action depuis controls_config."""
    keyboard_defaults = {
        "confirm": "Enter",
        "cancel": _("key_escape"),
        "left": "←",
        "right": "→",
        "up": "↑",
        "down": "↓",
        "start": "AltGR",
        "clear_history": "X",
        "history": "H",
        "page_up": "Page+",
        "page_down": "Page-",
        "filter": "F",
        "delete": "Backspace",
        "space": _("key_space"),
    }
    keyboard_default = keyboard_defaults.get(action)
    if not config.controls_config:
        logger.warning(f"controls_config vide pour l'action {action}, utilisation de la valeur par défaut")
        return keyboard_default or default
    
    control_config = config.controls_config.get(action, {})
    control_type = control_config.get('type', '')

    if getattr(config, 'keyboard', False) and control_type != 'key' and keyboard_default:
        return keyboard_default

    # Échap et Espace suivent la langue, même si controls.json contient un autre libellé
    if control_type == 'key':
        translated_key = {pygame.K_ESCAPE: _("key_escape"), pygame.K_SPACE: _("key_space")}.get(control_config.get('key'))
        if translated_key:
            return translated_key

    # Si un libellé personnalisé est défini dans controls.json, on le privilégie
    custom_label = control_config.get('display')
    if isinstance(custom_label, str) and custom_label.strip():
        return custom_label
    
    # Générer le nom d'affichage basé sur la configuration réelle
    if control_type == 'key':
        key_code = control_config.get('key')
        key_names = {
            pygame.K_RETURN: "Enter",
            pygame.K_ESCAPE: "Esc/Echap",
            pygame.K_SPACE: "Espace",
            pygame.K_UP: "↑",
            pygame.K_DOWN: "↓",
            pygame.K_LEFT: "←",
            pygame.K_RIGHT: "→",
            pygame.K_BACKSPACE: "Backspace",
            pygame.K_TAB: "Tab",
            pygame.K_LALT: "Alt",
            pygame.K_RALT: "AltGR",
            pygame.K_LCTRL: "LCtrl",
            pygame.K_RCTRL: "RCtrl",
            pygame.K_LSHIFT: "LShift",
            pygame.K_RSHIFT: "RShift",
            pygame.K_LMETA: "LMeta",
            pygame.K_RMETA: "RMeta",
            pygame.K_CAPSLOCK: "Verr Maj",
            pygame.K_NUMLOCK: "Verr Num",
            pygame.K_SCROLLOCK: "Verr Def",
            pygame.K_a: "A",
            pygame.K_b: "B",
            pygame.K_c: "C",
            pygame.K_d: "D",
            pygame.K_e: "E",
            pygame.K_f: "F",
            pygame.K_g: "G",
            pygame.K_h: "H",
            pygame.K_i: "I",
            pygame.K_j: "J",
            pygame.K_k: "K",
            pygame.K_l: "L",
            pygame.K_m: "M",
            pygame.K_n: "N",
            pygame.K_o: "O",
            pygame.K_p: "P",
            pygame.K_q: "Q",
            pygame.K_r: "R",
            pygame.K_s: "S",
            pygame.K_t: "T",
            pygame.K_u: "U",
            pygame.K_v: "V",
            pygame.K_w: "W",
            pygame.K_x: "X",
            pygame.K_y: "Y",
            pygame.K_z: "Z",
            pygame.K_0: "0",
            pygame.K_1: "1",
            pygame.K_2: "2",
            pygame.K_3: "3",
            pygame.K_4: "4",
            pygame.K_5: "5",
            pygame.K_6: "6",
            pygame.K_7: "7",
            pygame.K_8: "8",
            pygame.K_9: "9",
            pygame.K_KP0: "Num 0",
            pygame.K_KP1: "Num 1",
            pygame.K_KP2: "Num 2",
            pygame.K_KP3: "Num 3",
            pygame.K_KP4: "Num 4",
            pygame.K_KP5: "Num 5",
            pygame.K_KP6: "Num 6",
            pygame.K_KP7: "Num 7",
            pygame.K_KP8: "Num 8",
            pygame.K_KP9: "Num 9",
            pygame.K_KP_PERIOD: "Num .",
            pygame.K_KP_DIVIDE: "Num /",
            pygame.K_KP_MULTIPLY: "Num *",
            pygame.K_KP_MINUS: "Num -",
            pygame.K_KP_PLUS: "Num +",
            pygame.K_KP_ENTER: "Num Enter",
            pygame.K_KP_EQUALS: "Num =",
            pygame.K_F1: "F1",
            pygame.K_F2: "F2",
            pygame.K_F3: "F3",
            pygame.K_F4: "F4",
            pygame.K_F5: "F5",
            pygame.K_F6: "F6",
            pygame.K_F7: "F7",
            pygame.K_F8: "F8",
            pygame.K_F9: "F9",
            pygame.K_F10: "F10",
            pygame.K_F11: "F11",
            pygame.K_F12: "F12",
            pygame.K_F13: "F13",
            pygame.K_F14: "F14",
            pygame.K_F15: "F15",
            pygame.K_INSERT: "Inser",
            pygame.K_DELETE: "Suppr",
            pygame.K_HOME: "Debut",
            pygame.K_END: "Fin",
            pygame.K_PAGEUP: "Page+",
            pygame.K_PAGEDOWN: "Page-",
            pygame.K_PRINT: "Printscreen",
            pygame.K_SYSREQ: "SysReq",
            pygame.K_BREAK: "Pause",
            pygame.K_PAUSE: "Pause",
            pygame.K_BACKQUOTE: "`",
            pygame.K_MINUS: "-",
            pygame.K_EQUALS: "=",
            pygame.K_LEFTBRACKET: "[",
            pygame.K_RIGHTBRACKET: "]",
            pygame.K_BACKSLASH: "\\",
            pygame.K_SEMICOLON: ";",
            pygame.K_QUOTE: "'",
            pygame.K_COMMA: ",",
            pygame.K_PERIOD: ".",
            pygame.K_SLASH: "/",
        }
        return key_names.get(key_code, chr(key_code) if 32 <= key_code <= 126 else f"Key{key_code}")
    
    elif control_type == 'button':
        button_id = control_config.get('button')
        # Étendre le mapping pour couvrir plus de manettes (incl. Trimui)
        button_names = {
            0: "A", 1: "B", 2: "X", 3: "Y",
            4: "LB", 5: "RB",
            6: "Select", 7: "Start",
            8: "Select", 9: "Start",
            10: "L3", 11: "R3",
        }
        return button_names.get(button_id, f"Btn{button_id}")
    
    elif control_type == 'hat':
        hat_value = control_config.get('value', (0, 0))
        hat_names = {
            (0, 1): "D↑", (0, -1): "D↓",
            (-1, 0): "D←", (1, 0): "D→"
        }
        return hat_names.get(tuple(hat_value) if isinstance(hat_value, list) else hat_value, "D-Pad")
    
    elif control_type == 'axis':
        axis_id = control_config.get('axis')
        direction = control_config.get('direction')
        axis_names = {
            (0, -1): "J←", (0, 1): "J→",
            (1, -1): "J↑", (1, 1): "J↓"
        }
        return axis_names.get((axis_id, direction), f"Joy{axis_id}")
    
    # Fallback vers l'ancien système ou valeur par défaut
    return control_config.get('display', default)

# Cache pour les images des plateformes
platform_images_cache = {}
_BADGE_FONT_CACHE = {}


def _get_badge_font(size):
    size = max(10, int(size))
    family_id = config.FONT_FAMILIES[config.current_font_family_index] if 0 <= config.current_font_family_index < len(config.FONT_FAMILIES) else "pixel"
    cache_key = (family_id, size)
    if cache_key in _BADGE_FONT_CACHE:
        return _BADGE_FONT_CACHE[cache_key]

    try:
        if family_id == "pixel":
            path = os.path.join(config.APP_FOLDER, "assets", "fonts", "Pixel-UniCode.ttf")
            font = pygame.font.Font(path, size)
        else:
            try:
                font = pygame.font.SysFont("dejavusans", size)
            except Exception:
                font = pygame.font.SysFont("dejavu sans", size)
    except Exception:
        font = config.tiny_font

    _BADGE_FONT_CACHE[cache_key] = font
    return font


def _find_adaptive_badge_font_size(lines, max_text_width, min_font_size=10, max_font_size=None):
    footer_font_scale = config.accessibility_settings.get("footer_font_scale", 1.0)
    nominal_size = max(min_font_size, int(20 * footer_font_scale))
    if max_font_size:
        nominal_size = max(min_font_size, min(nominal_size, int(max_font_size)))
    for size in range(nominal_size, min_font_size - 1, -2):
        candidate_font = _get_badge_font(size)
        if all(candidate_font.size(line)[0] <= max_text_width for line in lines):
            return size
    return min_font_size


def get_header_badge_font_size(lines, max_badge_width, padding_x=12, min_font_size=10):
    clean_lines = [line for line in lines if isinstance(line, str) and line]
    if not clean_lines or not max_badge_width:
        return None
    max_text_width = max(40, max_badge_width - padding_x * 2)
    return _find_adaptive_badge_font_size(clean_lines, max_text_width, min_font_size)


def _get_adaptive_badge_layout(lines, base_font, max_badge_width=None, padding_x=12, min_font_size=10, max_font_size=None):
    clean_lines = [line for line in lines if isinstance(line, str) and line]
    if not clean_lines:
        return base_font, []
    if not max_badge_width:
        return base_font, clean_lines

    max_text_width = max(40, max_badge_width - padding_x * 2)
    font_size = _find_adaptive_badge_font_size(clean_lines, max_text_width, min_font_size, max_font_size)
    font = _get_badge_font(font_size)
    if all(font.size(line)[0] <= max_text_width for line in clean_lines):
        return font, clean_lines

    fitted_lines = [truncate_text_end(line, font, max_text_width) for line in clean_lines]
    return font, fitted_lines


def _fit_badge_lines(lines, font, max_badge_width=None, padding_x=12, max_font_size=None):
    _, fitted_lines = _get_adaptive_badge_layout(lines, font, max_badge_width=max_badge_width, padding_x=padding_x, max_font_size=max_font_size)
    return fitted_lines


def measure_header_badge(lines, font=None, max_badge_width=None, padding_x=12, padding_y=8, line_gap=4, max_font_size=None):
    header_font = font or config.tiny_font
    header_font, fitted_lines = _get_adaptive_badge_layout(lines, header_font, max_badge_width=max_badge_width, padding_x=padding_x, max_font_size=max_font_size)
    if not fitted_lines:
        return 0, 0, []

    text_surfaces = [header_font.render(line, True, THEME_COLORS["text"]) for line in fitted_lines]
    content_width = max((surface.get_width() for surface in text_surfaces), default=0)
    content_height = sum(surface.get_height() for surface in text_surfaces) + max(0, len(text_surfaces) - 1) * line_gap
    badge_width = content_width + padding_x * 2
    badge_height = content_height + padding_y * 2
    return badge_width, badge_height, fitted_lines


def draw_header_badge(screen, lines, badge_x, badge_y, light_mode=False, font=None, max_badge_width=None, padding_x=12, padding_y=8, line_gap=4, max_font_size=None):
    """Affiche une cartouche compacte de texte dans l'en-tete."""
    header_font = font or config.tiny_font
    header_font, _ = _get_adaptive_badge_layout(lines, header_font, max_badge_width=max_badge_width, padding_x=padding_x, max_font_size=max_font_size)
    badge_width, badge_height, fitted_lines = measure_header_badge(
        lines,
        font=header_font,
        max_badge_width=max_badge_width,
        padding_x=padding_x,
        padding_y=padding_y,
        line_gap=line_gap,
        max_font_size=max_font_size,
    )
    if not fitted_lines:
        return

    text_surfaces = [header_font.render(line, True, THEME_COLORS["text"]) for line in fitted_lines]

    if light_mode:
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (badge_x, badge_y, badge_width, badge_height), border_radius=12)
    else:
        shadow = pygame.Surface((badge_width + 8, badge_height + 8), pygame.SRCALPHA)
        pygame.draw.rect(shadow, (0, 0, 0, 110), (4, 4, badge_width, badge_height), border_radius=12)
        screen.blit(shadow, (badge_x - 4, badge_y - 4))

        badge_surface = pygame.Surface((badge_width, badge_height), pygame.SRCALPHA)
        pygame.draw.rect(badge_surface, THEME_COLORS["button_idle"], (0, 0, badge_width, badge_height), border_radius=12)
        highlight = pygame.Surface((badge_width - 6, max(10, badge_height // 3)), pygame.SRCALPHA)
        highlight.fill((255, 255, 255, 18))
        badge_surface.blit(highlight, (3, 3))
        screen.blit(badge_surface, (badge_x, badge_y))

    pygame.draw.rect(screen, THEME_COLORS["border"], (badge_x, badge_y, badge_width, badge_height), 2, border_radius=12)

    current_y = badge_y + padding_y
    for surface in text_surfaces:
        line_x = badge_x + (badge_width - surface.get_width()) // 2
        screen.blit(surface, (line_x, current_y))
        current_y += surface.get_height() + line_gap


def get_platform_header_info_lines(max_badge_width=None, include_details=True, max_font_size=None):
    """Retourne les lignes du cartouche version/controleur/IP, adaptees a une largeur max."""
    lines = [f"v{config.app_version}"]

    if not include_details:
        return _fit_badge_lines(lines, config.tiny_font, max_badge_width, padding_x=12, max_font_size=max_font_size)

    device_name = (getattr(config, 'controller_device_name', '') or '').strip()
    if device_name:
        lines.append(device_name)

    network_ip = ""
    system_info = getattr(config, 'SYSTEM_INFO', None)
    if isinstance(system_info, dict):
        network_ip = (system_info.get('network_ip', '') or '').strip()
    if network_ip:
        lines.append(network_ip)

    return _fit_badge_lines(lines, config.tiny_font, max_badge_width, padding_x=12, max_font_size=max_font_size)


def _format_disk_size_gb(size_bytes):
    gb_value = size_bytes / (1024 ** 3)
    if gb_value >= 100:
        return f"{gb_value:.0f} GB"
    if gb_value >= 10:
        return f"{gb_value:.1f} GB"
    return f"{gb_value:.2f} GB"


def get_default_disk_space_line():
    """Retourne l'espace disque libre du dossier ROMs par defaut sous forme 'Disk : libre/total(percent libre)'."""
    try:
        target_path = getattr(config, 'ROMS_FOLDER', '') or ''
        if not target_path:
            return ""

        resolved_path = os.path.abspath(target_path)
        while resolved_path and not os.path.exists(resolved_path):
            parent_path = os.path.dirname(resolved_path)
            if not parent_path or parent_path == resolved_path:
                break
            resolved_path = parent_path

        if not os.path.exists(resolved_path):
            return ""

        usage = get_disk_usage(resolved_path)
        if usage is None:
            return ""
        free_bytes = max(0, usage.free)
        free_percent = int(round((free_bytes / usage.total) * 100)) if usage.total > 0 else 0
        free_label = _("disk_percent_free") if _ else "free"
        return f"[HDD] {_format_disk_size_gb(free_bytes)}/{_format_disk_size_gb(usage.total)} ({free_percent}% {free_label})"
    except Exception:
        return ""


def get_display_resolution_line():
    """Retourne la resolution d'affichage pour le cartouche gauche de la page plateformes."""
    try:
        system_info = getattr(config, 'SYSTEM_INFO', None)
        if isinstance(system_info, dict):
            display_resolution = (system_info.get('display_resolution', '') or '').strip()
            if display_resolution:
                return f"Res : {display_resolution}"
    except Exception:
        pass

    try:
        if getattr(config, 'screen_width', 0) and getattr(config, 'screen_height', 0):
            return f"Res : {config.screen_width}x{config.screen_height}"
    except Exception:
        pass

    return ""


def _get_source_count_text(count):
    template = _("web_source_count")
    if template == "web_source_count":
        template = "{0} sources"
    return template.format(count)


def get_platform_corner_badge_rect(container_rect, count_text):
    """Zone du badge d'angle, partagee par le nombre de sources et le badge source."""
    badge_font = config.tiny_font or config.small_font or config.font
    if badge_font.size(count_text)[0] + 7 * 2 > container_rect.width * 0.4:
        radius = max(12, min(16, container_rect.width // 10))
        return "dot", pygame.Rect(container_rect.right - 2 - radius, container_rect.top + 2 - radius, radius * 2, radius * 2)
    size = badge_font.get_height() + 8
    return "pill", pygame.Rect(container_rect.right - size - 6, container_rect.top + 6, size, size)


def draw_platform_source_badge(screen, platform_name, container_rect):
    source_key = get_platform_source_badge_key(platform_name)
    if not source_key:
        return

    _, corner_rect = get_platform_corner_badge_rect(container_rect, _get_source_count_text(2))
    badge_surface = get_platform_source_badge_surface(source_key, corner_rect.width)
    if badge_surface is None:
        return

    screen.blit(badge_surface, corner_rect.topleft)


def draw_platform_header_info(screen, light_mode=False, badge_x=None, max_badge_width=None, include_details=True, max_font_size=None):
    """Affiche version, controleur connecte et IP reseau dans un cartouche en haut a droite."""
    lines = get_platform_header_info_lines(max_badge_width, include_details=include_details, max_font_size=max_font_size)
    badge_width, _, fitted_lines = measure_header_badge(lines, font=config.tiny_font, max_badge_width=max_badge_width, max_font_size=max_font_size)
    if not fitted_lines:
        return
    if badge_x is None:
        badge_x = config.screen_width - badge_width - 14
    badge_y = 10
    draw_header_badge(screen, fitted_lines, badge_x, badge_y, light_mode, font=config.tiny_font, max_badge_width=max_badge_width, max_font_size=max_font_size)


def get_platform_header_badge_layout(screen_width, left_lines=None, right_lines=None, center_min_width=None, header_margin_x=14, header_gap=None):
    """Calcule une repartition responsive des 3 cartouches d'en-tete avec priorite au cartouche droit."""
    if header_gap is None:
        header_gap = max(10, int(screen_width * 0.01))
    if center_min_width is None:
        center_min_width = max(160, int(screen_width * 0.18))

    left_lines = left_lines or []
    right_lines = right_lines or []

    available_width = screen_width - 2 * header_margin_x
    gap_count = (1 if left_lines else 0) + (1 if right_lines else 0)
    available_without_gaps = max(120, available_width - gap_count * header_gap)

    left_target = max(160, int(screen_width * 0.28)) if left_lines else 0
    right_target = max(220, int(screen_width * 0.26)) if right_lines else 0

    if left_lines and right_lines:
        max_side_total = max(120, available_without_gaps - center_min_width)
        desired_side_total = left_target + right_target
        if desired_side_total > max_side_total:
            scale = max_side_total / desired_side_total if desired_side_total > 0 else 1.0
            left_target = max(140, int(left_target * scale))
            right_target = max(180, int(right_target * scale))

            overflow = left_target + right_target - max_side_total
            if overflow > 0:
                left_reduction = min(overflow, max(0, left_target - 140))
                left_target -= left_reduction
                overflow -= left_reduction
            if overflow > 0:
                right_target = max(160, right_target - overflow)

    elif left_lines:
        left_target = max(160, min(left_target, available_without_gaps - center_min_width))
    elif right_lines:
        right_target = max(180, min(right_target, available_without_gaps - center_min_width))

    return {
        "header_gap": header_gap,
        "center_min_width": center_min_width,
        "left_max_width": left_target,
        "right_max_width": right_target,
    }

# Grille des systèmes
def draw_platform_grid(screen):
    """Affiche la grille des plateformes avec un style moderne et fluide."""
    global platform_images_cache
    
    # Vérifier si le mode performance est activé
    from rgsx_settings import get_light_mode
    light_mode = get_light_mode()
    
    platform_groups = getattr(config, "platform_groups", [])
    if not platform_groups or config.selected_platform >= len(platform_groups):
        platform_name = _("platform_no_platform")
        selected_platform_keys = []
        logger.warning("Aucune plateforme ou selected_platform hors limites")
    else:
        selected_group = platform_groups[config.selected_platform]
        selected_platform_keys = selected_group.get("platforms", [])
        platform_name = selected_group.get("display_name", _("platform_no_platform"))
    
    # Affichage du titre avec animation subtile
    # Afficher le nombre total de jeux disponibles (tous systèmes) pour cohérence avec l'écran jeux
    # Nombre de jeux pour la plateforme sélectionnée (utilise le cache pre-calculé si disponible)
    games_count = getattr(config, "games_count", {})
    game_count = sum(
        int(games_count.get(platform_key, 0) or 0)
        for platform_key in selected_platform_keys
    ) if isinstance(games_count, dict) else 0
    title_text = f"{platform_name}  ({game_count})" if game_count > 0 else f"{platform_name}"

    header_margin_x = 14
    center_badge_min_width = max(160, int(config.screen_width * 0.18))
    header_y = 10
    num_cols = getattr(config, 'GRID_COLS', 3)
    num_rows = getattr(config, 'GRID_ROWS', 4)

    total_pages = 0
    left_badge_lines = []
    left_badge_width = 0
    left_badge_height = 0
    page_indicator_text = ""

    # Effet de pulsation subtil pour le titre - calculé une seule fois par frame
    current_time = pygame.time.get_ticks()

    visible_platforms = list(platform_groups)

    # Ajuster selected_platform et current_platform/page si liste réduite
    if config.selected_platform >= len(visible_platforms):
        config.selected_platform = max(0, len(visible_platforms) - 1)
    systems_per_page = num_cols * num_rows
    if systems_per_page <= 0:
        systems_per_page = 1
    config.current_page = config.selected_platform // systems_per_page if systems_per_page else 0

    total_pages = (len(visible_platforms) + systems_per_page - 1) // systems_per_page
    left_badge_candidate_lines = []
    if total_pages > 1:
        page_indicator_text = _("platform_page").format(config.current_page + 1, total_pages)
        left_badge_candidate_lines.append(page_indicator_text)

    disk_space_line = get_default_disk_space_line()
    if disk_space_line:
        left_badge_candidate_lines.append(disk_space_line)

    display_resolution_line = get_display_resolution_line()
    if display_resolution_line:
        left_badge_candidate_lines.append(display_resolution_line)

    right_badge_raw_lines = get_platform_header_info_lines(None, include_details=True)
    header_layout = get_platform_header_badge_layout(
        config.screen_width,
        left_lines=left_badge_candidate_lines,
        right_lines=right_badge_raw_lines,
        center_min_width=center_badge_min_width,
        header_margin_x=header_margin_x,
    )
    header_gap = header_layout["header_gap"]
    left_badge_max_width = header_layout["left_max_width"]
    right_badge_max_width = header_layout["right_max_width"]

    left_badge_width, left_badge_height, left_badge_lines = measure_header_badge(
        left_badge_candidate_lines,
        font=config.tiny_font,
        max_badge_width=left_badge_max_width,
    )
    left_header_font_size = get_header_badge_font_size(left_badge_candidate_lines, left_badge_max_width)

    right_badge_lines = get_platform_header_info_lines(right_badge_max_width, include_details=True, max_font_size=left_header_font_size)
    right_badge_width, right_badge_height, right_badge_lines = measure_header_badge(
        right_badge_lines,
        font=config.tiny_font,
        max_badge_width=right_badge_max_width,
        max_font_size=left_header_font_size,
    )
    center_left = header_margin_x + (left_badge_width + header_gap if left_badge_lines else 0)
    center_right = config.screen_width - header_margin_x - (right_badge_width + header_gap if right_badge_lines else 0)
    center_badge_max_width = max(center_badge_min_width, center_right - center_left)

    center_font_candidates = [config.title_font, config.search_font, config.font, config.small_font]
    center_font = config.small_font
    center_line = title_text
    center_padding_x = 18
    center_padding_y = 10
    center_line_gap = 4

    for candidate_font in center_font_candidates:
        raw_width = candidate_font.size(title_text)[0] + center_padding_x * 2
        if raw_width <= center_badge_max_width:
            center_font = candidate_font
            center_line = title_text
            break
    else:
        center_font = None
        title_nominal_size = max(10, int(48 * config.accessibility_settings.get("font_scale", 1.0)))
        for size in range(title_nominal_size, 9, -2):
            candidate_font = _get_badge_font(size)
            if candidate_font.size(title_text)[0] + center_padding_x * 2 <= center_badge_max_width:
                center_font = candidate_font
                center_line = title_text
                break
        if center_font is None:
            center_font = center_font_candidates[-1]
            center_line = truncate_text_end(title_text, center_font, max(80, center_badge_max_width - center_padding_x * 2))

    title_surface = center_font.render(center_line, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect()
    title_rect_inflated = title_rect.inflate(center_padding_x * 2, center_padding_y * 2)
    title_rect_inflated.x = center_left + max(0, (center_badge_max_width - title_rect_inflated.width) // 2)
    title_rect_inflated.y = header_y
    title_rect.center = title_rect_inflated.center

    if not light_mode:
        # Mode normal : effets visuels complets
        pulse_factor = 0.08 * (1 + math.sin(current_time / 400))
        
        # Ombre portée pour le titre
        shadow_surf = pygame.Surface((title_rect_inflated.width + 12, title_rect_inflated.height + 12), pygame.SRCALPHA)
        pygame.draw.rect(shadow_surf, (0, 0, 0, 140), (6, 6, title_rect_inflated.width, title_rect_inflated.height), border_radius=16)
        screen.blit(shadow_surf, (title_rect_inflated.left - 6, title_rect_inflated.top - 6))
        
        # Glow multicouche pour le titre
        for i in range(2):
            glow_size = title_rect_inflated.inflate(15 + i * 8, 15 + i * 8)
            title_glow = pygame.Surface((glow_size.width, glow_size.height), pygame.SRCALPHA)
            alpha = int((30 + 20 * pulse_factor) * (1 - i / 2))
            pygame.draw.rect(title_glow, (*THEME_COLORS["neon"][:3], alpha), 
                            title_glow.get_rect(), border_radius=16 + i * 2)
            screen.blit(title_glow, (title_rect_inflated.left - 8 - i * 4, title_rect_inflated.top - 8 - i * 4))
        
        # Fond du titre avec dégradé
        title_bg = pygame.Surface((title_rect_inflated.width, title_rect_inflated.height), pygame.SRCALPHA)
        for i in range(title_rect_inflated.height):
            ratio = i / title_rect_inflated.height
            alpha = min(255, int(THEME_COLORS["button_idle"][3] * (1 + ratio * 0.1)))
            pygame.draw.line(title_bg, (*THEME_COLORS["button_idle"][:3], alpha), 
                            (0, i), (title_rect_inflated.width, i))
        screen.blit(title_bg, title_rect_inflated.topleft)
        
        # Reflet en haut du titre
        highlight = pygame.Surface((title_rect_inflated.width - 8, title_rect_inflated.height // 3), pygame.SRCALPHA)
        highlight.fill((255, 255, 255, 25))
        screen.blit(highlight, (title_rect_inflated.left + 4, title_rect_inflated.top + 4))
        
        pygame.draw.rect(screen, THEME_COLORS["border"], title_rect_inflated, 2, border_radius=14)
    else:
        # Mode performance : rendu simplifié
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=14)
        pygame.draw.rect(screen, THEME_COLORS["border"], title_rect_inflated, 2, border_radius=14)
    
    screen.blit(title_surface, title_rect)

    # Configuration de la grille - calculée une seule fois
    margin_left = int(config.screen_width * 0.026)
    margin_right = int(config.screen_width * 0.026)
    header_bottom = title_rect_inflated.bottom
    if left_badge_lines:
        header_bottom = max(header_bottom, header_y + left_badge_height)
    if right_badge_lines:
        header_bottom = max(header_bottom, header_y + right_badge_height)
    header_clearance = max(20, int(config.screen_height * 0.03))
    margin_top = max(int(config.screen_height * 0.140), header_bottom + header_clearance)
    footer_height = 70
    min_footer_gap = max(12, int(config.screen_height * 0.018))
    footer_reserved = max(footer_height + min_footer_gap, int(config.screen_height * 0.118))
    margin_bottom = footer_reserved
    if config.screen_height <= 600:
        # Le footer a une taille de police fixe : sur petit écran, la zone réservée peut être bien plus petite.
        footer_scale = config.accessibility_settings.get("footer_font_scale", 1.0)
        footer_line_height = max(int(20 * footer_scale), config.tiny_font.get_height() if config.tiny_font else 20)
        margin_bottom = footer_line_height + 24
    systems_per_page = num_cols * num_rows

    available_width = config.screen_width - margin_left - margin_right
    available_height = config.screen_height - margin_top - margin_bottom

    # Calculer la taille des cellules en tenant compte de l'espace nécessaire pour le glow
    # Réduire la taille effective pour laisser de l'espace entre les éléments
    col_width = available_width // num_cols
    row_height = available_height // num_rows
    
    # Calculer la taille du container basée sur la cellule la plus petite
    cell_size = min(col_width, row_height)
    container_size = int(cell_size * 0.82)
    
    # Keep a visible gutter around every card, including on dense grids.
    cell_padding = max(12, int(cell_size * 0.12))
    # Sur petite hauteur, la gouttière verticale est réduite pour donner plus de hauteur aux cartes.
    cell_padding_y = max(8, int(row_height * 0.1)) if config.screen_height <= 600 else cell_padding

    x_positions = [margin_left + col_width * i + col_width // 2 for i in range(num_cols)]

    first_row_center = margin_top + row_height // 2
    last_row_center = config.screen_height - margin_bottom - row_height // 2
    if num_rows <= 1:
        y_positions = [margin_top + available_height // 2]
    elif last_row_center <= first_row_center:
        y_positions = [margin_top + row_height * i + row_height // 2 for i in range(num_rows)]
    else:
        row_step = (last_row_center - first_row_center) / (num_rows - 1)
        y_positions = [int(first_row_center + row_step * i) for i in range(num_rows)]

    if left_badge_lines:
        draw_header_badge(
            screen,
            left_badge_lines,
            header_margin_x,
            header_y,
            light_mode,
            font=config.tiny_font,
            max_badge_width=left_badge_max_width,
            max_font_size=left_header_font_size,
        )

    if right_badge_lines:
        right_badge_x = config.screen_width - right_badge_width - header_margin_x
        draw_platform_header_info(
            screen,
            light_mode,
            badge_x=right_badge_x,
            max_badge_width=right_badge_max_width,
            include_details=True,
            max_font_size=left_header_font_size,
        )

    # Calculer une seule fois la pulsation pour les éléments sélectionnés (réduite)
    if not light_mode:
        pulse = 0.05 * math.sin(current_time / 300)  # Réduit de 0.1 à 0.05
        glow_intensity = 40 + int(30 * math.sin(current_time / 300))
    else:
        pulse = 0
        glow_intensity = 0
    
    # Pré-calcul des images pour optimiser le rendu
    start_idx = config.current_page * systems_per_page
    platform_dict_by_name = getattr(config, "platform_dict_by_name", {})
    page_entries = [
        platform_dict_by_name.get(group.get("platforms", [""])[0])
        for group in visible_platforms[start_idx:start_idx + systems_per_page]
        if group.get("platforms")
    ]
    preload_platform_images([entry for entry in page_entries if isinstance(entry, dict)])
    for idx in range(start_idx, start_idx + systems_per_page):
        if idx >= len(visible_platforms):
            break
        grid_idx = idx - start_idx
        row = grid_idx // num_cols
        col = grid_idx % num_cols
        x = x_positions[col]
        y = y_positions[row]
        
        # Animation fluide pour l'item sélectionné (réduite pour éviter chevauchement)
        is_selected = idx == config.selected_platform
        if light_mode:
            # Mode performance : pas d'animation, taille fixe
            scale_base = 1.0
            scale = 1.0
        else:
            # Mode normal : animation réduite
            scale_base = 1.15 if is_selected else 1.0  # Réduit de 1.5 à 1.15
            scale = scale_base + pulse if is_selected else scale_base
            
        # Récupération robuste du dict via nom
        platform_group = visible_platforms[idx]
        group_platforms = platform_group.get("platforms", [])
        if not group_platforms:
            continue
        display_name = group_platforms[0]
        platform_dict = getattr(config, 'platform_dict_by_name', {}).get(display_name)
        if not platform_dict:
            # Fallback index brut
            # Chercher en parcourant platform_dicts pour correspondance nom
            for pd in config.platform_dicts:
                n = pd.get("platform_name") or pd.get("platform")
                if n == display_name:
                    platform_dict = pd
                    break
            else:
                continue
        platform_id = platform_dict.get("platform_name") or platform_dict.get("platform") or display_name
        
        # Utiliser le cache d'images pour éviter de recharger/redimensionner à chaque frame
        cache_key = f"{platform_id}_{scale:.2f}_{col_width}_{row_height}_{container_size}"
        if cache_key not in platform_images_cache:
            image = load_system_image(platform_dict)
            if image:
                orig_width, orig_height = image.get_width(), image.get_height()
                border_radius = 12
                padding = min(
                    10 if config.screen_width <= 800 else 12,
                    max(1, col_width // 8),
                    max(1, row_height // 8),
                )
                max_card_width = max(1, col_width - 2 * cell_padding)
                max_card_height = max(1, row_height - 2 * cell_padding_y)
                max_inner_width = max(1, max_card_width - 2 * padding)
                max_inner_height = max(1, max_card_height - 2 * padding)

                # Utiliser presque tout l'espace de la cellule, tout en gardant une marge
                # stricte pour garantir l'absence de chevauchement.
                actual_container_width = min(max_inner_width, int(max_inner_width * scale))
                actual_container_height = min(max_inner_height, int(max_inner_height * scale))
                
                # Calculer le ratio pour fit dans le container en gardant l'aspect ratio
                ratio = min(actual_container_width / orig_width, actual_container_height / orig_height)
                new_width = int(orig_width * ratio)
                new_height = int(orig_height * ratio)
                
                scaled_image = pygame.transform.smoothscale(image, (new_width, new_height))
                platform_images_cache[cache_key] = {
                    "image": scaled_image,
                    "width": new_width,
                    "height": new_height,
                    "container_width": actual_container_width,
                    "container_height": actual_container_height,
                    "last_used": current_time
                }
            else:
                continue
        
        # Récupérer les données du cache (que ce soit nouveau ou existant)
        if cache_key in platform_images_cache:
            platform_images_cache[cache_key]["last_used"] = current_time
            scaled_image = platform_images_cache[cache_key]["image"]
            new_width = platform_images_cache[cache_key]["width"]
            new_height = platform_images_cache[cache_key]["height"]
            container_width = platform_images_cache[cache_key]["container_width"]
            container_height = platform_images_cache[cache_key]["container_height"]
        else:
            continue
        
        image_rect = scaled_image.get_rect(center=(x, y))


        # Effet visuel moderne similaire au titre pour toutes les images
        border_radius = 12
        padding = 10 if config.screen_width <= 800 else 12
        
        # Utiliser la taille du container normalisé au lieu de la taille variable de l'image
        rect_width = container_width + 2 * padding
        rect_height = container_height + 2 * padding
        
        # Centrer le conteneur sur la position (x, y)
        container_left = x - rect_width // 2
        container_top = y - rect_height // 2
        
        if not light_mode:
            # Mode normal : effets visuels complets
            # Ombre portée
            shadow_surf = pygame.Surface((rect_width + 12, rect_height + 12), pygame.SRCALPHA)
            pygame.draw.rect(shadow_surf, (0, 0, 0, 160), (6, 6, rect_width, rect_height), border_radius=border_radius + 4)
            screen.blit(shadow_surf, (container_left - 6, container_top - 6))
            
            # Effet de glow multicouche pour l'item sélectionné
            if is_selected:
                neon_color = THEME_COLORS["neon"]
                
                # Glow multicouche (2 couches pour effet profondeur)
                for i in range(2):
                    glow_size = (rect_width + 15 + i * 8, rect_height + 15 + i * 8)
                    glow_surf = pygame.Surface(glow_size, pygame.SRCALPHA)
                    alpha = int((glow_intensity + 40) * (1 - i / 2))
                    pygame.draw.rect(glow_surf, neon_color + (alpha,), glow_surf.get_rect(), border_radius=border_radius + i * 2)
                    screen.blit(glow_surf, (container_left - 8 - i * 4, container_top - 8 - i * 4))
            
            # Fond avec dégradé vertical (similaire au titre)
            bg_surface = pygame.Surface((rect_width, rect_height), pygame.SRCALPHA)
            base_color = THEME_COLORS["button_idle"] if is_selected else THEME_COLORS["fond_image"]
            
            for i in range(rect_height):
                ratio = i / rect_height
                # Dégradé du haut (plus clair) vers le bas (plus foncé)
                alpha = int(base_color[3] * (1 + ratio * 0.15)) if len(base_color) > 3 else int(200 * (1 + ratio * 0.15))
                color = (*base_color[:3], min(255, alpha))
                pygame.draw.line(bg_surface, color, (0, i), (rect_width, i))
            
            screen.blit(bg_surface, (container_left, container_top))
            
            # Reflet en haut (highlight pour effet glossy)
            highlight_height = rect_height // 3
            highlight = pygame.Surface((rect_width - 8, highlight_height), pygame.SRCALPHA)
            highlight.fill((255, 255, 255, 35 if is_selected else 20))
            screen.blit(highlight, (container_left + 4, container_top + 4))
        else:
            # Mode performance : fond simple sans effets
            bg_color = THEME_COLORS["button_selected"] if is_selected else THEME_COLORS["fond_image"]
            pygame.draw.rect(screen, bg_color, (container_left, container_top, rect_width, rect_height), border_radius=border_radius)
        
        # Bordure
        if light_mode and is_selected:
            # Mode performance : bordure épaisse et très visible pour l'item sélectionné
            border_color = THEME_COLORS["fond_lignes"]  # Vert de sélection utilisé dans toute l'app
            border_width = 4  # Bordure plus épaisse
        elif not light_mode and is_selected:
            # Mode normal : bordure neon, épaisseur définie par le thème
            border_color = THEME_COLORS["neon"]
            border_width = THEME_COLORS.get("selected_border_width", 2)
        else:
            # Non sélectionné : bordure standard
            border_color = THEME_COLORS["border"]
            border_width = 2
        
        border_rect = pygame.Rect(container_left, container_top, rect_width, rect_height)
        pygame.draw.rect(screen, border_color, border_rect, border_width, border_radius=border_radius)

        # Centrer l'image dans le container (l'image peut être plus petite que le container)
        centered_image_rect = scaled_image.get_rect(center=(x, y))
        
        # Affichage de l'image
        if light_mode:
            # Mode performance : pas d'effet de transparence
            screen.blit(scaled_image, centered_image_rect)
        else:
            # Mode normal : effet de transparence pour les items non sélectionnés
            if not is_selected:
                temp_image = scaled_image.copy()
                temp_image.set_alpha(220)
                screen.blit(temp_image, centered_image_rect)
            else:
                screen.blit(scaled_image, centered_image_rect)

        if len(group_platforms) > 1:
            source_count_text = _get_source_count_text(len(group_platforms))
            badge_font = config.tiny_font or config.small_font or config.font
            badge_padding_x = 7
            corner_kind, corner_rect = get_platform_corner_badge_rect(border_rect, source_count_text)
            if corner_kind == "dot":
                # Small tiles (e.g. 640x480): the count sits in a dot on the card corner, most of it in the grid gutter.
                radius = corner_rect.width // 2
                center = corner_rect.center
                count_surface = badge_font.render(str(len(group_platforms)), True, (52, 64, 91))
                max_text_height = radius * 2  # font height includes line spacing, so the digit stays inside the dot
                if count_surface.get_height() > max_text_height:
                    ratio = max_text_height / count_surface.get_height()
                    count_surface = pygame.transform.smoothscale(
                        count_surface, (max(1, int(count_surface.get_width() * ratio)), max_text_height)
                    )
                pygame.draw.circle(screen, (255, 255, 255), center, radius)
                pygame.draw.circle(screen, (205, 213, 229), center, radius, 1)
                screen.blit(count_surface, count_surface.get_rect(center=center))
                continue
            source_count_surface = badge_font.render(source_count_text, True, (52, 64, 91))
            badge_padding_y = 4
            badge_rect = pygame.Rect(
                border_rect.right - source_count_surface.get_width() - badge_padding_x * 2 - 6,
                border_rect.top + 6,
                source_count_surface.get_width() + badge_padding_x * 2,
                source_count_surface.get_height() + badge_padding_y * 2,
            )
            pygame.draw.rect(screen, (255, 255, 255, 225), badge_rect, border_radius=8)
            pygame.draw.rect(screen, (205, 213, 229), badge_rect, 1, border_radius=8)
            screen.blit(source_count_surface, (badge_rect.x + badge_padding_x, badge_rect.y + badge_padding_y))
        elif display_name:
            draw_platform_source_badge(screen, display_name, border_rect)
    
    # Nettoyer le cache périodiquement (garder seulement les images utilisées récemment)
    if len(platform_images_cache) > 50:  # Limite arbitraire pour éviter une croissance excessive
        current_time = pygame.time.get_ticks()
        cache_timeout = 30000  # 30 secondes
        keys_to_remove = [k for k, v in platform_images_cache.items() 
                         if current_time - v["last_used"] > cache_timeout]
        for key in keys_to_remove:
            del platform_images_cache[key]


def draw_platform_source_menu(screen):
    """Draw the source chooser over the grouped platform grid."""
    groups = getattr(config, "platform_groups", [])
    group_index = getattr(config, "platform_source_group_index", -1)
    if group_index < 0 or group_index >= len(groups):
        return

    group = groups[group_index]
    platforms = group.get("platforms", [])
    if not platforms:
        return

    overlay = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
    overlay.fill((12, 17, 34, 175))
    screen.blit(overlay, (0, 0))

    panel_width = min(config.screen_width - 32, 660)
    panel_height = min(config.screen_height - 32, 590)
    panel = pygame.Rect(
        (config.screen_width - panel_width) // 2,
        (config.screen_height - panel_height) // 2,
        panel_width,
        panel_height,
    )
    pygame.draw.rect(screen, (24, 31, 53), panel, border_radius=20)
    pygame.draw.rect(screen, (100, 119, 173), panel, 2, border_radius=20)

    title_font = config.title_font or config.font
    body_font = config.search_font or config.small_font or config.font
    small_font = config.tiny_font or config.small_font or config.font
    title = group.get("display_name", "")
    title_surface = title_font.render(title, True, (255, 255, 255))
    screen.blit(title_surface, title_surface.get_rect(midtop=(panel.centerx, panel.top + 22)))

    choose_label = _("web_choose_source")
    if choose_label == "web_choose_source":
        choose_label = "Choose a source"
    prompt_surface = body_font.render(choose_label, True, (190, 202, 227))
    screen.blit(prompt_surface, prompt_surface.get_rect(midtop=(panel.centerx, panel.top + 66)))

    list_top = panel.top + 112
    footer_height = 42
    row_height = 54
    visible_rows = max(1, min(len(platforms), (panel.bottom - list_top - footer_height) // row_height))
    selected = max(0, min(getattr(config, "platform_source_selected", 0), len(platforms) - 1))
    first_visible = max(0, min(
        getattr(config, "platform_source_scroll_offset", 0),
        len(platforms) - visible_rows,
    ))
    if selected < first_visible:
        first_visible = selected
    elif selected >= first_visible + visible_rows:
        first_visible = selected - visible_rows + 1
    config.platform_source_scroll_offset = first_visible

    for row, platform_name in enumerate(platforms[first_visible:first_visible + visible_rows]):
        index = first_visible + row
        rect = pygame.Rect(panel.left + 20, list_top + row * row_height, panel.width - 40, row_height - 7)
        is_selected = index == selected
        fill = (77, 89, 160) if is_selected else (39, 49, 76)
        border = (166, 178, 255) if is_selected else (66, 80, 113)
        pygame.draw.rect(screen, fill, rect, border_radius=11)
        pygame.draw.rect(screen, border, rect, 2 if is_selected else 1, border_radius=11)

        source_name = str(getattr(config, "platform_sources", {}).get(platform_name) or "").strip()
        if not source_name:
            source_name = platform_name
        source_surface = body_font.render(source_name, True, (255, 255, 255))
        count = int(getattr(config, "games_count", {}).get(platform_name, 0) or 0)
        count_text = f"{count:,} {(_('web_games') if _('web_games') != 'web_games' else 'games')}".replace(",", " ")
        count_surface = small_font.render(count_text, True, (195, 210, 228))
        screen.blit(source_surface, (rect.left + 14, rect.top + 6))
        screen.blit(count_surface, (rect.right - count_surface.get_width() - 14, rect.top + 9))

    footer_label = _("controls_confirm_select")
    cancel_label = _("controls_cancel_back")
    if footer_label == "controls_confirm_select":
        footer_label = "Confirm: choose"
    if cancel_label == "controls_cancel_back":
        cancel_label = "Cancel: back"
    footer_surface = small_font.render(f"{footer_label}  ·  {cancel_label}", True, (179, 192, 218))
    screen.blit(footer_surface, footer_surface.get_rect(midbottom=(panel.centerx, panel.bottom - 14)))



FBNEO_GAME_LIST = "fbneo_gamelist.txt"

def download_fbneo_list(path_to_save: str) -> None:
    url = "https://raw.githubusercontent.com/libretro/FBNeo/master/gamelist.txt"
    path = Path(path_to_save)

    if not path.exists():
        logger.debug("Downloading fbneo gamelist.txt from github ...")
        urllib.request.urlretrieve(url, path)
        logger.debug("Download finished: %s", path)
    ...

def parse_fbneo_list(path: str) -> Dict[str, Any]:
    games : Dict[str, Any] = {}
    headers = None

    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip()

            if line.startswith("+"):
                continue

            if "|" not in line:
                continue

            parts = [p.strip() for p in line.split("|")[1:-1]]

            if headers is None:
                headers = parts
                continue

            row = dict(zip(headers, parts))

            name = row["name"]
            games[name] = row

    return games

# Liste des jeux
def draw_game_list(screen):
    """Affiche la liste des jeux avec un style moderne."""
    #logger.debug(f"[DRAW_GAME_LIST] Called - platform={config.current_platform}, search_mode={config.search_mode}, filter_active={config.filter_active}")
    platform = config.platforms[config.current_platform]
    platform_name = config.platform_names.get(platform, platform)

    fbneo_selected = platform_name == 'Final Burn Neo'
    if fbneo_selected:
        fbneo_game_list_path = os.path.join(config.SAVE_FOLDER, FBNEO_GAME_LIST)
        if not config.fbneo_games:
            download_fbneo_list(fbneo_game_list_path) # download the fbneo game list if necessary - 10 MB file
            config.fbneo_games = parse_fbneo_list(fbneo_game_list_path)
        for game in config.games:
            clean_name = game.display_name
            if clean_name in config.fbneo_games:
                fbneo_game = config.fbneo_games[clean_name]
                full_name = fbneo_game["full name"]
                if game.display_name != full_name:
                    game.display_name = full_name
                    game.regions = None
                    game.is_non_release = None
                    game.base_name = None
        ...

    if config.game_filter_obj and config.game_filter_obj.is_active() and not config.search_query:
        config.filtered_games = sort_games_list(
            config.game_filter_obj.apply_filters(config.games),
            getattr(config, 'global_sort_option', 'name_asc'),
        )

    games = config.filtered_games if config.filter_active or config.search_mode else config.games
    game_count = len(games)
    #logger.debug(f"[DRAW_GAME_LIST] Games count={game_count}, current_game={config.current_game}, filtered_games={len(config.filtered_games) if config.filtered_games else 0}, config.games={len(config.games) if config.games else 0}")

    if not games:
        logger.debug("Aucune liste de jeux disponible")
        message = _("global_search_no_results").format(config.search_query) if config.search_query else _("game_no_games")
        lines = wrap_text(message, config.font, config.screen_width - 80)
        line_height = config.font.get_height() + 5
        text_height = len(lines) * line_height
        margin_top_bottom = 20
        rect_height = text_height + 2 * margin_top_bottom
        max_text_width = max([config.font.size(line)[0] for line in lines], default=300)
        rect_width = max_text_width + 80
        rect_x = (config.screen_width - rect_width) // 2
        rect_y = (config.screen_height - rect_height) // 2

        screen.blit(OVERLAY, (0, 0))

        # Garder le texte de recherche ou de filtre visible quand il ne donne aucun résultat
        if config.search_mode:
            header_text = _("game_search").format(config.search_query + "_")
        elif config.filter_active and config.search_query:
            header_text = _("game_filter").format(config.search_query)
        else:
            header_text = ""
        if header_text:
            header_font, header_text = fit_font(header_text, 48, config.screen_width - 100)
            header_surface = header_font.render(header_text, True, THEME_COLORS["text"])
            header_rect = header_surface.get_rect(center=(config.screen_width // 2, header_surface.get_height() // 2 + 20))
            header_box = header_rect.inflate(60, 30)
            header_box.topleft = ((config.screen_width - header_box.width) // 2, 10)
            pygame.draw.rect(screen, THEME_COLORS["button_idle"], header_box, border_radius=12)
            pygame.draw.rect(screen, THEME_COLORS["border"], header_box, 2, border_radius=12)
            screen.blit(header_surface, header_rect)
            # Le clavier virtuel couvre le centre de l'écran: le message passe entre l'en-tête et le clavier
            if config.search_mode and getattr(config, 'joystick', False):
                rect_y = max(header_box.bottom + 8, (header_box.bottom + get_search_keyboard_layout()[0].top - rect_height) // 2)
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
        pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

        for i, line in enumerate(lines):
            text_surface = config.font.render(line, True, THEME_COLORS["text"])
            text_rect = text_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
            screen.blit(text_surface, text_rect)
        return

    line_height = config.small_font.get_height() + 10
    header_height = line_height  # hauteur de l'en-tête identique à une ligne
    margin_top_bottom = 20
    extra_margin_top = 20
    extra_margin_bottom = get_search_list_bottom_margin(bool(getattr(config, 'joystick', False) and getattr(config, 'search_mode', False)))
    title_height = config.title_font.get_height() + 20

    # Réserver de l'espace pour l'en-tête (header_height)
    available_height = config.screen_height - title_height - extra_margin_top - extra_margin_bottom - 2 * margin_top_bottom - header_height
    items_per_page = max(1, available_height // line_height)

    rect_height = header_height + items_per_page * line_height + 2 * margin_top_bottom
    rect_width = int(0.95 * config.screen_width)
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = title_height + extra_margin_top + (config.screen_height - title_height - extra_margin_top - extra_margin_bottom - rect_height) // 2

    # Right preview panel: disabled in Light Mode, when ScreenScraper is disabled, and on small screens (keeps the 640x480 layout intact).
    # Small screens (e.g. R36S) can opt in to a cover-only panel; covers are local files, so it also works with ScreenScraper disabled.
    # The opt-in is explicit, so it also applies in Light Mode.
    preview_width = 0
    cover_only = config.screen_width < PREVIEW_MIN_SCREEN_WIDTH and get_cover_preview()
    full_preview = config.screen_width >= PREVIEW_MIN_SCREEN_WIDTH and not is_screenscraper_disabled() and not get_light_mode()
    if full_preview or cover_only:
        preview_width = int(rect_width * 0.28)
        rect_width -= preview_width + PREVIEW_GAP
    # Narrow list next to the cover panel: drop the date column so game names stay readable.
    show_date_column = not (preview_width and cover_only)

    config.scroll_offset = max(0, min(config.scroll_offset, max(0, len(games) - items_per_page)))
    if config.current_game < config.scroll_offset:
        config.scroll_offset = config.current_game
    elif config.current_game >= config.scroll_offset + items_per_page:
        config.scroll_offset = config.current_game - items_per_page + 1

    screen.blit(OVERLAY, (0, 0))

    header_margin_x = 14
    header_y = 10
    left_badge_lines = []
    left_badge_width = 0
    right_badge_lines = get_platform_header_info_lines(None, include_details=False)

    disk_space_line = get_default_disk_space_line()
    if disk_space_line:
        left_badge_candidate_lines = [disk_space_line]
    else:
        left_badge_candidate_lines = []

    header_layout = get_platform_header_badge_layout(
        config.screen_width,
        left_lines=left_badge_candidate_lines,
        right_lines=right_badge_lines,
        center_min_width=max(180, int(config.screen_width * 0.18)),
        header_margin_x=header_margin_x,
    )
    header_gap = header_layout["header_gap"]
    left_badge_max_width = header_layout["left_max_width"]
    right_badge_max_width = header_layout["right_max_width"]

    if left_badge_candidate_lines:
        left_badge_width, left_badge_height, left_badge_lines = measure_header_badge(
            left_badge_candidate_lines,
            font=config.tiny_font,
            max_badge_width=left_badge_max_width,
        )

    right_badge_lines = get_platform_header_info_lines(right_badge_max_width, include_details=False)
    right_badge_width, right_badge_height, right_badge_lines = measure_header_badge(
        right_badge_lines,
        font=config.tiny_font,
        max_badge_width=right_badge_max_width,
    )

    title_left = header_margin_x + (left_badge_width + header_gap if left_badge_lines else 0)
    title_right = config.screen_width - header_margin_x - (right_badge_width + header_gap if right_badge_lines else 0)
    title_badge_max_width = max(180, title_right - title_left)

    def _build_game_header_title(title_text_value, font_candidates, text_color, border_color=None):
        padding_x = 18
        padding_y = 10
        selected_font = font_candidates[-1]
        selected_text = title_text_value
        for candidate_font in font_candidates:
            raw_width = candidate_font.size(title_text_value)[0] + padding_x * 2
            if raw_width <= title_badge_max_width:
                selected_font = candidate_font
                selected_text = title_text_value
                break
        else:
            selected_text = truncate_text_end(title_text_value, selected_font, max(80, title_badge_max_width - padding_x * 2))

        title_surface_local = selected_font.render(selected_text, True, text_color)
        title_rect_local = title_surface_local.get_rect()
        title_rect_inflated_local = title_rect_local.inflate(padding_x * 2, padding_y * 2)
        title_rect_inflated_local.x = title_left + max(0, (title_badge_max_width - title_rect_inflated_local.width) // 2)
        title_rect_inflated_local.y = header_y
        title_rect_local.center = title_rect_inflated_local.center
        return title_surface_local, title_rect_local, title_rect_inflated_local, border_color or THEME_COLORS["border"]

    if config.search_mode:
        search_text = _("game_search").format(config.search_query + "_")
        title_surface, title_rect, title_rect_inflated, title_border_color = _build_game_header_title(
            search_text,
            [config.search_font, config.font, config.small_font],
            THEME_COLORS["text"],
        )
        
        # Ombre pour le titre de recherche
        shadow = pygame.Surface((title_rect_inflated.width + 10, title_rect_inflated.height + 10), pygame.SRCALPHA)
        pygame.draw.rect(shadow, (0, 0, 0, 120), (5, 5, title_rect_inflated.width, title_rect_inflated.height), border_radius=14)
        screen.blit(shadow, (title_rect_inflated.left - 5, title_rect_inflated.top - 5))
        
        # Glow pour recherche active
        glow = pygame.Surface((title_rect_inflated.width + 20, title_rect_inflated.height + 20), pygame.SRCALPHA)
        pygame.draw.rect(glow, (*THEME_COLORS["glow"][:3], 60), glow.get_rect(), border_radius=16)
        screen.blit(glow, (title_rect_inflated.left - 10, title_rect_inflated.top - 10))
        
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=12)
        pygame.draw.rect(screen, title_border_color, title_rect_inflated, 2, border_radius=12)
        screen.blit(title_surface, title_rect)
    elif config.filter_active:
        # Afficher le nom de la plateforme avec indicateur de filtre actif
        filter_indicator = " (Active Filter)"
        if config.search_query:
            # Si recherche par nom active, afficher aussi la recherche
            filter_indicator = f" - {_('game_filter').format(config.search_query)}"
        
        title_text = _("game_count").format(platform_name, game_count) + filter_indicator
        title_surface, title_rect, title_rect_inflated, title_border_color = _build_game_header_title(
            title_text,
            [config.title_font, config.search_font, config.font, config.small_font],
            THEME_COLORS["green"],
            border_color=THEME_COLORS["border_selected"],
        )
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=12)
        pygame.draw.rect(screen, title_border_color, title_rect_inflated, 3, border_radius=12)
        screen.blit(title_surface, title_rect)
    else:
        # Ajouter indicateur de filtre actif si filtres avancés sont actifs
        filter_indicator = ""
        if hasattr(config, 'game_filter_obj') and config.game_filter_obj and config.game_filter_obj.is_active():
            filter_indicator = " (Active Filter)"
        
        title_text = _("game_count").format(platform_name, game_count) + filter_indicator
        title_surface, title_rect, title_rect_inflated, title_border_color = _build_game_header_title(
            title_text,
            [config.title_font, config.search_font, config.font, config.small_font],
            THEME_COLORS["text"],
        )
        
        # Ombre et glow pour titre normal
        shadow = pygame.Surface((title_rect_inflated.width + 10, title_rect_inflated.height + 10), pygame.SRCALPHA)
        pygame.draw.rect(shadow, (0, 0, 0, 120), (5, 5, title_rect_inflated.width, title_rect_inflated.height), border_radius=14)
        screen.blit(shadow, (title_rect_inflated.left - 5, title_rect_inflated.top - 5))
        
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=12)
        pygame.draw.rect(screen, title_border_color, title_rect_inflated, 2, border_radius=12)
        screen.blit(title_surface, title_rect)

    if left_badge_lines:
        draw_header_badge(
            screen,
            left_badge_lines,
            header_margin_x,
            header_y,
            False,
            font=config.tiny_font,
            max_badge_width=left_badge_max_width,
        )

    if right_badge_lines:
        right_badge_x = config.screen_width - right_badge_width - header_margin_x
        draw_platform_header_info(
            screen,
            False,
            badge_x=right_badge_x,
            max_badge_width=right_badge_max_width,
            include_details=False,
        )

    # Ombre portée pour le cadre principal
    shadow_rect = pygame.Rect(rect_x + 6, rect_y + 6, rect_width, rect_height)
    shadow_surf = pygame.Surface((rect_width + 8, rect_height + 8), pygame.SRCALPHA)
    pygame.draw.rect(shadow_surf, (0, 0, 0, 100), (4, 4, rect_width, rect_height), border_radius=14)
    screen.blit(shadow_surf, (rect_x - 4, rect_y - 4))
    
    # Fond du cadre avec légère transparence glassmorphism
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    
    # Reflet en haut du cadre
    highlight = pygame.Surface((rect_width - 8, 40), pygame.SRCALPHA)
    highlight.fill((255, 255, 255, 15))
    screen.blit(highlight, (rect_x + 4, rect_y + 4))
    
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    # Largeur colonnes nom / ext / taille / date
    inner_col_width = max(0, rect_width - 40)
    ext_col_width = min(130, max(110, int(inner_col_width * 0.09)))
    size_col_width = min(150, max(120, int(inner_col_width * 0.13)))
    date_col_width = min(145, max(115, int(inner_col_width * 0.15))) if show_date_column else 0
    name_col_width = max(40, inner_col_width - ext_col_width - size_col_width - date_col_width)
    media_folder = (getattr(config, "platform_dict_by_name", {}).get(platform) or {}).get("folder", "")
    from media_manager import has_local_media

    # ---- En-tête ----
    header_name = _("game_header_name")
    header_ext = _("game_header_ext")
    header_size = _("game_header_size")
    header_date = _("game_header_date") if show_date_column else ""
    header_y_center = rect_y + margin_top_bottom + header_height // 2
    # Nom aligné gauche
    header_name_surface = config.small_font.render(header_name, True, THEME_COLORS["text"])
    header_name_rect = header_name_surface.get_rect()
    header_name_rect.midleft = (rect_x + 20, header_y_center)
    # Extension centree
    header_ext_surface = config.small_font.render(header_ext, True, THEME_COLORS["text"])
    header_ext_rect = header_ext_surface.get_rect()
    header_ext_rect.center = (rect_x + rect_width - 20 - date_col_width - size_col_width - ext_col_width // 2, header_y_center)
    # Taille alignée droite
    header_size_surface = config.small_font.render(header_size, True, THEME_COLORS["text"])
    header_size_rect = header_size_surface.get_rect()
    header_size_rect.midright = (rect_x + rect_width - 20 - date_col_width, header_y_center)
    header_date_surface = config.small_font.render(
        truncate_text_end(header_date, config.small_font, date_col_width - 8),
        True,
        THEME_COLORS["text"],
    )
    header_date_rect = header_date_surface.get_rect()
    header_date_rect.midright = (rect_x + rect_width - 20, header_y_center)
    screen.blit(header_name_surface, header_name_rect)
    screen.blit(header_ext_surface, header_ext_rect)
    screen.blit(header_size_surface, header_size_rect)
    screen.blit(header_date_surface, header_date_rect)
    # Ligne de séparation sous l'en-tête
    separator_y = rect_y + margin_top_bottom + header_height
    pygame.draw.line(screen, THEME_COLORS["border"], (rect_x + 20, separator_y), (rect_x + rect_width - 20, separator_y), 2)

    # Position de départ des lignes après l'en-tête
    list_start_y = rect_y + margin_top_bottom + header_height

    for i in range(config.scroll_offset, min(config.scroll_offset + items_per_page, len(games))):
        item = games[i]
        game_name = item.display_name
        size_val = item.size
        date_text = format_game_date(item.updated_at) if show_date_column else ""

        # Vérifier si le jeu est déjà téléchargé en comparant le nom réel sans extension
        is_downloaded = is_game_downloaded(platform, item.name)
        has_scraped_media = bool(media_folder and has_local_media(media_folder, item.name))
        
        ext_text = truncate_text_end(get_display_extension(item.name), config.small_font, ext_col_width - 8)
        size_text = truncate_text_end(format_game_size(size_val) or "N/A", config.small_font, size_col_width - 8)
        date_text = truncate_text_end(date_text, config.small_font, date_col_width - 8)
        color = THEME_COLORS["fond_lignes"] if i == config.current_game else THEME_COLORS["text"]
        
        # Ajouter un marqueur vert si le jeu est déjà téléchargé
        prefix = "[>] " if is_downloaded else ""
        media_icon_width = 16 if has_scraped_media else 0
        truncated_name = truncate_text_middle(
            prefix + game_name,
            config.small_font,
            max(1, name_col_width - media_icon_width),
            is_filename=False,
        )
        
        # Utiliser une couleur verte pour les jeux téléchargés
        name_color = (100, 255, 100) if is_downloaded else color  # Vert clair si téléchargé
        name_surface = config.small_font.render(truncated_name, True, name_color)
        ext_surface = config.small_font.render(ext_text, True, THEME_COLORS["text"])
        size_surface = config.small_font.render(size_text, True, THEME_COLORS["text"])
        date_surface = config.small_font.render(date_text, True, THEME_COLORS["text"])
        row_center_y = list_start_y + (i - config.scroll_offset) * line_height + line_height // 2
        # Position nom (aligné à gauche dans la boite)
        name_rect = name_surface.get_rect()
        name_rect.midleft = (rect_x + 20 + media_icon_width, row_center_y)
        ext_rect = ext_surface.get_rect()
        ext_rect.center = (rect_x + rect_width - 20 - date_col_width - size_col_width - ext_col_width // 2, row_center_y)
        size_rect = size_surface.get_rect()
        size_rect.midright = (rect_x + rect_width - 20 - date_col_width, row_center_y)
        date_rect = date_surface.get_rect()
        date_rect.midright = (rect_x + rect_width - 20, row_center_y)
        if i == config.current_game:
            glow_width = rect_width - 40
            glow_height = name_rect.height + 12
            
            # Effet de glow plus doux pour la sélection
            glow_surface = pygame.Surface((glow_width + 6, glow_height + 6), pygame.SRCALPHA)
            alpha = 50
            pygame.draw.rect(glow_surface, (*THEME_COLORS["fond_lignes"][:3], alpha), 
                           (3, 3, glow_width, glow_height), 
                           border_radius=8)
            screen.blit(glow_surface, (rect_x + 17, row_center_y - glow_height // 2 - 3))
            
            # Fond principal de la sélection avec dégradé subtil
            selection_bg = pygame.Surface((glow_width, glow_height), pygame.SRCALPHA)
            for j in range(glow_height):
                ratio = j / glow_height
                alpha = int(60 + 20 * ratio)
                pygame.draw.line(selection_bg, (*THEME_COLORS["fond_lignes"][:3], alpha), 
                               (0, j), (glow_width, j))
            screen.blit(selection_bg, (rect_x + 20, row_center_y - glow_height // 2))
            
            # Bordure lumineuse plus subtile
            border_rect = pygame.Rect(rect_x + 20, row_center_y - glow_height // 2, glow_width, glow_height)
            pygame.draw.rect(screen, (*THEME_COLORS["fond_lignes"][:3], 120), border_rect, width=1, border_radius=8)
        
        if has_scraped_media:
            icon_rect = pygame.Rect(rect_x + 22, row_center_y - 6, 12, 12)
            icon_color = THEME_COLORS.get("green", (100, 255, 100))
            pygame.draw.rect(screen, icon_color, icon_rect, 1, border_radius=2)
            pygame.draw.circle(screen, icon_color, (icon_rect.right - 3, icon_rect.top + 3), 1)
            pygame.draw.polygon(
                screen,
                icon_color,
                ((icon_rect.left + 1, icon_rect.bottom - 1),
                 (icon_rect.left + 4, icon_rect.top + 6),
                 (icon_rect.left + 6, icon_rect.bottom - 1)),
            )
            pygame.draw.polygon(
                screen,
                icon_color,
                ((icon_rect.left + 5, icon_rect.bottom - 1),
                 (icon_rect.left + 8, icon_rect.top + 5),
                 (icon_rect.right - 1, icon_rect.bottom - 1)),
            )

        screen.blit(name_surface, name_rect)
        screen.blit(ext_surface, ext_rect)
        screen.blit(size_surface, size_rect)
        screen.blit(date_surface, date_rect)

    if len(games) > items_per_page:
        try:
            draw_game_scrollbar(
                screen,
                config.scroll_offset,
                len(games),
                items_per_page,
                rect_x + rect_width - 10,
                rect_y,
                rect_height
            )
        except NameError as e:
            logger.error(f"Erreur : draw_game_scrollbar non défini: {str(e)}")

    if 0 <= config.current_game < len(games):
        folder = (getattr(config, "platform_dict_by_name", {}).get(platform) or {}).get("folder", "")
        rom_filename = games[config.current_game].name
        if preview_width:
            panel_rect = pygame.Rect(rect_x + rect_width + PREVIEW_GAP, rect_y, preview_width, rect_height)
            draw_game_preview_panel(screen, folder, rom_filename, panel_rect, cover_only)
        elif folder:
            import preview
            preview.get_preview(folder, rom_filename, 1, 1)


PREVIEW_MIN_SCREEN_WIDTH = 1024
PREVIEW_GAP = 12


def draw_game_preview_panel(screen, folder, rom_filename, panel_rect, cover_only=False):
    """Draw the selected game's cover, synopsis, and loading/unavailable states (cover only on small screens)."""
    import preview
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], panel_rect, border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], panel_rect, 2, border_radius=12)
    inner = panel_rect.inflate(-24, -24)
    data = preview.get_preview_data(folder, rom_filename, inner.width, inner.height) if folder else {
        "status": "unavailable",
        "image": None,
        "summary": "",
    }
    image = data["image"]
    summary = data["summary"]
    if data["status"] == "unavailable" and image is None and not summary:
        message = _("game_preview_no_info")
        lines = wrap_text(message, config.small_font, inner.width)
        line_height = config.small_font.get_height() + 5
        start_y = inner.centery - len(lines) * line_height // 2
        for index, line in enumerate(lines):
            text = config.small_font.render(line, True, THEME_COLORS["title_text"])
            screen.blit(text, text.get_rect(center=(inner.centerx, start_y + index * line_height)))
        return
    if data["status"] == "loading" and image is None:
        lines = wrap_text(_("game_preview_loading"), config.small_font, inner.width)
        line_height = config.small_font.get_height() + 5
        start_y = inner.centery - len(lines) * line_height // 2
        for index, line in enumerate(lines):
            text = config.small_font.render(line, True, THEME_COLORS["title_text"])
            screen.blit(text, text.get_rect(center=(inner.centerx, start_y + index * line_height)))
        return

    summary_height = 0 if cover_only else max(1, int(inner.height * 0.35)) + 12
    image_area = pygame.Rect(inner.left, inner.top, inner.width, max(1, inner.height - summary_height))
    if image is not None:
        image_width, image_height = image.get_size()
        scale = min(image_area.width / image_width, image_area.height / image_height)
        scaled_image = pygame.transform.smoothscale(
            image,
            (max(1, int(image_width * scale)), max(1, int(image_height * scale))),
        )
        screen.blit(scaled_image, scaled_image.get_rect(center=image_area.center))
    else:
        placeholder = _("game_info_no_image") if summary else _("game_preview_loading")
        lines = wrap_text(placeholder, config.small_font, image_area.width)
        line_height = config.small_font.get_height() + 5
        start_y = image_area.centery - len(lines) * line_height // 2
        for index, line in enumerate(lines):
            text = config.small_font.render(line, True, THEME_COLORS["title_text"])
            screen.blit(text, text.get_rect(center=(image_area.centerx, start_y + index * line_height)))
    if cover_only:
        return

    summary_y = image_area.bottom + 12
    summary_label = config.small_font.render(_("game_info_summary"), True, THEME_COLORS["neon"])
    screen.blit(summary_label, (inner.left, summary_y))
    summary_text = summary or (
        _("game_preview_loading") if data["status"] == "loading" else _("game_info_no_summary")
    )
    summary_lines = wrap_text(
        summary_text,
        config.small_font,
        inner.width,
    )
    line_height = config.small_font.get_height() + 4
    max_lines = max(1, (inner.bottom - summary_y - summary_label.get_height() - 4) // line_height)
    for index, line in enumerate(summary_lines[:max_lines]):
        text = config.small_font.render(line, True, THEME_COLORS["text"])
        screen.blit(text, (inner.left, summary_y + summary_label.get_height() + 4 + index * line_height))

# Barre de défilement des jeux
def draw_game_scrollbar(screen, scroll_offset, total_items, visible_items, x, y, height):
    """Affiche la barre de défilement pour la liste des jeux."""
    if total_items <= visible_items:
        return
    game_area_height = height
    scrollbar_height = game_area_height * (visible_items / total_items)
    scrollbar_y = y + (game_area_height - scrollbar_height) * (scroll_offset / max(1, total_items - visible_items))
    pygame.draw.rect(screen, THEME_COLORS["fond_lignes"], (x, scrollbar_y, 15, scrollbar_height), border_radius=4)


def get_display_extension(file_name):
    """Retourne l'extension finale d'un nom de fichier pour affichage."""
    if not isinstance(file_name, str) or not file_name.strip():
        return "-"
    suffix = Path(file_name).suffix.strip()
    if not suffix:
        return "-"
    return suffix.lower()


def draw_global_search_list(screen):
    """Affiche la vue globale unifiée (recherche, filtre, tri)."""
    query = getattr(config, 'global_search_query', '') or ''
    results = getattr(config, 'global_search_results', []) or []
    editing_active = bool(getattr(config, 'global_search_editing', False))
    keyboard_active = bool(getattr(config, 'joystick', False) and editing_active)
    allow_empty = bool(getattr(config, 'global_search_allow_empty', False))
    custom_title = (getattr(config, 'global_search_title_override', '') or '').strip()

    screen.blit(OVERLAY, (0, 0))

    title_query = query + "_" if editing_active else query
    if custom_title:
        title_text = custom_title if not title_query else f"{custom_title} : {title_query}"
    else:
        title_text = _("global_search_title").format(title_query)
    if results:
        title_text += f" ({len(results)})"

    title_font_used, title_text = fit_font(title_text, 48, config.screen_width - 100)
    title_surface = title_font_used.render(title_text, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, title_surface.get_height() // 2 + 20))
    title_rect_inflated = title_rect.inflate(60, 30)
    title_rect_inflated.topleft = ((config.screen_width - title_rect_inflated.width) // 2, 10)

    shadow = pygame.Surface((title_rect_inflated.width + 10, title_rect_inflated.height + 10), pygame.SRCALPHA)
    pygame.draw.rect(shadow, (0, 0, 0, 120), (5, 5, title_rect_inflated.width, title_rect_inflated.height), border_radius=14)
    screen.blit(shadow, (title_rect_inflated.left - 5, title_rect_inflated.top - 5))

    glow = pygame.Surface((title_rect_inflated.width + 20, title_rect_inflated.height + 20), pygame.SRCALPHA)
    pygame.draw.rect(glow, (*THEME_COLORS["glow"][:3], 60), glow.get_rect(), border_radius=16)
    screen.blit(glow, (title_rect_inflated.left - 10, title_rect_inflated.top - 10))

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], title_rect_inflated, 2, border_radius=12)
    screen.blit(title_surface, title_rect)

    reserved_bottom = config.screen_height - 40
    if keyboard_active:
        reserved_bottom = get_search_keyboard_layout()[0].top - 24
    message_zone_top = title_rect_inflated.bottom + 24
    message_zone_bottom = max(message_zone_top + 80, reserved_bottom)

    if not query.strip() and not allow_empty:
        message = _("global_search_empty_query")
        margin_top_bottom = 20
        msg_font, lines = fit_wrapped_text(message, 36, config.screen_width - 80, message_zone_bottom - message_zone_top - 2 * margin_top_bottom)
        line_height = msg_font.get_height() + 5
        text_height = len(lines) * line_height
        rect_height = text_height + 2 * margin_top_bottom
        max_text_width = max([msg_font.size(line)[0] for line in lines], default=300)
        rect_width = max_text_width + 80
        rect_x = (config.screen_width - rect_width) // 2
        available_message_height = max(rect_height, message_zone_bottom - message_zone_top)
        rect_y = message_zone_top + max(0, (available_message_height - rect_height) // 2)

        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
        pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

        for i, line in enumerate(lines):
            text_surface = msg_font.render(line, True, THEME_COLORS["text"])
            text_rect = text_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
            screen.blit(text_surface, text_rect)
        return

    if not results:
        message = _("global_search_no_results").format(query)
        margin_top_bottom = 20
        msg_font, lines = fit_wrapped_text(message, 36, config.screen_width - 80, message_zone_bottom - message_zone_top - 2 * margin_top_bottom)
        line_height = msg_font.get_height() + 5
        text_height = len(lines) * line_height
        rect_height = text_height + 2 * margin_top_bottom
        max_text_width = max([msg_font.size(line)[0] for line in lines], default=300)
        rect_width = max_text_width + 80
        rect_x = (config.screen_width - rect_width) // 2
        available_message_height = max(rect_height, message_zone_bottom - message_zone_top)
        rect_y = message_zone_top + max(0, (available_message_height - rect_height) // 2)

        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
        pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

        for i, line in enumerate(lines):
            text_surface = msg_font.render(line, True, THEME_COLORS["text"])
            text_rect = text_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
            screen.blit(text_surface, text_rect)
        return

    line_height = config.small_font.get_height() + 10
    header_height = line_height
    margin_top_bottom = 20
    extra_margin_top = 20
    extra_margin_bottom = get_search_list_bottom_margin(keyboard_active)
    title_height = config.title_font.get_height() + 20
    available_height = config.screen_height - title_height - extra_margin_top - extra_margin_bottom - 2 * margin_top_bottom - header_height
    items_per_page = max(1, available_height // line_height)

    rect_height = header_height + items_per_page * line_height + 2 * margin_top_bottom
    rect_width = int(0.95 * config.screen_width)
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = title_height + extra_margin_top + (config.screen_height - title_height - extra_margin_top - extra_margin_bottom - rect_height) // 2

    config.global_search_scroll_offset = max(0, min(config.global_search_scroll_offset, max(0, len(results) - items_per_page)))
    if config.global_search_selected < config.global_search_scroll_offset:
        config.global_search_scroll_offset = config.global_search_selected
    elif config.global_search_selected >= config.global_search_scroll_offset + items_per_page:
        config.global_search_scroll_offset = config.global_search_selected - items_per_page + 1

    shadow_rect = pygame.Rect(rect_x + 6, rect_y + 6, rect_width, rect_height)
    shadow_surf = pygame.Surface((rect_width + 8, rect_height + 8), pygame.SRCALPHA)
    pygame.draw.rect(shadow_surf, (0, 0, 0, 100), (4, 4, rect_width, rect_height), border_radius=14)
    screen.blit(shadow_surf, (rect_x - 4, rect_y - 4))

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    highlight = pygame.Surface((rect_width - 8, 40), pygame.SRCALPHA)
    highlight.fill((255, 255, 255, 15))
    screen.blit(highlight, (rect_x + 4, rect_y + 4))
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    inner_col_width = max(0, rect_width - 40)
    ext_col_width = min(130, max(110, int(inner_col_width * 0.09)))
    size_col_width = min(150, max(120, int(inner_col_width * 0.13)))
    show_date_column = config.screen_width >= 900
    date_col_width = min(145, max(115, int(inner_col_width * 0.15))) if show_date_column else 0
    platform_col_width = min(220, max(120, int(inner_col_width * 0.22)))
    name_col_width = max(40, inner_col_width - platform_col_width - ext_col_width - size_col_width - date_col_width)
    header_y_center = rect_y + margin_top_bottom + header_height // 2

    # Une seule taille pour toute la liste visible : réduite jusqu'à ce que chaque cellule tienne dans sa colonne
    visible_cells = []
    for item in results[config.global_search_scroll_offset:config.global_search_scroll_offset + items_per_page]:
        visible_cells.append((
            (item["platform_label"], platform_col_width - 10),
            (item["display_name"], name_col_width - 10),
            (get_display_extension(item.get("game_name")), ext_col_width - 8),
            (format_game_size(item.get("size")) or "N/A", size_col_width - 8),
            (format_game_date(item.get("updated_at")), date_col_width - 8) if show_date_column else ("", 0),
        ))
    list_font = make_font(12)
    list_base_size = max(12, int(28 * config.accessibility_settings.get("font_scale", 1.0)))
    for candidate_size in range(list_base_size, 11, -2):
        candidate_font = make_font(candidate_size)
        if all(candidate_font.size(text)[0] <= width for cells in visible_cells for text, width in cells):
            list_font = candidate_font
            break

    header_platform_surface = list_font.render(_("history_column_system"), True, THEME_COLORS["text"])
    header_platform_rect = header_platform_surface.get_rect()
    header_platform_rect.midleft = (rect_x + 20, header_y_center)
    header_name_surface = list_font.render(_("game_header_name"), True, THEME_COLORS["text"])
    header_name_rect = header_name_surface.get_rect()
    header_name_rect.midleft = (rect_x + 20 + platform_col_width, header_y_center)
    header_ext_surface = list_font.render(_("game_header_ext"), True, THEME_COLORS["text"])
    header_ext_rect = header_ext_surface.get_rect()
    header_ext_rect.center = (rect_x + rect_width - 20 - date_col_width - size_col_width - ext_col_width // 2, header_y_center)
    header_size_surface = list_font.render(_("game_header_size"), True, THEME_COLORS["text"])
    header_size_rect = header_size_surface.get_rect()
    header_size_rect.midright = (rect_x + rect_width - 20 - date_col_width, header_y_center)
    header_date_surface = list_font.render(
        truncate_text_end(_("game_header_date"), list_font, date_col_width - 8) if show_date_column else "",
        True,
        THEME_COLORS["text"],
    )
    header_date_rect = header_date_surface.get_rect()
    header_date_rect.midright = (rect_x + rect_width - 20, header_y_center)
    screen.blit(header_platform_surface, header_platform_rect)
    screen.blit(header_name_surface, header_name_rect)
    screen.blit(header_ext_surface, header_ext_rect)
    screen.blit(header_size_surface, header_size_rect)
    screen.blit(header_date_surface, header_date_rect)

    separator_y = rect_y + margin_top_bottom + header_height
    pygame.draw.line(screen, THEME_COLORS["border"], (rect_x + 20, separator_y), (rect_x + rect_width - 20, separator_y), 2)
    list_start_y = rect_y + margin_top_bottom + header_height

    for i in range(config.global_search_scroll_offset, min(config.global_search_scroll_offset + items_per_page, len(results))):
        item = results[i]
        row_center_y = list_start_y + (i - config.global_search_scroll_offset) * line_height + line_height // 2
        is_selected = i == config.global_search_selected
        row_color = THEME_COLORS["fond_lignes"] if is_selected else THEME_COLORS["text"]

        platform_text = truncate_text_end(item["platform_label"], list_font, platform_col_width - 10)
        game_text = truncate_text_middle(item["display_name"], list_font, name_col_width - 10, is_filename=False)
        ext_text = truncate_text_end(get_display_extension(item.get("game_name")), list_font, ext_col_width - 8)
        size_value = item.get("size")
        size_text = truncate_text_end(format_game_size(size_value) or "N/A", list_font, size_col_width - 8)
        date_text = truncate_text_end(format_game_date(item.get("updated_at")), list_font, date_col_width - 8) if show_date_column else ""

        platform_surface = list_font.render(platform_text, True, row_color)
        game_surface = list_font.render(game_text, True, row_color)
        ext_surface = list_font.render(ext_text, True, THEME_COLORS["text"])
        size_surface = list_font.render(size_text, True, THEME_COLORS["text"])
        date_surface = list_font.render(date_text, True, THEME_COLORS["text"])

        platform_rect = platform_surface.get_rect()
        platform_rect.midleft = (rect_x + 20, row_center_y)
        game_rect = game_surface.get_rect()
        game_rect.midleft = (rect_x + 20 + platform_col_width, row_center_y)
        ext_rect = ext_surface.get_rect()
        ext_rect.center = (rect_x + rect_width - 20 - date_col_width - size_col_width - ext_col_width // 2, row_center_y)
        size_rect = size_surface.get_rect()
        size_rect.midright = (rect_x + rect_width - 20 - date_col_width, row_center_y)
        date_rect = date_surface.get_rect()
        date_rect.midright = (rect_x + rect_width - 20, row_center_y)

        if is_selected:
            glow_width = rect_width - 40
            glow_height = game_rect.height + 12
            glow_surface = pygame.Surface((glow_width + 6, glow_height + 6), pygame.SRCALPHA)
            pygame.draw.rect(glow_surface, (*THEME_COLORS["fond_lignes"][:3], 50), (3, 3, glow_width, glow_height), border_radius=8)
            screen.blit(glow_surface, (rect_x + 17, row_center_y - glow_height // 2 - 3))

            selection_bg = pygame.Surface((glow_width, glow_height), pygame.SRCALPHA)
            for j in range(glow_height):
                ratio = j / glow_height
                alpha = int(60 + 20 * ratio)
                pygame.draw.line(selection_bg, (*THEME_COLORS["fond_lignes"][:3], alpha), (0, j), (glow_width, j))
            screen.blit(selection_bg, (rect_x + 20, row_center_y - glow_height // 2))

            border_rect = pygame.Rect(rect_x + 20, row_center_y - glow_height // 2, glow_width, glow_height)
            pygame.draw.rect(screen, (*THEME_COLORS["fond_lignes"][:3], 120), border_rect, width=1, border_radius=8)

        screen.blit(platform_surface, platform_rect)
        screen.blit(game_surface, game_rect)
        screen.blit(ext_surface, ext_rect)
        screen.blit(size_surface, size_rect)
        screen.blit(date_surface, date_rect)

    if len(results) > items_per_page:
        draw_game_scrollbar(
            screen,
            config.global_search_scroll_offset,
            len(results),
            items_per_page,
            rect_x + rect_width - 10,
            rect_y,
            rect_height
        )

def format_size(size):
    """Convertit une taille en octets en format lisible avec unités adaptées à la langue."""
    if not isinstance(size, (int, float)) or size == 0:
        return "N/A"
    
    units = get_size_units()
    for unit in units[:-1]:  # Tous sauf le dernier (Po/PB)
        if size < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} {units[-1]}"  # Dernier niveau (Po/PB)


def format_speed_adaptive(speed_mib_s):
    """Formate une vitesse stockée en MiB/s avec une unité lisible selon son ordre de grandeur."""
    try:
        speed_mib_s = float(speed_mib_s or 0.0)
    except Exception:
        speed_mib_s = 0.0

    if speed_mib_s <= 0:
        units = get_size_units()
        base = units[0] if units else "B"
        return f"0 {base}/s"

    bytes_per_second = speed_mib_s * 1024.0 * 1024.0
    units = get_size_units()
    if not units or len(units) < 4:
        units = ["B", "KB", "MB", "GB"]

    if bytes_per_second < 1024.0:
        return f"{bytes_per_second:.0f} {units[0]}/s"
    if bytes_per_second < (1024.0 ** 2):
        return f"{bytes_per_second / 1024.0:.1f} {units[1]}/s"
    if bytes_per_second < (1024.0 ** 3):
        return f"{bytes_per_second / (1024.0 ** 2):.2f} {units[2]}/s"
    return f"{bytes_per_second / (1024.0 ** 3):.2f} {units[3]}/s"


def draw_history_list(screen):
    # logger.debug(f"Dessin historique, history={config.history}, needs_redraw={config.needs_redraw}")
    history = config.history if hasattr(config, 'history') else load_history()
    history_count = len(history)
    
    # Inverser l'historique pour afficher les plus récents en premier
    # Convertir l'index sélectionné de l'original au tableau inversé
    original_index = config.current_history_item
    history = list(reversed(history))
    
    # Calcul de l'index dans la liste inversée
    # Si original_index=0 (premier), devient len-1 (dernier dans la liste inversée)
    # Si original_index=len-1 (dernier), devient 0 (premier dans la liste inversée)
    if history_count > 0 and original_index >= 0 and original_index < history_count:
        current_history_item_inverted = history_count - 1 - original_index
    else:
        current_history_item_inverted = 0

    active_statuses = {"Téléchargement", "Downloading", "Extracting", "Converting", "Connecting", "Queued", "Paused"}
    completed_statuses = {"Download_OK", "Completed"}
    error_statuses = {"Erreur", "Error"}
    canceled_statuses = {"Canceled", "Cancelled", "Annulé", "Annule"}

    selected_entry = history[current_history_item_inverted] if history and 0 <= current_history_item_inverted < len(history) else None
    selected_status = str((selected_entry or {}).get("status") or "")

    active_download_entry = None
    for entry in history:
        entry_status = str(entry.get("status") or "")
        if entry_status in active_statuses:
            active_download_entry = entry
            break

    # La barre de titre doit refléter l'élément actuellement sélectionné dans la liste
    # d'historique (navigation utilisateur), pas systématiquement le téléchargement actif
    # en arrière-plan si l'utilisateur regarde une autre entrée. On ne se rabat sur le
    # téléchargement actif que si rien n'est sélectionné (ex: historique vide).
    display_entry = selected_entry if selected_entry is not None else active_download_entry
    display_status = str((display_entry or {}).get("status") or "")

    if display_entry and display_status in active_statuses:
        downloaded_size = int(display_entry.get("downloaded_size", 0) or 0)
        total_size_val = int(display_entry.get("total_size", 0) or 0)
        size_text = f"{format_size(downloaded_size)} / {format_size(total_size_val)}" if total_size_val > 0 else format_size(downloaded_size)
        try:
            selected_speed = float(display_entry.get("speed", 0.0) or 0.0)
        except Exception:
            selected_speed = 0.0
        speed_text = format_speed_adaptive(selected_speed)
        title_text = _("history_title_downloading_active").format(size_text, speed_text)
        # SD/CN (seeds/connexions) n'a de sens que pour les téléchargements torrent.
        is_torrent_entry = str(display_entry.get("url") or "").startswith("rgsx+torrent://")
        if is_torrent_entry:
            # Afficher SD/CN dans le titre
            progress_entry = None
            entry_url = str(display_entry.get("url") or "")
            if entry_url and entry_url in config.download_progress:
                progress_entry = config.download_progress[entry_url]
            if progress_entry is not None:
                _sd = int(progress_entry.get("seeds", display_entry.get("seeds", 0) or 0) or 0)
                _cn = int(progress_entry.get("connections", display_entry.get("connections", 0) or 0) or 0)
                downloaded_size = int(progress_entry.get("downloaded_size", display_entry.get("downloaded_size", 0) or 0) or 0)
                total_size_val = int(progress_entry.get("total_size", display_entry.get("total_size", 0) or 0) or 0)
                size_text = f"{format_size(downloaded_size)} / {format_size(total_size_val)}" if total_size_val > 0 else format_size(downloaded_size)
                title_text = _("history_title_downloading_active").format(size_text, speed_text)
            else:
                _sd = int(display_entry.get("seeds", 0) or 0)
                _cn = int(display_entry.get("connections", 0) or 0)
            title_text = f"{title_text}  [{_sd}SD/{_cn}CN]"
        # Afficher l'étape torrent courante dans le titre (connecting / verifying / waiting).
        # On ne montre rien quand on télécharge activement (speed > 0) car l'info de vitesse suffit.
        _aria2_phase = str(display_entry.get("aria2_phase") or "")
        _phase_labels = {
            "connecting": _("aria2_phase_connecting"),
            "verifying":  _("aria2_phase_verifying"),
            "waiting":    _("aria2_phase_waiting"),
            "paused":     _("aria2_phase_paused"),
        }
        _phase_label = _phase_labels.get(_aria2_phase, "")
        if _phase_label:
            title_text = f"{title_text}  [{_phase_label}]"
    elif display_entry and display_status == "Seeding":
        _cn = int(display_entry.get("seeds", 0) or 0)
        _ul = float(display_entry.get("ul_speed", 0.0) or 0.0)
        _ul_text = format_speed_adaptive(_ul)
        title_text = f"Seeding - {_ul_text} - [{_cn}p]"
    elif display_entry and display_status in completed_statuses:
        completed_count = sum(1 for item in history if str(item.get("status") or "") in completed_statuses)
        title_text = _("history_title_completed_count").format(completed_count)
    elif selected_entry and selected_status in error_statuses:
        error_count = sum(1 for item in history if str(item.get("status") or "") in error_statuses)
        title_text = _("history_title_error_count").format(error_count)
    elif selected_entry and selected_status in canceled_statuses:
        canceled_count = sum(1 for item in history if str(item.get("status") or "") in canceled_statuses)
        title_text = _("history_title_canceled_count").format(canceled_count)
    else:
        title_text = _("history_title").format(history_count)

    screen.blit(OVERLAY, (0, 0))
    title_surface = config.title_font.render(title_text, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, title_surface.get_height() // 2 + 20))
    title_rect_inflated = title_rect.inflate(60, 30)
    title_rect_inflated.topleft = ((config.screen_width - title_rect_inflated.width) // 2, 10)
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=12)  # fond opaque
    pygame.draw.rect(screen, THEME_COLORS["border"], title_rect_inflated, 2, border_radius=12)
    screen.blit(title_surface, title_rect)

    # Prioritize the game title by shrinking size/status columns.
    column_width_percentages = {
        "platform": 0.13,
        "game_name": 0.40,
        "ext": 0.07,
        "folder": 0.16,
        "size": 0.06,
        "status": 0.18
    }
    available_width = int(0.95 * config.screen_width - 60)  # Total available width for columns
    col_platform_width = int(available_width * column_width_percentages["platform"])
    col_game_width = int(available_width * column_width_percentages["game_name"])
    col_ext_width = int(available_width * column_width_percentages["ext"])
    col_folder_width = int(available_width * column_width_percentages["folder"])
    col_size_width = int(available_width * column_width_percentages["size"])
    col_status_width = int(available_width * column_width_percentages["status"])
    rect_width = int(0.95 * config.screen_width)

    line_height = config.small_font.get_height() + 10
    header_height = line_height
    margin_top_bottom = 20
    extra_margin_top = 40
    extra_margin_bottom = 80
    title_height = config.title_font.get_height() + 20

    # Sécuriser current_history_item_inverted pour éviter IndexError
    if history:
        if current_history_item_inverted < 0 or current_history_item_inverted >= len(history):
            current_history_item_inverted = max(0, min(len(history) - 1, current_history_item_inverted))
    else:
        current_history_item_inverted = 0

    if not history:
        logger.debug("Aucun historique disponible")
        message = _("history_empty")
        lines = wrap_text(message, config.font, config.screen_width - 80)
        line_height = config.font.get_height() + 5
        text_height = len(lines) * line_height
        rect_height = text_height + 2 * margin_top_bottom
        max_text_width = max([config.font.size(line)[0] for line in lines], default=300)
        rect_width = max_text_width + 80
        rect_x = (config.screen_width - rect_width) // 2
        rect_y = (config.screen_height - rect_height) // 2

        screen.blit(OVERLAY, (0, 0))
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
        pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

        for i, line in enumerate(lines):
            text_surface = config.font.render(line, True, THEME_COLORS["text"])
            text_rect = text_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
            screen.blit(text_surface, text_rect)
        return

    # Espace visible garanti entre le titre et la liste, et au-dessus du footer
    top_gap = 20
    bottom_reserved = 70  # réserve pour le footer (barre des contrôles) + marge visuelle (réduit)

    # Positionner la liste juste après le titre, avec un espace dédié
    # Utiliser le rectangle du titre déjà dessiné pour une meilleure précision
    title_bottom = title_rect_inflated.bottom
    rect_y = title_bottom + top_gap

    # Calculer l'espace disponible en bas en réservant une zone pour le footer
    available_height = max(0, config.screen_height - rect_y - bottom_reserved)
    # Déterminer le nombre d'éléments par page en tenant compte de l'en-tête et des marges internes
    items_per_page = max(1, (available_height - header_height - 2 * margin_top_bottom) // line_height)

    rect_height = header_height + items_per_page * line_height + 2 * margin_top_bottom
    rect_x = (config.screen_width - rect_width) // 2

    config.history_scroll_offset = max(0, min(config.history_scroll_offset, max(0, len(history) - items_per_page)))
    if current_history_item_inverted < config.history_scroll_offset:
        config.history_scroll_offset = current_history_item_inverted
    elif current_history_item_inverted >= config.history_scroll_offset + items_per_page:
        config.history_scroll_offset = current_history_item_inverted - items_per_page + 1


    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    headers = [_("history_column_system"), _("history_column_game"), _("game_header_ext"), _("history_column_folder"), _("history_column_size"), _("history_column_status")]
    header_y = rect_y + margin_top_bottom + header_height // 2
    header_x_positions = [
        rect_x + 20 + col_platform_width // 2,
        rect_x + 20 + col_platform_width + col_game_width // 2,
        rect_x + 20 + col_platform_width + col_game_width + col_ext_width // 2,
        rect_x + 20 + col_platform_width + col_game_width + col_ext_width + col_folder_width // 2,
        rect_x + 20 + col_platform_width + col_game_width + col_ext_width + col_folder_width + col_size_width // 2,
        rect_x + 20 + col_platform_width + col_game_width + col_ext_width + col_folder_width + col_size_width + col_status_width // 2
    ]
    for header, x_pos, col_width in zip(headers, header_x_positions, [col_platform_width, col_game_width, col_ext_width, col_folder_width, col_size_width, col_status_width]):
        header_font, header_display = fit_font(header, 28, col_width - 8)
        text_surface = header_font.render(header_display, True, THEME_COLORS["text"])
        text_rect = text_surface.get_rect(center=(x_pos, header_y))
        screen.blit(text_surface, text_rect)

    separator_y = rect_y + margin_top_bottom + header_height
    pygame.draw.line(screen, THEME_COLORS["border"], (rect_x + 20, separator_y), (rect_x + rect_width - 20, separator_y), 2)

    for idx, i in enumerate(range(config.history_scroll_offset, min(config.history_scroll_offset + items_per_page, len(history)))):
        entry = history[i]
        platform = entry.get("platform", "Inconnu")
        raw_game_name = entry.get("game_name", "Inconnu")
        game_name = entry.get("display_name") or get_clean_display_name(raw_game_name, platform)
        ext_text = get_display_extension(raw_game_name)
        folder_text = _get_dest_folder_name(platform)
        
        # Correction du calcul de la taille
        status = entry.get("status", "Inconnu")
        progress = entry.get("progress", 0)
        progress = max(0, min(100, progress))  # Clamp progress between 0 and 100

        size = entry.get("total_size", 0)
        if (not size or int(size or 0) <= 0) and status in ["Téléchargement", "Downloading"]:
            size = entry.get("downloaded_size", 0)
        color = THEME_COLORS["fond_lignes"] if i == current_history_item_inverted else THEME_COLORS["text"]
        size_text = format_size(size)

        # Precompute provider prefix once
        provider_prefix = entry.get("provider_prefix") or (entry.get("provider") + ":" if entry.get("provider") else "")
        
        # Compute status text (optimized version without redundant prefix for errors)
        if status in ["Téléchargement", "Downloading"]:
            # Vérifier si un message personnalisé existe (ex: mode gratuit avec attente)
            custom_message = entry.get('message', '')
            total_size_value = int(entry.get("total_size", 0) or 0)
            downloaded_size_value = int(entry.get("downloaded_size", 0) or 0)
            seeds_value = int(entry.get("seeds", 0) or 0)
            connections_value = int(entry.get("connections", 0) or 0)
            torrent_phase = str(entry.get("aria2_phase") or "")
            # Détecter les messages du mode gratuit (commencent par '[' dans toutes les langues)
            if custom_message and (
                custom_message.strip().startswith('[')
                or (torrent_phase.startswith("qbt_") and torrent_phase != "qbt_downloading")
            ):
                # Afficher les étapes qBittorrent et les messages d'attente du mode gratuit.
                status_text = custom_message
            elif total_size_value <= 0 and downloaded_size_value > 0:
                status_text = str(status)
            else:
                # Comportement normal: afficher le pourcentage
                display_progress = "<1" if (progress <= 0 and total_size_value > 0 and downloaded_size_value > 0) else progress
                status_text = _("history_status_downloading").format(display_progress)
                # SD/CN sont maintenant affichés dans le titre, pas ici
                # Coerce to string and prefix provider when relevant
                status_text = str(status_text or "")
                if provider_prefix and not status_text.startswith(provider_prefix):
                    status_text = f"{provider_prefix} {status_text}"
        elif status == "Extracting":
            status_text = _("history_status_extracting").format(progress)
            status_text = str(status_text or "")
            if provider_prefix and not status_text.startswith(provider_prefix):
                status_text = f"{provider_prefix} {status_text}"
        elif status in ("Download_OK", "Completed"):
            # Completed: no provider prefix (per requirement)
            status_text = _("history_status_completed")
            status_text = str(status_text or "")
        elif status == "Seeding":
            _cn = int(entry.get("seeds", 0) or 0)
            status_text = _("history_status_seeding").format(_cn)
            status_text = str(status_text or "")
        elif status == "Erreur":
            # Prefer friendly mapped message now stored in 'message'
            status_text = entry.get('message')
            if not status_text:
                # Some legacy entries might have only raw in result[1] or auxiliary field
                status_text = entry.get('raw_error_realdebrid') or entry.get('error') or 'Échec'
            # Coerce to string early for safe operations
            status_text = str(status_text or "")
            # Strip redundant prefixes if any
            for prefix in ["Erreur :", "Erreur:", "Error:", "Error :"]:
                if status_text.startswith(prefix):
                    status_text = status_text[len(prefix):].strip()
                    break
            if provider_prefix and not status_text.startswith(provider_prefix):
                status_text = f"{provider_prefix} {status_text}"
        elif status == "Canceled":
            status_text = _("history_status_canceled")
            status_text = str(status_text or "")
        elif status == "Queued":
            status_text = _("download_queued")
            status_text = str(status_text or "")
        elif status == "Converting":
            status_text = _("web_history_status_converting")
            status_text = str(status_text or "")
        else:
            status_text = str(status or "")

        # Determine color dedicated to status (independent from selection for better readability)
        if status == "Erreur" or status == "Error":
            status_color = THEME_COLORS.get("error_text", (255, 0, 0))
        elif status == "Canceled":
            status_color = THEME_COLORS.get("warning_text", (255, 100, 0))
        elif status == "Download_OK" or status == "Completed":
            # Use green OK color
            status_color = THEME_COLORS.get("success_text", (0, 255, 0))
        elif status == "Seeding":
            # Seeding : couleur verte légèrement différente
            status_color = THEME_COLORS.get("success_text", (0, 220, 120))
        elif status in ("Downloading", "Téléchargement", "downloading", "Extracting", "Converting", "Queued", "Connecting"):
            # En cours - couleur bleue/cyan pour différencier des autres
            status_color = THEME_COLORS.get("text_selected", (100, 180, 255))
        else:
            status_color = THEME_COLORS.get("text", (255, 255, 255))

        platform_font, platform_text = fit_font(platform, 28, col_platform_width - 10)
        game_font, game_text = fit_font(str(game_name), 28, col_game_width - 10, truncator=lambda t, f, w: truncate_text_middle(t, f, w, is_filename=False))
        ext_font, ext_text = fit_font(ext_text, 28, col_ext_width - 10)
        folder_font, folder_text = fit_font(folder_text, 28, col_folder_width - 10)
        size_font, size_text = fit_font(size_text, 28, col_size_width - 10)
        status_font, status_text = fit_font(str(status_text or ""), 28, col_status_width - 10, truncator=lambda t, f, w: truncate_text_middle(t, f, w, is_filename=False))

        y_pos = rect_y + margin_top_bottom + header_height + idx * line_height + line_height // 2
        platform_surface = platform_font.render(platform_text, True, color)
        game_surface = game_font.render(game_text, True, color)
        ext_surface = ext_font.render(ext_text, True, color)
        folder_surface = folder_font.render(folder_text, True, color)
        size_surface = size_font.render(size_text, True, color)  # Correction ici
        status_surface = status_font.render(status_text, True, status_color)

        platform_rect = platform_surface.get_rect(center=(header_x_positions[0], y_pos))
        game_rect = game_surface.get_rect(center=(header_x_positions[1], y_pos))
        ext_rect = ext_surface.get_rect(center=(header_x_positions[2], y_pos))
        folder_rect = folder_surface.get_rect(center=(header_x_positions[3], y_pos))
        size_rect = size_surface.get_rect(center=(header_x_positions[4], y_pos))
        status_rect = status_surface.get_rect(center=(header_x_positions[5], y_pos))

        if i == current_history_item_inverted:
            glow_surface = pygame.Surface((rect_width - 40, line_height), pygame.SRCALPHA)
            pygame.draw.rect(glow_surface, THEME_COLORS["fond_lignes"] + (50,), (0, 0, rect_width - 40, line_height), border_radius=8)
            screen.blit(glow_surface, (rect_x + 20, y_pos - line_height // 2))

        screen.blit(platform_surface, platform_rect)
        screen.blit(game_surface, game_rect)
        screen.blit(ext_surface, ext_rect)
        screen.blit(folder_surface, folder_rect)
        screen.blit(size_surface, size_rect)
        screen.blit(status_surface, status_rect)

    if len(history) > items_per_page:
        try:
            draw_history_scrollbar(
                screen,
                config.history_scroll_offset,
                len(history),
                items_per_page,
                rect_x + rect_width - 10,
                rect_y,
                rect_height
            )
        except NameError as e:
            logger.error(f"Erreur : draw_history_scrollbar non défini: {str(e)}")

# Barre de défilement de l'historique
def draw_history_scrollbar(screen, scroll_offset, total_items, visible_items, x, y, height):
    """Affiche la barre de défilement avec un style moderne."""
    if total_items <= visible_items:
        return
    game_area_height = height
    scrollbar_height = game_area_height * (visible_items / total_items) - 10
    scrollbar_y = y + (game_area_height - scrollbar_height) * (scroll_offset / max(1, total_items - visible_items)) + 10
    pygame.draw.rect(screen, THEME_COLORS["fond_lignes"], (x, scrollbar_y, 5, scrollbar_height), border_radius=4)

# Écran confirmation vider historique
def draw_clear_history_dialog(screen):
    """Affiche la boîte de dialogue de confirmation pour vider l'historique."""
    screen.blit(OVERLAY, (0, 0))

    message = _("confirm_clear_history")
    wrapped_message = wrap_text(message, config.font, config.screen_width - 80)
    line_height = config.font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 150
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    for i, line in enumerate(wrapped_message):
        text = config.font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    button_width = min(160, (rect_width - 60) // 2)
    draw_stylized_button(screen, _("button_yes"), rect_x + rect_width // 2 - button_width - 10, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=config.confirm_clear_selection == 1)
    draw_stylized_button(screen, _("button_no"), rect_x + rect_width // 2 + 10, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=config.confirm_clear_selection == 0)

def draw_cancel_download_dialog(screen):
    """Affiche la boîte de dialogue de confirmation pour annuler un téléchargement."""
    screen.blit(OVERLAY, (0, 0))

    message = _("confirm_cancel_download")
    wrapped_message = wrap_text(message, config.font, config.screen_width - 80)
    line_height = config.font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 150
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    for i, line in enumerate(wrapped_message):
        text = config.font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    button_width = min(160, (rect_width - 60) // 2)
    draw_stylized_button(screen, _("button_yes"), rect_x + rect_width // 2 - button_width - 10, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=config.confirm_cancel_selection == 1)
    draw_stylized_button(screen, _("button_no"), rect_x + rect_width // 2 + 10, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=config.confirm_cancel_selection == 0)

# Affichage du clavier virtuel sur non-PC
def draw_virtual_keyboard(screen):
    """Affiche le clavier de recherche, identique à celui de ScreenScraper."""
    panel_rect, key_size, key_gap, padding = get_search_keyboard_layout()
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], panel_rect, border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], panel_rect, 2, border_radius=12)
    key_font = make_font(max(12, int(key_size * 0.75)))
    _draw_char_keys(screen, panel_rect.x + padding, panel_rect.y + padding, key_size, key_gap,
                    key_font, config.selected_key)

# Écran de progression de téléchargement/extraction
def draw_progress_screen(screen):
    """Affiche l'écran de progression des téléchargements avec un style moderne."""
    if not config.download_tasks:
        logger.debug("Aucune tâche de téléchargement active")
        return

    task = list(config.download_tasks.keys())[0]
    game_name = config.download_tasks[task][2]
    url = config.download_tasks[task][1]
    progress = config.download_progress.get(url, {"downloaded_size": 0, "total_size": 0, "status": "Téléchargement", "progress_percent": 0})
    status = progress.get("status", "Téléchargement")
    downloaded_size = progress["downloaded_size"]
    total_size = progress["total_size"]
    progress_percent = progress["progress_percent"]
    # S'assurer que le pourcentage est entre 0 et 100
    progress_percent = max(0, min(100, progress_percent))

    screen.blit(OVERLAY, (0, 0))

    title_text = _("download_status").format(status, truncate_text_middle(game_name, config.font, config.screen_width - 200))
    title_lines = wrap_text(title_text, config.font, config.screen_width - 80)
    line_height = config.font.get_height() + 5
    text_height = len(title_lines) * line_height
    margin_top_bottom = 20
    bar_height = int(config.screen_height * 0.0278)
    percent_height = config.progress_font.get_height() + 5
    rect_height = text_height + bar_height + percent_height + 3 * margin_top_bottom
    max_text_width = max([config.font.size(line)[0] for line in title_lines], default=300)
    bar_width = max_text_width
    rect_width = max_text_width + 80
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    for i, line in enumerate(title_lines):
        title_render = config.font.render(line, True, THEME_COLORS["text"])
        title_rect = title_render.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(title_render, title_rect)

    bar_y = rect_y + text_height + margin_top_bottom
    progress_width = 0
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x + 20, bar_y, bar_width, bar_height), border_radius=8)
    if total_size > 0:
        # Limiter le pourcentage entre 0 et 100 pour l'affichage de la barre
        progress_width = int(bar_width * (min(100, max(0, progress_percent)) / 100))

# Écran avertissement extension non supportée téléchargement
def draw_extension_warning(screen):
    """Affiche un avertissement pour une extension non reconnue ou un fichier ZIP."""
    if not config.pending_download:
        logger.error("config.pending_download est None ou vide dans extension_warning, retour anticipé")
        return
    
    url, platform, game_name, is_zip_non_supported = config.pending_download
    # Log réduit: pas de détail verbeux ici
    is_zip = is_zip_non_supported
    if not game_name:
        game_name = "Inconnu"
        logger.warning("game_name vide, utilisation de 'Inconnu'")

    if is_zip:
        core = _("extension_warning_zip").format(game_name)
        hint = ""
    else:
        # Ajout d'un indice pour activer le téléchargement des extensions inconnues
        try:
            hint = _("extension_warning_enable_unknown_hint")
        except Exception:
            hint = ""
        core = _("extension_warning_unsupported").format(game_name)

    # Nettoyer et préparer les lignes
    max_width = config.screen_width - 80
    core_lines = wrap_text(core, config.font, max_width)
    hint_text = (hint or "").replace("\n", " ").strip()
    hint_lines = wrap_text(hint_text, config.small_font, max_width) if hint_text else []

    try:
        line_height_core = config.font.get_height() + 5
        line_height_hint = config.small_font.get_height() + 4
        spacing_between = 6 if hint_lines else 0
        text_height = len(core_lines) * line_height_core + (spacing_between) + len(hint_lines) * line_height_hint
        button_height = int(config.screen_height * 0.0463)
        margin_top_bottom = 20
        rect_height = text_height + button_height + 2 * margin_top_bottom
        max_text_width = max(
            [config.font.size(l)[0] for l in core_lines] + ([config.small_font.size(l)[0] for l in hint_lines] if hint_lines else []),
            default=300,
        )
        rect_width = max_text_width + 80
        rect_x = (config.screen_width - rect_width) // 2
        rect_y = (config.screen_height - rect_height) // 2

        screen.blit(OVERLAY, (0, 0))
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
        pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

        # Lignes du cœur du message (orange)
        for i, line in enumerate(core_lines):
            text_surface = config.font.render(line, True, THEME_COLORS["warning_text"])
            text_rect = text_surface.get_rect(center=(
                config.screen_width // 2,
                rect_y + margin_top_bottom + i * line_height_core + line_height_core // 2,
            ))
            screen.blit(text_surface, text_rect)

        # Lignes d'indice (blanc/gris) si présentes
        if hint_lines:
            hint_start_y = rect_y + margin_top_bottom + len(core_lines) * line_height_core + spacing_between
            for j, hline in enumerate(hint_lines):
                hsurf = config.small_font.render(hline, True, THEME_COLORS["text"])
                hrect = hsurf.get_rect(center=(
                    config.screen_width // 2,
                    hint_start_y + j * line_height_hint + line_height_hint // 2,
                ))
                screen.blit(hsurf, hrect)

        draw_stylized_button(screen, _("button_yes"), rect_x + rect_width // 2 - 180, rect_y + text_height + margin_top_bottom, 160, button_height, selected=config.extension_confirm_selection == 0)
        draw_stylized_button(screen, _("button_no"), rect_x + rect_width // 2 + 20, rect_y + text_height + margin_top_bottom, 160, button_height, selected=config.extension_confirm_selection == 1)

    except Exception as e:
        logger.error(f"Erreur lors du rendu de extension_warning : {str(e)}")
        error_message = "Erreur d'affichage de l'avertissement."
        wrapped_error = wrap_text(error_message, config.font, config.screen_width - 80)
        line_height = config.font.get_height() + 5
        rect_height = len(wrapped_error) * line_height + 2 * 20
        max_text_width = max([config.font.size(line)[0] for line in wrapped_error], default=300)
        rect_width = max_text_width + 80
        rect_x = (config.screen_width - rect_width) // 2
        rect_y = (config.screen_height - rect_height) // 2

        screen.blit(OVERLAY, (0, 0))
        pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
        pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

        for i, line in enumerate(wrapped_error):
            error_surface = config.font.render(line, True, THEME_COLORS["error_text"])
            error_rect = error_surface.get_rect(center=(config.screen_width // 2, rect_y + 20 + i * line_height + line_height // 2))
            screen.blit(error_surface, error_rect)

# Affichage des contrôles en bas de page
def draw_controls(screen, menu_state, current_music_name=None, music_popup_start_time=0):
    """Affiche les contrôles contextuels en bas de l'écran selon le menu_state."""
    if menu_state == "platform_search" and getattr(config, 'joystick', False) and getattr(config, 'global_search_editing', False):
        menu_state = "platform_search_edit"
    
    hold_label = f"{config.confirm_long_press_threshold / 1000:g}s"

    # Mapping des contrôles par menu_state
    controls_map = {
        "platform": [
            ("history", _("controls_platform_history")),
            ("filter", _("controls_platform_filter")),
            ("confirm", _("controls_platform_confirm")),
            (f"confirm@{hold_label}", _("controls_platform_longpress")),
            ("start", _("controls_platform_settings")),
        ],
        "platform_search": [
            ("confirm", _("controls_confirm_select")),
            ("clear_history", _("controls_action_queue")),
            (("page_up", "page_down"), _("controls_pages")),
            ("filter", _("controls_action_edit_search")),
            ("cancel", _("controls_cancel_back")),
        ],
        "platform_search_edit": [
            ("confirm", _("controls_action_select_char")),
            ("delete", _("controls_action_delete")),
            ("space", _("controls_action_space")),
            ("filter", _("controls_action_show_results")),
            ("cancel", _("controls_cancel_back")),
        ],
        "game": [
            ("confirm", _("controls_action_download")),
            *([(f"confirm@{hold_label}", _("controls_longpress_game_info"))] if not is_screenscraper_disabled() else []),
            ("clear_history", _("controls_action_queue")),
            (("page_up", "page_down"), _("controls_pages")),
            ("filter", _("controls_filter_search")),
            ("history", _("controls_action_history")),
        ],
        "history": [
            ("confirm", _("history_game_options_title")),
            ("clear_history", _("controls_action_clear_history")),
            ("history", _("controls_action_close_history")),
            ("cancel", _("controls_cancel_back")),
        ],
        "history_show_folder": [
            ("confirm", _("button_OK")),
            ("clear_history", _("history_move_action")),
            ("cancel", _("controls_cancel_back")),
        ],
        "game_info": [
            ("cancel", _("controls_cancel_back")),
        ],
        "error": [
            ("confirm", _("controls_confirm_select")),
        ],
        "confirm_exit": [
            ("confirm", _("controls_confirm_select")),
            ("cancel", _("controls_cancel_back")),
        ],
        "extension_warning": [
            ("confirm", _("controls_confirm_select")),
        ],
        "folder_browser": [
            ("confirm", _("folder_browser_enter")),
            (("page_up", "page_down"), _("controls_pages")),
            ("history", _("folder_browser_select")),
            ("clear_history", _("folder_new_folder")),
            ("cancel", _("controls_cancel_back")),
        ],
        "folder_browser_new_folder": [
            ("confirm", _("controls_action_select_char")),
            ("delete", _("controls_action_delete")),
            ("space", _("controls_action_space")),
            ("history", _("folder_new_confirm")),
            ("cancel", _("controls_cancel_back")),
        ],
        "platform_folder_config": [
            ("confirm", _("controls_confirm_select")),
            ("cancel", _("controls_cancel_back")),
        ],
        "pause_settings_roms_folder": [
            ("confirm", _("folder_browser_browse")),
            ("clear_history", _("settings_roms_folder_default")),
            ("cancel", _("controls_cancel_back")),
        ],
        "pause_connection_status": [
            ("cancel", _("controls_cancel_back")),
        ],
        "pause_api_keys_status": [
            ("confirm", _("api_keys_action_edit")),
            ("history", _("api_keys_action_test")),
            ("cancel", _("controls_cancel_back")),
        ],
        "api_key_input": [
            *(
                [
                    ("confirm", _("controls_action_select_char")),
                    ("page_up", _("controls_action_delete")),
                    ("page_down", _("controls_action_space")),
                    ("filter", _("controls_action_shift")),
                    ("history", _("api_key_input_save")),
                    ("cancel", _("controls_cancel_back")),
                ]
                if getattr(config, "joystick", False)
                else [
                    ("confirm", _("api_key_input_save")),
                    ("delete", _("controls_action_delete")),
                    ("cancel", _("controls_cancel_back")),
                ]
            ),
        ],
        "filter_platforms": [
            ("confirm", _("controls_confirm_select")),
            (("left", "right"), (_("filter_expand_collapse") if _ and _("filter_expand_collapse") != "filter_expand_collapse" else "Expand/Collapse")),
            (("page_up", "page_down"), f"{_('filter_all')} / {_('filter_none')}"),
            ("history", _("filter_apply")),
            ("cancel", _("controls_cancel_back")),
        ],
        "support_dialog": [
            ("start", _("controls_cancel_back")),
        ],
        "screenscraper_input": [
            *(
                [
                    ("confirm", _("controls_action_select_char")),
                    ("page_up", _("controls_action_delete")),
                    ("page_down", _("controls_action_space")),
                    (("delete", "space"), _("screenscraper_input_switch_field")),
                    ("filter", _("controls_action_shift")),
                    ("history", _("screenscraper_input_save")),
                    ("cancel", _("controls_cancel_back")),
                ]
                if getattr(config, "joystick", False)
                else [
                    ("confirm", _("screenscraper_input_save")),
                    ("delete", _("controls_action_delete")),
                    (("page_up", "page_down"), _("screenscraper_input_switch_field")),
                    ("cancel", _("controls_cancel_back")),
                ]
            ),
        ],
        "archive_org_input": [
            *(
                [
                    ("confirm", _("controls_action_select_char")),
                    ("page_up", _("controls_action_delete")),
                    ("page_down", _("controls_action_space")),
                    (("delete", "space"), _("screenscraper_input_switch_field")),
                    ("filter", _("controls_action_shift")),
                    ("history", _("screenscraper_input_save")),
                    ("cancel", _("controls_cancel_back")),
                ]
                if getattr(config, "joystick", False)
                else [
                    ("confirm", _("screenscraper_input_save")),
                    ("delete", _("controls_action_delete")),
                    (("page_up", "page_down"), _("screenscraper_input_switch_field")),
                    ("cancel", _("controls_cancel_back")),
                ]
            ),
        ],
        "media_manager": [
            ("confirm", _("controls_confirm_select")),
            (("left", "right"), _("media_profile")),
            ("history", _("media_start_shortcut")),
            ("cancel", _("controls_cancel_back")),
        ],
        "pause_scrap_menu": [
            ("confirm", _("controls_confirm_select")),
            ("cancel", _("controls_cancel_back")),
        ],
    }
    controls_map["theromdepot_input"] = controls_map["archive_org_input"]

    if (
        menu_state == "pause_api_keys_status"
        and getattr(config, "api_keys_status_selection", 0) == len(API_KEY_PROVIDERS) + 1
    ):
        controls_map["pause_api_keys_status"] = [
            ("confirm", _("api_keys_action_edit")),
            ("cancel", _("controls_cancel_back")),
        ]
    
    # Cas spécial : pause_settings_menu avec option roms_folder sélectionnée
    if menu_state == "pause_settings_menu":
        roms_folder_index = 3  # Index de l'option Dossier ROMs
        if getattr(config, 'pause_settings_selection', 0) == roms_folder_index:
            menu_state = "pause_settings_roms_folder"
    
    # Récupérer les contrôles pour ce menu, sinon affichage par défaut
    controls_list = controls_map.get(menu_state, [
        ("confirm", _("controls_confirm_select")),
        ("cancel", _("controls_cancel_back")),
    ])
    
    # Construire les lignes avec icônes
    icon_lines = []
    
    # Sur la page loading afficher version et musique
    if menu_state == "loading":
        icon_lines.append(f"RGSX v{config.app_version}")
    else:
        # Pour les autres menus: affichage avec icônes et contrôles contextuels sur une seule ligne
        all_controls = []
        for action, label in controls_list:
            # Gérer les cas où action peut être une tuple (ex: ("page_up", "page_down"))
            if isinstance(action, tuple):
                # Afficher plusieurs touches avec icônes
                all_controls.append(("icons", list(action), label))
            else:
                # Une seule touche avec icône
                all_controls.append(("icons", [action], label))
        
        # Combiner tous les contrôles sur une seule ligne avec séparateurs
        icon_lines.append(("icons_combined", all_controls))
    
    # Rendu des lignes avec icônes
    max_width = config.screen_width - 40
    icon_surfs = []
    
    # Calculer la taille des icônes en fonction du footer_font_scale
    footer_scale = config.accessibility_settings.get("footer_font_scale", 1.0)
    base_icon_size = 20
    scaled_icon_size = int(base_icon_size * footer_scale)
    base_icon_gap = 6
    scaled_icon_gap = int(base_icon_gap * footer_scale)
    base_icon_text_gap = 10
    scaled_icon_text_gap = int(base_icon_text_gap * footer_scale)
    
    for line_data in icon_lines:
        if isinstance(line_data, tuple) and len(line_data) >= 2:
            if line_data[0] == "icons_combined":
                # Combiner tous les contrôles sur une seule ligne
                all_controls = line_data[1]
                try:
                    final_surf = _render_combined_footer_controls(all_controls, max_width - 20, THEME_COLORS["text"])
                    icon_surfs.append(final_surf)
                except Exception:
                    pass
            elif line_data[0] == "icons" and len(line_data) == 3:
                ignored, actions, label = line_data
                try:
                    surf = _render_icons_line(actions, label, max_width, config.tiny_font, THEME_COLORS["text"], icon_size=scaled_icon_size, icon_gap=scaled_icon_gap, icon_text_gap=scaled_icon_text_gap)
                    icon_surfs.append(surf)
                except Exception:
                    text_surface = config.tiny_font.render(f"{label}", True, THEME_COLORS["text"])
                    icon_surfs.append(text_surface)
        else:
            # Texte simple (pour la ligne platform)
            text_surface = config.tiny_font.render(line_data, True, THEME_COLORS["text"])
            icon_surfs.append(text_surface)
    
    # Calculer hauteur totale
    total_height = sum(s.get_height() for s in icon_surfs) + max(0, (len(icon_surfs) - 1)) * 4 + 8
    rect_height = total_height
    rect_y = config.screen_height - rect_height - 5
    rect_x = (config.screen_width - max_width) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, max_width, rect_height), border_radius=8)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, max_width, rect_height), 1, border_radius=8)

    # Afficher les lignes
    y = rect_y + 4
    for surf in icon_surfs:
        x_centered = rect_x + (max_width - surf.get_width()) // 2
        screen.blit(surf, (x_centered, y))
        y += surf.get_height() + 4


# Menu pause
def draw_language_menu(screen):
    """Dessine le menu de sélection de langue avec un style moderne.

    Améliorations:
    - Hauteur des boutons réduite et responsive selon la taille d'écran.
    - Bloc (titre + liste de langues) centré verticalement.
    - Gestion d'overflow: réduit légèrement la hauteur/espacement si nécessaire.
    """
    
    screen.blit(OVERLAY, (0, 0))
    
    # Obtenir les langues disponibles
    available_languages = get_available_languages()
    
    if not available_languages:
        logger.error("Aucune langue disponible")
        return
    
    # Instruction en haut - calculer d'abord pour connaître l'espace disponible
    instruction_text = _("language_select_instruction")
    instruction_height = get_top_instruction_height(instruction_text)
    footer_height = 70
    
    # Espace disponible pour le contenu (entre instruction et footer)
    available_h = config.screen_height - instruction_height - footer_height - 20
    
    # Titre (mesuré d'abord pour connaître la hauteur réelle du fond)
    title_text = _("language_select_title")
    title_surface = config.font.render(title_text, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect()
    # Padding responsive plus léger
    hpad = max(20, min(30, int(config.screen_width * 0.03)))
    vpad = max(6, min(10, int(title_surface.get_height() * 0.3)))
    title_bg_rect = title_rect.inflate(hpad, vpad)

    # Calculer hauteur dynamique basée sur la taille de police
    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    
    # Calculer largeur maximale nécessaire pour les noms de langues
    max_text_width = 0
    for lang_code in available_languages:
        lang_name = get_language_name(lang_code)
        text_surface = config.font.render(lang_name, True, THEME_COLORS["text"])
        if text_surface.get_width() > max_text_width:
            max_text_width = text_surface.get_width()
    
    # Largeur bornée entre valeur calculée et limites raisonnables
    button_width = max(200, min(400, max_text_width + 40))
    
    # Nombre de langues
    n = len(available_languages)
    
    # Calculer la hauteur de bouton idéale en fonction de l'espace disponible
    # Espace pour les boutons = available_h - titre - espacement titre
    title_total_height = title_bg_rect.height + 8  # titre + petit espace
    space_for_buttons = available_h - title_total_height
    
    # Calculer hauteur et espacement optimaux
    # On veut : n * button_height + (n-1) * spacing <= space_for_buttons
    # Avec spacing = 0.2 * button_height environ
    # Donc : n * h + (n-1) * 0.2 * h = h * (n + 0.2*(n-1)) <= space_for_buttons
    # h <= space_for_buttons / (n + 0.2*(n-1))
    
    max_button_height = space_for_buttons / (n + 0.15 * max(0, n - 1))
    
    # Borner la hauteur des boutons
    button_height = int(min(50, max(24, min(max_button_height, font_height + 12))))
    button_spacing = max(4, min(8, int(button_height * 0.15)))
    
    # Recalculer la hauteur totale
    total_buttons_height = n * button_height + (n - 1) * button_spacing
    content_height = title_bg_rect.height + 8 + total_buttons_height
    
    # Réduction supplémentaire si nécessaire
    safety_counter = 0
    while content_height > available_h and safety_counter < 30:
        if button_height > 24:
            button_height -= 1
        elif button_spacing > 2:
            button_spacing -= 1
        else:
            break
        total_buttons_height = n * button_height + (n - 1) * button_spacing
        content_height = title_bg_rect.height + 8 + total_buttons_height
        safety_counter += 1
    
    # Positionner le bloc au centre verticalement
    content_top = instruction_height + max(5, (available_h - content_height) // 2)
    
    # Positionner le titre
    title_bg_rect.centerx = config.screen_width // 2
    title_bg_rect.y = content_top
    title_rect.center = (title_bg_rect.centerx, title_bg_rect.y + title_bg_rect.height // 2)

    # Dessiner le titre
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_bg_rect, border_radius=8)
    pygame.draw.rect(screen, THEME_COLORS["border"], title_bg_rect, 2, border_radius=8)
    screen.blit(title_surface, title_rect)

    # Démarrer la liste juste sous le titre
    start_y = title_bg_rect.bottom + 8
    
    for i, lang_code in enumerate(available_languages):
        # Obtenir le nom de la langue
        lang_name = get_language_name(lang_code)

        # Position du bouton
        button_x = (config.screen_width - button_width) // 2
        button_y = start_y + i * (button_height + button_spacing)

        # Dessiner le bouton
        button_color = THEME_COLORS["button_hover"] if i == config.selected_language_index else THEME_COLORS["button_idle"]
        pygame.draw.rect(screen, button_color, (button_x, button_y, button_width, button_height), border_radius=8)
        pygame.draw.rect(screen, THEME_COLORS["border"], (button_x, button_y, button_width, button_height), 2, border_radius=8)

        # Texte avec gestion du dépassement
        text_surface = config.font.render(lang_name, True, THEME_COLORS["text"])
        available_width = button_width - 16  # Marge de 8px de chaque côté
        
        if text_surface.get_width() > available_width:
            # Tronquer le texte avec "..."
            truncated_text = lang_name
            while text_surface.get_width() > available_width and len(truncated_text) > 0:
                truncated_text = truncated_text[:-1]
                text_surface = config.font.render(truncated_text + "...", True, THEME_COLORS["text"])
        
        text_rect = text_surface.get_rect(center=(button_x + button_width // 2, button_y + button_height // 2))
        screen.blit(text_surface, text_rect)
    
    # Dessiner l'instruction en haut
    draw_menu_instruction(screen, instruction_text)

def _get_top_instruction_font(instruction_text):
    """Police de l'instruction du haut, réduite si le texte ne tient pas dans le cadre."""
    max_text_width = config.screen_width - (20 * 2) - (15 * 2)
    return fit_font(instruction_text, 28, max_text_width)

def get_top_instruction_height(instruction_text):
    """Calcule la hauteur totale occupée par l'instruction en haut (cadre + marge).
    
    Retourne 0 si pas d'instruction.
    """
    if not instruction_text:
        return 0
    try:
        margin_top = 3
        margin_bottom = 6  # Espace entre l'instruction et le menu
        padding_y = 4
        instruction_font, _display_text = _get_top_instruction_font(instruction_text)
        frame_height = instruction_font.get_height() + (padding_y * 2)
        return margin_top + frame_height + margin_bottom
    except Exception:
        return 0

def draw_top_instruction(screen, instruction_text):
    """Dessine une instruction en haut de l'écran dans un cadre élégant sur une ligne.
    
    - Largeur maximale de l'écran avec marges
    - Centré horizontalement
    - Fond semi-transparent avec bordure
    - Police réduite (puis texte tronqué) si l'instruction ne tient pas
    
    Retourne la hauteur totale occupée (pour le positionnement des menus).
    """
    if not instruction_text:
        return 0
    try:
        # Marges réduites pour coller au haut
        margin_x = 20
        margin_top = 3
        margin_bottom = 6  # Espace entre l'instruction et le menu
        padding_x = 15
        padding_y = 4
        
        # Rendre le texte (police adaptée à la largeur du cadre)
        instruction_font, display_text = _get_top_instruction_font(instruction_text)
        text_surface = instruction_font.render(display_text, True, THEME_COLORS["text"])
        
        # Calculer les dimensions du cadre
        max_width = config.screen_width - (margin_x * 2)
        frame_width = min(text_surface.get_width() + (padding_x * 2), max_width)
        frame_height = text_surface.get_height() + (padding_y * 2)
        
        # Position du cadre (centré en haut)
        frame_x = (config.screen_width - frame_width) // 2
        frame_y = margin_top
        
        # Créer surface avec transparence pour le fond
        frame_surface = pygame.Surface((frame_width, frame_height), pygame.SRCALPHA)
        
        # Dessiner le fond semi-transparent avec coins arrondis
        pygame.draw.rect(frame_surface, THEME_COLORS["button_idle"], 
                        (0, 0, frame_width, frame_height), border_radius=10)
        
        # Dessiner la bordure
        pygame.draw.rect(frame_surface, THEME_COLORS["border"], 
                        (0, 0, frame_width, frame_height), 2, border_radius=10)
        
        # Blitter le cadre sur l'écran
        screen.blit(frame_surface, (frame_x, frame_y))
        
        # Calculer la position du texte (centré dans le cadre)
        text_x = frame_x + (frame_width - text_surface.get_width()) // 2
        text_y = frame_y + padding_y
        
        # Dessiner le texte
        screen.blit(text_surface, (text_x, text_y))
        
        return margin_top + frame_height + margin_bottom
        
    except Exception as e:
        logger.error(f"Erreur draw_top_instruction: {e}")
        return 0

def draw_menu_instruction(screen, instruction_text, last_button_bottom=None):
    """Dessine une ligne d'instruction centrée en haut de l'écran dans un cadre.

    Utilise draw_top_instruction pour un affichage cohérent.
    Le paramètre last_button_bottom est conservé pour compatibilité mais n'est plus utilisé.
    Retourne la hauteur totale occupée.
    """
    return draw_top_instruction(screen, instruction_text)

def draw_display_menu(screen):
    """Affiche le sous-menu Affichage (layout, taille de police, systèmes non supportés, moniteur)."""
    screen.blit(OVERLAY, (0, 0))

    # États actuels
    layout_str = f"{getattr(config, 'GRID_COLS', 3)}x{getattr(config, 'GRID_ROWS', 4)}"
    font_scale = config.accessibility_settings.get("font_scale", 1.0)
    show_unsupported = get_show_unsupported_platforms()
    allow_unknown = get_allow_unknown_extensions()
    
    # Monitor info
    current_monitor = get_display_monitor()
    is_fullscreen = get_display_fullscreen()
    monitors = get_available_monitors()
    num_monitors = len(monitors)
    
    # Construire le label du moniteur
    if num_monitors > 1:
        monitor_info = monitors[current_monitor] if current_monitor < num_monitors else monitors[0]
        monitor_label = f"{_('display_monitor')}: {monitor_info['name']} ({monitor_info['resolution']})"
    else:
        monitor_label = f"{_('display_monitor')}: {_('display_monitor_single')}"
    
    # Label mode écran
    fullscreen_label = f"{_('display_mode')}: {_('display_fullscreen') if is_fullscreen else _('display_windowed')}"

    # Compter les systèmes non supportés actuellement masqués
    unsupported_list = getattr(config, "unsupported_platforms", []) or []
    try:
        hidden_count = 0 if show_unsupported else len(list(unsupported_list))
    except Exception:
        hidden_count = 0
    if hidden_count > 0:
        unsupported_label = _("menu_show_unsupported_and_hidden").format(hidden_count)
    else:
        unsupported_label = _("menu_show_unsupported_all_displayed")

    # Libellés - ajout des options moniteur et mode écran
    options = [
        f"{_('display_layout')}: {layout_str}",
        _("accessibility_font_size").format(f"{font_scale:.1f}"),
        monitor_label,
        fullscreen_label,
        unsupported_label,
        _("menu_allow_unknown_ext_on") if allow_unknown else _("menu_allow_unknown_ext_off"),
        _("menu_filter_platforms"),
    ]

    selected = getattr(config, 'display_menu_selection', 0)
    
    # Instruction à afficher en haut
    instruction_text = _("language_select_instruction")
    instruction_height = get_top_instruction_height(instruction_text)

    # Dimensions du cadre (cohérent avec le menu pause)
    title_text = _("menu_display")
    title_surface = config.title_font.render(title_text, True, THEME_COLORS["text"])
    title_height = title_surface.get_height() + 10
    menu_width = int(config.screen_width * 0.7)
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 20
    vertical_spacing = 10
    footer_height = 70
    menu_height = title_height + len(options) * (button_height + vertical_spacing) + 2 * margin_top_bottom
    menu_x = (config.screen_width - menu_width) // 2
    
    # Calculer menu_y en tenant compte de l'instruction et du footer
    available_height = config.screen_height - instruction_height - footer_height
    menu_y = instruction_height + (available_height - menu_height) // 2

    # Cadre
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (menu_x, menu_y, menu_width, menu_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (menu_x, menu_y, menu_width, menu_height), 2, border_radius=12)

    # Titre centré dans le cadre
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, menu_y + margin_top_bottom + title_surface.get_height() // 2))
    screen.blit(title_surface, title_rect)

    # Boutons des options
    for i, option_text in enumerate(options):
        y = menu_y + margin_top_bottom + title_height + i * (button_height + vertical_spacing)
        draw_stylized_button(
            screen,
            option_text,
            menu_x + 20,
            y,
            menu_width - 40,
            button_height,
            selected=(i == selected)
        )

    # Dessiner l'instruction en haut
    draw_menu_instruction(screen, instruction_text)

def draw_pause_menu(screen, selected_option):
    """Dessine le menu pause racine (catégories)."""
    screen.blit(OVERLAY, (0, 0))
    options = [
        _("menu_api_keys_status") if _ else "API Keys & Accounts",  # 0 -> API keys and accounts
        _("menu_games") if _ else "Games",                          # 1 -> games submenu
        _("menu_language") if _ else "Language",                    # 2 -> language selector
        _("menu_controls"),                                         # 3 -> controls submenu
        _("menu_display"),                                          # 4 -> display submenu
        _("menu_scrap_category"),                                   # 5 -> Scrap submenu
        _("menu_settings_category") if _ else "Settings",           # 6 -> settings submenu
        _("menu_support"),                                          # 7 -> support
        _("menu_quit")                                               # 8 -> quit submenu
    ]
    
    # Instruction contextuelle pour l'option sélectionnée
    instruction_keys = [
        "instruction_settings_api_keys",
        "instruction_pause_games",
        "instruction_pause_language",
        "instruction_pause_controls",
        "instruction_pause_display",
        "instruction_pause_scrap",
        "instruction_pause_settings",
        "instruction_pause_support",
        "instruction_pause_quit",
    ]
    try:
        key = instruction_keys[selected_option]
        instruction_text = _(key)
        if instruction_text == key:
            instruction_text = ""
    except Exception:
        instruction_text = ""
    
    # Calculer la hauteur de l'instruction AVANT de dessiner le menu
    instruction_height = get_top_instruction_height(instruction_text) if instruction_text else 0
    
    # Calculer hauteur dynamique basée sur la taille de police
    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    footer_height = 70
    top_margin = 12
    bottom_margin = 10
    available_height = max(0, config.screen_height - instruction_height - footer_height - top_margin - bottom_margin)
    ideal_button_height = max(int(config.screen_height * 0.048), font_height + 20)
    ideal_spacing = 12
    button_height = ideal_button_height
    button_spacing = ideal_spacing
    margin_top_bottom = 24
    visible_count = len(options)
    menu_height = len(options) * button_height + max(0, len(options) - 1) * button_spacing + 2 * margin_top_bottom

    if menu_height > available_height:
        min_button_height = font_height + 10
        min_spacing = 4
        margin_top_bottom = 16
        available_for_buttons = available_height - 2 * margin_top_bottom - max(0, len(options) - 1) * min_spacing
        button_height = max(min_button_height, available_for_buttons // max(1, len(options)))
        button_spacing = min_spacing
        menu_height = len(options) * button_height + max(0, len(options) - 1) * button_spacing + 2 * margin_top_bottom

        if menu_height > available_height:
            # Not even the smallest buttons fit (640x480): scroll through the options instead
            button_height = min_button_height
            visible_count = max(1, (available_height - 2 * margin_top_bottom + button_spacing) // (button_height + button_spacing))
            menu_height = visible_count * button_height + max(0, visible_count - 1) * button_spacing + 2 * margin_top_bottom

    # Calculer largeur maximale nécessaire pour le texte
    max_text_width = 0
    for option in options:
        text_surface = config.font.render(option, True, THEME_COLORS["text"])
        if text_surface.get_width() > max_text_width:
            max_text_width = text_surface.get_width()
    
    # Largeur du menu basée sur le texte le plus long + marges
    menu_width = min(int(config.screen_width * 0.8), max(int(config.screen_width * 0.5), max_text_width + 80))
    menu_x = (config.screen_width - menu_width) // 2
    
    # Calculer menu_y en tenant compte de l'instruction en haut
    menu_y = instruction_height + top_margin + max(0, (available_height - menu_height) // 2)
    
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (menu_x, menu_y, menu_width, menu_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (menu_x, menu_y, menu_width, menu_height), 2, border_radius=12)
    first, last = _scroll_window(len(options), selected_option, visible_count)
    for row, i in enumerate(range(first, last)):
        draw_stylized_button(
            screen,
            options[i],
            menu_x + 20,
            menu_y + margin_top_bottom + row * (button_height + button_spacing),
            menu_width - 40,
            button_height,
            selected=i == selected_option
        )
    _draw_scroll_arrows(screen, menu_x + menu_width - 10, menu_y + margin_top_bottom,
                        menu_y + menu_height - margin_top_bottom, first > 0, last < len(options))
    config.pause_menu_total_options = len(options)

    # Dessiner l'instruction en haut
    if instruction_text:
        draw_menu_instruction(screen, instruction_text)

def _scroll_window(num_options, selected_index, visible_count):
    """Return (first, last) option indexes to draw so the selection stays visible."""
    if num_options <= visible_count:
        return 0, num_options
    first = min(max(0, selected_index - visible_count // 2), num_options - visible_count)
    return first, first + visible_count


def _draw_scroll_arrows(screen, x, top_y, bottom_y, show_up, show_down):
    """Small triangles telling that a scrolled menu has hidden options above/below."""
    size = 6
    if show_up:
        pygame.draw.polygon(screen, THEME_COLORS["text"], [(x - size, top_y + size), (x + size, top_y + size), (x, top_y)])
    if show_down:
        pygame.draw.polygon(screen, THEME_COLORS["text"], [(x - size, bottom_y - size), (x + size, bottom_y - size), (x, bottom_y)])


def _calc_submenu_dimensions(num_options, instruction_height=0):
    """Calcule les dimensions adaptatives pour un sous-menu.
    
    Args:
        num_options: Nombre d'options dans le menu
        instruction_height: Hauteur de l'instruction en haut (0 si pas d'instruction)
    """
    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    title_height = font_height + 10
    margin_top_bottom = 20
    footer_height = 70
    
    # Stay between the top instruction and the footer (matters on 640x480 screens)
    max_menu_height = min(int(config.screen_height * 0.85), config.screen_height - instruction_height - footer_height - 8)
    available_height_for_buttons = max_menu_height - title_height - 2 * margin_top_bottom
    visible_count = num_options

    ideal_button_height = max(int(config.screen_height * 0.040), font_height + 12)
    ideal_spacing = 6
    total_ideal_height = num_options * ideal_button_height + (num_options - 1) * ideal_spacing
    
    if total_ideal_height <= available_height_for_buttons:
        button_height = ideal_button_height
        button_spacing = ideal_spacing
    else:
        min_spacing = 3
        min_button_height = font_height + 6
        available_for_buttons = available_height_for_buttons - (num_options - 1) * min_spacing
        button_height = max(min_button_height, available_for_buttons // num_options)
        button_spacing = min_spacing
        total_height = num_options * button_height + (num_options - 1) * button_spacing
        if total_height > available_height_for_buttons:
            # Not even the smallest buttons fit: scroll through the options instead
            button_height = min_button_height
            visible_count = max(1, (available_height_for_buttons + button_spacing) // (button_height + button_spacing))

    menu_height = title_height + visible_count * button_height + (visible_count - 1) * button_spacing + 2 * margin_top_bottom
    
    # Calculer menu_y en tenant compte de l'instruction en haut et du footer
    available_height = config.screen_height - instruction_height - footer_height
    menu_y = instruction_height + (available_height - menu_height) // 2
    
    start_y = menu_y + margin_top_bottom + title_height
    last_button_bottom = start_y + (visible_count - 1) * (button_height + button_spacing) + button_height
    
    return {
        'button_height': button_height,
        'button_spacing': button_spacing,
        'menu_height': menu_height,
        'menu_y': menu_y,
        'start_y': start_y,
        'last_button_bottom': last_button_bottom,
        'margin_top_bottom': margin_top_bottom,
        'visible_count': visible_count
    }

def _draw_submenu_generic(screen, title, options, selected_index, instruction_text=None):
    """Helper générique pour dessiner un sous-menu hiérarchique.
    
    Args:
        screen: Surface pygame
        title: Titre du menu
        options: Liste des options
        selected_index: Index de l'option sélectionnée
        instruction_text: Texte d'instruction optionnel à afficher en haut
    """
    screen.blit(OVERLAY, (0, 0))
    
    # Calculer la hauteur de l'instruction si présente
    instruction_height = get_top_instruction_height(instruction_text) if instruction_text else 0
    
    # Calculer les dimensions adaptatives en tenant compte de l'instruction
    dims = _calc_submenu_dimensions(len(options), instruction_height)
    button_height = dims['button_height']
    button_spacing = dims['button_spacing']
    menu_height = dims['menu_height']
    menu_y = dims['menu_y']
    margin_top_bottom = dims['margin_top_bottom']
    
    # Calculer largeur maximale nécessaire pour le texte (titre + options)
    max_text_width = 0
    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    max_text_width = title_surface.get_width()
    for option in options:
        text_surface = config.font.render(option, True, THEME_COLORS["text"])
        if text_surface.get_width() > max_text_width:
            max_text_width = text_surface.get_width()
    
    # Largeur du menu basée sur le texte le plus long + marges
    menu_width = min(int(config.screen_width * 0.85), max(int(config.screen_width * 0.55), max_text_width + 80))
    menu_x = (config.screen_width - menu_width) // 2
    
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (menu_x, menu_y, menu_width, menu_height), border_radius=14)
    pygame.draw.rect(screen, THEME_COLORS["border"], (menu_x, menu_y, menu_width, menu_height), 2, border_radius=14)
    # Title (réduit si le titre dépasse la largeur du menu)
    title_font, title_display = fit_font(title, 36, menu_width - 40)
    title_surface = title_font.render(title_display, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width//2, menu_y + margin_top_bottom//2 + title_surface.get_height()//2))
    screen.blit(title_surface, title_rect)
    # Options
    start_y = title_rect.bottom + 10
    first, last = _scroll_window(len(options), selected_index, dims['visible_count'])
    for row, i in enumerate(range(first, last)):
        draw_stylized_button(
            screen,
            options[i],
            menu_x + 20,
            start_y + row * (button_height + button_spacing),
            menu_width - 40,
            button_height,
            selected=(i == selected_index)
        )
    _draw_scroll_arrows(screen, menu_x + menu_width - 10, start_y,
                        start_y + (last - first) * (button_height + button_spacing) - button_spacing,
                        first > 0, last < len(options))
    
    # Dessiner l'instruction en haut si présente
    if instruction_text:
        draw_menu_instruction(screen, instruction_text)


def _calc_centered_button_menu_layout(num_options, title_bottom, font_height, bottom_reserved=70):
    """Calcule un empilement de boutons vertical adaptatif pour les petits écrans."""
    top_margin = 24
    bottom_margin = 12
    available_height = max(0, config.screen_height - title_bottom - bottom_reserved - top_margin - bottom_margin)

    ideal_button_height = max(int(config.screen_height * 0.08), font_height + 24)
    ideal_spacing = max(10, int(config.screen_height * 0.02))
    button_height = ideal_button_height
    button_spacing = ideal_spacing
    total_height = num_options * button_height + max(0, num_options - 1) * button_spacing

    if total_height > available_height:
        min_button_height = font_height + 12
        min_spacing = 6
        available_for_buttons = available_height - max(0, num_options - 1) * min_spacing
        button_height = max(min_button_height, available_for_buttons // max(1, num_options))
        button_spacing = min_spacing
        total_height = num_options * button_height + max(0, num_options - 1) * button_spacing

        if total_height > available_height:
            button_height = min_button_height
            remaining_height = available_height - num_options * button_height
            button_spacing = max(2, remaining_height // max(1, num_options - 1)) if num_options > 1 else 0
            total_height = num_options * button_height + max(0, num_options - 1) * button_spacing

    start_y = title_bottom + top_margin + max(0, (available_height - total_height) // 2)
    return {
        'button_height': button_height,
        'button_spacing': button_spacing,
        'start_y': start_y,
    }

def draw_pause_controls_menu(screen, selected_index):
    # Synchronisé avec controls.py : help, remap, back
    options = [
        _( "controls_help_title"),
        _( "menu_remap_controls"),
        _( "menu_back") if _ else "Back"
    ]
    instruction_keys = [
        "instruction_controls_help",
        "instruction_controls_remap",
        "instruction_generic_back",
    ]
    key = instruction_keys[selected_index] if 0 <= selected_index < len(instruction_keys) else None
    instruction_text = _(key) if key else None
    _draw_submenu_generic(screen, _( "menu_controls") if _ else "Controls", options, selected_index, instruction_text)

def draw_pause_display_menu(screen, selected_index):
    # Layout label - now opens a submenu
    layout_txt = f"{_('submenu_display_layout') if _ else 'Layout'} >"
    # Font size
    opts = getattr(config, 'font_scale_options', [0.75, 1.0, 1.25, 1.5, 1.75])
    cur_idx = getattr(config, 'current_font_scale_index', 1)
    font_value = f"{opts[cur_idx]}x"
    font_txt = f"{_('submenu_display_font_size') if _ else 'Font Size'}: < {font_value} >"
    # Footer font size
    footer_opts = getattr(config, 'footer_font_scale_options', [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2.0])
    footer_cur_idx = getattr(config, 'current_footer_font_scale_index', 3)
    footer_font_value = f"{footer_opts[footer_cur_idx]}x"
    footer_font_txt = f"{_('accessibility_footer_font_size').split(':')[0] if _ else 'Footer Font Size'}: < {footer_font_value} >"
    # Font family
    current_family = get_font_family()
    # Nom user-friendly
    family_map = {
        "pixel": "Pixel",
        "bell_centennial": "Bell Centennial",
        "dejavu": "DejaVu Sans"
    }
    fam_label = family_map.get(current_family, current_family)
    font_family_txt = f"{_('submenu_display_font_family') if _ else 'Font'}: < {fam_label} >"

    # Monitor selection - only show if multiple monitors
    current_monitor = get_display_monitor()
    monitors = get_available_monitors()
    num_monitors = len(monitors)
    show_monitor_option = num_monitors > 1
    
    if show_monitor_option:
        monitor_info = monitors[current_monitor] if current_monitor < num_monitors else monitors[0]
        monitor_value = f"{monitor_info['name']} ({monitor_info['resolution']})"
        monitor_txt = f"{_('display_monitor') if _ else 'Monitor'}: < {monitor_value} >"

    # Display mode - Windows only
    show_display_mode_option = getattr(config, 'OPERATING_SYSTEM', '') == "Windows"
    if show_display_mode_option:
        is_fullscreen = get_display_fullscreen()
        display_mode_value = _("display_fullscreen") if is_fullscreen else _("display_windowed")
        display_mode_txt = f"{_('display_mode') if _ else 'Screen mode'}: < {display_mode_value} >"
    
    # Allow unknown extensions
    allow_unknown = get_allow_unknown_extensions()
    status_unknown = _('status_on') if allow_unknown else _('status_off')
    raw_unknown_label = _('submenu_display_allow_unknown_ext') if _ else 'Hide unknown ext warn: {status}'
    if '{status}' in raw_unknown_label:
        raw_unknown_label = raw_unknown_label.split('{status}')[0].rstrip(' :')
    unknown_txt = f"{raw_unknown_label}: < {status_unknown} >"

    # Light mode (performance)
    light_mode = get_light_mode()
    light_status = _('status_on') if light_mode else _('status_off')
    light_txt = f"{_('display_light_mode') if _ else 'Light mode'}: < {light_status} >"

    # Cover preview on small screens
    cover_status = _('status_on') if get_cover_preview() else _('status_off')
    cover_txt = f"{_('display_cover_preview') if _ else 'Cover preview'}: < {cover_status} >"

    # Background gradient theme
    background_theme_label = get_background_theme_label()
    background_txt = f"{_('display_theme') if _ else 'Theme'}: < {background_theme_label} >"

    back_txt = _("menu_back") if _ else "Back"
    
    # Build options list - conditional monitor and display mode options
    font_submenu_txt = f"{_('submenu_display_font_size') if _ else 'Font Size'} >"
    options = [layout_txt, font_submenu_txt, font_family_txt]
    instructions = [
        _("instruction_display_layout"),
        _("instruction_display_font_size"),
        _("instruction_display_font_family"),
    ]
    
    if show_monitor_option:
        options.append(monitor_txt)
        instructions.append(_("instruction_display_monitor"))

    if show_display_mode_option:
        options.append(display_mode_txt)
        instructions.append(_("instruction_display_mode"))
    
    bg_instruction = _("instruction_display_background_theme") if _ else ""
    if not bg_instruction or bg_instruction == "instruction_display_background_theme":
        bg_instruction = "Left/Right: change theme"

    options.extend([background_txt, light_txt, cover_txt, unknown_txt, back_txt])
    instructions.extend([
        bg_instruction,
        _("instruction_display_light_mode"),
        _("instruction_display_cover_preview"),
        _("instruction_display_unknown_ext"),
        _("instruction_generic_back"),
    ])

    instruction_text = instructions[selected_index] if 0 <= selected_index < len(instructions) else None
    
    _draw_submenu_generic(screen, _("menu_display"), options, selected_index, instruction_text)

def draw_pause_display_layout_menu(screen, selected_index):
    """Sous-menu pour la disposition avec visualisation schématique des grilles."""
    layouts = DISPLAY_GRID_LAYOUTS
    layout_labels = [f"{cols}x{rows}" for cols, rows in layouts]
    
    # Trouver le layout actuel
    try:
        current_idx = layouts.index((config.GRID_COLS, config.GRID_ROWS))
    except ValueError:
        current_idx = 0
    
    # Créer les options avec indicateur du layout actuel
    options = []
    for i, label in enumerate(layout_labels):
        if i == current_idx:
            options.append(f"{label} [CURRENT]" if not _ else f"{label} [{_('status_current') if _ else 'ACTUEL'}]")
        else:
            options.append(label)
    options.append(_("menu_back") if _ else "Back")
    
    # Déterminer l'instruction
    if selected_index < len(layouts):
        instruction = _("instruction_display_layout") if _ else "Left/Right: Navigate • Confirm: Select"
    else:
        instruction = _("instruction_generic_back") if _ else "Confirm: Go back"
    
    # Calculer la hauteur de l'instruction
    instruction_height = get_top_instruction_height(instruction)
    
    # Dessiner le menu de base
    title = _("submenu_display_layout") if _ else "Layout"
    
    # Calculer les dimensions
    button_height = int(config.screen_height * 0.045)
    menu_width = int(config.screen_width * 0.72)
    margin_top_bottom = 26
    footer_height = 70

    # Reduce row height on shorter screens so all layouts remain reachable.
    available_height = max(1, config.screen_height - instruction_height - footer_height)
    row_count = len(options) + 1
    available_row_height = max(row_count, available_height - 2 * margin_top_bottom)
    row_pitch = min(button_height + 10, available_row_height // row_count)
    button_spacing = min(10, max(1, row_pitch // 4))
    button_height = max(1, row_pitch - button_spacing)
    menu_height = row_count * row_pitch + 2 * margin_top_bottom
    menu_x = (config.screen_width - menu_width) // 2

    # Center in the space between the instruction and footer.
    menu_y = instruction_height + max(0, (available_height - menu_height) // 2)
    
    # Fond du menu
    menu_rect = pygame.Rect(menu_x, menu_y, menu_width, menu_height)
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], menu_rect, border_radius=14)
    pygame.draw.rect(screen, THEME_COLORS["border"], menu_rect, 3, border_radius=14)
    
    # Titre
    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, menu_y + margin_top_bottom//2 + title_surface.get_height()//2))
    screen.blit(title_surface, title_rect)
    
    # Position de départ pour le contenu
    content_start_y = title_rect.bottom + 20
    
    # Division en deux colonnes : gauche pour la grille, droite pour les options
    left_column_x = menu_x + 20
    left_column_width = int(menu_width * 0.4)
    right_column_x = left_column_x + left_column_width + 20
    right_column_width = menu_width - left_column_width - 60
    
    # COLONNE GAUCHE : Dessiner uniquement la grille sélectionnée
    if selected_index < len(layouts):
        cols, rows = layouts[selected_index]
        
        # Calculer la taille des cellules pour le schéma
        cell_size = min(60, (left_column_width - 20) // max(cols, rows))
        grid_width = cols * cell_size
        grid_height = rows * cell_size
        
        # Centrer la grille verticalement dans l'espace disponible
        available_height = (len(options) * (button_height + button_spacing)) - button_spacing
        grid_x = left_column_x + (left_column_width - grid_width) // 2
        grid_y = content_start_y + (available_height - grid_height) // 2
        
        # Dessiner le schéma de la grille sélectionnée
        for row in range(rows):
            for col in range(cols):
                cell_rect = pygame.Rect(
                    grid_x + col * cell_size,
                    grid_y + row * cell_size,
                    cell_size - 3,
                    cell_size - 3
                )
                # Couleur selon si c'est aussi le layout actuel
                if selected_index == current_idx:
                    # Sélectionné ET actuel : vert brillant
                    pygame.draw.rect(screen, THEME_COLORS["fond_lignes"], cell_rect)
                    pygame.draw.rect(screen, THEME_COLORS["text"], cell_rect, 2)
                else:
                    # Seulement sélectionné : bleu clair
                    pygame.draw.rect(screen, THEME_COLORS["button_selected"], cell_rect)
                    pygame.draw.rect(screen, THEME_COLORS["text"], cell_rect, 2)
    
    # COLONNE DROITE : Dessiner les boutons d'options
    for i, option in enumerate(options):
        button_x = right_column_x
        button_y = content_start_y + i * (button_height + button_spacing)
        button_width = right_column_width
        
        button_rect = pygame.Rect(button_x, button_y, button_width, button_height)
        
        if i == selected_index:
            pygame.draw.rect(screen, THEME_COLORS["button_selected"], button_rect, border_radius=8)
        else:
            pygame.draw.rect(screen, THEME_COLORS["button_idle"], button_rect, border_radius=8)
        
        pygame.draw.rect(screen, THEME_COLORS["border"], button_rect, 2, border_radius=8)
        
        text_surface = config.font.render(option, True, THEME_COLORS["text"])
        text_rect = text_surface.get_rect(center=button_rect.center)
        screen.blit(text_surface, text_rect)
    
    # Dessiner l'instruction en haut
    draw_menu_instruction(screen, instruction)

def draw_pause_display_font_menu(screen, selected_index):
    """Sous-menu pour les tailles de police."""
    # Font size
    opts = getattr(config, 'font_scale_options', [0.75, 1.0, 1.25, 1.5, 1.75])
    cur_idx = getattr(config, 'current_font_scale_index', 1)
    font_value = f"{opts[cur_idx]}x"
    font_txt = f"{_('submenu_display_font_size') if _ else 'Font Size'}: < {font_value} >"
    
    # Footer font size
    footer_opts = getattr(config, 'footer_font_scale_options', [0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.7, 1.8, 1.9, 2.0])
    footer_cur_idx = getattr(config, 'current_footer_font_scale_index', 3)
    footer_font_value = f"{footer_opts[footer_cur_idx]}x"
    footer_font_txt = f"{_('accessibility_footer_font_size').split(':')[0] if _ else 'Footer Font Size'}: < {footer_font_value} >"
    
    back_txt = _("menu_back") if _ else "Back"
    
    options = [font_txt, footer_font_txt, back_txt]
    instruction_keys = [
        "instruction_display_font_size",
        "instruction_display_footer_font_size",
        "instruction_generic_back",
    ]
    
    key = instruction_keys[selected_index] if 0 <= selected_index < len(instruction_keys) else None
    instruction_text = _(key) if key else None
    _draw_submenu_generic(screen, _("submenu_display_font_size") if _ else "Font Size", options, selected_index, instruction_text)

def draw_pause_games_menu(screen, selected_index):
    update_txt = _("menu_redownload_cache")
    scan_txt = _("menu_scan_owned_roms") if _ else "Scan owned ROMs"
    history_txt = _("menu_history") if _ else "History"
    
    # Show unsupported systems
    unsupported = get_show_unsupported_platforms()
    status_unsupported = _('status_on') if unsupported else _('status_off')
    raw_unsupported_label = _('submenu_display_show_unsupported') if _ else 'Show unsupported systems: {status}'
    if '{status}' in raw_unsupported_label:
        raw_unsupported_label = raw_unsupported_label.split('{status}')[0].rstrip(' :')
    unsupported_txt = f"{raw_unsupported_label}: < {status_unsupported} >"
    
    # Filter platforms
    filter_txt = _("submenu_display_filter_platforms") if _ else "Show/Hide Platforms"
    transfer_txt = _("menu_games_import_export") if _ else "Import/Export"
    
    back_txt = _("menu_back") if _ else "Back"
    options = [update_txt, scan_txt, history_txt, unsupported_txt, filter_txt, transfer_txt, back_txt]
    instruction_keys = [
        "instruction_games_update_cache",
        "instruction_games_scan_owned",
        "instruction_games_history",
        "instruction_display_show_unsupported",
        "instruction_display_filter_platforms",
        "instruction_games_transfer_menu",
        "instruction_generic_back",
    ]
    key = instruction_keys[selected_index] if 0 <= selected_index < len(instruction_keys) else None
    instruction_text = None
    if key:
        instruction_text = _(key)
    
    _draw_submenu_generic(screen, _("menu_games") if _ else "Games", options, selected_index, instruction_text)


def draw_pause_games_transfer_menu(screen, selected_index):
    export_txt = _("menu_games_export_downloads") if _ else "Export downloaded games"
    import_txt = _("menu_games_import_downloads") if _ else "Import downloaded games"
    back_txt = _("menu_back") if _ else "Back"
    options = [export_txt, import_txt, back_txt]
    instruction_keys = [
        "instruction_games_export_downloads",
        "instruction_games_import_downloads",
        "instruction_generic_back",
    ]
    key = instruction_keys[selected_index] if 0 <= selected_index < len(instruction_keys) else None
    instruction_text = _(key) if key else None
    if key in {"instruction_games_export_downloads", "instruction_games_import_downloads"}:
        instruction_text = instruction_text.format(os.path.basename(config.DOWNLOADED_GAMES_EXPORT_PATH))

    _draw_submenu_generic(
        screen,
        _("menu_games_import_export") if _ else "Import/Export",
        options,
        selected_index,
        instruction_text,
    )


def draw_pause_settings_menu(screen, selected_index):
    from rgsx_settings import get_auto_extract, get_roms_folder, get_max_simultaneous_downloads
    # Music
    if config.music_enabled:
        music_name = config.current_music_name or ""
        music_option = _("menu_music_enabled").format(music_name)
    else:
        music_option = _("menu_music_disabled")
    # Uniformiser en < value > pour les réglages basculables
    if ' : ' in music_option:
        base, val = music_option.split(' : ',1)
        music_option = f"{base} : < {val.strip()} >"
    symlink_option = _("symlink_option_enabled") if get_symlink_option() else _("symlink_option_disabled")
    if ' ' in symlink_option:
        parts = symlink_option.split(' ',1)
        # On garde phrase intacte si elle n'a pas de forme label: valeur ; sinon transformer
    if ' : ' in symlink_option:
        base, val = symlink_option.split(' : ',1)
        symlink_option = f"{base} : < {val.strip()} >"
    
    # Auto Extract option
    auto_extract_enabled = get_auto_extract()
    auto_extract_status = _("settings_auto_extract_enabled") if auto_extract_enabled else _("settings_auto_extract_disabled")
    auto_extract_txt = f"{_('settings_auto_extract')} : < {auto_extract_status} >"
    
    # ROMs folder option
    roms_folder_custom = get_roms_folder()
    if roms_folder_custom:
        # Tronquer si trop long pour affichage
        max_display = 25
        display_path = roms_folder_custom if len(roms_folder_custom) <= max_display else "..." + roms_folder_custom[-(max_display-3):]
        roms_folder_txt = f"{_('settings_roms_folder')} : {display_path}"
    else:
        roms_folder_txt = f"{_('settings_roms_folder')} : < {_('settings_roms_folder_default')} >"

    # Max simultaneous downloads option
    max_dl = get_max_simultaneous_downloads()
    max_dl_txt = f"{_('settings_max_simultaneous_dl')} : < {max_dl} >"
    
    # Web Service at boot (only on Linux/Batocera)
    web_service_txt = ""
    custom_dns_txt = ""
    if config.OPERATING_SYSTEM == "Linux":
        web_service_enabled = check_web_service_status()
        web_service_status = _("settings_web_service_enabled") if web_service_enabled else _("settings_web_service_disabled")
        web_service_txt = f"{_('settings_web_service')} : < {web_service_status} >"

    # Custom DNS at boot (Batocera service; dArkOS DNS is managed by NetworkManager)
    if config.OPERATING_SYSTEM == "Linux" and not config.IS_DARKOS:
        custom_dns_enabled = check_custom_dns_status()
        custom_dns_status = _("settings_custom_dns_enabled") if custom_dns_enabled else _("settings_custom_dns_disabled")
        custom_dns_txt = f"{_('settings_custom_dns')} : < {custom_dns_status} >"
    
    connection_status_txt = _("menu_connection_status") if _ else "Connection status"
    reset_settings_txt = _("menu_reset_default_settings") if _ else "Reset default settings"
    if not reset_settings_txt or reset_settings_txt == "menu_reset_default_settings":
        reset_settings_txt = "Reset default settings"
    back_txt = _("menu_back") if _ else "Back"
    
    # Construction de la liste des options
    options = [music_option, symlink_option, auto_extract_txt, roms_folder_txt, max_dl_txt]
    if web_service_txt:  # Ajouter seulement si Linux/Batocera
        options.append(web_service_txt)
    if custom_dns_txt:  # Ajouter seulement si Linux/Batocera
        options.append(custom_dns_txt)
    options.extend([connection_status_txt, reset_settings_txt, back_txt])

    # Index de l'option Dossier ROMs
    roms_folder_index = 3

    # Instructions textuelles pour chaque option
    instruction_keys = [
        "instruction_settings_music",
        "instruction_settings_symlink",
        "instruction_settings_auto_extract",
        "instruction_settings_roms_folder",
        "instruction_settings_max_simultaneous_dl",
    ]
    if web_service_txt:
        instruction_keys.append("instruction_settings_web_service")
    if custom_dns_txt:
        instruction_keys.append("instruction_settings_custom_dns")
    instruction_keys.extend([
        "instruction_settings_connection_status",
        "instruction_pause_reset_settings",
        "instruction_generic_back",
    ])
    key = instruction_keys[selected_index] if 0 <= selected_index < len(instruction_keys) else None
    instruction_text = _(key) if key else None
    
    _draw_submenu_generic(screen, _("menu_settings_category") if _ else "Settings", options, selected_index, instruction_text)


def draw_pause_scrap_menu(screen, selected_index):
    toggle_label = _("menu_screenscraper_enable") if is_screenscraper_disabled() else _("menu_screenscraper_disable")
    options = [
        _("menu_screenscraper_account"),
        _("settings_media_manager"),
        toggle_label,
        _("menu_back"),
    ]
    instruction_keys = [
        "instruction_scrap_screenscraper_account",
        "instruction_settings_media_manager",
        "instruction_scrap_screenscraper_toggle",
        "instruction_generic_back",
    ]
    key = instruction_keys[selected_index] if 0 <= selected_index < len(instruction_keys) else None
    instruction_text = _(key) if key else None
    _draw_submenu_generic(screen, _("menu_scrap_category"), options, selected_index, instruction_text)


def draw_pause_api_keys_status(screen, selected_index=0):
    screen.blit(OVERLAY, (0, 0))
    keys = load_api_keys()
    title = _("api_keys_status_title") if _ else "API Keys and Accounts"
    rows = [
        (provider, label, keys.get(provider), "api")
        for provider, label in API_KEY_PROVIDERS
    ]
    rows.extend([
        ("screenscraper", "ScreenScraper", None, "account"),
        ("archive_org", "Archive.org", None, "archive"),
        ("theromdepot", _("menu_theromdepot_account"), None, "theromdepot"),
    ])

    title_height = max(58, config.font.get_height() + 32)
    footer_height = 18
    desired_row_height = max(30, config.small_font.get_height() + 12)
    available_row_height = (config.screen_height - 24 - title_height - footer_height) // len(rows)
    row_height = max(18, min(desired_row_height, available_row_height))
    menu_width = min(
        config.screen_width - 24,
        int(config.screen_width * (0.96 if config.screen_height <= 600 else 0.74)),
    )
    menu_height = title_height + len(rows) * row_height + footer_height
    menu_x = (config.screen_width - menu_width) // 2
    menu_y = (config.screen_height - menu_height) // 2
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (menu_x, menu_y, menu_width, menu_height), border_radius=18)
    pygame.draw.rect(screen, THEME_COLORS["border"], (menu_x, menu_y, menu_width, menu_height), 2, border_radius=18)

    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, menu_y + title_height // 2))
    screen.blit(title_surface, title_rect)

    provider_x = menu_x + 24
    status_x = menu_x + int(menu_width * 0.34)
    value_x = menu_x + int(menu_width * 0.68)
    status_width = max(40, value_x - status_x - 12)
    value_width = max(40, menu_x + menu_width - value_x - 20)
    list_top = menu_y + title_height
    statuses = getattr(config, "api_credential_validation_status", {}) or {}
    presence = getattr(config, "api_credential_presence", {}) or {}
    normal_font = config.tiny_font if hasattr(config, "tiny_font") else config.small_font

    for index, (name, label, value, kind) in enumerate(rows):
        y = list_top + index * row_height
        row_rect = pygame.Rect(menu_x + 12, y, menu_width - 24, row_height)
        if index == selected_index:
            pygame.draw.rect(screen, THEME_COLORS["button_selected"], row_rect, border_radius=5)

        entry = statuses.get(name) or {}
        state = entry.get("state", "")
        detail = str(entry.get("detail") or "")
        configured = bool(value) if kind == "api" else bool(presence.get(name))
        if state == "checking":
            status_key = "api_key_status_checking"
            status_color = THEME_COLORS.get("text_selected", THEME_COLORS["text"])
        elif state == "error":
            status_key = "api_key_status_invalid"
            status_color = THEME_COLORS.get("error_text", (255, 80, 80))
        elif not configured:
            status_key = "api_key_status_missing"
            status_color = THEME_COLORS.get("error_text", (255, 80, 80))
        elif state == "ok":
            status_key = "api_key_status_valid"
            status_color = THEME_COLORS.get("success_text", (0, 220, 120))
        elif kind == "api":
            status_key = "api_key_status_untested"
            status_color = THEME_COLORS.get("warning_text", (255, 180, 60))
        else:
            status_key = "api_key_status_configured"
            status_color = THEME_COLORS.get("warning_text", (255, 180, 60))

        status_text = _(status_key) if _ else status_key
        if state == "error" and detail:
            status_text = f"{status_text}: {detail}"
        label_color = THEME_COLORS["text_selected"] if index == selected_index else THEME_COLORS["text"]
        label_surface = config.small_font.render(label, True, label_color)
        screen.blit(label_surface, (provider_x, y + (row_height - label_surface.get_height()) // 2))

        status_surface = normal_font.render(status_text, True, status_color)
        previous_clip = screen.get_clip()
        screen.set_clip(pygame.Rect(status_x, y, status_width, row_height))
        screen.blit(status_surface, (status_x, y + (row_height - status_surface.get_height()) // 2))
        screen.set_clip(previous_clip)

        if kind == "api":
            value_text = f"****{str(value)[-4:]}" if value else ""
        elif kind == "archive":
            value_text = _("archive_org_cookie_present") if configured else ""
        elif kind == "theromdepot":
            value_text = _("theromdepot_session_present") if configured else ""
        else:
            username = str(getattr(config, "screenscraper_account_username", ""))
            value_text = f"{username} / ****" if configured and username else ""
        value_surface = normal_font.render(value_text, True, THEME_COLORS.get("text_dim", THEME_COLORS["text"]))
        previous_clip = screen.get_clip()
        screen.set_clip(pygame.Rect(value_x, y, value_width, row_height))
        screen.blit(value_surface, (value_x, y + (row_height - value_surface.get_height()) // 2))
        screen.set_clip(previous_clip)

        if index < len(rows) - 1:
            separator_y = y + row_height - 1
            pygame.draw.line(screen, THEME_COLORS["border"], (menu_x + 20, separator_y), (menu_x + menu_width - 20, separator_y), 1)

def draw_pause_connection_status(screen):
    screen.blit(OVERLAY, (0, 0))
    status_map, last_ts, in_progress, progress = get_connection_status_snapshot()
    targets = get_connection_status_targets()

    title = _("connection_status_title") if _ else "Connection status"
    cat_updates = _("connection_status_category_updates") if _ else "Updates"
    cat_sources = _("connection_status_category_sources") if _ else "Sources"

    # Group rows by category
    category_labels_map = {
        "updates": cat_updates,
        "sources": cat_sources,
    }

    categories_order = []
    for target in targets:
        cat = str(target.get("category", "sources")).strip().lower() or "sources"
        if cat not in categories_order:
            categories_order.append(cat)

    def _category_label(cat_key: str) -> str:
        if cat_key in category_labels_map:
            return category_labels_map[cat_key]
        cleaned = cat_key.replace("_", " ").strip()
        return cleaned.title() if cleaned else cat_sources

    rows = []  # list of (type, data)
    for cat in categories_order:
        cat_items = [t for t in targets if str(t.get("category", "sources")).strip().lower() == cat]
        if not cat_items:
            continue
        rows.append(("header", _category_label(cat)))
        for item in cat_items:
            rows.append(("item", item))

    # Title surface (used for sizing)
    title_surface = config.font.render(title, True, THEME_COLORS["text"])

    # Dimensions
    row_height = config.small_font.get_height() + 14
    header_row_height = config.small_font.get_height() + 10
    title_height = 60
    footer_height = 55
    content_height = 0
    for row_type, row_data in rows:
        content_height += header_row_height if row_type == "header" else row_height

    # Measure max text width to size the menu
    max_text_width = title_surface.get_width()
    for row_type, row_data in rows:
        if row_type == "header":
            w = config.small_font.size(str(row_data))[0]
        else:
            label = row_data.get("label") or row_data.get("key", "")
            w = config.small_font.size(str(label))[0]
        if w > max_text_width:
            max_text_width = w

    circle_area_width = 46  # status circle + gap
    inner_padding = 70
    menu_width = min(int(config.screen_width * 0.70), max(360, max_text_width + circle_area_width + inner_padding))
    menu_height = title_height + content_height + footer_height
    menu_x = (config.screen_width - menu_width) // 2
    menu_y = (config.screen_height - menu_height) // 2
    # Au-dessus du footer de l'écran, la liste défile quand le cadre est trop haut
    max_menu_height = config.screen_height - 80
    if menu_height > max_menu_height:
        menu_height = max_menu_height
        menu_y = (config.screen_height - 70 - menu_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (menu_x, menu_y, menu_width, menu_height), border_radius=22)
    pygame.draw.rect(screen, THEME_COLORS["border"], (menu_x, menu_y, menu_width, menu_height), 2, border_radius=22)

    # Title
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, menu_y + 34))
    screen.blit(title_surface, title_rect)

    # Columns
    col_site_x = menu_x + 40
    col_status_x = menu_x + int(menu_width * 0.70)

    list_top = menu_y + title_height - 5
    list_bottom = menu_y + menu_height - footer_height
    max_scroll = max(0, content_height - (list_bottom - list_top))
    scroll_offset = max(0, min(getattr(config, 'connection_status_scroll', 0), max_scroll))
    config.connection_status_scroll = scroll_offset
    previous_clip = screen.get_clip()
    screen.set_clip(pygame.Rect(menu_x, list_top, menu_width, list_bottom - list_top))

    y = list_top - scroll_offset
    for row_type, data in rows:
        if row_type == "header":
            header_text = data
            header_surf = config.small_font.render(header_text, True, THEME_COLORS.get("text_dim", THEME_COLORS["text"]))
            screen.blit(header_surf, (col_site_x, y))
            # separator line
            sep_y = y + header_row_height - 6
            pygame.draw.line(screen, THEME_COLORS["border"], (menu_x + 25, sep_y), (menu_x + menu_width - 25, sep_y), 1)
            y += header_row_height
            continue

        item = data
        key = item.get("key")
        label = item.get("label") or item.get("key", "")

        status_val = status_map.get(key)
        if status_val is True:
            circle_color = (60, 170, 60)
            circle_bg = (30, 70, 30)
        elif status_val is False:
            circle_color = (180, 55, 55)
            circle_bg = (70, 25, 25)
        else:
            circle_color = (140, 140, 140)
            circle_bg = (60, 60, 60)

        # Site label (indent to distinguish from category title)
        label_surf = config.small_font.render(label, True, THEME_COLORS["text"])
        screen.blit(label_surf, (col_site_x + 18, y))

        # Status circle
        radius = 14
        center_x = col_status_x + radius
        center_y = y + config.small_font.get_height() // 2
        pygame.draw.circle(screen, circle_bg, (center_x, center_y), radius)
        pygame.draw.circle(screen, circle_color, (center_x, center_y), radius, 2)

        # Separator
        sep_y = y + row_height - 8
        pygame.draw.line(screen, THEME_COLORS["border"], (menu_x + 25, sep_y), (menu_x + menu_width - 25, sep_y), 1)
        y += row_height

    screen.set_clip(previous_clip)

    if max_scroll > 0:
        indicator_color = THEME_COLORS["title_text"]
        if scroll_offset > 0:
            up_surface = config.small_font.render("^", True, indicator_color)
            screen.blit(up_surface, up_surface.get_rect(center=(menu_x + menu_width - 18, list_top + 10)))
        if scroll_offset < max_scroll:
            down_surface = config.small_font.render("v", True, indicator_color)
            screen.blit(down_surface, down_surface.get_rect(center=(menu_x + menu_width - 18, list_bottom - 10)))

    # Footer hint
    hint_font = config.tiny_font if hasattr(config, "tiny_font") else config.small_font
    if in_progress:
        done = int(progress.get("done", 0)) if isinstance(progress, dict) else 0
        total = int(progress.get("total", 0)) if isinstance(progress, dict) else 0
        if _ and _("connection_status_progress") != "connection_status_progress":
            try:
                hint_txt = _("connection_status_progress").format(done=done, total=total)
            except Exception:
                hint_txt = _("connection_status_checking") if _ else "Checking..."
        else:
            hint_txt = f"Checking... {done}/{total}" if total else ("Checking..." if not _ else _("connection_status_checking"))
    elif last_ts:
        try:
            time_str = datetime.fromtimestamp(last_ts).strftime("%H:%M:%S")
        except Exception:
            time_str = ""
        if _ and _("connection_status_last_check") != "connection_status_last_check":
            try:
                hint_txt = _("connection_status_last_check").format(time=time_str)
            except Exception:
                hint_txt = f"Last check: {time_str}" if time_str else ""
        else:
            hint_txt = f"Last check: {time_str}" if time_str else ""
    else:
        hint_txt = ""

    if hint_txt:
        hint_surf = hint_font.render(hint_txt, True, THEME_COLORS.get("text_dim", THEME_COLORS["text"]))
        hint_rect = hint_surf.get_rect(center=(config.screen_width // 2, menu_y + menu_height - 26))
        screen.blit(hint_surf, hint_rect)


def draw_media_manager(screen):
    """Settings > Media Manager: platform selection, profile, quota estimate and download progress."""
    from media_manager import manager
    screen.blit(OVERLAY, (0, 0))
    rows = manager.rows()
    config.media_manager_selection = max(0, min(getattr(config, 'media_manager_selection', 0), len(rows) - 1))

    title_surface = config.title_font.render(_("media_manager_title"), True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, title_surface.get_height() // 2 + 14))
    title_bg = title_rect.inflate(48, 16)
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_bg, border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], title_bg, 2, border_radius=12)
    screen.blit(title_surface, title_rect)

    # Info lines: quota, estimate, progress, status
    info_lines = []
    if manager.allowance:
        info_lines.append((_("media_allowance").format(manager.allowance[0], manager.allowance[1]), THEME_COLORS["text"]))
    else:
        info_lines.append((_("media_allowance_unknown"), THEME_COLORS["text"]))
    if manager.max_threads:
        info_lines.append((_("media_thread_limit").format(manager.max_threads), THEME_COLORS["text"]))
    elif manager.account_configured and not manager.thread_limit_ready.is_set():
        info_lines.append((_("media_threads_loading"), THEME_COLORS["text"]))
    if not manager.media_counts_ready:
        info_lines.append((_("media_scan_in_progress"), THEME_COLORS["text"]))
    games, per_game, capacity = manager.estimate()
    info_lines.append((_("media_estimate").format(games, games * per_game), THEME_COLORS["text"]))
    if capacity is not None and capacity < games:
        info_lines.append((_("media_estimate_insufficient").format(capacity), THEME_COLORS["warning_text"]))
    if manager.running or manager.progress["total"]:
        p = manager.progress
        info_lines.append((_("media_progress").format(p["done"], p["total"], p["found"], p["not_found"], p["errors"]), THEME_COLORS["text"]))
        if manager.running:
            for current in manager.active_games:
                info_lines.append((_("media_current_game").format(current["game"]), THEME_COLORS["text"]))
                found = current["found"]
                if found is None:
                    continue
                details = ", ".join(_("media_kind_" + kind).format(value) for kind, value in found.items())
                info_lines.append((_("media_found_line").format(details), THEME_COLORS["text"]))
    if manager.status and not manager.running:
        key, args = manager.status
        info_lines.append((_(key).format(*args), THEME_COLORS["warning_text"]))

    # Wrap long messages so they are not cut off on small screens.
    info_lines = [(part, color) for text, color in info_lines for part in wrap_text(text, config.small_font, config.screen_width - 40)]
    line_height = config.small_font.get_height() + 8
    info_height = len(info_lines) * (config.small_font.get_height() + 4)
    footer_reserved = max(50, int(config.screen_height * 0.10))
    list_width = int(config.screen_width * 0.78)
    list_x = (config.screen_width - list_width) // 2
    list_y = title_bg.bottom + 16
    list_height = max(line_height * 3 + 20, config.screen_height - footer_reserved - info_height - 16 - list_y)
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (list_x, list_y, list_width, list_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (list_x, list_y, list_width, list_height), 2, border_radius=12)

    visible_items = max(1, (list_height - 20) // line_height)
    sel = config.media_manager_selection
    offset = getattr(config, 'media_manager_scroll_offset', 0)
    if sel < offset:
        offset = sel
    elif sel >= offset + visible_items:
        offset = sel - visible_items + 1
    config.media_manager_scroll_offset = offset = max(0, min(offset, max(0, len(rows) - visible_items)))

    supported = {g["folder"] for g in manager.platforms if g["platform_id"]}
    for i in range(offset, min(offset + visible_items, len(rows))):
        row_type, group = rows[i]
        color = THEME_COLORS["text"]
        if row_type == "action":
            if manager.running:
                text = _("media_cancel")
            elif manager.account_configured:
                text = _("media_start")
            else:
                text = _("screenscraper_account_required")
                color = THEME_COLORS.get("text_dim", (130, 130, 130))
        elif row_type == "resume":
            text = _("media_resume").format(manager.pending)
        elif row_type == "profile":
            text = f"{_('media_profile')} : < {_('media_profile_' + manager.profile)} >"
        elif row_type == "select_all":
            checkbox = "[X]" if supported and supported <= manager.selected else "[ ]"
            text = f"{checkbox} {_('media_select_all')}"
        elif group["platform_id"]:
            checkbox = "[X]" if group["folder"] in manager.selected else "[ ]"
            if manager.media_counts_ready:
                progress = _("media_platform_progress").format(
                    group.get("scraped_count", 0),
                    group["count"],
                )
                text = f"{checkbox}   {group['label']} ({progress})"
            else:
                text = f"{checkbox}   {group['label']} ({group['count']})"
        else:
            # Platform without a ScreenScraper system id: disabled/greyed out
            text = f"[-]   {group['label']} - {_('media_unsupported')}"
            color = THEME_COLORS.get("text_dim", (130, 130, 130))
        y_center = list_y + 10 + (i - offset) * line_height + line_height // 2
        if i == sel:
            glow_surface = pygame.Surface((list_width - 32, line_height), pygame.SRCALPHA)
            pygame.draw.rect(glow_surface, THEME_COLORS["fond_lignes"] + (50,), glow_surface.get_rect(), border_radius=8)
            screen.blit(glow_surface, (list_x + 16, y_center - line_height // 2))
            color = THEME_COLORS["fond_lignes"]
        list_font, list_text = fit_font(text, 28, list_width - 60)
        text_surface = list_font.render(list_text, True, color)
        screen.blit(text_surface, text_surface.get_rect(midleft=(list_x + 20, y_center)))

    if len(rows) > visible_items:
        track = list_height - 20
        bar = max(20, int(visible_items / len(rows) * track))
        bar_y = int(offset / max(1, len(rows) - visible_items) * (track - bar))
        pygame.draw.rect(screen, THEME_COLORS["fond_lignes"], (list_x + list_width - 22, list_y + 10 + bar_y, 9, bar), border_radius=4)

    y = list_y + list_height + 8
    for text, color in info_lines:
        surface = config.small_font.render(text, True, color)
        screen.blit(surface, surface.get_rect(midtop=(config.screen_width // 2, y)))
        y += config.small_font.get_height() + 4


def draw_filter_platforms_menu(screen):
    """Affiche le menu de filtrage des plateformes (sources + plateformes collapsibles)."""
    screen.blit(OVERLAY, (0, 0))
    settings = load_rgsx_settings()
    hidden = set(settings.get("hidden_platforms", [])) if isinstance(settings, dict) else set()

    def _extract_source(platform_name: str, entry: dict | None = None) -> str:
        explicit_source = str((entry or {}).get("source") or "").strip()
        if explicit_source:
            return explicit_source
        match = re.search(r'\(([^()]+)\)\s*$', str(platform_name).strip())
        if match:
            return match.group(1).strip()
        fallback = _("games_source_rgsx") if _ else "RGSX"
        return fallback if fallback != "games_source_rgsx" else "RGSX"

    def _strip_source_suffix(platform_name: str) -> str:
        return re.sub(r'\s*\([^()]+\)\s*$', '', str(platform_name)).strip()

    # Construire mapping source -> plateformes (trié, sans doublons)
    source_to_platforms = {}
    for entry in config.platform_dicts:
        platform_name = entry.get("platform_name", "") if isinstance(entry, dict) else ""
        platform_name = str(platform_name).strip()
        if not platform_name:
            continue
        source_name = _extract_source(platform_name, entry if isinstance(entry, dict) else None)
        source_to_platforms.setdefault(source_name, []).append(platform_name)

    for source_name in list(source_to_platforms.keys()):
        source_to_platforms[source_name] = sorted(set(source_to_platforms[source_name]), key=lambda s: str(s).lower())
    source_to_platforms = dict(sorted(source_to_platforms.items(), key=lambda kv: str(kv[0]).lower()))
    config.filter_platforms_source_map = source_to_platforms

    all_platform_names = []
    for source_name in source_to_platforms:
        all_platform_names.extend(source_to_platforms[source_name])

    # Initialiser/synchroniser la copie de travail par plateforme
    current_map = {}
    if isinstance(config.filter_platforms_selection, list):
        for item in config.filter_platforms_selection:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                name = str(item[0]).strip()
                if name:
                    current_map[name] = bool(item[1])

    expected_set = set(all_platform_names)
    if set(current_map.keys()) != expected_set:
        config.filter_platforms_selection = [(name, name in hidden) for name in all_platform_names]
        config.selected_filter_index = 0
        config.filter_platforms_scroll_offset = 0
        config.filter_platforms_dirty = False
    else:
        config.filter_platforms_selection = [(name, current_map.get(name, False)) for name in all_platform_names]

    hidden_map = {name: bool(is_hidden) for name, is_hidden in config.filter_platforms_selection}

    expanded_raw = getattr(config, 'filter_platforms_expanded_sources', [])
    expanded_sources = set(expanded_raw if isinstance(expanded_raw, list) else [])
    expanded_sources = {source_name for source_name in expanded_sources if source_name in source_to_platforms}
    config.filter_platforms_expanded_sources = sorted(expanded_sources, key=lambda s: str(s).lower())

    rows = []
    for source_name, platforms in source_to_platforms.items():
        total = len(platforms)
        hidden_count = sum(1 for platform_name in platforms if hidden_map.get(platform_name, False))
        rows.append({
            "type": "source",
            "source": source_name,
            "platforms": platforms,
            "total": total,
            "hidden_count": hidden_count,
            "expanded": source_name in expanded_sources,
        })
        if source_name in expanded_sources:
            for platform_name in platforms:
                rows.append({
                    "type": "platform",
                    "source": source_name,
                    "platform": platform_name,
                    "hidden": bool(hidden_map.get(platform_name, False)),
                })

    if rows:
        config.selected_filter_index = max(0, min(config.selected_filter_index, len(rows) - 1))
    else:
        config.selected_filter_index = 0

    title_text = _("filter_platforms_title")
    title_surface = config.title_font.render(title_text, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, title_surface.get_height() // 2 + 14))
    hpad = max(36, min(64, int(config.screen_width * 0.06)))
    vpad = max(10, min(20, int(title_surface.get_height() * 0.45)))
    title_rect_inflated = title_rect.inflate(hpad, vpad)
    title_rect_inflated.topleft = ((config.screen_width - title_rect_inflated.width) // 2, 10)
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], title_rect_inflated, border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], title_rect_inflated, 2, border_radius=12)
    screen.blit(title_surface, title_rect)

    # Zone liste: laisser de la place au footer de controls + infos
    footer_reserved = max(95, int(config.screen_height * 0.15))
    list_width = int(config.screen_width * 0.78)
    list_x = (config.screen_width - list_width) // 2
    list_y = title_rect_inflated.bottom + 16
    list_bottom_limit = config.screen_height - footer_reserved - 38
    list_height = max(140, list_bottom_limit - list_y)

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (list_x, list_y, list_width, list_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (list_x, list_y, list_width, list_height), 2, border_radius=12)

    line_height = config.small_font.get_height() + 8
    visible_items = max(4, (list_height - 20) // line_height)
    total_items = len(rows)

    if config.selected_filter_index < config.filter_platforms_scroll_offset:
        config.filter_platforms_scroll_offset = config.selected_filter_index
    elif config.selected_filter_index >= config.filter_platforms_scroll_offset + visible_items:
        config.filter_platforms_scroll_offset = config.selected_filter_index - visible_items + 1
    config.filter_platforms_scroll_offset = max(0, min(config.filter_platforms_scroll_offset, max(0, total_items - visible_items)))

    # Dessin des lignes source + plateformes
    start = config.filter_platforms_scroll_offset
    end = min(start + visible_items, total_items)
    for i in range(start, end):
        row = rows[i]
        idx_on_screen = i - start
        y_center = list_y + 10 + idx_on_screen * line_height + line_height // 2
        selected = (config.selected_filter_index == i)

        if selected:
            glow_surface = pygame.Surface((list_width - 32, line_height), pygame.SRCALPHA)
            pygame.draw.rect(glow_surface, THEME_COLORS["fond_lignes"] + (50,), (0, 0, list_width - 32, line_height), border_radius=8)
            screen.blit(glow_surface, (list_x + 16, y_center - line_height // 2))

        if row.get("type") == "source":
            total = max(1, int(row.get("total", 0)))
            hidden_count = int(row.get("hidden_count", 0))
            visible_count = max(0, total - hidden_count)
            if hidden_count == 0:
                checkbox = "[X]"
            elif hidden_count >= total:
                checkbox = "[ ]"
            else:
                checkbox = "[-]"
            collapse = "v" if row.get("expanded") else ">"
            display_text = f"{checkbox} {collapse} {row.get('source', '')} ({visible_count}/{total})"
            text_x = list_x + 20
        else:
            platform_name = row.get("platform", "")
            checkbox = "[X]" if not row.get("hidden") else "[ ]"
            clean_name = str(getattr(config, "platform_names", {}).get(platform_name) or _strip_source_suffix(platform_name) or platform_name)
            display_text = f"{checkbox}   {clean_name}"
            text_x = list_x + 44

        max_text_w = max(60, list_width - (text_x - list_x) - 38)
        row_font, fitted_text = fit_font(display_text, 28, max_text_w)
        color = THEME_COLORS["fond_lignes"] if selected else THEME_COLORS["text"]
        text_surface = row_font.render(fitted_text, True, color)
        text_rect = text_surface.get_rect(midleft=(text_x, y_center))
        screen.blit(text_surface, text_rect)

    # Scrollbar
    if total_items > visible_items:
        scroll_track_height = list_height - 20
        scroll_height = int((visible_items / total_items) * scroll_track_height)
        scroll_height = max(20, scroll_height)
        scroll_range = max(1, total_items - visible_items)
        scroll_y = int((config.filter_platforms_scroll_offset / scroll_range) * (scroll_track_height - scroll_height))
        pygame.draw.rect(screen, THEME_COLORS["fond_lignes"], (list_x + list_width - 22, list_y + 10 + scroll_y, 9, scroll_height), border_radius=4)

    # Infos bas
    total_platforms = len(all_platform_names)
    hidden_count = sum(1 for _, is_hidden in config.filter_platforms_selection if is_hidden)
    visible_count = total_platforms - hidden_count
    info_text = _("filter_platforms_info").format(visible_count, hidden_count, total_platforms)
    info_surface = config.small_font.render(info_text, True, THEME_COLORS["text"])
    info_rect = info_surface.get_rect(center=(config.screen_width // 2, list_y + list_height + 18))
    screen.blit(info_surface, info_rect)

    if config.filter_platforms_dirty:
        dirty_text = _("filter_unsaved_warning")
        dirty_surface = config.small_font.render(dirty_text, True, THEME_COLORS["warning_text"])
        dirty_rect = dirty_surface.get_rect(center=(config.screen_width // 2, info_rect.bottom + 22))
        screen.blit(dirty_surface, dirty_rect)

# Menu aide contrôles
def draw_controls_help(screen, previous_state):
    """Affiche la liste des contrôles (aide) avec mise en page adaptative."""
    # Contenu des catégories (avec icônes si disponibles)
    control_categories = {
        _("controls_category_navigation"): [
            ("icons", ["up", "down", "left", "right"], _('controls_navigation')),
            ("icons", ["page_up", "page_down"], _('controls_pages')),
        ],
        _("controls_category_main_actions"): [
            ("icons", ["confirm"], _('controls_confirm_select')),
            ("icons", ["cancel"], _('controls_cancel_back')),
            ("icons", ["start"], _('controls_action_start')),
        ],
        _("controls_category_downloads"): [
            ("icons", ["history"], _('controls_action_history')),
            ("icons", ["clear_history"], _('controls_action_clear_history')),
        ],
        _("controls_category_search"): [
            ("icons", ["filter"], _('controls_filter_search')),
            ("icons", ["delete"], _('controls_action_delete')),
            ("icons", ["space"], _('controls_action_space')),
        ],
    }

    # États autorisés (même logique qu'avant)
    allowed_states = {
        # États classiques où l'aide était accessible
        "error", "platform", "game", "confirm_exit",
        "extension_warning", "history", "clear_history",
        # Nouveaux états hiérarchiques pause
        "pause_controls_menu", "pause_menu"
    }
    if previous_state not in allowed_states:
        return

    screen.blit(OVERLAY, (0, 0))

    # Paramètres d'affichage
    font = config.small_font
    title_font = config.title_font
    section_font = config.font
    line_spacing = max(4, font.get_height() // 6)
    section_spacing = font.get_height() // 2
    title_spacing = font.get_height()
    padding = 24
    inter_col_spacing = 48
    max_panel_width = int(config.screen_width * 0.9)
    footer_reserved = 70
    max_panel_height = min(int(config.screen_height * 0.9), config.screen_height - footer_reserved - 10)

    # Découpage en 2 colonnes (équilibré)
    categories_list = list(control_categories.items())
    mid = len(categories_list) // 2
    col1_categories = categories_list[:mid]
    col2_categories = categories_list[mid:]

    # Largeur cible par colonne (avant wrapping)
    target_col_width = (max_panel_width - 2 * padding - inter_col_spacing) // 2

    def wrap_lines_for_column(cat_pairs):
        wrapped = []  # liste de (is_section_title, surface)
        max_width = 0
        total_height = 0
        for section_title, lines in cat_pairs:
            # Titre section
            sec_surf = section_font.render(section_title, True, THEME_COLORS["fond_lignes"])
            wrapped.append((True, sec_surf))
            total_height += sec_surf.get_height() + line_spacing

            for raw_line in lines:
                # Deux formats possibles:
                # - tuple ("icons", [actions], text)
                # - chaîne texte simple
                line_surface = None
                if isinstance(raw_line, tuple) and len(raw_line) >= 3 and raw_line[0] == "icons":
                    _, actions, text = raw_line
                    try:
                        line_surface = _render_icons_line(actions, text, target_col_width, font, THEME_COLORS["text"])
                    except Exception:
                        line_surface = None
                if line_surface is None:
                    # Fallback: traitement texte comme avant
                    words = str(raw_line).split()
                    cur = ""
                    for word in words:
                        test = (cur + " " + word).strip()
                        if font.size(test)[0] <= target_col_width:
                            cur = test
                        else:
                            if cur:
                                line_surf = font.render(cur, True, THEME_COLORS["text"])
                                wrapped.append((False, line_surf))
                                total_height += line_surf.get_height() + line_spacing
                                max_width = max(max_width, line_surf.get_width())
                            cur = word
                    if cur:
                        line_surf = font.render(cur, True, THEME_COLORS["text"])
                        wrapped.append((False, line_surf))
                        total_height += line_surf.get_height() + line_spacing
                        max_width = max(max_width, line_surf.get_width())
                else:
                    wrapped.append((False, line_surface))
                    total_height += line_surface.get_height() + line_spacing
                    max_width = max(max_width, line_surface.get_width())

            total_height += section_spacing  # espace après section
            max_width = max(max_width, sec_surf.get_width())

        if wrapped and not wrapped[-1][0]:
            total_height -= section_spacing  # retirer excédent final
        return wrapped, max_width, total_height

    col1_wrapped, col1_w, col1_h = wrap_lines_for_column(col1_categories)
    col2_wrapped, col2_w, col2_h = wrap_lines_for_column(col2_categories)

    col_widths_sum = col1_w + col2_w + inter_col_spacing
    content_width = min(max_panel_width - 2 * padding, max(col_widths_sum, col1_w + col2_w + inter_col_spacing))
    panel_width = content_width + 2 * padding

    title_surf = title_font.render(_("controls_help_title"), True, THEME_COLORS["text"])
    title_height = title_surf.get_height()

    content_height = max(col1_h, col2_h)
    # Réserver un espace supplémentaire en bas pour éviter que le cadre ne coupe les icônes/boutons
    extra_bottom_space = max(20, int(font.get_height() * 1.5))
    panel_height = title_height + title_spacing + content_height + 2 * padding + extra_bottom_space
    if panel_height > max_panel_height:
        panel_height = max_panel_height
        enable_clip = True
    else:
        enable_clip = False

    panel_x = (config.screen_width - panel_width) // 2
    panel_y = max(10, min((config.screen_height - panel_height) // 2, config.screen_height - footer_reserved - panel_height))

    # Fond panel
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (panel_x, panel_y, panel_width, panel_height), border_radius=16)
    pygame.draw.rect(screen, THEME_COLORS["border"], (panel_x, panel_y, panel_width, panel_height), 2, border_radius=16)

    # Titre
    title_rect = title_surf.get_rect(center=(panel_x + panel_width // 2, panel_y + padding + title_height // 2))
    screen.blit(title_surf, title_rect)

    # Zones de colonnes
    col_top = panel_y + padding + title_height + title_spacing
    col1_x = panel_x + padding
    col2_x = panel_x + panel_width - padding - col2_w

    # Les colonnes défilent au-dessus de la ligne du style de manette quand le cadre est tronqué
    view_height = panel_height - (col_top - panel_y) - padding - extra_bottom_space
    max_scroll = max(0, content_height - view_height) if enable_clip else 0
    scroll_offset = max(0, min(getattr(config, 'controls_help_scroll', 0), max_scroll))
    config.controls_help_scroll = scroll_offset

    # Clip si nécessaire
    prev_clip = None
    if enable_clip:
        prev_clip = screen.get_clip()
        clip_rect = pygame.Rect(panel_x + padding, col_top, panel_width - 2 * padding, view_height)
        screen.set_clip(clip_rect)

    # Dessin colonne 1
    y1 = col_top - scroll_offset
    last_section = False
    for is_section, surf in col1_wrapped:
        if is_section:
            y1 += 0
        if y1 + surf.get_height() > panel_y + panel_height - padding:
            break
        screen.blit(surf, (col1_x, y1))
        y1 += surf.get_height() + (section_spacing if is_section else line_spacing)

    # Dessin colonne 2
    y2 = col_top - scroll_offset
    for is_section, surf in col2_wrapped:
        if y2 + surf.get_height() > panel_y + panel_height - padding:
            break
        screen.blit(surf, (col2_x, y2))
        y2 += surf.get_height() + (section_spacing if is_section else line_spacing)

    if enable_clip and prev_clip is not None:
        screen.set_clip(prev_clip)

    if max_scroll > 0:
        indicator_color = THEME_COLORS["title_text"]
        if scroll_offset > 0:
            up_surface = config.small_font.render("^", True, indicator_color)
            screen.blit(up_surface, up_surface.get_rect(center=(panel_x + panel_width - 18, col_top + 10)))
        if scroll_offset < max_scroll:
            down_surface = config.small_font.render("v", True, indicator_color)
            screen.blit(down_surface, down_surface.get_rect(center=(panel_x + panel_width - 18, col_top + view_height - 10)))

    # Footer: controller style selector display
    try:
        style_is_inverted = getattr(config, 'nintendo_layout', False)
        style_label = _('controller_style_label') if _ else 'Controller Style :'
        # When inverted flag is True we show Nintendo style (A/B swapped vs Xbox)
        style_name = _('controller_style_nintendo') if style_is_inverted else _('controller_style_xbox')
        # Render footer with left/right helper icons and the current controller style label
        style_label = style_label
        style_name = style_name
        icon_size = max(18, font.get_height())
        left_icon = get_help_icon_surface('left', icon_size)
        right_icon = get_help_icon_surface('right', icon_size)
        label_surf = font.render(f"{style_label} {style_name}", True, THEME_COLORS['text'])

        # Compose horizontal footer surface: [left_icon]  label  [right_icon]
        parts_width = 0
        parts_height = 0
        if left_icon:
            parts_width += left_icon.get_width() + 8
            parts_height = max(parts_height, left_icon.get_height())
        parts_width += label_surf.get_width()
        parts_height = max(parts_height, label_surf.get_height())
        if right_icon:
            parts_width += 8 + right_icon.get_width()
            parts_height = max(parts_height, right_icon.get_height())

        footer_surf = pygame.Surface((max(1, parts_width), max(1, parts_height)), pygame.SRCALPHA)
        x = 0
        if left_icon:
            footer_surf.blit(left_icon, (x, (parts_height - left_icon.get_height()) // 2))
            x += left_icon.get_width() + 8
        footer_surf.blit(label_surf, (x, (parts_height - label_surf.get_height()) // 2))
        x += label_surf.get_width()
        if right_icon:
            x += 8
            footer_surf.blit(right_icon, (x, (parts_height - right_icon.get_height()) // 2))

        # Place footer inside the panel, just above the bottom padding so it stays visible
        try:
            footer_y = panel_y + panel_height - padding - (footer_surf.get_height() // 2) - 4
        except Exception:
            footer_y = panel_y + panel_height - padding - 8
        footer_rect = footer_surf.get_rect(center=(config.screen_width // 2, int(footer_y)))
        screen.blit(footer_surf, footer_rect)
    except Exception:
        pass


# Menu Quitter Appli
def draw_confirm_dialog(screen):
    """Affiche le sous-menu Quit avec les options Quit et Restart."""
    options = [
        _("menu_quit_app") if _ else "Quit RGSX",
        _("menu_restart") if _ else "Restart RGSX",
        _("menu_back") if _ else "Back"
    ]
    instruction_keys = [
        "instruction_quit_app",
        "instruction_quit_restart",
        "instruction_generic_back",
    ]
    key = instruction_keys[config.confirm_selection] if 0 <= config.confirm_selection < len(instruction_keys) else None
    instruction_text = _(key) if key else None
    _draw_submenu_generic(screen, _("menu_quit") if _ else "Quit", options, config.confirm_selection, instruction_text)


def draw_reload_games_data_dialog(screen):
    """Affiche la confirmation de rafraîchissement du catalogue DB."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 150))

    screen.blit(OVERLAY, (0, 0))
    message = _("confirm_redownload_cache")
    wrapped_message = wrap_text(message, config.small_font, config.screen_width - 80)
    line_height = config.small_font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    # Adapter hauteur bouton en fonction de la taille de police
    sample_text = config.small_font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    button_height = max(int(config.screen_height * 0.0463), font_height + 15)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 80
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    for i, line in enumerate(wrapped_message):
        text = config.small_font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    # Calcule une largeur de bouton cohérente avec la boîte et centre les deux boutons
    button_width = min(160, (rect_width - 60) // 2)
    yes_x = rect_x + rect_width // 2 - button_width - 10
    no_x = rect_x + rect_width // 2 + 10
    buttons_y = rect_y + text_height + margin_top_bottom
    draw_stylized_button(screen, _("button_yes"), yes_x, buttons_y, button_width, button_height, selected=config.redownload_confirm_selection == 1)
    draw_stylized_button(screen, _("button_no"), no_x, buttons_y, button_width, button_height, selected=config.redownload_confirm_selection == 0)


def draw_reset_settings_confirm_dialog(screen):
    """Affiche un avertissement avant reset des paramètres (oui/non)."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 150))

    screen.blit(OVERLAY, (0, 0))

    title = _("menu_reset_default_settings") if _ else "Reset default settings"
    if not title or title == "menu_reset_default_settings":
        title = "Reset default settings"

    message = _("confirm_reset_settings_warning") if _ else (
        "Warning: no file, history or game will be deleted.\n"
        "Only settings will be reset (platform filtering, sort order, custom ROM paths).\n"
        "Continue?"
    )
    if not message or message == "confirm_reset_settings_warning":
        message = (
            "Warning: no file, history or game will be deleted.\n"
            "Only settings will be reset (platform filtering, sort order, custom ROM paths).\n"
            "Continue?"
        )

    wrapped_message = []
    for paragraph in str(message).split("\n"):
        lines = wrap_text(paragraph, config.small_font, config.screen_width - 120) if paragraph else [""]
        wrapped_message.extend(lines)

    line_height = config.small_font.get_height() + 5
    title_height = config.font.get_height() + 10
    text_height = len(wrapped_message) * line_height
    sample_text = config.small_font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    button_height = max(int(config.screen_height * 0.0463), font_height + 15)
    margin_top_bottom = 20
    rect_height = title_height + text_height + button_height + 2 * margin_top_bottom + 8
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_message], default=420)
    title_width = config.font.size(title)[0]
    rect_width = max(max_text_width + 80, title_width + 80)
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + title_height // 2))
    screen.blit(title_surface, title_rect)

    text_top = rect_y + margin_top_bottom + title_height
    for i, line in enumerate(wrapped_message):
        text = config.small_font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, text_top + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    button_width = min(170, (rect_width - 60) // 2)
    yes_x = rect_x + rect_width // 2 - button_width - 10
    no_x = rect_x + rect_width // 2 + 10
    buttons_y = rect_y + margin_top_bottom + title_height + text_height + 8
    sel = int(getattr(config, 'reset_settings_confirm_selection', 0))
    draw_stylized_button(screen, _("button_yes"), yes_x, buttons_y, button_width, button_height, selected=sel == 1)
    draw_stylized_button(screen, _("button_no"), no_x, buttons_y, button_width, button_height, selected=sel == 0)


def draw_gamelist_update_prompt(screen):
    """Affiche la boîte de dialogue pour proposer la mise à jour de la liste des jeux."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 150))

    screen.blit(OVERLAY, (0, 0))
    
    from rgsx_settings import get_last_gamelist_update, format_gamelist_update_display
    
    last_update = get_last_gamelist_update()
    remote_update = getattr(config, 'gamelist_remote_update_display', '') or ''
    local_update = getattr(config, 'gamelist_local_update_display', '') or format_gamelist_update_display(last_update)
    if last_update and remote_update:
        message = _("gamelist_update_prompt_remote_newer").format(local_update, remote_update) if _ else f"A newer online game list is available (local: {local_update}, online: {remote_update}). Download the latest version?"
    elif last_update:
        message = _("gamelist_update_prompt_with_date").format(local_update) if _ else f"Local game list last update: {local_update}. Download the latest version?"
    else:
        message = _("gamelist_update_prompt_first_time") if _ else "Would you like to download the latest game list?"
    
    wrapped_message = wrap_text(message, config.small_font, config.screen_width - 80)
    line_height = config.small_font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    
    sample_text = config.small_font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    button_height = max(int(config.screen_height * 0.0463), font_height + 15)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 80
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    for i, line in enumerate(wrapped_message):
        text = config.small_font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    button_width = min(160, (rect_width - 60) // 2)
    yes_x = rect_x + rect_width // 2 - button_width - 10
    no_x = rect_x + rect_width // 2 + 10
    buttons_y = rect_y + text_height + margin_top_bottom
    draw_stylized_button(screen, _("button_yes"), yes_x, buttons_y, button_width, button_height, selected=config.gamelist_update_selection == 1)
    draw_stylized_button(screen, _("button_no"), no_x, buttons_y, button_width, button_height, selected=config.gamelist_update_selection == 0)


def draw_platform_folder_config_dialog(screen):
    """Affiche le dialogue de configuration du dossier personnalisé pour une plateforme."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 150))

    screen.blit(OVERLAY, (0, 0))
    
    from rgsx_settings import get_platform_custom_path
    platform_name = getattr(config, 'platform_config_name', '')
    current_path = get_platform_custom_path(platform_name)
    
    # Message d'information
    if current_path:
        message = _("platform_folder_config_current").format(platform_name, current_path) if _ else f"Configure download folder for {platform_name}\nCurrent: {current_path}"
    else:
        message = _("platform_folder_config_default").format(platform_name) if _ else f"Configure download folder for {platform_name}\nUsing default location"
    
    # Traiter les sauts de ligne explicites, puis wrapper chaque partie
    wrapped_message = []
    for part in message.split('\n'):
        wrapped_message.extend(wrap_text(part, config.small_font, config.screen_width - 100))
    
    line_height = config.small_font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    
    # Options
    options = [
        _("platform_folder_show_current") if _ else "Show current path",
        _("platform_folder_browse") if _ else "Browse",
        _("platform_folder_reset") if _ else "Reset to default",
        _("web_cancel") if _ else "Cancel"
    ]
    
    sample_text = config.small_font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    button_height = max(int(config.screen_height * 0.0463), font_height + 15)
    margin_top_bottom = 20
    buttons_spacing = 10
    
    rect_height = text_height + len(options) * (button_height + buttons_spacing) + 2 * margin_top_bottom
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_message], default=400)
    max_button_width = max([config.small_font.size(opt)[0] for opt in options], default=200) + 60  # Plus de marge pour les boutons
    rect_width = max(max_text_width + 80, max_button_width + 40, 550)  # Largeur minimale augmentée
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    # Afficher le message
    for i, line in enumerate(wrapped_message):
        text = config.small_font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)

    # Afficher les boutons
    button_width = min(max_button_width, rect_width - 60)
    buttons_start_y = rect_y + text_height + margin_top_bottom
    
    for i, option in enumerate(options):
        button_x = rect_x + (rect_width - button_width) // 2
        button_y = buttons_start_y + i * (button_height + buttons_spacing)
        selected = config.platform_folder_selection == i
        draw_stylized_button(screen, option, button_x, button_y, button_width, button_height, selected=selected)


def draw_folder_browser(screen):
    """Affiche le navigateur de dossiers intégré."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 180))

    screen.blit(OVERLAY, (0, 0))
    
    browser_mode = getattr(config, 'folder_browser_mode', 'platform')
    platform_name = getattr(config, 'platform_config_name', '')
    current_path = config.folder_browser_path
    items = config.folder_browser_items
    selection = config.folder_browser_selection
    scroll_offset = config.folder_browser_scroll_offset
    visible_items = config.folder_browser_visible_items
    
    # Dimensions du panneau
    panel_width = int(config.screen_width * 0.8)
    panel_height = int(config.screen_height * 0.85)
    panel_x = (config.screen_width - panel_width) // 2
    panel_y = (config.screen_height - panel_height) // 2
    
    # Fond du panneau
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (panel_x, panel_y, panel_width, panel_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (panel_x, panel_y, panel_width, panel_height), 2, border_radius=12)
    
    # Titre selon le mode
    if browser_mode == "roms_root":
        title = _("folder_browser_title_roms_root") if _ else "Select default ROMs folder"
    elif browser_mode == "history_move":
        title = _("folder_browser_title_history_move") if _ else "Select destination folder"
    else:
        title = _("folder_browser_title").format(platform_name) if _ else f"Select folder for {platform_name}"
    title_text = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_text.get_rect(center=(config.screen_width // 2, panel_y + 30))
    screen.blit(title_text, title_rect)
    
    # Chemin actuel (tronqué si trop long)
    path_max_width = panel_width - 40
    path_display = current_path
    if not path_display and os.name == 'nt':
        path_display = "Available drives"
    while config.small_font.size(path_display)[0] > path_max_width and len(path_display) > 10:
        path_display = "..." + path_display[4:]
    path_text = config.small_font.render(path_display, True, THEME_COLORS["highlight"])
    path_rect = path_text.get_rect(center=(config.screen_width // 2, panel_y + 70))
    screen.blit(path_text, path_rect)
    
    # Zone de liste des dossiers
    list_y = panel_y + 100
    list_height = panel_height - 180
    item_height = max(35, config.small_font.get_height() + 10)
    visible_items = max(1, list_height // item_height)
    config.folder_browser_visible_items = visible_items

    max_scroll_offset = max(0, len(items) - visible_items)
    if scroll_offset > max_scroll_offset:
        scroll_offset = max_scroll_offset
        config.folder_browser_scroll_offset = scroll_offset

    if selection >= len(items) and items:
        selection = len(items) - 1
        config.folder_browser_selection = selection
    
    # Afficher les éléments visibles
    for i in range(visible_items):
        item_index = scroll_offset + i
        if item_index >= len(items):
            break
        
        item = items[item_index]
        item_y = list_y + i * item_height
        is_selected = item_index == selection
        
        # Fond de l'élément sélectionné
        if is_selected:
            sel_rect = (panel_x + 20, item_y, panel_width - 40, item_height)
            pygame.draw.rect(screen, THEME_COLORS["button_hover"], sel_rect, border_radius=6)
            pygame.draw.rect(screen, THEME_COLORS["highlight"], sel_rect, 2, border_radius=6)
        
        # Icône dossier (texte simple au lieu d'emoji)
        is_drive = isinstance(item, str) and len(item) >= 2 and item[1] == ':'
        folder_icon = "[..]" if item == ".." else ("[DRV]" if is_drive else "[D]")
        icon_text = config.small_font.render(folder_icon, True, THEME_COLORS["highlight"] if item == ".." else THEME_COLORS["text"])
        icon_x = panel_x + 30
        icon_y = item_y + (item_height - icon_text.get_height()) // 2
        screen.blit(icon_text, (icon_x, icon_y))
        
        # Nom du dossier
        display_name = _("folder_browser_parent") if item == ".." and _ else (".." if item == ".." else item)
        text_color = THEME_COLORS["highlight"] if is_selected else THEME_COLORS["text"]
        item_text = config.small_font.render(display_name, True, text_color)
        text_x = icon_x + icon_text.get_width() + 12
        screen.blit(item_text, (text_x, item_y + (item_height - item_text.get_height()) // 2))
    
    # Indicateur de scroll si nécessaire
    if len(items) > visible_items:
        scrollbar_x = panel_x + panel_width - 25
        scrollbar_y = list_y
        scrollbar_height = list_height
        scrollbar_width = 8
        
        # Fond de la scrollbar
        pygame.draw.rect(screen, THEME_COLORS["border"], (scrollbar_x, scrollbar_y, scrollbar_width, scrollbar_height), border_radius=4)
        
        # Curseur de la scrollbar
        cursor_height = max(20, scrollbar_height * visible_items // len(items))
        cursor_y = scrollbar_y + (scrollbar_height - cursor_height) * scroll_offset // max(1, len(items) - visible_items)
        pygame.draw.rect(screen, THEME_COLORS["highlight"], (scrollbar_x, cursor_y, scrollbar_width, cursor_height), border_radius=4)


def draw_folder_browser_new_folder(screen):
    """Affiche l'écran de création d'un nouveau dossier avec clavier virtuel."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 200))

    screen.blit(OVERLAY, (0, 0))
    
    # Dimensions du panneau
    panel_width = int(config.screen_width * 0.7)
    panel_height = int(config.screen_height * 0.6)
    panel_x = (config.screen_width - panel_width) // 2
    panel_y = (config.screen_height - panel_height) // 2
    
    # Fond du panneau
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (panel_x, panel_y, panel_width, panel_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (panel_x, panel_y, panel_width, panel_height), 2, border_radius=12)
    
    # Titre
    title = _("folder_new_title") if _ else "Create New Folder"
    title_text = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_text.get_rect(center=(config.screen_width // 2, panel_y + 30))
    screen.blit(title_text, title_rect)
    
    # Champ de saisie avec le nom actuel
    folder_name = getattr(config, 'new_folder_name', '')
    input_y = panel_y + 70
    input_width = panel_width - 60
    input_height = 40
    input_x = panel_x + 30
    
    # Fond du champ de saisie
    pygame.draw.rect(screen, THEME_COLORS["button_selected"], (input_x, input_y, input_width, input_height), border_radius=6)
    pygame.draw.rect(screen, THEME_COLORS["border_selected"], (input_x, input_y, input_width, input_height), 2, border_radius=6)
    
    # Texte du champ de saisie avec curseur
    display_text = folder_name + "_"
    input_text = config.font.render(display_text, True, THEME_COLORS["text"])
    input_rect = input_text.get_rect(midleft=(input_x + 10, input_y + input_height // 2))
    screen.blit(input_text, input_rect)
    
    # Clavier virtuel
    keyboard_layout = [
        ['0', '1', '2', '3', '4', '5', '6', '7', '8', '9'],
        ['A', 'Z', 'E', 'R', 'T', 'Y', 'U', 'I', 'O', 'P'],
        ['Q', 'S', 'D', 'F', 'G', 'H', 'J', 'K', 'L', 'M'],
        ['W', 'X', 'C', 'V', 'B', 'N', '-', '_', '.']
    ]
    
    selected_row, selected_col = getattr(config, 'new_folder_selected_key', (0, 0))
    
    keyboard_y = input_y + input_height + 30
    key_size = min(40, (panel_width - 60) // 10)
    key_gap = 5
    
    for row_idx, row in enumerate(keyboard_layout):
        row_width = len(row) * (key_size + key_gap) - key_gap
        row_x = (config.screen_width - row_width) // 2
        
        for col_idx, key in enumerate(row):
            key_x = row_x + col_idx * (key_size + key_gap)
            key_y = keyboard_y + row_idx * (key_size + key_gap)
            
            is_selected = (row_idx == selected_row and col_idx == selected_col)
            
            # Fond de la touche
            if is_selected:
                pygame.draw.rect(screen, THEME_COLORS["button_hover"], (key_x, key_y, key_size, key_size), border_radius=4)
                pygame.draw.rect(screen, THEME_COLORS["border_selected"], (key_x, key_y, key_size, key_size), 2, border_radius=4)
            else:
                pygame.draw.rect(screen, THEME_COLORS["button_idle"], (key_x, key_y, key_size, key_size), border_radius=4)
                pygame.draw.rect(screen, THEME_COLORS["border"], (key_x, key_y, key_size, key_size), 1, border_radius=4)
            
            # Lettre
            key_text = config.small_font.render(key, True, THEME_COLORS["text_selected"] if is_selected else THEME_COLORS["text"])
            key_rect = key_text.get_rect(center=(key_x + key_size // 2, key_y + key_size // 2))
            screen.blit(key_text, key_rect)


# Virtual keyboard for account credentials and global search.
SCREENSCRAPER_KEYBOARD_LAYOUT = [
    ['1', '2', '3', '4', '5', '6', '7', '8', '9', '0'],
    ['q', 'w', 'e', 'r', 't', 'y', 'u', 'i', 'o', 'p'],
    ['a', 's', 'd', 'f', 'g', 'h', 'j', 'k', 'l', '@'],
    ['z', 'x', 'c', 'v', 'b', 'n', 'm', '-', '_', '.'],
    ['!', '#', '$', '%', '&', '*', '+', '=', '?', '/'],
    ['(', ')', '[', ']', '{', '}', ':', ';', "'", '"'],
    [',', '<', '>', '\\', '|', '^', '~', '`', '-', '.'],
]
SEARCH_KEYBOARD_FOOTER_HEIGHT = 70


def _draw_char_keys(screen, x, y, key_size, key_gap, font, selected, shift=False):
    """Dessine les touches de SCREENSCRAPER_KEYBOARD_LAYOUT à partir de (x, y)."""
    for row_idx, row in enumerate(SCREENSCRAPER_KEYBOARD_LAYOUT):
        for col_idx, key in enumerate(row):
            key_rect = pygame.Rect(x + col_idx * (key_size + key_gap), y + row_idx * (key_size + key_gap), key_size, key_size)
            is_selected = (row_idx, col_idx) == tuple(selected)
            pygame.draw.rect(screen, THEME_COLORS["button_hover" if is_selected else "button_idle"], key_rect, border_radius=4)
            pygame.draw.rect(screen, THEME_COLORS["border_selected" if is_selected else "border"], key_rect, 2 if is_selected else 1, border_radius=4)
            key_text = font.render(key.upper() if shift else key, True, THEME_COLORS["text_selected"] if is_selected else THEME_COLORS["text"])
            screen.blit(key_text, key_text.get_rect(center=key_rect.center))


def get_search_keyboard_layout():
    """Retourne (rectangle du panneau, taille des touches, espacement, marge) du clavier de recherche, posé au-dessus du pied de page."""
    rows, cols = len(SCREENSCRAPER_KEYBOARD_LAYOUT), len(SCREENSCRAPER_KEYBOARD_LAYOUT[0])
    key_gap = 4
    padding = 8
    key_size = min(42, int(config.screen_height * 0.06), (config.screen_width - 40 - 2 * padding - (cols - 1) * key_gap) // cols)
    key_size = max(20, key_size)
    width = cols * key_size + (cols - 1) * key_gap + 2 * padding
    height = rows * key_size + (rows - 1) * key_gap + 2 * padding
    x = (config.screen_width - width) // 2
    y = config.screen_height - SEARCH_KEYBOARD_FOOTER_HEIGHT - height - 8
    return pygame.Rect(x, y, width, height), key_size, key_gap, padding


def get_search_list_bottom_margin(keyboard_active):
    """Marge basse d'une liste de recherche : laisse la place au clavier quand il est affiché."""
    if not keyboard_active:
        return 60
    keyboard_rect = get_search_keyboard_layout()[0]
    return max(60, config.screen_height - keyboard_rect.top + 8)


def fit_wrapped_text(text, base_size, max_width, max_height, min_size=12):
    """Retourne (police, lignes) : la police est réduite jusqu'à ce que le texte tienne dans max_width x max_height."""
    size = max(min_size, int(base_size * config.accessibility_settings.get("font_scale", 1.0)))
    while True:
        font = make_font(size)
        lines = wrap_text(text, font, max_width)
        if len(lines) * (font.get_height() + 5) <= max_height or size <= min_size:
            return font, lines
        size = max(min_size, size - 2)


def _draw_account_input(screen, title_key, username_key, password_key, input_prefix):
    """Draw a two-field account form with a controller keyboard when needed."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 200))
    screen.blit(OVERLAY, (0, 0))
    panel_width = int(config.screen_width * 0.86)
    panel_height = int(config.screen_height * 0.9)
    panel_x = (config.screen_width - panel_width) // 2
    panel_y = (config.screen_height - panel_height) // 2
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (panel_x, panel_y, panel_width, panel_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (panel_x, panel_y, panel_width, panel_height), 2, border_radius=12)

    field = getattr(config, f"{input_prefix}_field", 'username')
    title_text = config.title_font.render(_(title_key), True, THEME_COLORS["text"])
    screen.blit(title_text, title_text.get_rect(center=(config.screen_width // 2, panel_y + 30)))

    input_x = panel_x + 24
    input_width = panel_width - 48
    input_height = min(38, max(30, int(config.screen_height * 0.075)))
    field_gap = 8
    for index, field_name in enumerate(("username", "password")):
        input_y = panel_y + 52 + index * (input_height + field_gap)
        active = field == field_name
        background = THEME_COLORS["button_selected"] if active else THEME_COLORS["button_idle"]
        border = THEME_COLORS["border_selected"] if active else THEME_COLORS["border"]
        pygame.draw.rect(screen, background, (input_x, input_y, input_width, input_height), border_radius=6)
        pygame.draw.rect(screen, border, (input_x, input_y, input_width, input_height), 2 if active else 1, border_radius=6)
        label = _(username_key if field_name == "username" else password_key)
        value = str(getattr(config, f"{input_prefix}_{field_name}", ""))
        if field_name == "password":
            value = "*" * len(value)
        available_width = input_width - 24
        while value and config.small_font.size(f"{label}: {value}")[0] > available_width:
            value = value[1:]
        cursor = "_" if active else ""
        field_text = config.small_font.render(f"{label}: {value}{cursor}", True, THEME_COLORS["text"])
        screen.blit(field_text, field_text.get_rect(midleft=(input_x + 12, input_y + input_height // 2)))

    shift = getattr(config, f"{input_prefix}_shift", False)
    selected_row, selected_col = getattr(config, f"{input_prefix}_selected_key", (0, 0))
    if getattr(config, "joystick", False):
        keyboard_y = panel_y + 52 + 2 * (input_height + field_gap) + 18
        key_gap = 4
        keyboard_rows = len(SCREENSCRAPER_KEYBOARD_LAYOUT)
        key_size = min(
            42,
            max(
                24,
                (panel_height - (keyboard_y - panel_y) - 36 - (keyboard_rows - 1) * key_gap)
                // keyboard_rows,
            ),
        )
        key_width = len(SCREENSCRAPER_KEYBOARD_LAYOUT[0]) * (key_size + key_gap) - key_gap
        keyboard_x = (config.screen_width - key_width) // 2
        key_font = config.small_font
        _draw_char_keys(screen, keyboard_x, keyboard_y, key_size, key_gap, key_font,
                        (selected_row, selected_col), shift)
    else:
        hint = config.small_font.render(_("screenscraper_keyboard_hint"), True, THEME_COLORS["title_text"])
        screen.blit(hint, hint.get_rect(center=(config.screen_width // 2, panel_y + panel_height - 24)))


def draw_screenscraper_input(screen):
    """Edit both ScreenScraper credentials."""
    _draw_account_input(
        screen,
        "menu_screenscraper_account",
        "settings_screenscraper_user",
        "settings_screenscraper_password",
        "ss_input",
    )


def draw_archive_org_input(screen):
    """Edit Archive.org login credentials without displaying the password."""
    _draw_account_input(
        screen,
        "menu_archive_org_account",
        "archive_org_email",
        "archive_org_password",
        "archive_org_input",
    )


def draw_theromdepot_input(screen):
    """Edit TheRomDepot credentials without displaying or persisting the password."""
    _draw_account_input(
        screen,
        "menu_theromdepot_account",
        "theromdepot_username",
        "theromdepot_password",
        "theromdepot_input",
    )


def draw_api_key_input(screen):
    """Edit a provider key using text input or the shared controller keyboard."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 200))
    screen.blit(OVERLAY, (0, 0))

    provider = str(getattr(config, "api_key_input_provider", ""))
    provider_label = dict(API_KEY_PROVIDERS).get(provider, provider)
    title = _("api_key_input_title").format(provider=provider_label)
    panel_width = int(config.screen_width * 0.88)
    panel_height = int(config.screen_height * 0.9)
    panel_x = (config.screen_width - panel_width) // 2
    panel_y = (config.screen_height - panel_height) // 2
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (panel_x, panel_y, panel_width, panel_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (panel_x, panel_y, panel_width, panel_height), 2, border_radius=12)

    title_surface = config.title_font.render(title, True, THEME_COLORS["text"])
    screen.blit(title_surface, title_surface.get_rect(center=(config.screen_width // 2, panel_y + 30)))

    value = str(getattr(config, "api_key_input_value", ""))
    field_rect = pygame.Rect(panel_x + 24, panel_y + 54, panel_width - 48, 42)
    pygame.draw.rect(screen, THEME_COLORS["button_selected"], field_rect, border_radius=6)
    pygame.draw.rect(screen, THEME_COLORS["border_selected"], field_rect, 2, border_radius=6)
    masked_value = "*" * len(value)
    available_width = field_rect.width - 24
    while masked_value and config.small_font.size(masked_value)[0] > available_width:
        masked_value = masked_value[1:]
    value_surface = config.small_font.render(f"{masked_value}_", True, THEME_COLORS["text"])
    screen.blit(value_surface, value_surface.get_rect(midleft=(field_rect.x + 12, field_rect.centery)))

    if getattr(config, "joystick", False):
        keyboard_y = field_rect.bottom + 18
        key_gap = 4
        keyboard_rows = len(SCREENSCRAPER_KEYBOARD_LAYOUT)
        key_size = min(
            42,
            max(
                20,
                (panel_y + panel_height - keyboard_y - 40 - (keyboard_rows - 1) * key_gap)
                // keyboard_rows,
            ),
        )
        key_width = len(SCREENSCRAPER_KEYBOARD_LAYOUT[0]) * (key_size + key_gap) - key_gap
        keyboard_x = (config.screen_width - key_width) // 2
        _draw_char_keys(
            screen,
            keyboard_x,
            keyboard_y,
            key_size,
            key_gap,
            config.small_font,
            getattr(config, "api_key_input_selected_key", (0, 0)),
            getattr(config, "api_key_input_shift", False),
        )
    else:
        hint = config.small_font.render(
            _("api_key_input_hint"),
            True,
            THEME_COLORS.get("text_dim", THEME_COLORS["text"]),
        )
        screen.blit(hint, hint.get_rect(center=(config.screen_width // 2, panel_y + panel_height - 24)))


def draw_support_dialog(screen):
    """Affiche la boîte de dialogue du fichier de support généré."""
    global OVERLAY
    if OVERLAY is None or OVERLAY.get_size() != (config.screen_width, config.screen_height):
        OVERLAY = pygame.Surface((config.screen_width, config.screen_height), pygame.SRCALPHA)
        OVERLAY.fill((0, 0, 0, 150))
        logger.debug("OVERLAY recréé dans draw_support_dialog")

    screen.blit(OVERLAY, (0, 0))
    
    # Cet écran se ferme via l'action Start dans la navigation actuelle.
    return_key = get_control_display("start", "Start")
    
    # Déterminer le message à afficher (succès ou erreur)
    if hasattr(config, 'support_zip_error') and config.support_zip_error:
        title = _("support_dialog_title")
        message = _("support_dialog_error").format(config.support_zip_error, return_key)
    else:
        title = _("support_dialog_title")
        zip_path = getattr(config, 'support_zip_path', 'rgsx_support.zip')
        message = _("support_dialog_message").format(zip_path, return_key)
    
    # Diviser le message par les retours à la ligne puis wrapper chaque segment
    raw_segments = message.split('\n') if message else []
    wrapped_message = []
    for seg in raw_segments:
        if seg.strip() == "":
            wrapped_message.append("")  # Ligne vide pour espacement
        else:
            wrapped_message.extend(wrap_text(seg, config.small_font, config.screen_width - 100))
    
    line_height = config.small_font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    
    # Calculer la hauteur du titre
    title_height = config.font.get_height() + 10
    
    # Calculer les dimensions de la boîte
    margin_top_bottom = 20
    rect_height = title_height + text_height + 2 * margin_top_bottom
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_message if line], default=300)
    title_width = config.font.size(title)[0]
    rect_width = max(max_text_width, title_width) + 100
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2

    # Dessiner la boîte
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)

    # Afficher le titre
    title_surf = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surf.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + title_height // 2))
    screen.blit(title_surf, title_rect)

    # Afficher le message
    for i, line in enumerate(wrapped_message):
        if line:  # Ne pas rendre les lignes vides
            text = config.small_font.render(line, True, THEME_COLORS["text"])
            text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + title_height + i * line_height + line_height // 2))
            screen.blit(text, text_rect)


# Popup avec compte à rebours
def draw_popup(screen):
    """Dessine un popup avec un message (adapté en largeur) et un compte à rebours."""
    screen.blit(OVERLAY, (0, 0))

    # Largeur de base (peut s'élargir un peu si très petit écran)
    popup_width = int(config.screen_width * 0.8)
    max_inner_width = popup_width - 60  # padding horizontal interne pour le texte
    line_height = config.small_font.get_height() + 8
    margin_top_bottom = 24

    raw_segments = config.popup_message.split('\n') if config.popup_message else []
    wrapped_lines = []
    for seg in raw_segments:
        if seg.strip() == "":
            wrapped_lines.append("")
        else:
            wrapped_lines.extend(wrap_text(seg, config.small_font, max_inner_width))
    if not wrapped_lines:
        wrapped_lines = [""]

    text_height = len(wrapped_lines) * line_height
    # Ajouter une ligne pour le compte à rebours
    popup_height = text_height + 2 * margin_top_bottom + line_height
    popup_x = (config.screen_width - popup_width) // 2
    popup_y = (config.screen_height - popup_height) // 2

    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (popup_x, popup_y, popup_width, popup_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (popup_x, popup_y, popup_width, popup_height), 2, border_radius=12)

    for i, line in enumerate(wrapped_lines):
        # Alignment centre horizontal global
        text_surface = config.small_font.render(line, True, THEME_COLORS["text"])
        text_rect = text_surface.get_rect(center=(config.screen_width // 2, popup_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text_surface, text_rect)

    remaining_time = max(0, config.popup_timer // 1000)
    countdown_text = _("popup_countdown").format(remaining_time, 's' if remaining_time != 1 else '')
    countdown_surface = config.small_font.render(countdown_text, True, THEME_COLORS["text"])
    countdown_rect = countdown_surface.get_rect(center=(config.screen_width // 2, popup_y + margin_top_bottom + len(wrapped_lines) * line_height + line_height // 2))
    screen.blit(countdown_surface, countdown_rect)


def draw_toast(screen):
    """Affiche les notifications temporaires et le suivi persistant du scrap."""
    current_time = pygame.time.get_ticks()
    from media_manager import manager
    media_toast = manager.running
    media_notification = media_toast or (
        manager.toast_notification and current_time < getattr(manager, "toast_until", 0)
    )
    if media_toast:
        message = _("media_toast_progress").format(
            manager.progress["done"],
            manager.progress["total"],
        )
        toast_duration = None
        elapsed = 0
    elif manager.toast_notification and current_time < getattr(manager, "toast_until", 0):
        key, args = manager.toast_notification
        message = _(key).format(*args)
        toast_duration = manager.toast_duration
        elapsed = current_time - manager.toast_start_time
    else:
        if not hasattr(config, 'toast_message') or not config.toast_message:
            return
        if not hasattr(config, 'toast_start_time'):
            config.toast_start_time = current_time
        elapsed = current_time - config.toast_start_time
        toast_duration = getattr(config, 'toast_duration', 2000)
        if elapsed > toast_duration:
            config.toast_message = ""
            config.toast_start_time = 0
            return
        message = config.toast_message

    opacity = 255
    if toast_duration is not None:
        fade_start = max(0, toast_duration - 300)
        if elapsed > fade_start:
            opacity = int(255 * (1 - (elapsed - fade_start) / 300))
    
    # Créer une surface temporaire pour le toast
    toast_padding = 15
    line_height = config.small_font.get_height() + 6
    
    text_lines = message.split('\n')
    wrapped_lines = []
    # 30% de la largeur, mais pas moins de 360 px (colonne illisible sur petit écran)
    max_width = max(int(config.screen_width * (0.25 if media_notification else 0.3)), min(360, config.screen_width - 40))
    
    for line in text_lines:
        if line.strip() == "":
            wrapped_lines.append("")
        else:
            wrapped_lines.extend(wrap_text(line, config.small_font, max_width - 2 * toast_padding))
    
    toast_width = max_width
    if media_notification:
        widest_line = max((config.small_font.size(line)[0] for line in wrapped_lines), default=0)
        toast_width = min(max_width, max(150, widest_line + 2 * toast_padding))
    toast_height = len(wrapped_lines) * line_height + 2 * toast_padding
    
    # Position: coin supérieur droit
    margin = 20
    toast_x = config.screen_width - toast_width - margin
    toast_y = margin
    
    # Créer une surface avec transparence
    toast_surface = pygame.Surface((toast_width, toast_height), pygame.SRCALPHA)
    
    # Fond avec bordure (couleur vert succès - fond_lignes)
    toast_bg_color = (*THEME_COLORS["fond_lignes"], int(opacity * 0.4))  # vert semi-transparent
    toast_border_color = (*THEME_COLORS["fond_lignes"], int(opacity))  # vert opaque
    
    pygame.draw.rect(toast_surface, toast_bg_color, (0, 0, toast_width, toast_height), border_radius=8)
    pygame.draw.rect(toast_surface, toast_border_color, (0, 0, toast_width, toast_height), 2, border_radius=8)
    
    # Afficher le texte
    for i, line in enumerate(wrapped_lines):
        text_render = config.small_font.render(line, True, THEME_COLORS["text"])
        toast_surface.blit(text_render, (toast_padding, toast_padding + i * line_height))
    
    # Blit sur l'écran
    screen.blit(toast_surface, (toast_x, toast_y))


def show_toast(message, duration=2000):
    """Fonction helper pour afficher un toast de notification.
    
    Args:
        message (str): Le message à afficher (peut contenir des sauts de ligne)
        duration (int): Durée d'affichage en millisecondes (par défaut 2000)
    """
    config.toast_message = message
    config.toast_duration = duration
    config.toast_start_time = pygame.time.get_ticks()
def draw_history_game_options(screen):
    """Affiche le menu d'options pour un jeu de l'historique."""
    
    screen.blit(OVERLAY, (0, 0))
    
    if not config.history or config.current_history_item >= len(config.history):
        return
    
    entry = config.history[config.current_history_item]
    status = entry.get("status", "")
    game_name = entry.get("game_name", "Unknown")
    platform = entry.get("platform", "Unknown")
    
    # Vérifier l'existence du fichier (avec ou sans extension)
    dest_folder = _get_dest_folder_name(platform)
    base_path = os.path.join(config.ROMS_FOLDER, dest_folder)
    file_exists, actual_filename, actual_path = find_file_with_or_without_extension(base_path, game_name)
    actual_matches = find_matching_files(base_path, game_name)
    local_path = entry.get("local_path")
    local_filename = entry.get("local_filename")
    if not file_exists and local_path and os.path.isfile(local_path):
        actual_filename = os.path.basename(local_path)
        actual_path = local_path
        file_exists = True
        actual_matches = [(actual_filename, actual_path)]
        logger.debug("[HISTORY_OPTIONS_RENDER] direct local_path match used: %s", actual_path)
    elif not file_exists and local_filename:
        local_filename_path = os.path.join(base_path, str(local_filename))
        if os.path.isfile(local_filename_path):
            actual_filename = os.path.basename(local_filename_path)
            actual_path = local_filename_path
            file_exists = True
            actual_matches = [(actual_filename, actual_path)]
            logger.debug("[HISTORY_OPTIONS_RENDER] direct local_filename match used: %s", actual_path)
    if not actual_matches:
        actual_matches = get_existing_history_matches(entry)
        if actual_matches:
            actual_filename, actual_path = actual_matches[0]
            file_exists = True
    if file_exists and actual_path:
        remember_history_local_match(entry, actual_filename, actual_path)
    
    # Déterminer les options disponibles selon le statut
    options = []
    option_labels = []
    
    # Options communes

    if not is_screenscraper_disabled():
        options.append("game_info")
        option_labels.append(_("history_option_scraper"))
 
    # Options selon statut
    if status == "Queued":
        # En attente dans la queue
        options.append("force_download")
        option_labels.append(_("history_option_force_download"))
        options.append("remove_from_queue")
        option_labels.append(_("history_option_remove_from_queue"))
    elif status in ["Downloading", "Téléchargement", "Paused"]:
        # Téléchargement en cours ou en pause
        options.append("pause_resume_download")
        # Afficher le bon label selon l'état actuel
        if status == "Paused":
            option_labels.append(_("history_option_resume_download"))
        else:
            option_labels.append(_("history_option_pause_download"))
        options.append("cancel_download")
        option_labels.append(_("history_option_cancel_download"))
    elif status == "Seeding":
        options.append("cancel_download")
        option_labels.append(_("history_option_stop_seeding"))
        # Vérifier si c'est une archive ET si le fichier existe
        if actual_filename and file_exists:
            ext = os.path.splitext(actual_filename)[1].lower()
            if ext in ['.zip', '.rar', '.7z']:
                options.append("extract_archive")
                option_labels.append(_("history_option_extract_archive"))
            elif ext == '.txt':
                options.append("open_file")
                option_labels.append(_("history_option_open_file"))
    elif status == "Download_OK" or status == "Completed":
        # Vérifier si c'est une archive ET si le fichier existe
        if actual_filename and file_exists:
            ext = os.path.splitext(actual_filename)[1].lower()
            if ext in ['.zip', '.rar', '.7z']:
                options.append("extract_archive")
                option_labels.append(_("history_option_extract_archive"))
            elif ext == '.txt':
                options.append("open_file")
                option_labels.append(_("history_option_open_file"))
    elif status in ["Erreur", "Error", "Canceled"]:
        options.append("error_info")
        option_labels.append(_("history_option_error_info"))
        options.append("retry")
        option_labels.append(_("history_option_retry"))

    # Options communes
    if file_exists:
        options.append("download_folder")
        option_labels.append(_("history_option_download_folder"))
        options.append("delete_game")
        option_labels.append(_("history_option_delete_game"))
    options.append("back")
    option_labels.append(_("history_option_back"))

    diagnostics_signature = (
        entry.get("url", ""),
        status,
        file_exists,
        actual_filename or "",
        actual_path or "",
        tuple(options),
    )
    if getattr(config, 'history_options_render_signature', None) != diagnostics_signature:
        config.history_options_render_signature = diagnostics_signature
        logger.debug(
            "[HISTORY_OPTIONS_RENDER] platform=%s game=%s status=%s dest_folder=%s base_path=%s file_exists=%s actual_filename=%s actual_path=%s local_path=%s moved_paths=%s options=%s",
            platform,
            game_name,
            status,
            dest_folder,
            base_path,
            file_exists,
            actual_filename,
            actual_path,
            entry.get("local_path"),
            entry.get("moved_paths"),
            options,
        )
    
    # Calculer dimensions
    title = _("history_game_options_title")
    line_height = config.font.get_height() + 10
    margin_top_bottom = 30
    margin_sides = 40
    
    # Hauteur pour titre + options
    total_height = margin_top_bottom * 2 + line_height + len(option_labels) * line_height
    max_width = max(
        config.font.size(title)[0],
        max([config.font.size(label)[0] for label in option_labels], default=300)
    ) + margin_sides * 2
    
    rect_width = min(max_width + 100, config.screen_width - 100)
    rect_height = total_height
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2
    
    # Fond
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    # Titre
    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom))
    screen.blit(title_surface, title_rect)
    
    # Options
    sel = getattr(config, 'history_game_option_selection', 0)
    for i, label in enumerate(option_labels):
        y_pos = rect_y + margin_top_bottom + line_height + i * line_height
        
        if i == sel:
            # Option sélectionnée
            highlight_rect = pygame.Rect(rect_x + 20, y_pos - 5, rect_width - 40, line_height)
            pygame.draw.rect(screen, THEME_COLORS["button_hover"], highlight_rect, border_radius=8)
            text_color = THEME_COLORS["text_selected"]
        else:
            text_color = THEME_COLORS["text"]
        
        text_surface = config.font.render(label, True, text_color)
        text_rect = text_surface.get_rect(left=rect_x + margin_sides, centery=y_pos + line_height // 2 - 5)
        screen.blit(text_surface, text_rect)


def draw_history_show_folder(screen):
    """Affiche le chemin complet du fichier téléchargé."""
    
    screen.blit(OVERLAY, (0, 0))
    
    if not config.history or config.current_history_item >= len(config.history):
        return
    
    entry = config.history[config.current_history_item]
    game_name = entry.get("game_name", "Unknown")
    platform = entry.get("platform", "Unknown")
    
    # Utiliser le chemin réel trouvé (avec ou sans extension)
    actual_path = getattr(config, 'history_actual_path', None)
    actual_filename = getattr(config, 'history_actual_filename', None)
    actual_matches = getattr(config, 'history_actual_matches', None) or []
    
    if not actual_path or not actual_filename:
        # Fallback si pas trouvé
        dest_folder = _get_dest_folder_name(platform)
        actual_path = os.path.join(config.ROMS_FOLDER, dest_folder, game_name)
        actual_filename = game_name
    
    # Vérifier si le fichier existe
    file_exists = bool(actual_matches) or os.path.exists(actual_path)
    
    # Message
    title = _("history_folder_path_label") if _ else "Destination path:"
    
    # Calculer dimensions d'abord pour avoir la largeur correcte
    line_height = config.font.get_height() + 10
    small_line_height = config.small_font.get_height() + 5
    margin_top_bottom = 30
    rect_width = min(config.screen_width - 100, 800)
    
    # Wrapper les chemins avec la bonne largeur (largeur de la boîte - marges)
    if actual_matches:
        path_wrapped = []
        for index, (match_filename, match_path) in enumerate(actual_matches, start=1):
            wrapped_match = wrap_text(match_path, config.small_font, rect_width - 80)
            if wrapped_match:
                path_wrapped.append(f"{index}. {wrapped_match[0]}")
                path_wrapped.extend(wrapped_match[1:])
            else:
                path_wrapped.append(f"{index}. {match_path}")
    else:
        path_wrapped = wrap_text(actual_path, config.small_font, rect_width - 80)
    
    # Ajouter un message si le fichier n'existe pas
    warning_lines = []
    if not file_exists:
        warning_text = "⚠️ " + (_("history_file_not_found") if _ else "File not found")
        warning_lines = wrap_text(warning_text, config.small_font, rect_width - 80)
    
    total_height = margin_top_bottom * 2 + line_height + len(path_wrapped) * small_line_height + len(warning_lines) * small_line_height + 60
    rect_height = total_height
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2
    
    # Fond
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    # Titre
    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom))
    screen.blit(title_surface, title_rect)
    
    # Chemin
    current_y = rect_y + margin_top_bottom + line_height + 10
    for i, line in enumerate(path_wrapped):
        color = THEME_COLORS["text_selected"] if file_exists else THEME_COLORS["error_text"]
        path_surface = config.small_font.render(line, True, color)
        path_rect = path_surface.get_rect(left=rect_x + 40, top=current_y + i * small_line_height)
        screen.blit(path_surface, path_rect)
    
    # Avertissement si fichier non trouvé
    if warning_lines:
        current_y += len(path_wrapped) * small_line_height + 10
        for i, line in enumerate(warning_lines):
            warning_surface = config.small_font.render(line, True, THEME_COLORS["error_text"])
            warning_rect = warning_surface.get_rect(left=rect_x + 40, top=current_y + i * small_line_height)
            screen.blit(warning_surface, warning_rect)
    
    # Bouton OK
    button_height = int(config.screen_height * 0.0463)
    button_width = 120
    draw_stylized_button(screen, _("button_OK"), rect_x + (rect_width - button_width) // 2, rect_y + rect_height - button_height - 20, button_width, button_height, selected=True)


def draw_history_error_details(screen):
    """Affiche les détails de l'erreur du téléchargement."""
    screen.blit(OVERLAY, (0, 0))
    
    if not config.history or config.current_history_item >= len(config.history):
        return
    
    entry = config.history[config.current_history_item]
    error_message = entry.get("message", _("history_no_error_message"))
    
    title = _("history_error_details_title")
    wrapped_error = wrap_text(error_message, config.small_font, config.screen_width - 120)
    
    line_height = config.font.get_height() + 10
    small_line_height = config.small_font.get_height() + 5
    text_height = len(wrapped_error) * small_line_height
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 30
    rect_height = text_height + button_height + line_height + 3 * margin_top_bottom
    max_text_width = max([config.small_font.size(line)[0] for line in wrapped_error], default=300)
    rect_width = min(max_text_width + 150, config.screen_width - 100)
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2
    
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    # Titre
    title_surface = config.font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom))
    screen.blit(title_surface, title_rect)
    
    # Message d'erreur
    for i, line in enumerate(wrapped_error):
        text = config.small_font.render(line, True, THEME_COLORS["text_selected"])
        text_rect = text.get_rect(left=rect_x + 40, top=rect_y + margin_top_bottom + line_height + 10 + i * small_line_height)
        screen.blit(text, text_rect)
    
    button_width = 120
    draw_stylized_button(screen, _("button_OK"), rect_x + (rect_width - button_width) // 2, rect_y + rect_height - button_height - 20, button_width, button_height, selected=True)


def draw_history_confirm_delete(screen):
    """Affiche la confirmation de suppression d'un jeu."""
    screen.blit(OVERLAY, (0, 0))
    
    message = _("history_confirm_delete")
    wrapped_message = wrap_text(message, config.font, config.screen_width - 80)
    line_height = config.font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 150
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2
    
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    for i, line in enumerate(wrapped_message):
        text = config.font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)
    
    button_width = min(160, (rect_width - 60) // 2)
    sel = getattr(config, 'history_delete_confirm_selection', 0)
    draw_stylized_button(screen, _("button_yes"), rect_x + rect_width // 2 - button_width - 10, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=sel == 1)
    draw_stylized_button(screen, _("button_no"), rect_x + rect_width // 2 + 10, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=sel == 0)


def draw_history_extract_archive(screen):
    """Affiche la confirmation d'extraction forcée d'archive."""
    screen.blit(OVERLAY, (0, 0))
    
    if not config.history or config.current_history_item >= len(config.history):
        return
    
    entry = config.history[config.current_history_item]
    game_name = entry.get("game_name", "Unknown")
    
    prompt = _("history_extract_archive_confirm") if _ else "Force extract archive"
    message = f"{prompt}: {game_name}?"
    wrapped_message = wrap_text(message, config.font, config.screen_width - 80)
    line_height = config.font.get_height() + 5
    text_height = len(wrapped_message) * line_height
    button_height = int(config.screen_height * 0.0463)
    margin_top_bottom = 20
    rect_height = text_height + button_height + 2 * margin_top_bottom
    max_text_width = max([config.font.size(line)[0] for line in wrapped_message], default=300)
    rect_width = max_text_width + 150
    rect_x = (config.screen_width - rect_width) // 2
    rect_y = (config.screen_height - rect_height) // 2
    
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    for i, line in enumerate(wrapped_message):
        text = config.font.render(line, True, THEME_COLORS["text"])
        text_rect = text.get_rect(center=(config.screen_width // 2, rect_y + margin_top_bottom + i * line_height + line_height // 2))
        screen.blit(text, text_rect)
    
    button_width = 120
    draw_stylized_button(screen, _("button_OK"), rect_x + (rect_width - button_width) // 2, rect_y + text_height + margin_top_bottom, button_width, button_height, selected=True)


def draw_text_file_viewer(screen):
    """Affiche le contenu d'un fichier texte avec défilement."""
    screen.blit(OVERLAY, (0, 0))
    
    # Récupérer les données du fichier texte
    content = getattr(config, 'text_file_content', '')
    filename = getattr(config, 'text_file_name', 'Unknown')
    scroll_offset = getattr(config, 'text_file_scroll_offset', 0)
    viewer_mode = getattr(config, 'text_file_mode', '')
    
    # Dimensions
    margin = 40
    header_height = 60
    controls_y = config.screen_height - int(config.screen_height * 0.037)
    bottom_margin = 10
    
    rect_width = config.screen_width - 2 * margin
    rect_height = controls_y - 2 * margin - bottom_margin
    rect_x = margin
    rect_y = margin
    
    content_area_y = rect_y + header_height
    content_area_height = rect_height - header_height - 20
    
    # Fond principal
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    # Titre/nom du fichier
    title_text = f"{filename}"
    title_surface = config.font.render(title_text, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, rect_y + 30))
    screen.blit(title_surface, title_rect)
    
    # Séparateur
    pygame.draw.line(screen, THEME_COLORS["border"], (rect_x + 20, content_area_y - 10), (rect_x + rect_width - 20, content_area_y - 10), 2)
    
    # Contenu du fichier
    if content:
        # Diviser le contenu en lignes et appliquer le word wrap
        original_lines = content.split('\n')
        wrapped_lines = []
        max_width = rect_width - 60
        
        # Appliquer wrap_text à chaque ligne originale
        for original_line in original_lines:
            if original_line.strip():  # Si la ligne n'est pas vide
                wrapped = wrap_text(original_line, config.small_font, max_width)
                wrapped_lines.extend(wrapped)
            else:  # Ligne vide
                wrapped_lines.append('')
        
        line_height = config.small_font.get_height() + 2
        
        # Calculer le nombre de lignes visibles
        visible_lines = int(content_area_height / line_height)
        
        # Appliquer le scroll
        start_line = scroll_offset
        end_line = min(start_line + visible_lines, len(wrapped_lines))
        
        # Afficher les lignes visibles
        for i, line_index in enumerate(range(start_line, end_line)):
            if line_index < len(wrapped_lines):
                line = wrapped_lines[line_index]
                line_surface = config.small_font.render(line, True, THEME_COLORS["text"])
                line_rect = line_surface.get_rect(left=rect_x + 30, top=content_area_y + i * line_height)
                screen.blit(line_surface, line_rect)
        
        # Scrollbar si nécessaire
        if len(wrapped_lines) > visible_lines:
            scrollbar_height = int((visible_lines / len(wrapped_lines)) * content_area_height)
            scrollbar_y = content_area_y + int((scroll_offset / len(wrapped_lines)) * content_area_height)
            scrollbar_x = rect_x + rect_width - 15
            
            # Fond de la scrollbar
            pygame.draw.rect(screen, THEME_COLORS["border"], (scrollbar_x, content_area_y, 8, content_area_height), border_radius=4)
            # Barre de défilement
            pygame.draw.rect(screen, THEME_COLORS["button_hover"], (scrollbar_x, scrollbar_y, 8, scrollbar_height), border_radius=4)
        
        # Indicateur de position
        position_text = f"{scroll_offset + 1}-{end_line}/{len(wrapped_lines)}"
        position_surface = config.small_font.render(position_text, True, THEME_COLORS["title_text"])
        position_rect = position_surface.get_rect(right=rect_x + rect_width - 30, bottom=rect_y + rect_height - 10)
        screen.blit(position_surface, position_rect)

        if viewer_mode == 'ota_update':
            hint_surface = config.small_font.render("Confirm: Update   Cancel: Skip", True, THEME_COLORS["text_selected"])
            hint_rect = hint_surface.get_rect(left=rect_x + 30, bottom=rect_y + rect_height - 10)
            screen.blit(hint_surface, hint_rect)
    else:
        # Aucun contenu
        no_content_text = "Empty file"
        no_content_surface = config.font.render(no_content_text, True, THEME_COLORS["title_text"])
        no_content_rect = no_content_surface.get_rect(center=(config.screen_width // 2, content_area_y + content_area_height // 2))
        screen.blit(no_content_surface, no_content_rect)


def draw_game_info_screen(screen):
    screen.blit(OVERLAY, (0, 0))
    
    # Dimensions de l'écran avec marge pour les contrôles en bas
    margin = 40
    # Calcul exact de la position des contrôles (même formule que draw_controls)
    controls_y = config.screen_height - int(config.screen_height * 0.037)
    bottom_margin = 10
    
    rect_width = config.screen_width - 2 * margin
    rect_height = controls_y - 2 * margin - bottom_margin
    rect_x = margin
    rect_y = margin
    
    # Fond principal
    pygame.draw.rect(screen, THEME_COLORS["button_idle"], (rect_x, rect_y, rect_width, rect_height), border_radius=12)
    pygame.draw.rect(screen, THEME_COLORS["border"], (rect_x, rect_y, rect_width, rect_height), 2, border_radius=12)
    
    # Titre (réduit si le nom du jeu est long)
    title_text = _("game_info_title").format(config.game_info_game_name)
    max_title_width = rect_width - 40
    title_font, title_display = fit_font(title_text, 48, max_title_width)
    title_surface = title_font.render(title_display, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, rect_y + 40))
    screen.blit(title_surface, title_rect)
    
    # Sous-titre avec plateforme
    subtitle_text = _("game_info_source").format(config.game_info_platform_name)
    subtitle_font, subtitle_display = fit_font(subtitle_text, 36, rect_width - 40)
    subtitle_surface = subtitle_font.render(subtitle_display, True, THEME_COLORS["title_text"])
    subtitle_rect = subtitle_surface.get_rect(center=(config.screen_width // 2, rect_y + 80))
    screen.blit(subtitle_surface, subtitle_rect)
    
    # Zone de contenu (après titre et sous-titre)
    content_y = rect_y + 120
    content_height = rect_height - 140  # Ajusté pour ne pas inclure les marges du bas
    
    # Si chargement en cours
    if config.game_info_loading:
        loading_text = _("game_info_loading")
        loading_surface = config.font.render(loading_text, True, THEME_COLORS["text"])
        loading_rect = loading_surface.get_rect(center=(config.screen_width // 2, config.screen_height // 2))
        screen.blit(loading_surface, loading_rect)
    
    else:
        if config.game_info_error_message:
            error_lines = wrap_text(config.game_info_error_message, config.small_font, rect_width - 80)
            line_height = config.small_font.get_height() + 5
            max_error_lines = max(1, min(len(error_lines), 3))
            for index, line in enumerate(error_lines[:max_error_lines]):
                error_surface = config.small_font.render(line, True, THEME_COLORS["error_text"])
                error_rect = error_surface.get_rect(
                    center=(config.screen_width // 2, content_y + line_height // 2 + index * line_height)
                )
                screen.blit(error_surface, error_rect)
            used_height = max_error_lines * line_height + 8
            content_y += used_height
            content_height = max(1, content_height - used_height)

        # Division en deux colonnes: image à gauche, métadonnées à droite
        left_width = int(rect_width * 0.4)
        right_width = rect_width - left_width - 20
        left_x = rect_x + 20
        right_x = left_x + left_width + 20
        
        # ScreenScraper cover and screenshot previews.
        slot_gap = 12
        slot_height = max(1, (content_height - slot_gap) // 2)
        for index, (image, label_key) in enumerate((
            (config.game_info_cover_surface, "game_info_cover"),
            (config.game_info_screenshot_surface, "game_info_screenshot"),
        )):
            slot_y = content_y + index * (slot_height + slot_gap)
            slot_rect = pygame.Rect(left_x, slot_y, left_width, slot_height)
            pygame.draw.rect(screen, THEME_COLORS["fond_image"], slot_rect, border_radius=8)
            pygame.draw.rect(screen, THEME_COLORS["border"], slot_rect, 1, border_radius=8)
            label = config.small_font.render(_(label_key), True, THEME_COLORS["title_text"])
            screen.blit(label, label.get_rect(midtop=(slot_rect.centerx, slot_rect.top + 4)))
            if image:
                max_width = max(1, slot_rect.width - 16)
                max_height = max(1, slot_rect.height - label.get_height() - 16)
                image_width, image_height = image.get_size()
                scale = min(max_width / image_width, max_height / image_height, 1.0)
                scaled = pygame.transform.smoothscale(
                    image,
                    (max(1, int(image_width * scale)), max(1, int(image_height * scale))),
                )
                screen.blit(scaled, scaled.get_rect(center=(slot_rect.centerx, slot_rect.centery + label.get_height() // 2)))
            else:
                missing = config.small_font.render(_("game_info_no_image"), True, THEME_COLORS["title_text"])
                screen.blit(missing, missing.get_rect(center=(slot_rect.centerx, slot_rect.centery + label.get_height() // 2)))

        summary_label = config.font.render(_("game_info_summary"), True, THEME_COLORS["neon"])
        screen.blit(summary_label, (right_x, content_y))
        summary = config.game_info_summary or _("game_info_no_summary")
        line_height = config.small_font.get_height() + 5
        summary_lines = wrap_text(summary, config.small_font, max(1, right_width - 20))
        max_lines = max(1, (content_height - summary_label.get_height() - 12) // line_height)
        for index, line in enumerate(summary_lines[:max_lines]):
            text = config.small_font.render(line, True, THEME_COLORS["text"])
            screen.blit(text, (right_x, content_y + summary_label.get_height() + 12 + index * line_height))
        if len(summary_lines) > max_lines:
            more = config.small_font.render("...", True, THEME_COLORS["title_text"])
            screen.blit(more, (right_x, content_y + summary_label.get_height() + 12 + max_lines * line_height))


def draw_filter_menu_choice(screen):
    """Affiche le menu filtre unifie."""
    screen.blit(OVERLAY, (0, 0))
    
    # Titre
    title = _("filter_menu_title")
    title_surface = config.title_font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, max(36, title_surface.get_height() // 2 + 18)))
    screen.blit(title_surface, title_rect)
    
    # Options
    entries = getattr(config, 'filter_menu_entries', []) or []
    options = [entry.get('label', '') for entry in entries]
    
    # Calculer hauteur dynamique basée sur la taille de police
    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    layout = _calc_centered_button_menu_layout(len(options), title_rect.bottom, font_height)
    button_height = layout['button_height']
    button_spacing = layout['button_spacing']
    
    # Calculer largeur maximale nécessaire pour le texte
    max_text_width = 0
    for option in options:
        text_surface = config.font.render(option, True, THEME_COLORS["text"])
        if text_surface.get_width() > max_text_width:
            max_text_width = text_surface.get_width()
    
    # Largeur du bouton basée sur le texte le plus long + marges
    button_width = min(int(config.screen_width * 0.84), max(int(config.screen_width * 0.52), max_text_width + 60))
    menu_y = layout['start_y']

    # Les options défilent dans la zone au-dessus du footer quand elles ne tiennent pas
    row_pitch = button_height + button_spacing
    viewport_bottom = config.screen_height - 52
    viewport_height = viewport_bottom - menu_y
    content_height = len(options) * row_pitch - button_spacing
    max_scroll = max(0, content_height - viewport_height)
    selected_top = config.selected_filter_choice * row_pitch
    selected_bottom = selected_top + button_height
    scroll_offset = max(0, min(getattr(config, 'filter_menu_scroll', 0), max_scroll))
    if selected_top < scroll_offset:
        scroll_offset = selected_top
    elif selected_bottom > scroll_offset + viewport_height:
        scroll_offset = min(max_scroll, selected_bottom - viewport_height)
    config.filter_menu_scroll = scroll_offset

    previous_clip = screen.get_clip()
    screen.set_clip(pygame.Rect(0, menu_y, config.screen_width, viewport_height))

    for i, option in enumerate(options):
        y = menu_y + i * row_pitch - scroll_offset
        x = (config.screen_width - button_width) // 2
        
        # Couleur selon sélection
        if i == config.selected_filter_choice:
            color = THEME_COLORS["button_selected"]
            border_color = THEME_COLORS["border_selected"]
        else:
            color = THEME_COLORS["button_idle"]
            border_color = THEME_COLORS["border"]
        
        # Dessiner bouton
        pygame.draw.rect(screen, color, (x, y, button_width, button_height), border_radius=12)
        pygame.draw.rect(screen, border_color, (x, y, button_width, button_height), 3, border_radius=12)
        
        # Texte avec gestion du dépassement (police réduite puis troncature)
        available_width = button_width - 40  # Marge de 20px de chaque côté
        option_font, display_option = fit_font(option, 36, available_width)
        text_surface = option_font.render(display_option, True, THEME_COLORS["text"])
        
        text_rect = text_surface.get_rect(center=(config.screen_width // 2, y + button_height // 2))
        screen.blit(text_surface, text_rect)

    screen.set_clip(previous_clip)

    if max_scroll > 0:
        indicator_color = THEME_COLORS["title_text"]
        if scroll_offset > 0:
            up_surface = config.small_font.render("^", True, indicator_color)
            screen.blit(up_surface, up_surface.get_rect(center=(config.screen_width - 18, menu_y + 10)))
        if scroll_offset < max_scroll:
            down_surface = config.small_font.render("v", True, indicator_color)
            screen.blit(down_surface, down_surface.get_rect(center=(config.screen_width - 18, viewport_bottom - 10)))


def draw_global_sort_menu(screen):
    screen.blit(OVERLAY, (0, 0))

    title = _("web_sort") if _ else "Trier"
    title_surface = config.title_font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, max(36, title_surface.get_height() // 2 + 18)))
    screen.blit(title_surface, title_rect)

    options = [
        _("web_sort_name_asc") if _ else "A-Z (Nom)",
        _("web_sort_name_desc") if _ else "Z-A (Nom)",
        _("web_sort_size_asc") if _ else "Taille -+ (Petit d'abord)",
        _("web_sort_size_desc") if _ else "Taille +- (Grand d'abord)",
        _("web_sort_date_asc") if _ else "Date -+ (Plus ancien d'abord)",
        _("web_sort_date_desc") if _ else "Date +- (Plus récent d'abord)",
        _("menu_back") if _ else "Retour",
    ]

    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    layout = _calc_centered_button_menu_layout(len(options), title_rect.bottom, font_height)
    button_height = layout['button_height']
    button_spacing = layout['button_spacing']
    max_text_width = 0
    for option in options:
        text_surface = config.font.render(option, True, THEME_COLORS["text"])
        max_text_width = max(max_text_width, text_surface.get_width())
    button_width = min(int(config.screen_width * 0.86), max(int(config.screen_width * 0.56), max_text_width + 60))
    menu_y = layout['start_y']

    # Les options défilent dans la zone au-dessus du footer quand elles ne tiennent pas
    row_pitch = button_height + button_spacing
    viewport_bottom = config.screen_height - 70
    viewport_height = viewport_bottom - menu_y
    content_height = len(options) * row_pitch - button_spacing
    max_scroll = max(0, content_height - viewport_height)
    selected_top = getattr(config, 'global_sort_selected', 0) * row_pitch
    selected_bottom = selected_top + button_height
    scroll_offset = max(0, min(getattr(config, 'global_sort_scroll', 0), max_scroll))
    if selected_top < scroll_offset:
        scroll_offset = selected_top
    elif selected_bottom > scroll_offset + viewport_height:
        scroll_offset = min(max_scroll, selected_bottom - viewport_height)
    config.global_sort_scroll = scroll_offset

    previous_clip = screen.get_clip()
    screen.set_clip(pygame.Rect(0, menu_y, config.screen_width, viewport_height))

    for i, option in enumerate(options):
        y = menu_y + i * row_pitch - scroll_offset
        x = (config.screen_width - button_width) // 2
        if i == getattr(config, 'global_sort_selected', 0):
            color = THEME_COLORS["button_selected"]
            border_color = THEME_COLORS["border_selected"]
        else:
            color = THEME_COLORS["button_idle"]
            border_color = THEME_COLORS["border"]
        pygame.draw.rect(screen, color, (x, y, button_width, button_height), border_radius=12)
        pygame.draw.rect(screen, border_color, (x, y, button_width, button_height), 3, border_radius=12)
        display_option_font, display_option = fit_font(option, 36, button_width - 40)
        text_surface = display_option_font.render(display_option, True, THEME_COLORS["text"])
        text_rect = text_surface.get_rect(center=(config.screen_width // 2, y + button_height // 2))
        screen.blit(text_surface, text_rect)

    screen.set_clip(previous_clip)

    if max_scroll > 0:
        indicator_color = THEME_COLORS["title_text"]
        if scroll_offset > 0:
            up_surface = config.small_font.render("^", True, indicator_color)
            screen.blit(up_surface, up_surface.get_rect(center=(config.screen_width - 18, menu_y + 10)))
        if scroll_offset < max_scroll:
            down_surface = config.small_font.render("v", True, indicator_color)
            screen.blit(down_surface, down_surface.get_rect(center=(config.screen_width - 18, viewport_bottom - 10)))


def draw_filter_advanced(screen):
    """Affiche l'écran de filtrage avancé"""
    
    screen.blit(OVERLAY, (0, 0))
    
    # Initialiser le filtre si nécessaire
    if not hasattr(config, 'game_filter_obj'):
        config.game_filter_obj = GameFilters()
        # Charger depuis settings
        from rgsx_settings import load_game_filters
        filter_dict = load_game_filters()
        if filter_dict:
            config.game_filter_obj.load_from_dict(filter_dict)
    
    # Liste des options (sans les régions pour l'instant)
    options = []
    
    # Section Régions (titre seulement)
    region_title = _("filter_region_title")
    options.append(('header', region_title))
    
    # On va afficher les régions en grille 3x3, donc on ajoute des placeholders
    regions_list = []
    for region in GameFilters.REGIONS:
        region_key = f"filter_region_{region.lower()}"
        region_label = _(region_key)
        filter_state = config.game_filter_obj.region_filters.get(region, 'include')  # Par défaut: include
        
        if filter_state == 'exclude':
            status = f"[X] {_('filter_region_exclude')}"
            color = THEME_COLORS["red"]
        else:  # 'include'
            status = f"[V] {_('filter_region_include')}"
            color = THEME_COLORS["green"]
        
        regions_list.append(('region', region, f"{region_label}: {status}", color))
    
    # Ajouter les régions comme une seule entrée "grid" dans options
    options.append(('region_grid', regions_list))
    
    # Section Autres options
    options.append(('separator', ''))
    options.append(('header', _("filter_other_options")))
    
    hide_text = _("filter_hide_non_release")
    hide_status = "[X]" if config.game_filter_obj.hide_non_release else "[ ]"
    options.append(('toggle', 'hide_non_release', f"{hide_text}: {hide_status}"))
    
    one_rom_text = _("filter_one_rom_per_game")
    one_rom_status = "[X]" if config.game_filter_obj.one_rom_per_game else "[ ]"
    # Afficher les 3 premières régions de priorité
    priority_preview = " → ".join(config.game_filter_obj.region_priority[:3]) + "..."
    options.append(('toggle', 'one_rom_per_game', f"{one_rom_text}: {one_rom_status}"))
    options.append(('button_inline', 'priority_config', f"{_('filter_priority_order')}: {priority_preview}"))
    
    # Boutons d'action (seront affichés séparément en bas)
    buttons = [
        ('apply', _("filter_apply_filters")),
        ('reset', _("filter_reset_filters")),
        ('back', _("filter_back"))
    ]
    
    # Afficher les options (sans les boutons)
    if not hasattr(config, 'selected_filter_option'):
        config.selected_filter_option = 0
    
    # Calculer le nombre total d'items sélectionnables (régions individuelles + autres options + boutons)
    total_items = len(regions_list) + len([opt for opt in options if opt[0] in ['toggle', 'button_inline']]) + len(buttons)
    if config.selected_filter_option >= total_items:
        config.selected_filter_option = total_items - 1
    
    # Adapter la hauteur en fonction de la taille de police
    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    line_height = max(50, font_height + 30)
    item_height = max(45, font_height + 20)
    item_spacing_y = 10

    max_region_width = 0
    for _region_kind, _region_name, region_text, _region_color in regions_list:
        text_surface = config.font.render(region_text, True, THEME_COLORS["text"])
        max_region_width = max(max_region_width, text_surface.get_width() + 30)
    item_spacing_x = 20
    available_grid_width = max(180, config.screen_width - 40)
    items_per_row = min(3, max(1, (available_grid_width + item_spacing_x) // max(1, max_region_width + item_spacing_x)))
    
    # Titre
    title_height = 60
    
    # Hauteur du header régions
    header_height = line_height
    
    # Hauteur de la grille de régions
    num_rows = (len(regions_list) + items_per_row - 1) // items_per_row
    grid_height = num_rows * (item_height + item_spacing_y)
    
    # Hauteur du séparateur
    separator_height = 10
    
    # Hauteur du header autres options
    header2_height = line_height
    
    # Hauteur des autres options (3 options)
    num_other_options = len([opt for opt in options if opt[0] in ['toggle', 'button_inline']])
    other_options_height = num_other_options * (item_height + 10)
    
    # Hauteur des boutons
    sample_text = config.font.render("Sample", True, THEME_COLORS["text"])
    font_height = sample_text.get_height()
    button_height = max(50, font_height + 20)
    buttons_top_margin = 30

    # Titre
    title = _("filter_advanced_title")
    title_surface = config.title_font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, max(38, title_surface.get_height() // 2 + 18)))
    screen.blit(title_surface, title_rect)

    # Zone scrollable sous le titre et au-dessus du footer
    footer_reserved = 82
    viewport_top = title_rect.bottom + 20
    viewport_bottom = max(viewport_top + 40, config.screen_height - footer_reserved)
    viewport_height = max(40, viewport_bottom - viewport_top)

    # Hauteur totale du contenu scrollable
    active_info_height = config.small_font.get_height() + 10 if config.game_filter_obj.is_active() else 0
    grid_bottom_spacing = 10
    total_content_height = (
        header_height +
        grid_height + grid_bottom_spacing +
        separator_height +
        header2_height +
        other_options_height +
        buttons_top_margin +
        button_height +
        active_info_height
    )

    # Calculer quelle zone doit rester visible selon l'élément sélectionné.
    selected_top = 0
    selected_bottom = item_height
    if config.selected_filter_option < len(regions_list):
        selected_row = config.selected_filter_option // items_per_row
        selected_top = header_height + selected_row * (item_height + item_spacing_y)
        selected_bottom = selected_top + item_height
    elif config.selected_filter_option < len(regions_list) + num_other_options:
        option_idx = config.selected_filter_option - len(regions_list)
        options_start_y = header_height + grid_height + grid_bottom_spacing + separator_height + header2_height
        selected_top = options_start_y + option_idx * (item_height + 10)
        selected_bottom = selected_top + item_height
    else:
        button_idx = config.selected_filter_option - (len(regions_list) + num_other_options)
        buttons_y = header_height + grid_height + grid_bottom_spacing + separator_height + header2_height + other_options_height + buttons_top_margin
        selected_top = buttons_y
        selected_bottom = buttons_y + button_height
        if 0 <= button_idx < len(buttons):
            selected_top = buttons_y
            selected_bottom = buttons_y + button_height

    max_scroll = max(0, total_content_height - viewport_height)
    scroll_offset = max(0, min(getattr(config, 'filter_advanced_scroll_offset', 0), max_scroll))
    scroll_padding = 12

    if max_scroll == 0:
        scroll_offset = 0
    else:
        if selected_top - scroll_offset < scroll_padding:
            scroll_offset = max(0, selected_top - scroll_padding)
        elif selected_bottom - scroll_offset > viewport_height - scroll_padding:
            scroll_offset = min(max_scroll, selected_bottom - (viewport_height - scroll_padding))

    config.filter_advanced_scroll_offset = scroll_offset

    content_start_y = viewport_top if total_content_height > viewport_height else viewport_top + (viewport_height - total_content_height) // 2
    current_y = content_start_y - scroll_offset
    
    region_index_start = 0  # Les régions commencent à l'index 0

    previous_clip = screen.get_clip()
    screen.set_clip(pygame.Rect(0, viewport_top, config.screen_width, viewport_height))
    
    for option in options:
        option_type = option[0]
        
        if option_type == 'header':
            # En-tête de section
            text_surface = config.font.render(option[1], True, THEME_COLORS["title_text"])
            text_rect = text_surface.get_rect(center=(config.screen_width // 2, current_y + 20))
            screen.blit(text_surface, text_rect)
            current_y += line_height
        
        elif option_type == 'separator':
            current_y += separator_height
        
        elif option_type == 'region_grid':
            # Afficher les régions en grille 3 par ligne
            regions_data = option[1]

            items_per_row = min(3, max(1, (available_grid_width + item_spacing_x) // max(1, max_region_width + item_spacing_x)))
            item_width = (available_grid_width - (items_per_row - 1) * item_spacing_x) // items_per_row
            item_width = max(140, item_width)

            # Recalculer le nombre de lignes selon le layout réellement affiché
            num_rows = (len(regions_data) + items_per_row - 1) // items_per_row

            # Calculer la largeur totale de la grille
            total_grid_width = items_per_row * item_width + (items_per_row - 1) * item_spacing_x
            grid_start_x = (config.screen_width - total_grid_width) // 2
            
            for idx, region_data in enumerate(regions_data):
                row = idx // items_per_row
                col = idx % items_per_row
                
                x = grid_start_x + col * (item_width + item_spacing_x)
                y = current_y + row * (item_height + item_spacing_y)
                
                # Index global de cette région
                global_idx = region_index_start + idx
                
                # Couleur selon sélection
                if global_idx == config.selected_filter_option:
                    bg_color = THEME_COLORS["button_selected"]
                    border_color = THEME_COLORS["border_selected"]
                else:
                    bg_color = THEME_COLORS["button_idle"]
                    border_color = THEME_COLORS["border"]
                
                # Dessiner fond
                pygame.draw.rect(screen, bg_color, (x, y, item_width, item_height), border_radius=8)
                pygame.draw.rect(screen, border_color, (x, y, item_width, item_height), 2, border_radius=8)
                
                # Texte centré
                text_font, text = fit_font(region_data[2], 36, item_width - 20)
                text_color = region_data[3]
                
                text_surface = text_font.render(text, True, text_color)
                text_rect = text_surface.get_rect(center=(x + item_width // 2, y + item_height // 2))
                screen.blit(text_surface, text_rect)
            
            # Calculer la hauteur occupée par la grille
            current_y += num_rows * (item_height + item_spacing_y) + 10
        
        elif option_type in ['toggle', 'button_inline']:
            # Option sélectionnable - largeur adaptée au texte
            text = option[2]
            max_text_width = config.screen_width - 80
            display_font, display_text = fit_font(text, 36, max_text_width)
            text_surface = display_font.render(display_text, True, THEME_COLORS["text"])
            text_width = text_surface.get_width()
            
            # Largeur avec padding
            width = text_width + 40
            x = (config.screen_width - width) // 2  # Centrer
            height = item_height
            
            # Index global de cette option (après les régions)
            global_idx = len(regions_list) + len([opt for opt in options[:options.index(option)] if opt[0] in ['toggle', 'button_inline']])
            
            # Couleur selon sélection
            if global_idx == config.selected_filter_option:
                bg_color = THEME_COLORS["button_selected"]
                border_color = THEME_COLORS["border_selected"]
            else:
                bg_color = THEME_COLORS["button_idle"]
                border_color = THEME_COLORS["border"]
            
            # Dessiner fond
            pygame.draw.rect(screen, bg_color, (x, current_y, width, height), border_radius=8)
            pygame.draw.rect(screen, border_color, (x, current_y, width, height), 2, border_radius=8)
            
            # Texte centré
            text_color = THEME_COLORS["text"]
            text_rect = text_surface.get_rect(center=(x + width // 2, current_y + height // 2))
            screen.blit(text_surface, text_rect)
            
            current_y += height + 10
    
    # Afficher les 3 boutons côte à côte en bas
    current_y += buttons_top_margin
    button_y = current_y
    button_spacing = 20
    
    # Calculer la largeur de chaque bouton en fonction du texte
    button_widths = []
    for button_id, button_text in buttons:
        text_surface = config.font.render(button_text, True, THEME_COLORS["text"])
        button_widths.append(text_surface.get_width() + 40)  # Padding de 40px

    max_buttons_width = config.screen_width - 40
    total_buttons_width = sum(button_widths) + button_spacing * (len(buttons) - 1)
    if total_buttons_width > max_buttons_width:
        button_spacing = 10
        shared_button_width = (max_buttons_width - button_spacing * (len(buttons) - 1)) // len(buttons)
        button_widths = [max(110, shared_button_width) for _ in buttons]
        total_buttons_width = sum(button_widths) + button_spacing * (len(buttons) - 1)

    button_start_x = (config.screen_width - total_buttons_width) // 2
    
    # Calculer l'index de début des boutons (après toutes les régions et autres options)
    button_index_start = len(regions_list) + num_other_options
    
    current_button_x = button_start_x
    for i, (button_id, button_text) in enumerate(buttons):
        button_index = button_index_start + i
        button_width = button_widths[i]
        
        # Couleur selon sélection
        if button_index == config.selected_filter_option:
            bg_color = THEME_COLORS["button_selected"]
            border_color = THEME_COLORS["border_selected"]
        else:
            bg_color = THEME_COLORS["button_idle"]
            border_color = THEME_COLORS["border"]
        
        # Dessiner bouton
        pygame.draw.rect(screen, bg_color, (current_button_x, button_y, button_width, button_height), border_radius=8)
        pygame.draw.rect(screen, border_color, (current_button_x, button_y, button_width, button_height), 2, border_radius=8)
        
        # Texte centré
        display_font, display_text = fit_font(button_text, 36, button_width - 20)
        text_surface = display_font.render(display_text, True, THEME_COLORS["text"])
        text_rect = text_surface.get_rect(center=(current_button_x + button_width // 2, button_y + button_height // 2))
        screen.blit(text_surface, text_rect)
        
        current_button_x += button_width + button_spacing
    
    # Info filtre actif (au-dessus des boutons)
    if config.game_filter_obj.is_active():
        info_text = _("filter_active")
        info_surface = config.small_font.render(info_text, True, THEME_COLORS["green"])
        info_rect = info_surface.get_rect(center=(config.screen_width // 2, button_y - 20))
        screen.blit(info_surface, info_rect)

    screen.set_clip(previous_clip)

    if max_scroll > 0:
        indicator_color = THEME_COLORS["title_text"]
        if scroll_offset > 0:
            up_surface = config.small_font.render("^", True, indicator_color)
            up_rect = up_surface.get_rect(center=(config.screen_width - 18, viewport_top + 10))
            screen.blit(up_surface, up_rect)
        if scroll_offset < max_scroll:
            down_surface = config.small_font.render("v", True, indicator_color)
            down_rect = down_surface.get_rect(center=(config.screen_width - 18, viewport_bottom - 10))
            screen.blit(down_surface, down_rect)


def draw_filter_priority_config(screen):
    """Affiche l'écran de configuration de la priorité des régions pour One ROM per game"""
    
    screen.blit(OVERLAY, (0, 0))
    
    # Titre
    title = _("filter_priority_title")
    title_surface = config.title_font.render(title, True, THEME_COLORS["text"])
    title_rect = title_surface.get_rect(center=(config.screen_width // 2, 40))
    screen.blit(title_surface, title_rect)
    
    # Description
    desc = _("filter_priority_desc")
    desc_surface = config.small_font.render(desc, True, THEME_COLORS["title_text"])
    desc_rect = desc_surface.get_rect(center=(config.screen_width // 2, 85))
    screen.blit(desc_surface, desc_rect)
    
    # Initialiser le filtre si nécessaire
    if not hasattr(config, 'game_filter_obj'):
        from rgsx_settings import load_game_filters
        config.game_filter_obj = GameFilters()
        filter_dict = load_game_filters()
        if filter_dict:
            config.game_filter_obj.load_from_dict(filter_dict)
    
    # Liste des régions avec leur priorité
    start_y = 130
    line_height = 60
    
    if not hasattr(config, 'selected_priority_index'):
        config.selected_priority_index = 0
    
    priority_list = config.game_filter_obj.region_priority.copy()

    # Les régions et le bouton Back défilent dans la zone au-dessus du footer
    button_height = 50
    footer_reserved = 82
    viewport_bottom = config.screen_height - footer_reserved
    viewport_height = viewport_bottom - start_y
    content_height = len(priority_list) * line_height + button_height
    max_scroll = max(0, content_height - viewport_height)
    selected_top = min(config.selected_priority_index, len(priority_list)) * line_height
    selected_bottom = selected_top + button_height
    scroll_offset = max(0, min(getattr(config, 'priority_scroll_offset', 0), max_scroll))
    if selected_top < scroll_offset:
        scroll_offset = selected_top
    elif selected_bottom > scroll_offset + viewport_height:
        scroll_offset = min(max_scroll, selected_bottom - viewport_height)
    config.priority_scroll_offset = scroll_offset

    previous_clip = screen.get_clip()
    screen.set_clip(pygame.Rect(0, start_y, config.screen_width, viewport_height))

    # Afficher chaque région avec sa position
    for i, region in enumerate(priority_list):
        y = start_y + i * line_height - scroll_offset
        x = 120
        width = config.screen_width - 240
        height = 50
        
        # Couleur selon sélection
        if i == config.selected_priority_index:
            bg_color = THEME_COLORS["button_selected"]
            border_color = THEME_COLORS["border_selected"]
        else:
            bg_color = THEME_COLORS["button_idle"]
            border_color = THEME_COLORS["border"]
        
        # Dessiner fond
        pygame.draw.rect(screen, bg_color, (x, y, width, height), border_radius=8)
        pygame.draw.rect(screen, border_color, (x, y, width, height), 2, border_radius=8)
        
        # Numéro de priorité
        priority_text = f"#{i+1}"
        priority_surface = config.font.render(priority_text, True, THEME_COLORS["text"])
        screen.blit(priority_surface, (x + 15, y + (height - priority_surface.get_height()) // 2))
        
        # Nom de la région (traduit si possible)
        region_key = f"filter_region_{region.lower()}"
        region_label = _(region_key)
        region_surface = config.font.render(region_label, True, THEME_COLORS["text"])
        screen.blit(region_surface, (x + 80, y + (height - region_surface.get_height()) // 2))
        
        # Flèches pour réorganiser (si sélectionné)
        if i == config.selected_priority_index:
            arrows_text = "← →"
            arrows_surface = config.font.render(arrows_text, True, THEME_COLORS["green"])
            screen.blit(arrows_surface, (x + width - 50, y + (height - arrows_surface.get_height()) // 2))
    
    # Bouton Back à la suite de la liste
    button_width = 300
    button_x = (config.screen_width - button_width) // 2
    button_y = start_y + len(priority_list) * line_height - scroll_offset
    
    # Bouton Back
    is_button_selected = config.selected_priority_index >= len(priority_list)
    bg_color = THEME_COLORS["button_selected"] if is_button_selected else THEME_COLORS["button_idle"]
    border_color = THEME_COLORS["border_selected"] if is_button_selected else THEME_COLORS["border"]
    
    pygame.draw.rect(screen, bg_color, (button_x, button_y, button_width, button_height), border_radius=8)
    pygame.draw.rect(screen, border_color, (button_x, button_y, button_width, button_height), 2, border_radius=8)
    
    back_text = _("filter_back")
    text_surface = config.font.render(back_text, True, THEME_COLORS["text"])
    text_rect = text_surface.get_rect(center=(button_x + button_width // 2, button_y + button_height // 2))
    screen.blit(text_surface, text_rect)

    screen.set_clip(previous_clip)

    if max_scroll > 0:
        indicator_color = THEME_COLORS["title_text"]
        if scroll_offset > 0:
            up_surface = config.small_font.render("^", True, indicator_color)
            screen.blit(up_surface, up_surface.get_rect(center=(config.screen_width - 18, start_y + 10)))
        if scroll_offset < max_scroll:
            down_surface = config.small_font.render("v", True, indicator_color)
            screen.blit(down_surface, down_surface.get_rect(center=(config.screen_width - 18, viewport_bottom - 10)))

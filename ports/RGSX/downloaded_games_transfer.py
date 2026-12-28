"""Export and import the locally recorded downloaded-game list."""

from __future__ import annotations

import json
import os
import tempfile
from typing import Any

import config
import database
from history import normalize_downloaded_game_name

EXPORT_FORMAT = "rgsx-downloaded-games"
EXPORT_VERSION = 1
COMPLETED_STATUSES = {"Download_OK", "Completed"}


def export_downloaded_games(
    output_path: str | os.PathLike[str] | None = None,
    db_path: str | os.PathLike[str] | None = None,
) -> int:
    """Write downloaded games to a portable JSON file and return the entry count."""
    database_path = db_path or config.DB_PATH
    downloaded = database.load_downloaded_games(database_path)
    history = database.load_history(database_path)

    original_names: dict[tuple[str, str], str] = {}
    for entry in history:
        if not isinstance(entry, dict) or entry.get("status") not in COMPLETED_STATUSES:
            continue
        platform = str(entry.get("platform") or "").strip()
        game_name = str(entry.get("game_name") or "").strip()
        normalized_name = normalize_downloaded_game_name(game_name)
        if platform and normalized_name and game_name:
            original_names[(platform, normalized_name)] = game_name

    catalog_names: dict[tuple[str, str], dict[str, str]] = {}
    for platform in downloaded:
        for row in database.list_games(str(platform), database_path):
            game_name = str(row.get("name") or "").strip()
            normalized_name = normalize_downloaded_game_name(game_name)
            if not normalized_name or not game_name:
                continue
            names = catalog_names.setdefault((str(platform), normalized_name), {})
            names.setdefault(game_name.casefold(), game_name)

    games: list[dict[str, str]] = []
    for platform, platform_games in downloaded.items():
        if not isinstance(platform_games, dict):
            continue
        for game_name in platform_games:
            normalized_name = normalize_downloaded_game_name(game_name)
            if not normalized_name:
                continue
            catalog_matches = catalog_names.get((str(platform), normalized_name), {})
            exported_name = original_names.get((str(platform), normalized_name))
            if not exported_name and len(catalog_matches) == 1:
                exported_name = next(iter(catalog_matches.values()))
            games.append({
                "platform": str(platform),
                "game_name": exported_name or str(game_name),
            })
    games.sort(key=lambda game: (game["platform"].casefold(), game["game_name"].casefold()))

    target_path = os.path.abspath(os.fspath(output_path or config.DOWNLOADED_GAMES_EXPORT_PATH))
    target_directory = os.path.dirname(target_path)
    os.makedirs(target_directory, exist_ok=True)
    payload = {
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "games": games,
    }

    temporary_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            dir=target_directory,
            delete=False,
        ) as export_file:
            temporary_path = export_file.name
            json.dump(payload, export_file, ensure_ascii=False, indent=2)
            export_file.write("\n")
        os.replace(temporary_path, target_path)
    finally:
        if temporary_path and os.path.exists(temporary_path):
            os.remove(temporary_path)
    return len(games)


def load_exported_downloaded_games(
    input_path: str | os.PathLike[str] | None = None,
) -> list[tuple[str, str]]:
    """Load and validate an export file, returning unique (platform, game) pairs."""
    source_path = os.path.abspath(os.fspath(input_path or config.DOWNLOADED_GAMES_EXPORT_PATH))
    with open(source_path, "r", encoding="utf-8") as export_file:
        payload: Any = json.load(export_file)

    if not isinstance(payload, dict) or payload.get("format") != EXPORT_FORMAT:
        raise ValueError("This is not an RGSX downloaded-games export.")
    if type(payload.get("version")) is not int or payload["version"] != EXPORT_VERSION:
        raise ValueError("Unsupported downloaded-games export version.")
    raw_games = payload.get("games")
    if not isinstance(raw_games, list):
        raise ValueError("The downloaded-games export has no valid games list.")

    games: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for index, entry in enumerate(raw_games, start=1):
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid game entry at position {index}.")
        platform = entry.get("platform")
        game_name = entry.get("game_name")
        if not isinstance(platform, str) or not isinstance(game_name, str):
            raise ValueError(f"Invalid platform or game name at position {index}.")
        platform = platform.strip()
        game_name = game_name.strip()
        if not platform or not game_name:
            raise ValueError(f"Empty platform or game name at position {index}.")
        key = (platform.casefold(), game_name.casefold())
        if key not in seen:
            games.append((platform, game_name))
            seen.add(key)
    return games

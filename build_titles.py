import argparse
import gzip
import io
import json
import os
import shutil
import tempfile
import time
from contextlib import contextmanager

import requests
from loguru import logger

IMDB_BASICS_URL = "https://datasets.imdbws.com/title.basics.tsv.gz"
IMDB_RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
IMDB_CREW_URL = "https://datasets.imdbws.com/title.crew.tsv.gz"
IMDB_PRINCIPALS_URL = "https://datasets.imdbws.com/title.principals.tsv.gz"
IMDB_NAMES_URL = "https://datasets.imdbws.com/name.basics.tsv.gz"

ALLOWED_TITLE_TYPES = {"movie", "tvMovie"}
ALLOWED_CAST_CATEGORIES = {"actor", "actress"}
DEFAULT_LIMIT = 50_000
DEFAULT_MIN_VOTES = 500
DEFAULT_SHARD_COUNT = 64
DEFAULT_MAX_CAST = 10
DEFAULT_MAX_DIRECTORS = 5
DEFAULT_META_DIR = "movie_meta"

GENRE_CANONICAL_MAP = {
    "sci-fi": "Science Fiction",
    "musical": "Music",
}

STANDARD_MOVIE_GENRES = frozenset(
    {
        "action",
        "adventure",
        "animation",
        "biography",
        "comedy",
        "crime",
        "documentary",
        "drama",
        "family",
        "fantasy",
        "film-noir",
        "history",
        "horror",
        "music",
        "musical",
        "mystery",
        "romance",
        "sci-fi",
        "science fiction",
        "sport",
        "tv movie",
        "thriller",
        "war",
        "western",
    }
)

_AUTO = object()


def shard_index_for_id(movie_id: str, shard_count: int = DEFAULT_SHARD_COUNT) -> int:
    """Return deterministic shard index matching app.js shardIndexForId()."""
    h = 0
    for ch in movie_id:
        h = (h * 31 + ord(ch)) & 0x7FFFFFFF
    return h % shard_count


def normalize_genre_name(genre: str) -> str:
    """Normalize genre label and map IMDb aliases to canonical Letterboxd names."""
    if not isinstance(genre, str):
        return ""
    cleaned = " ".join(genre.strip().split())
    if not cleaned or cleaned == r"\N":
        return ""
    return GENRE_CANONICAL_MAP.get(cleaned.casefold(), cleaned)


def _normalize_genres(raw_genres, *, filter_themes: bool = False) -> list[str]:
    if isinstance(raw_genres, str):
        parts = raw_genres.split(",")
    elif isinstance(raw_genres, list):
        parts = raw_genres
    else:
        return []

    items: list[str] = []
    seen: set[str] = set()
    for part in parts:
        norm = normalize_genre_name(part)
        if not norm:
            continue
        key = norm.casefold()
        if filter_themes and key not in STANDARD_MOVIE_GENRES:
            continue
        if key not in seen:
            seen.add(key)
            items.append(norm)
    return items


def _normalize_people(raw_people, limit: int) -> list[str]:
    if not isinstance(raw_people, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for person in raw_people:
        if not isinstance(person, str):
            continue
        cleaned = " ".join(person.strip().split())
        if not cleaned or cleaned == r"\N":
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
        if len(result) >= limit:
            break
    return result


def parse_year(raw) -> int | None:
    """Parse a valid release year integer or return None."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if 1850 <= raw <= 2100 else None
    text = str(raw).strip()
    if text.isdigit():
        val = int(text)
        return val if 1850 <= val <= 2100 else None
    return None


def parse_runtime(raw) -> int | None:
    """Parse a positive runtime integer in minutes or return None."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    text = str(raw).strip()
    if text.isdigit():
        val = int(text)
        return val if val > 0 else None
    return None


@contextmanager
def _open_tsv_gz(source: str, timeout: int = 120):
    """Yield a text iterator over a local or remote gzipped TSV file."""
    if source.startswith(("http://", "https://")):
        with requests.get(source, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            with gzip.GzipFile(fileobj=resp.raw) as gz:
                with io.TextIOWrapper(gz, encoding="utf-8", errors="replace") as text:
                    yield text
    else:
        with gzip.open(source, mode="rt", encoding="utf-8", errors="replace") as text:
            yield text


def load_votes(
    ratings_source: str, min_votes: int = DEFAULT_MIN_VOTES
) -> dict[str, int]:
    """Load IMDb title IDs and vote counts meeting min_votes."""
    votes_by_id: dict[str, int] = {}
    with _open_tsv_gz(ratings_source) as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Empty ratings dataset: {ratings_source}")
        cols = header.rstrip("\r\n").split("\t")
        id_idx = cols.index("tconst")
        votes_idx = cols.index("numVotes")

        for line in stream:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) <= max(id_idx, votes_idx):
                continue
            try:
                votes = int(parts[votes_idx])
            except ValueError:
                continue
            if votes >= min_votes:
                votes_by_id[parts[id_idx]] = votes

    logger.info(
        f"Loaded {len(votes_by_id)} titles with >= {min_votes} votes from {ratings_source}."
    )
    return votes_by_id


def extract_imdb_movies(
    basics_source: str,
    votes_by_id: dict[str, int],
    limit: int = DEFAULT_LIMIT,
) -> list[dict]:
    """Extract top movie metadata sorted by IMDb vote count, preserving remakes by (title, year)."""
    candidates: list[tuple[int, str, int, dict]] = []
    with _open_tsv_gz(basics_source) as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Empty basics dataset: {basics_source}")
        cols = header.rstrip("\r\n").split("\t")
        id_idx = cols.index("tconst")
        type_idx = cols.index("titleType")
        title_idx = cols.index("primaryTitle")
        adult_idx = cols.index("isAdult")
        year_idx = cols.index("startYear") if "startYear" in cols else None
        runtime_idx = cols.index("runtimeMinutes") if "runtimeMinutes" in cols else None
        genres_idx = cols.index("genres") if "genres" in cols else None
        max_required_idx = max(id_idx, type_idx, title_idx, adult_idx)

        for line in stream:
            if id_idx == 0:
                tab = line.find("\t")
                if tab == -1 or line[:tab] not in votes_by_id:
                    continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) <= max_required_idx:
                continue
            tconst = parts[id_idx]
            votes = votes_by_id.get(tconst)
            if votes is None:
                continue
            if parts[type_idx] not in ALLOWED_TITLE_TYPES:
                continue
            if parts[adult_idx] != "0":
                continue
            title = parts[title_idx].strip()
            if not title or title == r"\N":
                continue

            year = (
                parse_year(parts[year_idx])
                if year_idx is not None and year_idx < len(parts)
                else None
            )
            runtime = (
                parse_runtime(parts[runtime_idx])
                if runtime_idx is not None and runtime_idx < len(parts)
                else None
            )
            genres = (
                _normalize_genres(parts[genres_idx])
                if genres_idx is not None and genres_idx < len(parts)
                else []
            )

            movie = {
                "id": tconst,
                "title": title,
                "year": year,
                "runtime": runtime,
                "genres": genres,
                "directors": [],
                "cast": [],
            }
            candidates.append((-votes, title.casefold(), -(year or 0), movie))

    candidates.sort(key=lambda item: (item[0], item[1], item[2]))

    seen: set[tuple[str, int | None]] = set()
    movies: list[dict] = []
    for _, title_key, _, movie in candidates:
        dedupe_key = (title_key, movie["year"])
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        movies.append(movie)
        if len(movies) >= limit:
            break

    logger.info(f"Extracted {len(movies)} unique movies from {basics_source}.")
    return movies


def extract_imdb_titles(
    basics_source: str,
    votes_by_id: dict[str, int],
    limit: int = DEFAULT_LIMIT,
) -> list[str]:
    """Extract top deduplicated movie primary titles sorted by IMDb vote count."""
    return [
        m["title"] for m in extract_imdb_movies(basics_source, votes_by_id, limit=limit)
    ]


def load_imdb_directors(
    crew_source: str,
    selected_ids: set[str],
    max_directors: int = DEFAULT_MAX_DIRECTORS,
) -> dict[str, list[str]]:
    """Load director nconst IDs for selected titles from title.crew.tsv.gz."""
    if not selected_ids:
        return {}
    directors_by_title: dict[str, list[str]] = {}
    with _open_tsv_gz(crew_source) as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Empty crew dataset: {crew_source}")
        cols = header.rstrip("\r\n").split("\t")
        id_idx = cols.index("tconst")
        directors_idx = cols.index("directors")
        max_idx = max(id_idx, directors_idx)

        for line in stream:
            if id_idx == 0:
                tab = line.find("\t")
                if tab == -1 or line[:tab] not in selected_ids:
                    continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) <= max_idx:
                continue
            tconst = parts[id_idx]
            if tconst not in selected_ids:
                continue
            raw = parts[directors_idx].strip()
            if not raw or raw == r"\N":
                continue
            nconsts: list[str] = []
            seen: set[str] = set()
            for token in raw.split(","):
                nconst = token.strip()
                if not nconst or nconst == r"\N" or nconst in seen:
                    continue
                seen.add(nconst)
                nconsts.append(nconst)
                if len(nconsts) >= max_directors:
                    break
            if nconsts:
                directors_by_title[tconst] = nconsts

    logger.info(
        f"Loaded directors for {len(directors_by_title)} titles from {crew_source}."
    )
    return directors_by_title


def load_imdb_cast(
    principals_source: str,
    selected_ids: set[str],
    max_cast: int = DEFAULT_MAX_CAST,
) -> dict[str, list[str]]:
    """Load top billed actor/actress nconst IDs for selected titles from title.principals.tsv.gz."""
    if not selected_ids:
        return {}
    raw_by_title: dict[str, list[tuple[int, str]]] = {}
    with _open_tsv_gz(principals_source) as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Empty principals dataset: {principals_source}")
        cols = header.rstrip("\r\n").split("\t")
        id_idx = cols.index("tconst")
        order_idx = cols.index("ordering")
        nconst_idx = cols.index("nconst")
        category_idx = cols.index("category")
        max_idx = max(id_idx, order_idx, nconst_idx, category_idx)

        for line in stream:
            if id_idx == 0:
                tab = line.find("\t")
                if tab == -1 or line[:tab] not in selected_ids:
                    continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) <= max_idx:
                continue
            tconst = parts[id_idx]
            if tconst not in selected_ids:
                continue
            if parts[category_idx] not in ALLOWED_CAST_CATEGORIES:
                continue
            nconst = parts[nconst_idx].strip()
            if not nconst or nconst == r"\N":
                continue
            try:
                ordering = int(parts[order_idx])
            except ValueError:
                ordering = 9999
            raw_by_title.setdefault(tconst, []).append((ordering, nconst))

    cast_by_title: dict[str, list[str]] = {}
    for tconst, entries in raw_by_title.items():
        entries.sort(key=lambda item: item[0])
        ordered: list[str] = []
        seen: set[str] = set()
        for _, nconst in entries:
            if nconst in seen:
                continue
            seen.add(nconst)
            ordered.append(nconst)
            if len(ordered) >= max_cast:
                break
        if ordered:
            cast_by_title[tconst] = ordered

    logger.info(
        f"Loaded cast for {len(cast_by_title)} titles from {principals_source}."
    )
    return cast_by_title


def load_imdb_names(names_source: str, needed_nconsts: set[str]) -> dict[str, str]:
    """Load primaryName for required nconst IDs from name.basics.tsv.gz."""
    if not needed_nconsts:
        return {}
    names: dict[str, str] = {}
    with _open_tsv_gz(names_source) as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Empty names dataset: {names_source}")
        cols = header.rstrip("\r\n").split("\t")
        id_idx = cols.index("nconst")
        name_idx = cols.index("primaryName")
        max_idx = max(id_idx, name_idx)

        for line in stream:
            if id_idx == 0:
                tab = line.find("\t")
                if tab == -1 or line[:tab] not in needed_nconsts:
                    continue
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) <= max_idx:
                continue
            nconst = parts[id_idx]
            if nconst not in needed_nconsts:
                continue
            name = parts[name_idx].strip()
            if name and name != r"\N":
                names[nconst] = name

    logger.info(f"Loaded {len(names)} people names from {names_source}.")
    return names


def enrich_movies_with_people(
    movies: list[dict],
    crew_source: str | None = None,
    principals_source: str | None = None,
    names_source: str | None = None,
    max_cast: int = DEFAULT_MAX_CAST,
    max_directors: int = DEFAULT_MAX_DIRECTORS,
) -> list[dict]:
    """Attach resolved director and cast names to movies when people TSV sources are provided."""
    if not movies or not names_source or (not crew_source and not principals_source):
        return movies

    selected_ids = {m["id"] for m in movies if m.get("id")}
    directors_by_title = (
        load_imdb_directors(crew_source, selected_ids, max_directors=max_directors)
        if crew_source
        else {}
    )
    cast_by_title = (
        load_imdb_cast(principals_source, selected_ids, max_cast=max_cast)
        if principals_source
        else {}
    )

    needed_nconsts: set[str] = set()
    for nconsts in directors_by_title.values():
        needed_nconsts.update(nconsts)
    for nconsts in cast_by_title.values():
        needed_nconsts.update(nconsts)

    names = load_imdb_names(names_source, needed_nconsts)

    for movie in movies:
        tconst = movie["id"]
        movie["directors"] = _normalize_people(
            [names[n] for n in directors_by_title.get(tconst, []) if n in names],
            limit=max_directors,
        )
        movie["cast"] = _normalize_people(
            [names[n] for n in cast_by_title.get(tconst, []) if n in names],
            limit=max_cast,
        )

    return movies


def _game_entry_to_movie(entry: dict) -> dict | None:
    title = entry.get("title")
    if not isinstance(title, str) or not title.strip():
        return None
    raw_imdb = entry.get("imdb_id")
    imdb_id = (
        raw_imdb.strip()
        if isinstance(raw_imdb, str) and raw_imdb.strip().startswith("tt")
        else None
    )
    raw_slug = entry.get("slug")
    slug = raw_slug.strip() if isinstance(raw_slug, str) and raw_slug.strip() else None
    return {
        "imdb_id": imdb_id,
        "slug": slug,
        "title": title.strip(),
        "year": parse_year(entry.get("year")),
        "runtime": parse_runtime(entry.get("runtime")),
        "genres": _normalize_genres(entry.get("genres"), filter_themes=True),
        "directors": _normalize_people(entry.get("directors"), DEFAULT_MAX_DIRECTORS),
        "cast": _normalize_people(entry.get("cast"), DEFAULT_MAX_CAST),
    }


def extract_game_movies(
    movie_data_path: str | None,
    history_path: str | None,
) -> list[dict]:
    """Collect structured movie metadata from movie_data.json and history.json if present."""
    movies: list[dict] = []

    if movie_data_path and os.path.exists(movie_data_path):
        try:
            with open(movie_data_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            by_day = data.get("movies", {}) if isinstance(data, dict) else {}
            if isinstance(by_day, dict):
                for day_movies in by_day.values():
                    if not isinstance(day_movies, list):
                        continue
                    for entry in day_movies:
                        if isinstance(entry, dict):
                            movie = _game_entry_to_movie(entry)
                            if movie is not None:
                                movies.append(movie)
        except Exception as e:
            logger.warning(f"Failed to read movies from {movie_data_path}: {e}")

    if history_path and os.path.exists(history_path):
        try:
            with open(history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            games = data.get("games", []) if isinstance(data, dict) else []
            if isinstance(games, list):
                for entry in games:
                    if isinstance(entry, dict):
                        movie = _game_entry_to_movie(entry)
                        if movie is not None:
                            movies.append(movie)
        except Exception as e:
            logger.warning(f"Failed to read movies from {history_path}: {e}")

    return movies


def extract_game_titles(
    movie_data_path: str | None,
    history_path: str | None,
) -> list[str]:
    """Collect movie titles from movie_data.json and history.json if present."""
    return [m["title"] for m in extract_game_movies(movie_data_path, history_path)]


def _merge_people_lists(existing: list[str], extra: list[str], limit: int) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for name in (*existing, *extra):
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        merged.append(name)
        if len(merged) >= limit:
            break
    return merged


def merge_catalog_movies(
    primary_movies: list[dict],
    game_movies: list[dict],
    max_cast: int = DEFAULT_MAX_CAST,
    max_directors: int = DEFAULT_MAX_DIRECTORS,
) -> list[dict]:
    """Merge game movies into primary catalog, backfilling missing attributes or appending new entries."""
    merged: list[dict] = []
    by_id: dict[str, dict] = {}
    by_title_year: dict[tuple[str, int | None], dict] = {}
    by_title: dict[str, list[dict]] = {}

    def _register(movie: dict) -> None:
        merged.append(movie)
        by_id[movie["id"]] = movie
        title_key = movie["title"].casefold()
        by_title_year[(title_key, movie["year"])] = movie
        by_title.setdefault(title_key, []).append(movie)

    for raw in primary_movies:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        if not title:
            continue
        movie_id = str(raw.get("id") or "").strip()
        if not movie_id:
            movie_id = f"legacy:{len(merged)}"
        year = parse_year(raw.get("year"))
        dedupe_key = (title.casefold(), year)
        if movie_id in by_id or dedupe_key in by_title_year:
            continue
        _register(
            {
                "id": movie_id,
                "title": title,
                "year": year,
                "runtime": parse_runtime(raw.get("runtime")),
                "genres": _normalize_genres(raw.get("genres")),
                "directors": _normalize_people(raw.get("directors"), max_directors),
                "cast": _normalize_people(raw.get("cast"), max_cast),
            }
        )

    synthetic_counter = 0
    for game in game_movies:
        title = game["title"]
        title_key = title.casefold()
        year = game["year"]
        imdb_id = game.get("imdb_id")

        target = None
        if imdb_id and imdb_id in by_id:
            target = by_id[imdb_id]
        elif (title_key, year) in by_title_year:
            target = by_title_year[(title_key, year)]
        elif year is not None:
            near_matches = [
                m
                for m in by_title.get(title_key, [])
                if m["year"] is not None and abs(m["year"] - year) <= 1
            ]
            if len(near_matches) == 1:
                target = near_matches[0]

        if target is not None:
            if target["year"] is None and year is not None:
                target["year"] = year
            if target["runtime"] is None and game.get("runtime") is not None:
                target["runtime"] = game["runtime"]
            if not target["genres"] and game.get("genres"):
                target["genres"] = list(game["genres"])
            if not target["directors"] and game.get("directors"):
                target["directors"] = list(game["directors"])[:max_directors]
            if game.get("cast"):
                target["cast"] = _merge_people_lists(
                    target["cast"], game["cast"], limit=max_cast
                )
            continue

        if (title_key, year) in by_title_year:
            continue

        slug = game.get("slug")
        if imdb_id and imdb_id not in by_id:
            new_id = imdb_id
        elif slug and f"game:{slug}" not in by_id:
            new_id = f"game:{slug}"
        else:
            while f"game:{synthetic_counter}" in by_id:
                synthetic_counter += 1
            new_id = f"game:{synthetic_counter}"
            synthetic_counter += 1

        _register(
            {
                "id": new_id,
                "title": title,
                "year": year,
                "runtime": game.get("runtime"),
                "genres": list(game.get("genres") or []),
                "directors": list(game.get("directors") or [])[:max_directors],
                "cast": list(game.get("cast") or [])[:max_cast],
            }
        )

    return merged


def merge_titles(primary_titles: list[str], extra_titles: list[str]) -> list[str]:
    """Merge extra titles into primary_titles with case-insensitive deduplication."""
    seen: set[str] = set()
    merged: list[str] = []

    for title in (*primary_titles, *extra_titles):
        cleaned = title.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        merged.append(cleaned)

    return merged


def load_existing_catalog(
    output_path: str,
    meta_dir: str | None = None,
) -> list[dict]:
    """Load previously generated catalog movies from v2 or legacy v1 cache."""
    if not output_path or not os.path.exists(output_path):
        return []
    try:
        with open(output_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        if isinstance(data, dict) and data.get("v") == 2:
            genre_table = data.get("genres") or []
            raw_movies = data.get("movies") or []
            shard_count = int(data.get("shards") or 0)
            people_by_id: dict[str, tuple[list[str], list[str]]] = {}

            if meta_dir and os.path.isdir(meta_dir) and shard_count > 0:
                for shard_idx in range(shard_count):
                    shard_path = os.path.join(meta_dir, f"{shard_idx:02x}.json")
                    if not os.path.exists(shard_path):
                        continue
                    try:
                        with open(shard_path, "r", encoding="utf-8") as sf:
                            shard_data = json.load(sf)
                        people_table = shard_data.get("p") or []
                        mapping = shard_data.get("m") or {}
                        for mid, pair in mapping.items():
                            if not isinstance(pair, list) or len(pair) != 2:
                                continue
                            dirs = [
                                people_table[i]
                                for i in pair[0]
                                if isinstance(i, int) and 0 <= i < len(people_table)
                            ]
                            cast = [
                                people_table[i]
                                for i in pair[1]
                                if isinstance(i, int) and 0 <= i < len(people_table)
                            ]
                            people_by_id[mid] = (dirs, cast)
                    except Exception as e:
                        logger.warning(f"Failed to load shard {shard_path}: {e}")

            movies: list[dict] = []
            for row in raw_movies:
                if not isinstance(row, list) or len(row) < 2:
                    continue
                mid = str(row[0]).strip()
                title = str(row[1]).strip()
                if not mid or not title:
                    continue
                year = parse_year(row[2]) if len(row) > 2 else None
                runtime = parse_runtime(row[3]) if len(row) > 3 else None
                genre_idxs = row[4] if len(row) > 4 and isinstance(row[4], list) else []
                genres = [
                    genre_table[i]
                    for i in genre_idxs
                    if isinstance(i, int) and 0 <= i < len(genre_table)
                ]
                dirs, cast = people_by_id.get(mid, ([], []))
                movies.append(
                    {
                        "id": mid,
                        "title": title,
                        "year": year,
                        "runtime": runtime,
                        "genres": genres,
                        "directors": dirs,
                        "cast": cast,
                    }
                )
            return movies

        if isinstance(data, dict) and isinstance(data.get("titles"), list):
            return [
                {
                    "id": f"legacy:{i}",
                    "title": t.strip(),
                    "year": None,
                    "runtime": None,
                    "genres": [],
                    "directors": [],
                    "cast": [],
                }
                for i, t in enumerate(data["titles"])
                if isinstance(t, str) and t.strip()
            ]
        if isinstance(data, list):
            return [
                {
                    "id": f"legacy:{i}",
                    "title": t.strip(),
                    "year": None,
                    "runtime": None,
                    "genres": [],
                    "directors": [],
                    "cast": [],
                }
                for i, t in enumerate(data)
                if isinstance(t, str) and t.strip()
            ]
    except Exception as e:
        logger.warning(f"Failed to load existing catalog from {output_path}: {e}")
    return []


def load_existing_titles(output_path: str) -> list[str]:
    """Load previously generated titles from output_path as a fallback cache."""
    return [m["title"] for m in load_existing_catalog(output_path)]


def _is_remote_source(source: str | None) -> bool:
    return isinstance(source, str) and source.startswith(("http://", "https://"))


def _fetch_imdb_catalog_with_retry(
    basics_source: str,
    ratings_source: str,
    limit: int,
    min_votes: int,
    crew_source: str | None = None,
    principals_source: str | None = None,
    names_source: str | None = None,
    max_cast: int = DEFAULT_MAX_CAST,
    max_attempts: int = 3,
) -> list[dict]:
    sources = (
        basics_source,
        ratings_source,
        crew_source,
        principals_source,
        names_source,
    )
    is_remote = any(_is_remote_source(src) for src in sources)
    attempts = max_attempts if is_remote else 1
    last_err: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            votes_by_id = load_votes(ratings_source, min_votes=min_votes)
            movies = extract_imdb_movies(basics_source, votes_by_id, limit=limit)
            enrich_movies_with_people(
                movies,
                crew_source=crew_source,
                principals_source=principals_source,
                names_source=names_source,
                max_cast=max_cast,
            )
            return movies
        except Exception as e:
            last_err = e
            if attempt < attempts:
                wait_seconds = 2 * attempt
                logger.warning(
                    f"IMDb fetch attempt {attempt}/{attempts} failed: {e}. "
                    f"Retrying in {wait_seconds}s..."
                )
                time.sleep(wait_seconds)

    assert last_err is not None
    raise last_err


def _fetch_imdb_titles_with_retry(
    basics_source: str,
    ratings_source: str,
    limit: int,
    min_votes: int,
    max_attempts: int = 3,
) -> list[str]:
    movies = _fetch_imdb_catalog_with_retry(
        basics_source=basics_source,
        ratings_source=ratings_source,
        limit=limit,
        min_votes=min_votes,
        max_attempts=max_attempts,
    )
    return [m["title"] for m in movies]


def _serialize_v2_catalog(movies: list[dict], shard_count: int) -> dict:
    genres: list[str] = []
    genre_idx_map: dict[str, int] = {}
    rows: list[list] = []

    for movie in movies:
        g_idxs: list[int] = []
        for g in movie.get("genres") or []:
            if g not in genre_idx_map:
                genre_idx_map[g] = len(genres)
                genres.append(g)
            g_idxs.append(genre_idx_map[g])
        rows.append(
            [
                movie["id"],
                movie["title"],
                movie["year"],
                movie["runtime"],
                g_idxs,
            ]
        )

    return {
        "v": 2,
        "shards": shard_count,
        "genres": genres,
        "movies": rows,
    }


def _write_json_atomic(path: str, payload: dict) -> None:
    out_dir = os.path.dirname(os.path.abspath(path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def _write_meta_shards_atomic(
    meta_dir: str,
    movies: list[dict],
    shard_count: int = DEFAULT_SHARD_COUNT,
) -> None:
    abs_meta_dir = os.path.abspath(meta_dir)
    parent_dir = os.path.dirname(abs_meta_dir) or "."
    os.makedirs(parent_dir, exist_ok=True)

    buckets_people_sets: list[set[str]] = [set() for _ in range(shard_count)]
    buckets_raw_movies: list[dict[str, tuple[list[str], list[str]]]] = [
        {} for _ in range(shard_count)
    ]

    for movie in movies:
        dirs = movie.get("directors") or []
        cast = movie.get("cast") or []
        if not dirs and not cast:
            continue
        bucket_idx = shard_index_for_id(movie["id"], shard_count)
        buckets_people_sets[bucket_idx].update(dirs)
        buckets_people_sets[bucket_idx].update(cast)
        buckets_raw_movies[bucket_idx][movie["id"]] = (dirs, cast)

    tmp_dir = tempfile.mkdtemp(dir=parent_dir, prefix=".movie_meta_tmp_")
    backup_dir = None
    try:
        for shard_idx in range(shard_count):
            sorted_people = sorted(buckets_people_sets[shard_idx])
            person_idx = {name: idx for idx, name in enumerate(sorted_people)}
            raw_movies = buckets_raw_movies[shard_idx]
            sorted_movies = {
                mid: [
                    [person_idx[name] for name in raw_movies[mid][0]],
                    [person_idx[name] for name in raw_movies[mid][1]],
                ]
                for mid in sorted(raw_movies.keys())
            }
            shard_path = os.path.join(tmp_dir, f"{shard_idx:02x}.json")
            with open(shard_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "p": sorted_people,
                        "m": sorted_movies,
                    },
                    f,
                    separators=(",", ":"),
                    ensure_ascii=False,
                )
            os.chmod(shard_path, 0o644)

        if os.path.exists(abs_meta_dir):
            backup_dir = tempfile.mkdtemp(dir=parent_dir, prefix=".movie_meta_old_")
            os.rmdir(backup_dir)
            os.replace(abs_meta_dir, backup_dir)

        os.replace(tmp_dir, abs_meta_dir)
        tmp_dir = ""
        if backup_dir and os.path.exists(backup_dir):
            shutil.rmtree(backup_dir)
    except Exception:
        if (
            backup_dir
            and os.path.exists(backup_dir)
            and not os.path.exists(abs_meta_dir)
        ):
            os.replace(backup_dir, abs_meta_dir)
        if tmp_dir and os.path.exists(tmp_dir):
            shutil.rmtree(tmp_dir)
        raise


def build_titles_catalog(
    output_path: str = "movie_titles.json",
    limit: int = DEFAULT_LIMIT,
    min_votes: int = DEFAULT_MIN_VOTES,
    movie_data_path: str | None = "movie_data.json",
    history_path: str | None = "history.json",
    basics_source: str = IMDB_BASICS_URL,
    ratings_source: str = IMDB_RATINGS_URL,
    crew_source=_AUTO,
    principals_source=_AUTO,
    names_source=_AUTO,
    meta_dir=_AUTO,
    shard_count: int = DEFAULT_SHARD_COUNT,
    max_cast: int = DEFAULT_MAX_CAST,
) -> list[str]:
    """Build and write the v2 movie catalog JSON and sharded people metadata."""
    is_remote_basics = _is_remote_source(basics_source)
    resolved_crew = (
        (IMDB_CREW_URL if is_remote_basics else None)
        if crew_source is _AUTO
        else crew_source
    )
    resolved_principals = (
        (IMDB_PRINCIPALS_URL if is_remote_basics else None)
        if principals_source is _AUTO
        else principals_source
    )
    resolved_names = (
        (IMDB_NAMES_URL if is_remote_basics else None)
        if names_source is _AUTO
        else names_source
    )
    resolved_meta_dir = (
        os.path.join(os.path.dirname(os.path.abspath(output_path)), DEFAULT_META_DIR)
        if meta_dir is _AUTO
        else meta_dir
    )

    try:
        primary_movies = _fetch_imdb_catalog_with_retry(
            basics_source=basics_source,
            ratings_source=ratings_source,
            limit=limit,
            min_votes=min_votes,
            crew_source=resolved_crew,
            principals_source=resolved_principals,
            names_source=resolved_names,
            max_cast=max_cast,
        )
    except Exception as e:
        existing = load_existing_catalog(output_path, meta_dir=resolved_meta_dir)
        if existing:
            logger.warning(
                f"Falling back to {len(existing)} existing movies from {output_path} "
                f"after IMDb fetch failure: {e}"
            )
            primary_movies = existing
        else:
            raise

    game_movies = extract_game_movies(movie_data_path, history_path)
    merged_movies = merge_catalog_movies(primary_movies, game_movies, max_cast=max_cast)

    has_people = any(m.get("directors") or m.get("cast") for m in merged_movies)
    wrote_shards = bool(resolved_meta_dir and shard_count > 0 and has_people)

    if wrote_shards:
        _write_meta_shards_atomic(resolved_meta_dir, merged_movies, shard_count)
        total_meta_bytes = sum(
            os.path.getsize(os.path.join(resolved_meta_dir, name))
            for name in os.listdir(resolved_meta_dir)
            if name.endswith(".json")
        )
        logger.success(
            f"Saved {shard_count} metadata shards to {resolved_meta_dir} "
            f"({total_meta_bytes / 1024:.1f} KB total)."
        )

    payload = _serialize_v2_catalog(
        merged_movies, shard_count=shard_count if wrote_shards else 0
    )
    _write_json_atomic(output_path, payload)

    size_kb = os.path.getsize(output_path) / 1024
    logger.success(
        f"Saved {len(merged_movies)} movies to {output_path} ({size_kb:.1f} KB)."
    )
    return [m["title"] for m in merged_movies]


def main():
    parser = argparse.ArgumentParser(
        description="Build a compact v2 movie catalog and sharded people metadata from IMDb bulk datasets."
    )
    parser.add_argument(
        "--output",
        type=str,
        default="movie_titles.json",
        help="Output JSON file path.",
    )
    parser.add_argument(
        "--meta-dir",
        type=str,
        default=DEFAULT_META_DIR,
        help="Output directory for sharded director/cast metadata JSON files.",
    )
    parser.add_argument(
        "--shards",
        type=int,
        default=DEFAULT_SHARD_COUNT,
        help="Number of metadata shards to generate.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help="Maximum number of IMDb movies to include.",
    )
    parser.add_argument(
        "--min-votes",
        type=int,
        default=DEFAULT_MIN_VOTES,
        help="Minimum IMDb vote count required for inclusion.",
    )
    parser.add_argument(
        "--movie-data",
        type=str,
        default="movie_data.json",
        help="Path to movie_data.json to merge movies from.",
    )
    parser.add_argument(
        "--history",
        type=str,
        default="history.json",
        help="Path to history.json to merge movies from.",
    )
    parser.add_argument(
        "--basics-file",
        type=str,
        default=IMDB_BASICS_URL,
        help="Local path or URL for IMDb title.basics.tsv.gz.",
    )
    parser.add_argument(
        "--ratings-file",
        type=str,
        default=IMDB_RATINGS_URL,
        help="Local path or URL for IMDb title.ratings.tsv.gz.",
    )
    parser.add_argument(
        "--crew-file",
        type=str,
        default=IMDB_CREW_URL,
        help="Local path or URL for IMDb title.crew.tsv.gz.",
    )
    parser.add_argument(
        "--principals-file",
        type=str,
        default=IMDB_PRINCIPALS_URL,
        help="Local path or URL for IMDb title.principals.tsv.gz.",
    )
    parser.add_argument(
        "--names-file",
        type=str,
        default=IMDB_NAMES_URL,
        help="Local path or URL for IMDb name.basics.tsv.gz.",
    )
    parser.add_argument(
        "--no-people",
        action="store_true",
        help="Skip downloading crew/principals/names datasets for directors and cast.",
    )
    args = parser.parse_args()

    build_titles_catalog(
        output_path=args.output,
        limit=args.limit,
        min_votes=args.min_votes,
        movie_data_path=args.movie_data,
        history_path=args.history,
        basics_source=args.basics_file,
        ratings_source=args.ratings_file,
        crew_source=None if args.no_people else args.crew_file,
        principals_source=None if args.no_people else args.principals_file,
        names_source=None if args.no_people else args.names_file,
        meta_dir=args.meta_dir,
        shard_count=args.shards,
    )


if __name__ == "__main__":
    main()

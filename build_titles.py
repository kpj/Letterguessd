import argparse
import gzip
import io
import json
import os
import tempfile
import time
from contextlib import contextmanager

import requests
from loguru import logger

IMDB_BASICS_URL = "https://datasets.imdbws.com/title.basics.tsv.gz"
IMDB_RATINGS_URL = "https://datasets.imdbws.com/title.ratings.tsv.gz"
ALLOWED_TITLE_TYPES = {"movie", "tvMovie"}
DEFAULT_LIMIT = 50_000
DEFAULT_MIN_VOTES = 500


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


def extract_imdb_titles(
    basics_source: str,
    votes_by_id: dict[str, int],
    limit: int = DEFAULT_LIMIT,
) -> list[str]:
    """Extract top deduplicated movie primary titles sorted by IMDb vote count."""
    candidates: list[tuple[int, str]] = []
    with _open_tsv_gz(basics_source) as stream:
        header = stream.readline()
        if not header:
            raise ValueError(f"Empty basics dataset: {basics_source}")
        cols = header.rstrip("\r\n").split("\t")
        id_idx = cols.index("tconst")
        type_idx = cols.index("titleType")
        title_idx = cols.index("primaryTitle")
        adult_idx = cols.index("isAdult")
        max_idx = max(id_idx, type_idx, title_idx, adult_idx)

        for line in stream:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) <= max_idx:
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
            candidates.append((votes, title))

    candidates.sort(key=lambda item: (-item[0], item[1].casefold()))

    seen: set[str] = set()
    titles: list[str] = []
    for _, title in candidates:
        key = title.casefold()
        if key in seen:
            continue
        seen.add(key)
        titles.append(title)
        if len(titles) >= limit:
            break

    logger.info(f"Extracted {len(titles)} unique movie titles from {basics_source}.")
    return titles


def extract_game_titles(
    movie_data_path: str | None,
    history_path: str | None,
) -> list[str]:
    """Collect movie titles from movie_data.json and history.json if present."""
    titles: list[str] = []

    if movie_data_path and os.path.exists(movie_data_path):
        try:
            with open(movie_data_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            movies = data.get("movies", {}) if isinstance(data, dict) else {}
            if isinstance(movies, dict):
                for day_movies in movies.values():
                    if not isinstance(day_movies, list):
                        continue
                    for entry in day_movies:
                        if isinstance(entry, dict):
                            title = entry.get("title")
                            if isinstance(title, str) and title.strip():
                                titles.append(title.strip())
        except Exception as e:
            logger.warning(f"Failed to read titles from {movie_data_path}: {e}")

    if history_path and os.path.exists(history_path):
        try:
            with open(history_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            games = data.get("games", []) if isinstance(data, dict) else []
            if isinstance(games, list):
                for entry in games:
                    if isinstance(entry, dict):
                        title = entry.get("title")
                        if isinstance(title, str) and title.strip():
                            titles.append(title.strip())
        except Exception as e:
            logger.warning(f"Failed to read titles from {history_path}: {e}")

    return titles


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


def load_existing_titles(output_path: str) -> list[str]:
    """Load previously generated titles from output_path as a fallback cache."""
    if not output_path or not os.path.exists(output_path):
        return []
    try:
        with open(output_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and isinstance(data.get("titles"), list):
            return [t for t in data["titles"] if isinstance(t, str) and t.strip()]
        if isinstance(data, list):
            return [t for t in data if isinstance(t, str) and t.strip()]
    except Exception as e:
        logger.warning(f"Failed to load existing titles from {output_path}: {e}")
    return []


def _fetch_imdb_titles_with_retry(
    basics_source: str,
    ratings_source: str,
    limit: int,
    min_votes: int,
    max_attempts: int = 3,
) -> list[str]:
    is_remote = basics_source.startswith(("http://", "https://")) or (
        ratings_source.startswith(("http://", "https://"))
    )
    attempts = max_attempts if is_remote else 1
    last_err: Exception | None = None

    for attempt in range(1, attempts + 1):
        try:
            votes_by_id = load_votes(ratings_source, min_votes=min_votes)
            return extract_imdb_titles(basics_source, votes_by_id, limit=limit)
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


def build_titles_catalog(
    output_path: str = "movie_titles.json",
    limit: int = DEFAULT_LIMIT,
    min_votes: int = DEFAULT_MIN_VOTES,
    movie_data_path: str | None = "movie_data.json",
    history_path: str | None = "history.json",
    basics_source: str = IMDB_BASICS_URL,
    ratings_source: str = IMDB_RATINGS_URL,
) -> list[str]:
    """Build and write the deduplicated movie titles catalog JSON."""
    try:
        primary_titles = _fetch_imdb_titles_with_retry(
            basics_source=basics_source,
            ratings_source=ratings_source,
            limit=limit,
            min_votes=min_votes,
        )
    except Exception as e:
        existing = load_existing_titles(output_path)
        if existing:
            logger.warning(
                f"Falling back to {len(existing)} existing titles from {output_path} "
                f"after IMDb fetch failure: {e}"
            )
            primary_titles = existing
        else:
            raise

    game_titles = extract_game_titles(movie_data_path, history_path)
    merged_titles = merge_titles(primary_titles, game_titles)

    out_dir = os.path.dirname(os.path.abspath(output_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=out_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(
                {"titles": merged_titles},
                f,
                separators=(",", ":"),
                ensure_ascii=False,
            )
        os.replace(tmp_path, output_path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise

    size_kb = os.path.getsize(output_path) / 1024
    logger.success(
        f"Saved {len(merged_titles)} titles to {output_path} ({size_kb:.1f} KB)."
    )
    return merged_titles


def main():
    parser = argparse.ArgumentParser(
        description="Build a compact movie titles catalog from IMDb bulk datasets."
    )
    parser.add_argument(
        "--output",
        type=str,
        default="movie_titles.json",
        help="Output JSON file path.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=DEFAULT_LIMIT,
        help="Maximum number of IMDb movie titles to include.",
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
        help="Path to movie_data.json to merge titles from.",
    )
    parser.add_argument(
        "--history",
        type=str,
        default="history.json",
        help="Path to history.json to merge titles from.",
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
    args = parser.parse_args()

    build_titles_catalog(
        output_path=args.output,
        limit=args.limit,
        min_votes=args.min_votes,
        movie_data_path=args.movie_data,
        history_path=args.history,
        basics_source=args.basics_file,
        ratings_source=args.ratings_file,
    )


if __name__ == "__main__":
    main()

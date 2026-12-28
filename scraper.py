import argparse
import json
import os
import random
import re
import tempfile
import textwrap
import time
from datetime import date, timedelta

import dotenv
import yaml
from google import genai
from letterboxdpy.core.exceptions import AccessDeniedError
from letterboxdpy.core.scraper import Scraper
from letterboxdpy.movie import Movie
from loguru import logger
from pydantic import BaseModel, Field

_INVISIBLE_TEXT_RE = re.compile(r"[\u200b\u200c\ufeff\u00ad]")

USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:125.0) Gecko/20100101 Firefox/125.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:125.0) Gecko/20100101 Firefox/125.0",
]


def _normalize_review(item) -> dict:
    """Normalize a review dict or legacy (text, author) tuple into a canonical dict."""
    if isinstance(item, dict):
        return {
            "text": item.get("text"),
            "author": item.get("author"),
            "rank": item.get("rank"),
            "likes": item.get("likes"),
            "rating": item.get("rating"),
        }
    text, author = item
    return {
        "text": text,
        "author": author,
        "rank": None,
        "likes": None,
        "rating": None,
    }


def _write_json_atomic(path, payload, **dump_kwargs):
    """Write JSON atomically via a temporary file in the target directory."""
    target_dir = os.path.dirname(os.path.abspath(path))
    if target_dir:
        os.makedirs(target_dir, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(dir=target_dir, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, **dump_kwargs)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise


def harden_scraper():
    """Patch letterboxdpy's Scraper with robust, browser-consistent headers."""
    ua = random.choice(USER_AGENTS)

    # Clear stale Chromium Client Hints if switching between browsers
    for key in ("Sec-Ch-Ua", "Sec-Ch-Ua-Mobile", "Sec-Ch-Ua-Platform"):
        Scraper.headers.pop(key, None)

    # Base headers
    headers = {
        "User-Agent": ua,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Upgrade-Insecure-Requests": "1",
    }

    # Only add Client Hints for Chromium-based browsers
    if "Chrome" in ua or "Chromium" in ua:
        if "Windows" in ua:
            platform = '"Windows"'
        elif "Linux" in ua:
            platform = '"Linux"'
        else:
            platform = '"macOS"'
        headers.update(
            {
                "Sec-Ch-Ua": '"Chromium";v="124", "Google Chrome";v="124", "Not-A.Brand";v="99"',
                "Sec-Ch-Ua-Mobile": "?0",
                "Sec-Ch-Ua-Platform": platform,
            }
        )

    Scraper.headers.update(headers)


def jitter_sleep(min_s, max_s):
    """Sleep for a random duration between min_s and max_s."""
    time.sleep(random.uniform(min_s, max_s))


class SelectedReviewsSchema(BaseModel):
    indices: list[int] = Field(
        description="Exactly 10 unique 0-based indices from the provided review list, ordered from hardest (index 0) to easiest (index 9)."
    )


class ReviewCurator:
    """Handles interaction with Gemini AI to select and rank movie review clues."""

    def __init__(self, api_key: str, model: str = "gemini-flash-lite-latest"):
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY not set.")
        self.client = genai.Client(api_key=api_key)
        self.model = model

    @staticmethod
    def _contains_phrase(text_lower: str, phrase: str) -> bool:
        if not phrase:
            return False
        pattern = rf"(?<!\w){re.escape(phrase)}(?!\w)"
        return re.search(pattern, text_lower) is not None

    @classmethod
    def _is_valid_review(cls, text, author, title):
        """Pure validation for a single review."""
        if not text or not isinstance(text, str):
            return False
        if not author or not isinstance(author, str):
            return False

        t_lower = title.lower()
        t_no_year = re.sub(r"\s*\(\d{4}\)\s*$", "", t_lower).strip()
        review_lower = text.lower()

        # Reject if title is mentioned on word boundaries (safe for short titles like "It", "Up", "Her")
        if cls._contains_phrase(review_lower, t_no_year):
            return False

        # Also reject article-stripped title leaks when non-trivial (e.g. "Matrix" for "The Matrix")
        t_no_article = re.sub(r"^(the|a|an)\s+", "", t_no_year).strip()
        if t_no_article != t_no_year and len(t_no_article) >= 4:
            if cls._contains_phrase(review_lower, t_no_article):
                return False

        return True

    def _pre_filter_reviews(self, reviews_data, title):
        """Strip out obviously bad reviews before LLM call to save tokens."""
        valid = []
        for item in reviews_data:
            review = _normalize_review(item)
            if self._is_valid_review(review["text"], review["author"], title):
                valid.append((review["text"], review["author"]))
        return valid

    def curate_reviews(self, title, year, reviews_data):
        """Use Gemini AI to select the best 10 puzzle clues by index from the review pool."""
        # Pre-filter the full fetched pool before applying the token-efficiency cap
        working_pool = self._pre_filter_reviews(reviews_data, title)
        logger.debug(
            f"Pre-filtered pool: {len(working_pool)} reviews (was {len(reviews_data)})"
        )

        if len(working_pool) < 10:
            logger.warning(
                f"Skipping {title}: insufficient valid reviews after pre-filtering."
            )
            return None

        # Limit to top ~50 valid reviews to stay token-efficient while keeping good candidates
        working_pool = working_pool[:50]
        reviews_input = [
            f"[{i}] Author: {a}\nReview: {t}" for i, (t, a) in enumerate(working_pool)
        ]

        prompt = textwrap.dedent(f"""\
            I am building a trivia game where users guess a movie based on its Letterboxd reviews.
            Movie: {title} ({year})

            Select exactly 10 unique review indices from the list below to serve as puzzle clues.

            CRITICAL CONSTRAINTS:
            - NO GENERIC PRAISE: Absolutely skip one-liners like "Masterpiece", "10/10", "World-class filmmaking", "Cinematic excellence", or "Great movie". These are useless for trivia.
            - ENGLISH ONLY: Only select reviews that are written in English.
            - NO MOVIE TITLE: Skip any review that mentions the title (partial or full).
            - NO SPOILERS: Skip any review that reveals major plot twists.
            - NO DUPLICATES: Every returned index must be unique and within [0, {len(working_pool) - 1}].
            - CHARACTER NAMES: Avoid character names in the first 7 clues. They are okay in clues 8-10.
            - ACTORS/DIRECTORS: Only allowed in clues 8, 9, and 10 (Easiest clues).

            RANKING (1 = Hardest, 10 = Easiest):
            - Clues 1-4 (Hard): Focus on unique visual motifs, atmospheric descriptions, or clever "Letterboxd-style" observational humor that doesn't name specifics. Use clues that capture the "flavor" of the film.
            - Clues 5-7 (Medium): Focus on specific plot premises (without naming roles), genre tropes, or technical praise that relates to the movie's unique identity.
            - Clues 8-10 (Easy): Iconic/famous quotes, mentions of the director's specific style, or notable actors.

            Reviews to choose from:
            {"\n\n".join(reviews_input)}
        """)

        max_attempts = 5
        for attempt in range(max_attempts):
            try:
                response = self.client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config={
                        "response_mime_type": "application/json",
                        "response_schema": SelectedReviewsSchema,
                    },
                )

                if not response.text:
                    raise ValueError(
                        "Empty response from LLM (possibly safety filter)."
                    )

                parsed = json.loads(response.text)
                raw_indices = (
                    parsed.get("indices", []) if isinstance(parsed, dict) else []
                )

                valid_indices = []
                seen = set()
                for idx in raw_indices:
                    if (
                        isinstance(idx, int)
                        and not isinstance(idx, bool)
                        and 0 <= idx < len(working_pool)
                        and idx not in seen
                    ):
                        seen.add(idx)
                        valid_indices.append(idx)

                if len(valid_indices) >= 10:
                    return [
                        {"text": working_pool[i][0], "author": working_pool[i][1]}
                        for i in valid_indices[:10]
                    ]

                logger.warning(
                    f"Attempt {attempt + 1} only returned {len(valid_indices)} valid unique indices (expected 10). Retrying..."
                )
                time.sleep(3)

            except Exception as e:
                wait_time = min(60.0, (2**attempt) * 5.0 + random.uniform(1.0, 3.0))
                logger.error(
                    f"LLM attempt {attempt + 1}/{max_attempts} failed: {e}. "
                    f"Waiting {wait_time:.1f}s before retrying..."
                )
                time.sleep(wait_time)

        return None


class MovieProvider:
    """Handles low-level Letterboxd fetching and high-level movie data orchestration."""

    @staticmethod
    def _extract_review_text(body) -> str:
        """Extract review text preserving spaces around <br> and inline tags."""
        paragraphs = []
        for p in body.find_all("p"):
            for br in p.find_all("br"):
                br.replace_with(" ")
            raw = p.get_text().replace("\xa0", " ")
            raw = _INVISIBLE_TEXT_RE.sub("", raw)
            cleaned = re.sub(r"\s+", " ", raw).strip()
            if cleaned:
                paragraphs.append(cleaned)
        return " ".join(paragraphs)

    @staticmethod
    def _extract_rating(art) -> float | None:
        """Extract star rating (0.5-5.0) from a Letterboxd review article if present."""
        title_el = art.select_one("span.inline-rating title")
        if title_el:
            title_text = title_el.get_text()
            stars = title_text.count("★") + title_text.count("½") * 0.5
            if stars > 0:
                return float(stars)

        rating_el = art.select_one("span.rating")
        if rating_el:
            for cls_name in rating_el.get("class") or []:
                match = re.fullmatch(r"rated-(\d+)", cls_name)
                if match:
                    return int(match.group(1)) / 2.0
            rating_text = rating_el.get_text()
            stars = rating_text.count("★") + rating_text.count("½") * 0.5
            if stars > 0:
                return float(stars)

        return None

    @staticmethod
    def _extract_likes(art) -> int | None:
        """Extract review like count from Letterboxd's like-link-target data-count attribute."""
        like_el = art.select_one(".like-link-target[data-count]")
        if like_el:
            raw_count = str(like_el.get("data-count", "")).strip()
            if raw_count.isdigit():
                return int(raw_count)
        return None

    @staticmethod
    def _is_non_english_body(body) -> bool:
        """Return True when Letterboxd explicitly tags the review body as non-English."""
        lang = str(body.get("lang") or "").strip().lower()
        return bool(lang) and not (lang == "en" or lang.startswith("en-"))

    @staticmethod
    def _is_spoiler_article(art, body) -> bool:
        """Return True if a review article or body is marked as containing spoilers."""
        art_classes = set(art.get("class") or [])
        body_classes = set(body.get("class") or [])
        spoiler_classes = {"contains-spoilers", "hidden-spoilers"}
        if (art_classes & spoiler_classes) or (body_classes & spoiler_classes):
            return True
        if (
            body.has_attr("hidden")
            or body.get("data-js-reveal-on-trigger") == "spoiler.reveal"
        ):
            return True
        return (
            art.select_one(
                ".js-spoiler-container, .contains-spoilers, .hidden-spoilers, .js-spoilers"
            )
            is not None
        )

    @staticmethod
    def _is_truncated_body(body) -> bool:
        """Return True if a review body appears truncated/collapsed on the listing page."""
        body_classes = set(body.get("class") or [])
        if "collapsed-text" in body_classes:
            return True
        return body.select_one(".collapsed-text, .more-link") is not None

    @staticmethod
    def _has_body_links(body) -> bool:
        """Return True if the review body contains user-authored hyperlinks."""
        return bool(body.select("p a"))

    @staticmethod
    def get_list_slugs(base_url):
        """Fetch unique movie slugs from up to 6 randomly sampled pages."""
        slugs = set()
        logger.info(f"Finding max pages for {base_url}...")

        try:
            dom = Scraper.get_page(base_url)
        except AccessDeniedError:
            raise
        except Exception as e:
            logger.error(f"Failed to load base URL {base_url}: {e}")
            return []

        # Find max page
        max_page = 1
        pagination_links = dom.select(".paginate-pages a")
        if pagination_links:
            try:
                # The last element usually points to the highest page number
                last_page_text = pagination_links[-1].get_text(strip=True)
                max_page = int(last_page_text.replace(",", ""))
            except ValueError:
                pass

        # Select up to 6 random page numbers to fetch
        all_pages = list(range(1, max_page + 1))
        pages_to_fetch = random.sample(all_pages, min(6, max_page))

        logger.info(
            f"Max page is {max_page}. Selected {len(pages_to_fetch)} random pages: {sorted(pages_to_fetch)}"
        )

        base_url_cleaned = base_url.rstrip("/")
        for page_num in pages_to_fetch:
            url = (
                f"{base_url_cleaned}/page/{page_num}/"
                if page_num > 1
                else f"{base_url_cleaned}/"
            )

            logger.info(f"Fetching slugs from {url}...")
            try:
                # Reuse the initial DOM when page 1 is sampled instead of fetching it twice
                page_dom = dom if page_num == 1 else Scraper.get_page(url)
                poster_divs = page_dom.select("div[data-target-link]")
                page_slugs = 0
                for div in poster_divs:
                    target = div.get("data-target-link", "")
                    if "/film/" in target:
                        slug = target.strip("/").split("/")[-1]
                        slugs.add(slug)
                        page_slugs += 1

                logger.info(f"Found {page_slugs} movies on this page.")
                if page_slugs == 0:
                    break

                if page_num != 1:
                    jitter_sleep(2, 5)
            except AccessDeniedError:
                raise
            except Exception as e:
                logger.warning(f"Failed to fetch {url}: {e}")
                break

        return list(slugs)

    @classmethod
    def fetch_paginated_reviews(cls, movie_slug, max_pages=6, target_count=50):
        """Fetch multiple pages of all-time popular reviews with rank and rating metadata."""
        reviews_data = []
        seen_texts = set()
        raw_rank = 0

        for page in range(1, max_pages + 1):
            url = f"https://letterboxd.com/film/{movie_slug}/reviews/by/activity/page/{page}/"
            logger.info(f"Fetching reviews page {page}...")
            try:
                dom = Scraper.get_page(url)
                articles = dom.select("article.production-viewing")

                for art in articles:
                    raw_rank += 1
                    display_el = art.select_one(".displayname")
                    author = art.get("data-person") or (
                        display_el.get_text(strip=True) if display_el else "Unknown"
                    )
                    body = art.select_one(".js-review-body") or art.select_one(
                        ".body-text"
                    )
                    if not body:
                        continue

                    if cls._is_spoiler_article(art, body):
                        continue
                    if cls._is_truncated_body(body):
                        continue
                    if cls._has_body_links(body):
                        continue
                    if cls._is_non_english_body(body):
                        continue

                    text = cls._extract_review_text(body)
                    text_lower = text.lower()
                    if "this review may contain spoilers" in text_lower:
                        continue
                    if text.endswith("…") and len(text) >= 250:
                        continue

                    if 20 <= len(text) <= 500 and text_lower not in seen_texts:
                        seen_texts.add(text_lower)
                        reviews_data.append(
                            {
                                "text": text,
                                "author": author,
                                "rank": raw_rank,
                                "likes": cls._extract_likes(art),
                                "rating": cls._extract_rating(art),
                            }
                        )

                if len(reviews_data) >= target_count or len(articles) < 12:
                    break

                if page < max_pages:
                    jitter_sleep(3, 7)
            except AccessDeniedError:
                raise
            except Exception as e:
                logger.error(f"Error: {e}")
                break

        return reviews_data

    def provide_movie_data(self, slug, curator: ReviewCurator = None):
        """High-level orchestrator that returns final game data for a given movie slug."""
        jitter_sleep(2, 4)

        try:
            m = Movie(slug)
            title, year = m.title, m.year
            logger.info(f"Processing: {title} ({year})")

            reviews = self.fetch_paginated_reviews(slug)
            logger.info(f"Collected {len(reviews)} valid reviews.")

            if len(reviews) < 10:
                logger.warning(f"Skipping {title}: insufficient reviews.")
                return None

            genres = (
                [
                    g["name"]
                    for g in m.genres
                    if isinstance(g, dict) and g.get("type", "genre") == "genre"
                ]
                if hasattr(m, "genres") and m.genres
                else []
            )
            directors = (
                [d["name"] for d in m.crew.get("director", [])]
                if hasattr(m, "crew") and m.crew
                else []
            )
            cast = (
                [c["name"] for c in m.cast[:5]] if hasattr(m, "cast") and m.cast else []
            )

            if not curator:
                logger.info("Bypassing LLM (fallback to first 10 reviews).")
                normalized = [_normalize_review(r) for r in reviews[:10]]
                final_reviews = [
                    {"text": r["text"], "author": r["author"]} for r in normalized
                ]
            else:
                final_reviews = curator.curate_reviews(title, year, reviews)

            if not final_reviews:
                return None

            return {
                "title": title,
                "year": year,
                "genres": genres,
                "directors": directors,
                "cast": cast,
                "link": f"https://letterboxd.com/film/{slug}/",
                "poster": m.poster or "",
                "reviews": final_reviews,
            }
        except AccessDeniedError:
            # Re-raise hard errors to stop the run immediately
            raise
        except Exception as e:
            logger.error(f"Error processing {slug}: {e}")
            return None


# Day 1 = April 11, 2026 (first new-format scraper run).
_EPOCH = date(2026, 4, 10)


class ScraperApp:
    """The main application that coordinates the scraping process."""

    def __init__(
        self,
        count,
        no_llm=False,
        config_file="schedule.yml",
        next_week=False,
    ):
        self.count = count
        self.next_week = next_week
        self.provider = MovieProvider()
        self.curator = (
            ReviewCurator(os.environ.get("GEMINI_API_KEY")) if not no_llm else None
        )
        self.history_file = "history.json"
        self.output_file = "movie_data.json"
        self.history = self._load_history()
        self.days_mapping = self._load_config(config_file)

    def _load_config(self, config_file):
        try:
            with open(config_file, "r") as f:
                return yaml.safe_load(f) or {}
        except Exception as e:
            logger.error(f"Failed to load schedule from {config_file}: {e}")
            return {}

    def _load_history(self):
        if os.path.exists(self.history_file):
            try:
                with open(self.history_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception as e:
                raise RuntimeError(
                    f"Failed to parse existing {self.history_file}: {e}"
                ) from e
            if not isinstance(data, dict) or not isinstance(data.get("games"), list):
                raise RuntimeError(
                    f"Invalid {self.history_file}: expected object with 'games' list."
                )
            return data
        return {"games": []}

    def _save_history(self):
        if "games" in self.history:
            self.history["games"].sort(key=lambda g: g.get("id", 0))
        _write_json_atomic(self.history_file, self.history, indent=2)

    @classmethod
    def _target_monday(cls, today: date | None = None, next_week: bool = False) -> date:
        """Determine the Monday of the target weekly cycle.

        - When run on Sunday (normal weekly cron), target the upcoming week (tomorrow's Monday).
        - When run mid-week (Mon-Sat, e.g. recovery / manual runs), target the current week's Monday.
        - If next_week=True, shift target by +7 days.
        """
        if today is None:
            today = date.today()
        weekday = today.weekday()  # Monday = 0, Sunday = 6
        if weekday == 6:
            base_monday = today + timedelta(days=1)
        else:
            base_monday = today - timedelta(days=weekday)

        if next_week:
            base_monday += timedelta(days=7)

        return base_monday

    @classmethod
    def _display_date_for_day(
        cls,
        day_name: str,
        today: date | None = None,
        next_week: bool = False,
    ) -> date:
        """Return the calendar date matching the given weekday name for the target weekly cycle."""
        day_names = [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ]
        target_weekday = day_names.index(day_name.lower())
        monday = cls._target_monday(today, next_week=next_week)
        return monday + timedelta(days=target_weekday)

    @staticmethod
    def _game_id_for_date(d: date) -> int:
        """Compute the 1-indexed game ID for a given display date."""
        return (d - _EPOCH).days

    def run(self):
        """Execute the full scraping run."""
        if self.count < 1:
            raise RuntimeError(f"count must be >= 1 (got {self.count}).")
        if not self.days_mapping:
            raise RuntimeError("Schedule configuration is empty.")

        movies_by_day = {}
        used_slugs_this_run = set()
        slug_cache = {}
        replaced_game_ids = set()

        # Derive used slugs from existing history (no separate field needed)
        used_slugs_history = {g["slug"] for g in self.history.get("games", [])}

        for day_name, list_url in self.days_mapping.items():
            logger.info(f"=== Processing for {day_name.capitalize()} ===")
            if list_url not in slug_cache:
                slug_cache[list_url] = self.provider.get_list_slugs(list_url)
            slugs = list(slug_cache[list_url])
            random.shuffle(slugs)

            display_date = self._display_date_for_day(
                day_name, next_week=self.next_week
            )
            game_id = self._game_id_for_date(display_date)

            collected_for_day = []
            for slug in slugs:
                if len(collected_for_day) >= self.count:
                    break

                if slug in used_slugs_history or slug in used_slugs_this_run:
                    logger.debug(
                        f"Skipping {slug} (already in history or used this run)."
                    )
                    continue

                data = self.provider.provide_movie_data(slug, self.curator)
                if data:
                    used_slugs_this_run.add(slug)

                    game_entry = {
                        "id": game_id,
                        "date": display_date.isoformat(),
                        "day": day_name.lower(),
                        "slug": slug,
                        **data,
                    }
                    collected_for_day.append(game_entry)

                    # Replace prior entries for this game_id once, then append (supports --count > 1)
                    games = self.history.setdefault("games", [])
                    if game_id not in replaced_game_ids:
                        games[:] = [g for g in games if g.get("id") != game_id]
                        replaced_game_ids.add(game_id)
                    games.append(game_entry)

                    logger.success(
                        f"Added ({len(collected_for_day)}/{self.count}) for {day_name} [game #{game_id}, {display_date}]."
                    )
                else:
                    jitter_sleep(2, 4)

            if len(collected_for_day) < self.count:
                raise RuntimeError(
                    f"Failed to collect {self.count} movies for {day_name} (only found {len(collected_for_day)}). "
                )

            movies_by_day[day_name] = collected_for_day

            jitter_sleep(10, 20)

        self._save_results(movies_by_day)
        self._save_history()
        logger.success(f"Saved schedule to {self.output_file}.")

    def _save_results(self, movies_by_day):
        _write_json_atomic(self.output_file, {"movies": movies_by_day}, indent=2)


def main():
    parser = argparse.ArgumentParser(description="Letterboxd scraper.")
    parser.add_argument(
        "--count",
        type=int,
        default=1,
        help="Number of movies to collect per day",
    )
    parser.add_argument(
        "--config",
        type=str,
        default="schedule.yml",
        help="Path to the schedule YAML file",
    )
    parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Bypass Gemini LLM and use first 10 reviews as fallback",
    )
    parser.add_argument(
        "--next-week",
        action="store_true",
        help="Target next week's cycle rather than current week during mid-week runs",
    )
    args = parser.parse_args()

    dotenv.load_dotenv()

    harden_scraper()

    app = ScraperApp(args.count, args.no_llm, args.config, args.next_week)
    app.run()


if __name__ == "__main__":
    main()

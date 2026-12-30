import argparse
import json
import os
import random
import re
import tempfile
import textwrap
import time
import unicodedata
from datetime import date, timedelta
from functools import lru_cache

import dotenv
import yaml
from google import genai
from letterboxdpy.core.exceptions import AccessDeniedError
from letterboxdpy.core.scraper import Scraper
from letterboxdpy.movie import Movie
from loguru import logger
from pydantic import BaseModel, Field
from wordfreq import zipf_frequency

DEFAULT_MODEL = "gemini-helium"
FALLBACK_MODELS = ("gemini-4-hydrogen", "gemini-3.5-flash-lite")
DEFAULT_LLM_TIMEOUT_MS = 60_000


class GeminiAuthError(RuntimeError):
    """Raised when Gemini API returns a non-retryable authentication or permission error."""


def _parse_fallback_models(
    raw: str | list[str] | tuple[str, ...] | None, primary_model: str
) -> list[str]:
    """Parse, deduplicate, and exclude the primary model from fallback model names."""
    if raw is None or raw == "":
        return []
    candidates = raw.split(",") if isinstance(raw, str) else list(raw)
    result = []
    seen = {primary_model}
    for item in candidates:
        name = item.strip() if isinstance(item, str) else ""
        if name and name not in seen:
            seen.add(name)
            result.append(name)
    return result


_INVISIBLE_TEXT_RE = re.compile(r"[\u200b\u200c\ufeff\u00ad]")
_DASH_TITLE_SPLIT_RE = re.compile(r"\s+[—–-]\s+")
_STRONG_TITLE_SPLIT_RE = re.compile(r"(?:\s*:\s*|\s+vs\.?\s+)", re.IGNORECASE)
_CONJUNCTION_TITLE_SPLIT_RE = re.compile(r"(?:\s+&\s+|\s+and\s+)", re.IGNORECASE)
_LEADING_ARTICLE_RE = re.compile(r"^(?:the|a|an)\s+")
_SINGLE_PLAIN_WORD_RE = re.compile(r"[^\W\d_]+")

# English Zipf frequency thresholds (0 = absent, ~7.7 = "the").
# Single-word segments below the threshold are treated as distinctive title leaks;
# common everyday words above it are exempted to prevent false positives.
_STRONG_SEGMENT_MAX_ZIPF = 4.30
_CONJUNCTION_SEGMENT_MAX_ZIPF = 4.10
_SHORT_SEGMENT_MAX_ZIPF = 3.80


def _is_distinctive_title_segment(segment: str, *, from_conjunction: bool) -> bool:
    """Return True if a title segment is distinctive enough to act as a leak phrase."""
    if not segment or not any(ch.isalpha() for ch in segment):
        return False

    if _SINGLE_PLAIN_WORD_RE.fullmatch(segment):
        if len(segment) < 4:
            return False
        if len(segment) == 4:
            return zipf_frequency(segment, "en") < _SHORT_SEGMENT_MAX_ZIPF
        threshold = (
            _CONJUNCTION_SEGMENT_MAX_ZIPF
            if from_conjunction
            else _STRONG_SEGMENT_MAX_ZIPF
        )
        return zipf_frequency(segment, "en") < threshold

    # Multi-word, hyphenated, or punctuated compounds (e.g. "spider-man", "x-men", "star wars")
    # are kept directly rather than decomposed by wordfreq's tokenizer.
    return len(segment) >= 5


@lru_cache(maxsize=512)
def _extract_title_leak_phrases(title: str) -> tuple[str, ...]:
    """Extract exact, article-stripped, and distinctive multi-part title phrases."""
    t_lower = title.lower()
    t_no_year = re.sub(r"\s*\(\d{4}\)\s*$", "", t_lower).strip()
    if not t_no_year:
        return ()

    phrases: list[str] = []
    seen: set[str] = set()

    def _add(phrase: str) -> None:
        if phrase and phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)

    def _strip_article(segment: str) -> str:
        return _LEADING_ARTICLE_RE.sub("", segment.strip()).strip()

    # Full title and article-stripped full title are never exempted by frequency.
    _add(t_no_year)
    t_no_article = _strip_article(t_no_year)
    if t_no_article != t_no_year and len(t_no_article) >= 4:
        _add(t_no_article)

    dash_parts = _DASH_TITLE_SPLIT_RE.split(t_no_year)
    if len(dash_parts) > 1:
        for dp in dash_parts:
            cleaned = _strip_article(dp)
            if _is_distinctive_title_segment(cleaned, from_conjunction=False):
                _add(cleaned)

    for dp in dash_parts:
        strong_parts = _STRONG_TITLE_SPLIT_RE.split(dp)
        if len(strong_parts) > 1:
            for sp in strong_parts:
                cleaned = _strip_article(sp)
                if _is_distinctive_title_segment(cleaned, from_conjunction=False):
                    _add(cleaned)

        for sp in strong_parts:
            conj_parts = _CONJUNCTION_TITLE_SPLIT_RE.split(sp)
            if len(conj_parts) > 1:
                for cp in conj_parts:
                    cleaned = _strip_article(cp)
                    if _is_distinctive_title_segment(cleaned, from_conjunction=True):
                        _add(cleaned)

    return tuple(phrases)


_COMMON_PUNCT = frozenset(".,!?;:'\"()-–—…/&%$#@+*[]{}<>~`^|\\")
_SELF_PROMO_PATTERNS = (
    re.compile(
        r"https?://|\bwww\.|\b(?:youtu\.be|youtube\.com|tiktok\.com|instagram\.com|"
        r"patreon\.com|substack\.com|linktr\.ee|letterboxd\.com|boxd\.it|"
        r"spotify\.com|vimeo\.com|twitter\.com|x\.com)\b",
        re.IGNORECASE,
    ),
    re.compile(r"\bclick\s+here\b", re.IGNORECASE),
    re.compile(r"\blink\s+in\s+(?:my|our)\s+bio\b", re.IGNORECASE),
    re.compile(
        r"\b(?:check\s+out|watch|read|listen\s+to)\s+(?:my|our)\s+(?:full\s+)?"
        r"(?:review|edit|video|podcast|youtube|channel|ranked|list|essay|"
        r"newsletter|substack|blog|patreon|tiktok|instagram)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:full|more)\s+(?:review|thoughts|discussion)\s+(?:on|in|at)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:episode|ep\.?)\s*#?\d+\b.*\bpodcast\b|\bpodcast\b.*\b(?:episode|ep\.?)\s*#?\d+\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(?:my|our)\s+podcast\b", re.IGNORECASE),
    re.compile(
        r"\b(?:my|our)\s+\d{4}\s+ranked\b|\branked\s+list\s+below\b", re.IGNORECASE
    ),
    re.compile(r"\bsubscribe\s+to\s+(?:my|our)\b", re.IGNORECASE),
)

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


class SelectedClue(BaseModel):
    index: int = Field(description="0-based index from the provided review list.")
    difficulty: int = Field(
        description="Clue position from 1 (hardest opening hook) to 10 (easiest clue)."
    )
    reason: str = Field(
        description="Brief 5-12 word justification for why this clue is engaging, specific, and fits its tier."
    )


class SelectedReviewsSchema(BaseModel):
    sufficient: bool = Field(
        description="True if at least 10 genuinely distinctive, entertaining, non-spoiler English clues exist in the pool; False if the pool is too weak."
    )
    clues: list[SelectedClue] = Field(
        description="Exactly 10 unique clues ordered from difficulty 1 (hardest opening hook) to 10 (easiest), or an empty list if sufficient is False."
    )


class ReviewCurator:
    """Handles interaction with Gemini AI to select and rank movie review clues."""

    def __init__(
        self,
        api_key: str,
        model: str | None = None,
        fallback_models: str | list[str] | tuple[str, ...] | None = FALLBACK_MODELS,
        timeout_ms: int = DEFAULT_LLM_TIMEOUT_MS,
    ):
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY not set.")
        self.client = genai.Client(
            api_key=api_key,
            http_options={"timeout": timeout_ms},
        )
        self.model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self.fallback_models = _parse_fallback_models(fallback_models, self.model)

    @staticmethod
    def _is_non_retryable_auth_error(exc: Exception) -> bool:
        """Return True for Gemini API auth/permission errors that should fail fast."""
        if getattr(exc, "code", None) in (401, 403):
            return True
        msg = str(exc)
        return any(
            token in msg
            for token in (
                "API_KEY_INVALID",
                "API key not valid",
                "UNAUTHENTICATED",
                "PERMISSION_DENIED",
            )
        )

    @staticmethod
    def _contains_phrase(text_lower: str, phrase: str) -> bool:
        if not phrase:
            return False
        pattern = rf"(?<!\w){re.escape(phrase)}(?!\w)"
        return re.search(pattern, text_lower) is not None

    @classmethod
    def _title_leak_phrases(cls, title: str) -> list[str]:
        """Extract exact, article-stripped, and distinctive multi-part title phrases."""
        return list(_extract_title_leak_phrases(title))

    @staticmethod
    def _is_self_promo(text: str) -> bool:
        """Return True if review contains URLs, broken link text, or off-platform plugs."""
        return any(pattern.search(text) for pattern in _SELF_PROMO_PATTERNS)

    @staticmethod
    def _is_clean_english_script(text: str) -> bool:
        """Reject reviews that are mostly non-Latin script, emoji spam, or ASCII art."""
        normalized = unicodedata.normalize("NFKC", text)
        alpha_count = 0
        latin_count = 0
        symbol_count = 0
        non_ws_count = 0

        for ch in normalized:
            if ch.isspace():
                continue
            non_ws_count += 1
            if ch.isalpha():
                alpha_count += 1
                if "LATIN" in unicodedata.name(ch, ""):
                    latin_count += 1
            elif not ch.isdigit() and ch not in _COMMON_PUNCT:
                symbol_count += 1

        if alpha_count > 0 and (alpha_count - latin_count) / alpha_count > 0.25:
            return False

        if latin_count < 12:
            return False

        if non_ws_count > 0 and symbol_count / non_ws_count > 0.40 and latin_count < 25:
            return False

        return True

    @classmethod
    def _is_valid_review(cls, text, author, title):
        """Pure validation for a single review."""
        if not text or not isinstance(text, str):
            return False
        if not author or not isinstance(author, str):
            return False

        # Check raw text first because NFKC expands "…" into "..."
        if text.endswith("…") and len(text) >= 250:
            return False

        normalized = unicodedata.normalize("NFKC", text)
        review_lower = normalized.lower()

        if "this review may contain spoilers" in review_lower:
            return False

        for phrase in cls._title_leak_phrases(title):
            if cls._contains_phrase(review_lower, phrase):
                return False

        if cls._is_self_promo(normalized):
            return False

        if not cls._is_clean_english_script(normalized):
            return False

        return True

    def _pre_filter_reviews(self, reviews_data, title):
        """Strip out obviously bad reviews before LLM call to save tokens."""
        valid = []
        for item in reviews_data:
            review = _normalize_review(item)
            if self._is_valid_review(review["text"], review["author"], title):
                valid.append(review)
        return valid

    @staticmethod
    def _format_candidate(index: int, review: dict) -> str:
        """Format a candidate review with optional popularity rank, likes, and star rating."""
        meta_parts = []
        if review.get("rank") is not None:
            meta_parts.append(f"Rank #{review['rank']}")
        if review.get("likes") is not None:
            meta_parts.append(f"{review['likes']:,} likes")
        if review.get("rating") is not None:
            rating = review["rating"]
            rating_str = f"{int(rating)}" if float(rating).is_integer() else f"{rating}"
            meta_parts.append(f"★{rating_str}")
        meta = f" ({', '.join(meta_parts)})" if meta_parts else ""
        return f"[{index}]{meta} Author: {review['author']}\nReview: {review['text']}"

    def curate_reviews(
        self, title, year, reviews_data, genres=None, directors=None, cast=None
    ):
        """Use Gemini AI to select and rank the best 10 puzzle clues from the review pool."""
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
            self._format_candidate(i, r) for i, r in enumerate(working_pool)
        ]

        metadata_lines = [f"Movie: {title} ({year})"]
        if genres:
            metadata_lines.append(f"Genres: {', '.join(genres)}")
        if directors:
            metadata_lines.append(f"Director(s): {', '.join(directors)}")
        if cast:
            metadata_lines.append(f"Top Cast: {', '.join(cast)}")
        metadata_block = "\n".join(metadata_lines)

        prompt = textwrap.dedent(f"""\
            I am building a trivia game where players guess a movie based on its Letterboxd reviews, revealed one at a time from hardest (Clue 1) to easiest (Clue 10).
            {metadata_block}

            Select exactly 10 unique review indices from the list below to serve as puzzle clues.

            WHAT MAKES A GREAT CLUE:
            - Wit, voice, vivid imagery, clever observations, or sharp emotional specificity that genuinely belongs to this film.
            - Fun Letterboxd-style meta-commentary about watching the movie (e.g. runtime jokes, theater reactions, or clever pop-culture comparisons) IS welcome when it unmistakably reflects the film's vibe.
            - Prefer higher-liked / higher-ranked (lower Rank #) community favorites as a tie-breaker when clue quality is equal.

            CRITICAL CONSTRAINTS:
            - NO GENERIC FILLER OR THROWAWAY REACTIONS: Skip vague praise or reactions that could apply to hundreds of movies, such as "Masterpiece", "10/10", "Great movie", "I need to go for a walk", "white people be crazy", "maybe i do have an attention span", or pure vibes with no tie to this specific film.
            - NO SELF-PROMOTION OR BROKEN REFERENCES: Skip plugs for edits, podcasts, YouTube videos, ranked lists, or "click here" style text.
            - ENGLISH ONLY: Only select reviews written in English.
            - NO MOVIE TITLE: Skip any review that mentions the title, franchise name, or distinctive subtitle.
            - NO SPOILERS: Skip any review that reveals major plot twists or endings.
            - NO DUPLICATES: Every returned index must be unique and within [0, {len(working_pool) - 1}].
            - CHARACTERS / ACTORS / DIRECTORS: Keep character names, actor names, and director names OUT of clues 1-7. They are allowed only in clues 8-10.
            - QUALITY GATE: If fewer than 10 genuinely distinctive, entertaining, non-spoiler English clues exist in the pool, set `sufficient` to false and return an empty `clues` list rather than padding with weak reviews.

            DIFFICULTY ORDERING (1 = Hardest Opening Hook, 10 = Easiest):
            - Clue 1 (Opening Hook): Must be clever, vivid, or intriguing — never generic filler. It should feel hard to guess at first, yet unmistakably about this movie in hindsight.
            - Clues 2-4 (Hard): Unique visual motifs, tonal quirks, atmospheric descriptions, or clever Letterboxd-style humor/meta-commentary tied to the film without naming specifics.
            - Clues 5-7 (Medium): Specific plot premises (without naming characters/cast/directors), recognizable genre riffs, iconic props/settings, or distinctive craft praise.
            - Clues 8-10 (Easy): Famous quotes, unmistakable references, or mentions of the director's style, notable actors, or characters.

            Reviews to choose from:
            {"\n\n".join(reviews_input)}
        """)

        models_to_try = [self.model, *self.fallback_models]
        attempts_per_model = (
            2 if len(models_to_try) >= 3 else (3 if len(models_to_try) == 2 else 5)
        )

        for model_idx, current_model in enumerate(models_to_try):
            for attempt in range(attempts_per_model):
                try:
                    response = self.client.models.generate_content(
                        model=current_model,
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
                    if isinstance(parsed, dict) and parsed.get("sufficient") is False:
                        logger.warning(
                            f"Curator ({current_model}) rejected {title}: pool insufficient for 10 strong clues."
                        )
                        return None

                    raw_clues = (
                        parsed.get("clues", []) if isinstance(parsed, dict) else []
                    )

                    valid_entries = []
                    seen = set()
                    for pos, entry in enumerate(raw_clues):
                        if not isinstance(entry, dict):
                            continue
                        idx = entry.get("index")
                        difficulty = entry.get("difficulty")
                        if (
                            isinstance(idx, int)
                            and not isinstance(idx, bool)
                            and 0 <= idx < len(working_pool)
                            and idx not in seen
                        ):
                            seen.add(idx)
                            sort_key = (
                                difficulty
                                if isinstance(difficulty, int)
                                and not isinstance(difficulty, bool)
                                else 999
                            )
                            valid_entries.append((sort_key, pos, idx))

                    if len(valid_entries) >= 10:
                        valid_entries.sort(key=lambda x: (x[0], x[1]))
                        return [
                            {
                                "text": working_pool[idx]["text"],
                                "author": working_pool[idx]["author"],
                            }
                            for _, _, idx in valid_entries[:10]
                        ]

                    logger.warning(
                        f"Attempt {attempt + 1} ({current_model}) only returned "
                        f"{len(valid_entries)} valid unique clues (expected 10). Retrying..."
                    )
                    if attempt + 1 < attempts_per_model:
                        time.sleep(3)

                except Exception as e:
                    if self._is_non_retryable_auth_error(e):
                        logger.error(
                            f"Non-retryable Gemini API auth error ({current_model}): {e}"
                        )
                        raise GeminiAuthError(
                            f"Non-retryable Gemini API auth error: {e}"
                        ) from e
                    if attempt + 1 < attempts_per_model:
                        wait_time = min(
                            60.0, (2**attempt) * 5.0 + random.uniform(1.0, 3.0)
                        )
                        logger.error(
                            f"LLM attempt {attempt + 1}/{attempts_per_model} ({current_model}) failed: {e}. "
                            f"Waiting {wait_time:.1f}s before retrying..."
                        )
                        time.sleep(wait_time)
                    else:
                        logger.error(
                            f"LLM attempt {attempt + 1}/{attempts_per_model} ({current_model}) failed: {e}."
                        )

            if model_idx + 1 < len(models_to_try):
                logger.warning(
                    f"Model {current_model} exhausted {attempts_per_model} attempts; "
                    f"falling back to {models_to_try[model_idx + 1]}."
                )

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
                [c["name"] for c in m.cast[:10]]
                if hasattr(m, "cast") and m.cast
                else []
            )
            raw_runtime = getattr(m, "runtime", None)
            runtime = (
                raw_runtime
                if isinstance(raw_runtime, int)
                and not isinstance(raw_runtime, bool)
                and raw_runtime > 0
                else None
            )
            raw_imdb_id = getattr(m, "imdb_id", None)
            imdb_id = (
                raw_imdb_id.strip()
                if isinstance(raw_imdb_id, str) and raw_imdb_id.strip().startswith("tt")
                else None
            )

            if not curator:
                logger.info("Bypassing LLM (fallback to first 10 reviews).")
                normalized = [_normalize_review(r) for r in reviews[:10]]
                final_reviews = [
                    {"text": r["text"], "author": r["author"]} for r in normalized
                ]
            else:
                final_reviews = curator.curate_reviews(
                    title,
                    year,
                    reviews,
                    genres=genres,
                    directors=directors,
                    cast=cast[:5],
                )

            if not final_reviews:
                return None

            return {
                "title": title,
                "year": year,
                "runtime": runtime,
                "imdb_id": imdb_id,
                "genres": genres,
                "directors": directors,
                "cast": cast,
                "link": f"https://letterboxd.com/film/{slug}/",
                "poster": m.poster or "",
                "reviews": final_reviews,
            }
        except (AccessDeniedError, GeminiAuthError):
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
        model=None,
        fallback_models=FALLBACK_MODELS,
    ):
        self.count = count
        self.next_week = next_week
        self.provider = MovieProvider()
        self.curator = (
            ReviewCurator(
                os.environ.get("GEMINI_API_KEY"),
                model=model,
                fallback_models=fallback_models,
            )
            if not no_llm
            else None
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

    def recurate_games(self, game_ids: list[int]):
        """Re-scrape and re-curate existing games in history.json (and movie_data.json if present)."""
        if not game_ids:
            raise RuntimeError("No game IDs provided for re-curation.")

        unique_ids = list(dict.fromkeys(game_ids))
        games = self.history.get("games", [])
        existing_ids = {g.get("id") for g in games}
        missing_ids = [gid for gid in unique_ids if gid not in existing_ids]
        if missing_ids:
            raise RuntimeError(
                f"Game ID(s) not found in {self.history_file}: {missing_ids}"
            )

        updated_by_key = {}
        updated_by_id = {}
        failed_ids = []

        for game_id in unique_ids:
            targets = [i for i, g in enumerate(games) if g.get("id") == game_id]
            game_failed = False
            for idx in targets:
                old_entry = games[idx]
                slug = old_entry["slug"]
                logger.info(
                    f"=== Re-curating game #{game_id} ({old_entry.get('title', slug)}) ==="
                )
                data = self.provider.provide_movie_data(slug, self.curator)
                if not data:
                    logger.error(f"Failed to re-curate game #{game_id} ({slug}).")
                    game_failed = True
                    continue

                updated_entry = {
                    "id": old_entry["id"],
                    "date": old_entry["date"],
                    "day": old_entry["day"],
                    "slug": slug,
                    **data,
                }
                games[idx] = updated_entry
                updated_by_key[(game_id, slug)] = updated_entry
                updated_by_id.setdefault(game_id, []).append(updated_entry)
                logger.success(
                    f"Re-curated game #{game_id}: {updated_entry['title']} ({updated_entry['year']})."
                )

            if game_failed:
                failed_ids.append(game_id)

        if updated_by_key:
            self._save_history()
            if os.path.exists(self.output_file):
                with open(self.output_file, "r", encoding="utf-8") as f:
                    output_data = json.load(f)
                movies = output_data.get("movies", {})
                modified = False
                for _day_name, entries in movies.items():
                    if not isinstance(entries, list):
                        continue
                    replacements_used = {}
                    for i, entry in enumerate(entries):
                        eid = entry.get("id")
                        eslug = entry.get("slug")
                        if eslug and (eid, eslug) in updated_by_key:
                            entries[i] = updated_by_key[(eid, eslug)]
                            modified = True
                        elif not eslug and eid in updated_by_id:
                            pos = replacements_used.get(eid, 0)
                            repl_list = updated_by_id[eid]
                            if pos < len(repl_list):
                                entries[i] = repl_list[pos]
                                replacements_used[eid] = pos + 1
                                modified = True
                if modified:
                    _write_json_atomic(self.output_file, output_data, indent=2)
                    logger.success(f"Updated matching games in {self.output_file}.")

        if failed_ids:
            raise RuntimeError(f"Failed to re-curate game ID(s): {failed_ids}")

    def _save_results(self, movies_by_day):
        _write_json_atomic(self.output_file, {"movies": movies_by_day}, indent=2)


def _parse_recurate_ids(raw: str) -> list[int]:
    """Parse a comma-separated list of positive integer game IDs."""
    ids = []
    for token in raw.split(","):
        stripped = token.strip()
        if not stripped:
            continue
        if not stripped.isdigit() or int(stripped) < 1:
            raise ValueError(
                f"Invalid game ID '{stripped}': expected positive integers separated by commas."
            )
        ids.append(int(stripped))
    if not ids:
        raise ValueError("No valid game IDs provided in --recurate-ids.")
    return ids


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
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help=f"Primary Gemini model (defaults to GEMINI_MODEL env var or {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--fallback-model",
        "--fallback-models",
        dest="fallback_models",
        type=str,
        default=",".join(FALLBACK_MODELS),
        help=(
            f"Comma-separated fallback Gemini models on API errors "
            f"(default: {','.join(FALLBACK_MODELS)}; pass empty string to disable)"
        ),
    )
    parser.add_argument(
        "--recurate-ids",
        type=str,
        default=None,
        help="Comma-separated game IDs in history.json to re-scrape and re-curate instead of running the weekly schedule",
    )
    args = parser.parse_args()

    game_ids = None
    if args.recurate_ids is not None:
        try:
            game_ids = _parse_recurate_ids(args.recurate_ids)
        except ValueError as e:
            parser.error(str(e))

    dotenv.load_dotenv()

    harden_scraper()

    app = ScraperApp(
        args.count,
        args.no_llm,
        args.config,
        args.next_week,
        model=args.model,
        fallback_models=args.fallback_models,
    )
    if game_ids is not None:
        app.recurate_games(game_ids)
    else:
        app.run()


if __name__ == "__main__":
    main()

import json
import os
import subprocess
from datetime import date

import pytest
from bs4 import BeautifulSoup
from letterboxdpy.core.exceptions import AccessDeniedError

from scraper import (
    DEFAULT_LLM_TIMEOUT_MS,
    DEFAULT_MODEL,
    FALLBACK_MODELS,
    GeminiAuthError,
    MovieProvider,
    ReviewCurator,
    Scraper,
    ScraperApp,
    _parse_fallback_models,
    _parse_recurate_ids,
    _write_json_atomic,
    harden_scraper,
)


def test_game_id_logic():
    # April 10, 2026 is Day 0. April 11 is Day 1.
    assert ScraperApp._game_id_for_date(date(2026, 4, 11)) == 1
    assert ScraperApp._game_id_for_date(date(2026, 4, 10)) == 0


def test_display_date_for_day(mocker):
    # Case 1: "today" is Sunday, April 12, 2026.
    # Targets the upcoming week: Monday April 13 to Sunday April 19.
    mock_date = mocker.patch("scraper.date")
    mock_date.today.return_value = date(2026, 4, 12)
    mock_date.side_effect = lambda *args, **kwargs: date(*args, **kwargs)

    # Monday should be tomorrow (April 13)
    d = ScraperApp._display_date_for_day("monday")
    assert d == date(2026, 4, 13)

    # Sunday should be the concluding Sunday of the upcoming cycle (April 19)
    d_sun = ScraperApp._display_date_for_day("sunday")
    assert d_sun == date(2026, 4, 19)

    # Case 2: Mid-week run on Wednesday, October 14, 2026.
    # Should target the current week: Monday Oct 12 to Sunday Oct 18.
    mock_date.today.return_value = date(2026, 10, 14)
    assert ScraperApp._display_date_for_day("monday") == date(2026, 10, 12)
    assert ScraperApp._display_date_for_day("wednesday") == date(2026, 10, 14)
    assert ScraperApp._display_date_for_day("sunday") == date(2026, 10, 18)

    # Case 3: Mid-week run with next_week=True.
    # Shifts target to the next week: Monday Oct 19 to Sunday Oct 25.
    assert ScraperApp._display_date_for_day("monday", next_week=True) == date(
        2026, 10, 19
    )
    assert ScraperApp._display_date_for_day("wednesday", next_week=True) == date(
        2026, 10, 21
    )


def test_history_deduplication_and_multi_count(mocker, tmp_path):
    mocker.patch("scraper.jitter_sleep")
    mock_date = mocker.patch("scraper.date")
    mock_date.today.return_value = date(2026, 4, 12)  # Sunday -> Monday Apr 13 = ID 3
    mock_date.side_effect = lambda *args, **kwargs: date(*args, **kwargs)

    test_history = str(tmp_path / "test_history.json")
    with open(test_history, "w", encoding="utf-8") as f:
        json.dump(
            {
                "games": [
                    {
                        "id": 3,
                        "date": "2026-04-13",
                        "day": "monday",
                        "slug": "old-slug",
                        "title": "Old Movie",
                    }
                ]
            },
            f,
        )

    app = ScraperApp(count=2, no_llm=True)
    app.history_file = test_history
    app.output_file = str(tmp_path / "movie_data.json")
    app.history = app._load_history()
    app.days_mapping = {"monday": "http://fake.url/list"}

    mocker.patch.object(
        app.provider,
        "get_list_slugs",
        return_value=["old-slug", "new-slug-1", "new-slug-2"],
    )
    mocker.patch.object(
        app.provider,
        "provide_movie_data",
        side_effect=lambda slug, _curator: {
            "title": f"Title {slug}",
            "year": 2024,
            "genres": ["Drama"],
            "directors": [],
            "cast": [],
            "link": f"https://letterboxd.com/film/{slug}/",
            "poster": "",
            "reviews": [{"text": "Great clue text here", "author": "User"}] * 10,
        },
    )

    app.run()

    with open(test_history, encoding="utf-8") as f:
        data = json.load(f)
    # Old entry for ID 3 replaced, both new movies for ID 3 preserved
    assert len(data["games"]) == 2
    assert {g["slug"] for g in data["games"]} == {"new-slug-1", "new-slug-2"}
    assert all(g["id"] == 3 for g in data["games"])


def _clues_payload(indices_and_difficulties=None, sufficient=True):
    if indices_and_difficulties is None:
        indices_and_difficulties = [(i, i + 1) for i in range(10)]
    return json.dumps(
        {
            "sufficient": sufficient,
            "clues": [
                {
                    "index": idx,
                    "difficulty": diff,
                    "reason": "Vivid film-specific clue",
                }
                for idx, diff in indices_and_difficulties
            ],
        }
    )


def test_review_validation():
    curator = ReviewCurator(api_key="fake_key")
    # Title mentions should be rejected (case insensitive)
    assert (
        curator._is_valid_review("I love Inception!", "Author", "Inception (2010)")
        is False
    )
    assert (
        curator._is_valid_review("inception is great", "Author", "Inception (2010)")
        is False
    )
    # Normal review passes
    assert (
        curator._is_valid_review("A dream within a dream", "Author", "Inception (2010)")
        is True
    )
    # Word-boundary checks avoid starving short titles like "It"
    assert (
        curator._is_valid_review(
            "This film is lit and gripping throughout", "Author", "It (2017)"
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "I watched it yesterday and loved every scene", "Author", "It (2017)"
        )
        is False
    )
    # Article-stripped title leaks are rejected for non-trivial titles
    assert (
        curator._is_valid_review(
            "Enter the Matrix simulation now", "Author", "The Matrix (1999)"
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "A bold sci-fi action film with trench coats", "Author", "The Matrix (1999)"
        )
        is True
    )


def test_review_validation_title_segments_and_generic_words():
    curator = ReviewCurator(api_key="fake_key")
    # Distinctive franchise/subtitle segments are rejected
    assert (
        curator._is_valid_review(
            "Guy next to me wore a deadpool graphic tee",
            "Author",
            "Deadpool & Wolverine",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Spider-Man swings between skyscrapers with heart",
            "Author",
            "Spider-Man: No Way Home",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "An exuberant multiverse reunion full of laughs",
            "Author",
            "Spider-Man: No Way Home",
        )
        is True
    )
    # Generic title words are not falsely blocked
    assert (
        curator._is_valid_review(
            "A sweeping drama about love and grief by the ocean",
            "Author",
            "Love of Your Life",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "A rare moment of peace amidst all the spectacle",
            "Author",
            "War and Peace",
        )
        is True
    )


def test_title_leak_phrases_wordfreq_and_delimiters():
    curator = ReviewCurator(api_key="fake_key")

    # Newly exempted common English segments that were previously falsely blocked
    common_allowed = [
        ("Mission: Impossible", "An impossible stunt sequence carried by charm"),
        ("Mission: Impossible", "A tight espionage mission with great pacing"),
        ("Secrets & Lies", "Family secrets simmer beneath every quiet dinner"),
        ("Dazed and Confused", "Everyone feels slightly confused about the future"),
        ("Beauty and the Beast", "Pure visual beauty in every hand-drawn frame"),
        ("Beauty and the Beast", "This director is a beast behind the camera"),
        ("Sense and Sensibility", "Sharp comic sense elevates the period drama"),
        ("The Sound and the Fury", "The sound design rattles the entire theater"),
        ("The Sound and the Fury", "Pure cinematic fury from start to finish"),
        ("Crime and Punishment", "A bleak crime tale with moral weight"),
        ("Crime and Punishment", "No easy punishment saves these flawed characters"),
        ("A Silent Voice: The Movie", "The movie left the whole room speechless"),
    ]
    for title, review in common_allowed:
        assert curator._is_valid_review(review, "Author", title) is True, (
            f"Expected valid for {title!r}: {review!r}"
        )

    # Colon + dash franchise prefix is preserved while common sub-words stay allowed
    assert (
        curator._is_valid_review(
            "Best entry since the first Mission: Impossible outing",
            "Author",
            "Mission: Impossible - Fallout",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Dealing with the fallout of one bad choice",
            "Author",
            "Mission: Impossible - Fallout",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Pulls off an impossible helicopter chase",
            "Author",
            "Mission: Impossible - Fallout",
        )
        is True
    )

    # Rare 4-letter segments are now caught; common 4-letter words and years are not
    assert (
        curator._is_valid_review(
            "Massive sandworms on dune look unbelievable",
            "Author",
            "Dune: Part Two",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Best solo thor adventure in years",
            "Author",
            "Thor: Ragnarok",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Classic acme cartoon physics brought to live action",
            "Author",
            "Coyote vs. Acme",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Glowing neon grid aesthetics straight out of tron",
            "Author",
            "Tron: Legacy",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "A dazzling sci-fi epic made in 2001 wouldn't feel this fresh",
            "Author",
            "2001: A Space Odyssey",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "Every love scene feels honest and tender",
            "Author",
            "Love and Mercy",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "Relentlessly fast editing keeps your pulse up",
            "Author",
            "Fast & Furious",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "Glad I did not pay the full bill for a matinee",
            "Author",
            "Kill Bill: Vol. 1",
        )
        is True
    )

    # Hyphenated compound franchises are not weakened by wordfreq tokenization
    assert (
        curator._is_valid_review(
            "My favorite x-men prequel by a mile",
            "Author",
            "X-Men: First Class",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Easily the funniest spider-man outing yet",
            "Author",
            "Spider-Man: No Way Home",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Lighthearted ant-man heist energy throughout",
            "Author",
            "Ant-Man and the Wasp",
        )
        is False
    )

    # Conjunction proper nouns and nested colon + conjunction segments are caught
    assert (
        curator._is_valid_review(
            "Peak buddy road energy like thelma all over again",
            "Author",
            "Thelma & Louise",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Peak buddy road energy with louise stealing scenes",
            "Author",
            "Thelma & Louise",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Stop-motion charm with gromit doing all the heavy lifting",
            "Author",
            "Wallace & Gromit: The Curse of the Were-Rabbit",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Stoner comedy perfection whenever harold loses his cool",
            "Author",
            "Harold & Kumar Go to White Castle",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Baby grogu steals every single frame of this adventure",
            "Author",
            "Star Wars: The Mandalorian and Grogu",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "A lone mandalorian bounty hunter takes center stage",
            "Author",
            "Star Wars: The Mandalorian and Grogu",
        )
        is False
    )

    # Non-English / rare proper nouns are caught while generic companion segments stay allowed
    assert (
        curator._is_valid_review(
            "Mythic silent spectacle centered on siegfried and fate",
            "Author",
            "Die Nibelungen: Siegfried",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Poetic meditation reminiscent of nostos in its pacing",
            "Author",
            "Nostos: The Return",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "A quiet return to handmade filmmaking",
            "Author",
            "Nostos: The Return",
        )
        is True
    )

    # Single-word common titles remain strictly blocked on full/article-stripped title
    assert (
        curator._is_valid_review(
            "Chilling portrayal of a lone witch in the woods",
            "Author",
            "The Witch",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "A quiet meditation on finding peace after grief",
            "Author",
            "Peace",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Every shadow in the hallway feels alive",
            "Author",
            "Shadow",
        )
        is False
    )


def test_review_validation_self_promo_vs_meta_commentary():
    curator = ReviewCurator(api_key="fake_key")
    # Self-promotion / broken links / URLs are rejected
    assert (
        curator._is_valid_review(
            "what a privilege to feel. click here to see an edit i made",
            "dima",
            "Love of Your Life",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Great western atmosphere. Full discussion on ep 233 of my podcast SLEAZOIDS.",
            "User",
            "Once Upon a Time in the West",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Solid comedy. Check out my 2026 ranked list below!",
            "User",
            "Little Brother",
        )
        is False
    )
    assert (
        curator._is_valid_review(
            "Watch my full thoughts at https://youtube.com/watch?v=abc",
            "User",
            "Some Movie",
        )
        is False
    )
    # Fun Letterboxd meta-commentary MUST be kept
    assert (
        curator._is_valid_review(
            "if they had a podcast I would totally listen to it",
            "User",
            "Before Sunrise",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "this is what happens when we let men have podcasts",
            "User",
            "Bugonia",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "bro just ask for her instagram it’s not that hard????",
            "User",
            "Before Sunrise",
        )
        is True
    )
    # "awwww." must not trigger the www. domain filter, while real www. URLs are rejected
    assert (
        curator._is_valid_review(
            "awwww. the big bear and the little mouse are friends.",
            "User",
            "Ernest & Celestine",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "Check out www.myblog.com for full thoughts",
            "User",
            "Some Movie",
        )
        is False
    )


def test_review_validation_scripts_emoji_and_truncation():
    curator = ReviewCurator(api_key="fake_key")
    # Non-Latin script rejected
    assert (
        curator._is_valid_review(
            "Этот фильм просто невероятный шедевр кино",
            "User",
            "Some Movie",
        )
        is False
    )
    # Stylized Unicode English fonts accepted via NFKC normalization
    assert (
        curator._is_valid_review(
            "𝙏𝙝𝙚 𝙜𝙧𝙚𝙖𝙩𝙚𝙨𝙩 𝙩𝙧𝙞𝙘𝙠 𝙋𝙞𝙭𝙖𝙧 𝙚𝙫𝙚𝙧 𝙥𝙪𝙡𝙡𝙚𝙙 𝙬𝙖𝙨 𝙘𝙤𝙣𝙫𝙞𝙣𝙘𝙞𝙣𝙜 𝙩𝙝𝙚 𝙬𝙤𝙧𝙡𝙙 𝙩𝙝𝙖𝙩 𝙘𝙤𝙘𝙠𝙧𝙤𝙖𝙘𝙝𝙚𝙨 𝙘𝙖𝙣 𝙗𝙚 𝙘𝙪𝙩𝙚.",
            "User",
            "WALL·E",
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "all the leaves are brown ᵃˡˡ ᵗʰᵉ ˡᵉᵃᵛᵉˢ ᵃʳᵉ ᵇʳᵒʷⁿ",
            "User",
            "Chungking Express",
        )
        is True
    )
    # Stylized Unicode title leak still rejected after NFKC normalization
    assert (
        curator._is_valid_review(
            "I loved 𝙄𝙣𝙘𝙚𝙥𝙩𝙞𝙤𝙣 so much",
            "User",
            "Inception (2010)",
        )
        is False
    )
    # Emoji wall with very few Latin letters rejected
    assert (
        curator._is_valid_review(
            "Miguel: 😭😢😩😫😢😭💙😭💙😩😰😭💙",
            "User",
            "Coco",
        )
        is False
    )
    # Normal review with compound emoji accepted
    assert (
        curator._is_valid_review(
            "Pure chaos in the kitchen and I loved every second 👨🏽‍🍳",
            "User",
            "Boiling Point",
        )
        is True
    )
    # Long server-truncated review rejected; short stylistic "…" and ASCII "..." accepted
    assert curator._is_valid_review("x" * 260 + "…", "User", "Some Movie") is False
    assert (
        curator._is_valid_review(
            "A page-turner. Her and that damn camera…", "User", "Some Movie"
        )
        is True
    )
    assert (
        curator._is_valid_review(
            "she's bound to snap one of these days...", "User", "Some Movie"
        )
        is True
    )
    # Spoiler boilerplate rejected
    assert (
        curator._is_valid_review(
            "This review may contain spoilers. Let us talk about it.",
            "User",
            "Some Movie",
        )
        is False
    )


def test_curate_reviews_retry_with_backoff(mocker):
    mocker.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key"})
    mock_genai = mocker.patch("scraper.genai.Client")
    mock_sleep = mocker.patch("scraper.time.sleep")
    client = mock_genai.return_value

    mock_resp = mocker.MagicMock()
    # Intentionally shuffled order to verify sorting by difficulty
    mock_resp.text = _clues_payload(
        [
            (9, 10),
            (0, 1),
            (4, 5),
            (1, 2),
            (2, 3),
            (3, 4),
            (5, 6),
            (6, 7),
            (7, 8),
            (8, 9),
        ]
    )

    # First call fails with 503, second call succeeds on primary model
    client.models.generate_content.side_effect = [
        RuntimeError("503 UNAVAILABLE"),
        mock_resp,
    ]

    curator = ReviewCurator(api_key="fake-key")
    reviews_data = [
        {
            "text": f"Distinctive review clue number {i}",
            "author": f"User {i}",
            "rank": i + 1,
            "likes": 5972 if i == 0 else 100,
            "rating": 4.5,
        }
        for i in range(15)
    ]
    result = curator.curate_reviews(
        "Test Movie",
        2024,
        reviews_data,
        genres=["Drama"],
        directors=["Jane Director"],
        cast=["Actor One"],
    )

    assert result is not None
    assert len(result) == 10
    assert result[0] == {
        "text": "Distinctive review clue number 0",
        "author": "User 0",
    }
    assert result[9] == {
        "text": "Distinctive review clue number 9",
        "author": "User 9",
    }
    assert client.models.generate_content.call_count == 2
    call_kwargs = client.models.generate_content.call_args_list[0].kwargs
    assert call_kwargs["model"] == DEFAULT_MODEL == "gemini-helium"
    assert "Genres: Drama" in call_kwargs["contents"]
    assert "Director(s): Jane Director" in call_kwargs["contents"]
    assert "Top Cast: Actor One" in call_kwargs["contents"]
    assert "(Rank #1, 5,972 likes, ★4.5)" in call_kwargs["contents"]
    assert mock_sleep.called


def test_review_curator_client_timeout_and_fallback_parsing(mocker):
    mock_genai = mocker.patch("scraper.genai.Client")
    curator = ReviewCurator(api_key="fake-key")
    assert mock_genai.call_args.kwargs == {
        "api_key": "fake-key",
        "http_options": {"timeout": DEFAULT_LLM_TIMEOUT_MS},
    }
    assert curator.model == DEFAULT_MODEL
    assert curator.fallback_models == list(FALLBACK_MODELS)

    assert _parse_fallback_models("", DEFAULT_MODEL) == []
    assert _parse_fallback_models(None, DEFAULT_MODEL) == []
    assert _parse_fallback_models(
        " gemini-helium, gemini-4-hydrogen , gemini-4-hydrogen, gemini-3.5-flash-lite ",
        "gemini-helium",
    ) == ["gemini-4-hydrogen", "gemini-3.5-flash-lite"]


def test_curate_reviews_three_tier_fallback(mocker):
    mock_genai = mocker.patch("scraper.genai.Client")
    mocker.patch("scraper.time.sleep")
    client = mock_genai.return_value

    good_resp = mocker.MagicMock()
    good_resp.text = _clues_payload()
    reviews_data = [
        (f"Distinctive review clue number {i}", f"User {i}") for i in range(12)
    ]

    # Case 1: primary fails twice -> succeeds on gemini-4-hydrogen
    client.models.generate_content.side_effect = [
        RuntimeError("503 primary 1"),
        RuntimeError("503 primary 2"),
        good_resp,
    ]
    curator = ReviewCurator(api_key="fake-key")
    result = curator.curate_reviews("Test Movie", 2024, reviews_data)
    assert result is not None and len(result) == 10
    assert [
        c.kwargs["model"] for c in client.models.generate_content.call_args_list
    ] == [
        DEFAULT_MODEL,
        DEFAULT_MODEL,
        FALLBACK_MODELS[0],
    ]

    # Case 2: primary and gemini-4-hydrogen fail twice each -> succeeds on gemini-3.5-flash-lite
    client.models.generate_content.reset_mock()
    client.models.generate_content.side_effect = [
        RuntimeError("503 primary 1"),
        RuntimeError("503 primary 2"),
        RuntimeError("503 hydrogen 1"),
        RuntimeError("503 hydrogen 2"),
        good_resp,
    ]
    result = curator.curate_reviews("Test Movie", 2024, reviews_data)
    assert result is not None and len(result) == 10
    assert [
        c.kwargs["model"] for c in client.models.generate_content.call_args_list
    ] == [
        DEFAULT_MODEL,
        DEFAULT_MODEL,
        FALLBACK_MODELS[0],
        FALLBACK_MODELS[0],
        FALLBACK_MODELS[1],
    ]


def test_curate_reviews_fails_fast_on_auth_error(mocker):
    mock_genai = mocker.patch("scraper.genai.Client")
    mock_sleep = mocker.patch("scraper.time.sleep")
    client = mock_genai.return_value
    curator = ReviewCurator(api_key="bad-key")
    reviews_data = [
        (f"Distinctive review clue number {i}", f"User {i}") for i in range(12)
    ]

    # 400 API_KEY_INVALID message fails fast without sleeping or falling back
    client.models.generate_content.side_effect = RuntimeError(
        "400 INVALID_ARGUMENT. API key not valid. API_KEY_INVALID"
    )
    with pytest.raises(GeminiAuthError):
        curator.curate_reviews("Test Movie", 2024, reviews_data)
    assert client.models.generate_content.call_count == 1
    mock_sleep.assert_not_called()

    # Numeric 401 code also fails fast and propagates out of provide_movie_data
    class FakeAuthExc(Exception):
        code = 401

    client.models.generate_content.reset_mock()
    client.models.generate_content.side_effect = FakeAuthExc("Unauthorized")
    mocker.patch("scraper.jitter_sleep")
    mock_movie = mocker.patch("scraper.Movie")
    m = mock_movie.return_value
    m.title = "Test Movie"
    m.year = 2024
    m.genres = []
    m.crew = {}
    m.cast = []
    m.poster = ""
    provider = MovieProvider()
    mocker.patch.object(provider, "fetch_paginated_reviews", return_value=reviews_data)

    with pytest.raises(GeminiAuthError):
        provider.provide_movie_data("test-movie", curator=curator)
    assert client.models.generate_content.call_count == 1
    mock_sleep.assert_not_called()


def test_curate_reviews_respects_insufficient_flag_without_retry(mocker):
    mock_genai = mocker.patch("scraper.genai.Client")
    mocker.patch("scraper.time.sleep")
    client = mock_genai.return_value

    reject_resp = mocker.MagicMock()
    reject_resp.text = _clues_payload([], sufficient=False)
    client.models.generate_content.return_value = reject_resp

    curator = ReviewCurator(api_key="fake-key")
    reviews_data = [
        (f"Generic filler review number {i}", f"User {i}") for i in range(12)
    ]
    assert curator.curate_reviews("Weak Movie", 2024, reviews_data) is None
    assert client.models.generate_content.call_count == 1


def test_curate_reviews_deduplicates_and_prefilters_full_pool(mocker):
    mock_genai = mocker.patch("scraper.genai.Client")
    mocker.patch("scraper.time.sleep")
    client = mock_genai.return_value

    bad_resp = mocker.MagicMock()
    bad_resp.text = _clues_payload(
        [
            (0, 1),
            (0, 2),
            (99, 3),
            (True, 4),
            (1, 5),
            (2, 6),
            (3, 7),
            (4, 8),
            (5, 9),
            (6, 10),
            (7, 11),
            (8, 12),
        ]
    )
    good_resp = mocker.MagicMock()
    good_resp.text = _clues_payload([(i * 2, i + 1) for i in range(10)])
    client.models.generate_content.side_effect = [bad_resp, good_resp]

    curator = ReviewCurator(api_key="fake-key")
    # 35 invalid reviews before 20 valid reviews proves pre-filtering runs before slicing
    reviews_data = [("I love Inception so much", f"Bad {i}") for i in range(35)] + [
        (f"Valid dream clue number {i}", f"Good {i}") for i in range(20)
    ]
    result = curator.curate_reviews("Inception", 2010, reviews_data)

    assert result is not None
    assert len(result) == 10
    assert result[0] == {"text": "Valid dream clue number 0", "author": "Good 0"}
    assert result[1] == {"text": "Valid dream clue number 2", "author": "Good 2"}
    assert client.models.generate_content.call_count == 2


def test_extract_review_text_keeps_spaces_around_inline_tags():
    html = (
        '<div class="body-text">'
        "<p>From the <em>first</em>\u200b line.\xa0<br>Second line.</p>"
        "<p>Final note 👨🏽\u200d🍳.</p>"
        "</div>"
    )
    soup = BeautifulSoup(html, "lxml")
    body = soup.select_one(".body-text")
    assert (
        MovieProvider._extract_review_text(body)
        == "From the first line. Second line. Final note 👨🏽\u200d🍳."
    )


def test_provide_movie_data_filters_themes_from_genres(mocker):
    mocker.patch("scraper.jitter_sleep")
    mock_movie = mocker.patch("scraper.Movie")
    m = mock_movie.return_value
    m.title = "Inglourious Basterds"
    m.year = 2009
    m.genres = [
        {"type": "genre", "name": "War"},
        {"type": "genre", "name": "Drama"},
        {"type": "theme", "name": "Nazis and World War II"},
        {"type": "mini-theme", "name": "Gritty crime"},
        {"name": "LegacyGenre"},
    ]
    m.crew = {"director": [{"name": "Quentin Tarantino"}]}
    m.cast = [{"name": "Brad Pitt"}]
    m.poster = "https://example.com/poster.jpg"

    provider = MovieProvider()
    mocker.patch.object(
        provider,
        "fetch_paginated_reviews",
        return_value=[(f"Clue {i} about the film", f"User {i}") for i in range(12)],
    )

    data = provider.provide_movie_data("inglourious-basterds", curator=None)
    assert data is not None
    assert data["genres"] == ["War", "Drama", "LegacyGenre"]
    # MagicMock attributes for runtime and imdb_id safely normalize to None
    assert data["runtime"] is None
    assert data["imdb_id"] is None


def test_provide_movie_data_enriches_runtime_imdb_id_and_top_10_cast(mocker):
    mocker.patch("scraper.jitter_sleep")
    mock_movie = mocker.patch("scraper.Movie")
    m = mock_movie.return_value
    m.title = "Inception"
    m.year = 2010
    m.runtime = 148
    m.imdb_id = " tt1375666 "
    m.genres = [{"type": "genre", "name": "Science Fiction"}]
    m.crew = {"director": [{"name": "Christopher Nolan"}]}
    m.cast = [{"name": f"Actor {i}"} for i in range(1, 13)]
    m.poster = "https://example.com/poster.jpg"

    provider = MovieProvider()
    mocker.patch.object(
        provider,
        "fetch_paginated_reviews",
        return_value=[(f"Clue {i} about the film", f"User {i}") for i in range(12)],
    )
    mock_curator = mocker.MagicMock()
    mock_curator.curate_reviews.return_value = [
        {"text": f"Clue {i}", "author": f"U{i}"} for i in range(10)
    ]

    data = provider.provide_movie_data("inception", curator=mock_curator)
    assert data is not None
    assert data["runtime"] == 148
    assert data["imdb_id"] == "tt1375666"
    assert len(data["cast"]) == 10
    assert data["cast"][-1] == "Actor 10"
    # Curator prompt still receives only top 5 billed actors
    assert len(mock_curator.curate_reviews.call_args.kwargs["cast"]) == 5

    # Invalid runtime/imdb_id values fall back to None
    for bad_runtime, bad_imdb_id in [
        (True, "invalid-id"),
        (0, "   "),
        (-5, ""),
        ("148", "tt1375666"),
    ]:
        m.runtime = bad_runtime
        m.imdb_id = bad_imdb_id
        data_invalid = provider.provide_movie_data("inception", curator=None)
        assert data_invalid["runtime"] is None
        if bad_imdb_id.strip().startswith("tt"):
            assert data_invalid["imdb_id"] == bad_imdb_id.strip()
        else:
            assert data_invalid["imdb_id"] is None


def test_access_denied_propagates(mocker):
    mocker.patch(
        "scraper.Scraper.get_page", side_effect=AccessDeniedError("403 forbidden")
    )
    with pytest.raises(AccessDeniedError):
        MovieProvider.get_list_slugs("https://letterboxd.com/films/")

    with pytest.raises(AccessDeniedError):
        MovieProvider.fetch_paginated_reviews("inception")


def test_scraper_app_rejects_corrupt_history_and_empty_schedule(tmp_path):
    bad_history = tmp_path / "bad_history.json"
    bad_history.write_text("{not valid json", encoding="utf-8")

    app = ScraperApp(count=1, no_llm=True)
    app.history_file = str(bad_history)
    with pytest.raises(RuntimeError, match="Failed to parse existing"):
        app._load_history()

    app.history_file = str(tmp_path / "missing_history.json")
    app.days_mapping = {}
    with pytest.raises(RuntimeError, match="empty"):
        app.run()


def test_full_scrape_integration(mocker, tmp_path):
    mocker.patch("scraper.jitter_sleep")

    # 1. Mock movie data (Letterboxdpy Movie class)
    mock_movie = mocker.patch("scraper.Movie")
    m = mock_movie.return_value
    m.title = "Test Movie"
    m.year = "2024"
    m.genres = [{"type": "genre", "name": "Action"}]
    m.crew = {"director": [{"name": "Christopher Nolan"}]}
    m.cast = [{"name": "Leo"}]
    m.poster = "https://example.com/poster.jpg"

    # 2. Mock list slug fetching (Letterboxdpy Scraper.get_page)
    mock_get_page = mocker.patch("scraper.Scraper.get_page")
    mock_dom = mocker.MagicMock()
    # Mock behavior for pagination and then items (page 1 DOM is reused)
    mock_dom.select.side_effect = [
        [],  # paginate-pages
        [
            mocker.MagicMock(**{"get.return_value": "/film/test-slug-1/"}),
            mocker.MagicMock(**{"get.return_value": "/film/test-slug-2/"}),
        ],
    ]
    mock_get_page.return_value = mock_dom

    # 3. Mock Gemini response (google-genai) returning structured clues
    mock_genai = mocker.patch("scraper.genai.Client")
    client = mock_genai.return_value
    mock_response = mocker.MagicMock()
    mock_response.text = _clues_payload()
    client.models.generate_content.return_value = mock_response

    # 4. Setup App with duplicate list URL across two days to verify caching
    mocker.patch.dict(os.environ, {"GEMINI_API_KEY": "fake-key-for-testing"})
    test_history = str(tmp_path / "test_history.json")
    mocker.patch("scraper.ScraperApp._load_history", return_value={"games": []})

    app = ScraperApp(count=1, no_llm=False)
    app.history_file = test_history
    app.output_file = str(tmp_path / "test_movie_data.json")
    app.days_mapping = {
        "monday": "http://fake.url/list",
        "tuesday": "http://fake.url/list",
    }

    mock_loop_date = mocker.patch("scraper.date")
    mock_loop_date.today.return_value = date(2026, 4, 12)
    mock_loop_date.side_effect = lambda *args, **kwargs: date(*args, **kwargs)

    mocker.patch.object(
        MovieProvider,
        "fetch_paginated_reviews",
        return_value=[
            {
                "text": f"Distinctive clue number {i}",
                "author": f"Author {i}",
                "rank": i + 1,
                "rating": 4.0,
            }
            for i in range(20)
        ],
    )

    app.run()

    # Page 1 fetched once across both days because of slug caching + DOM reuse
    assert mock_get_page.call_count == 1
    assert os.path.exists(test_history)
    with open(test_history, "r", encoding="utf-8") as f:
        data = json.load(f)

    assert "games" in data
    assert len(data["games"]) == 2
    assert {g["id"] for g in data["games"]} == {3, 4}
    assert {g["slug"] for g in data["games"]} == {"test-slug-1", "test-slug-2"}
    assert all(len(g["reviews"]) == 10 for g in data["games"])
    assert all(
        set(r.keys()) == {"text", "author"} for g in data["games"] for r in g["reviews"]
    )


def test_fetch_paginated_reviews_parsing_bounds_and_pagination(mocker):
    mocker.patch("scraper.jitter_sleep")

    def make_article(
        text=None,
        data_person=None,
        displayname=None,
        body_classes="body-text js-review-body js-collapsible-text",
        art_classes="production-viewing",
        rating_html="",
        extra_body_html="",
        body_attrs="",
        inner_body_html=None,
        pre_body_html="",
        likes=None,
    ):
        attrs = f' data-person="{data_person}"' if data_person else ""
        name_html = (
            f'<span class="displayname">{displayname}</span>' if displayname else ""
        )
        if inner_body_html is not None:
            body_html = (
                f'<div class="{body_classes}"{body_attrs}>{inner_body_html}</div>'
            )
        elif text is not None:
            body_html = f'<div class="{body_classes}"{body_attrs}><p>{text}</p>{extra_body_html}</div>'
        else:
            body_html = ""
        likes_html = (
            f'<p class="like-link-target" data-count="{likes}"></p>'
            if likes is not None
            else ""
        )
        return (
            f'<article class="{art_classes}"{attrs}>'
            f"{name_html}{rating_html}{pre_body_html}{body_html}{likes_html}</article>"
        )

    # Page 1 has exactly 12 articles so page 2 is fetched
    page1_articles = [
        make_article("a" * 19, data_person="TooShort"),  # 19 chars: rejected
        make_article(
            "b" * 20,
            data_person="MinBound",
            body_attrs=' lang="en"',
            likes=5972,
            rating_html='<span class="inline-rating"><title>★★★★½</title></span>',
        ),  # 20 chars + js-collapsible-text: accepted, rating 4.5, likes 5972
        make_article(
            "c" * 500,
            displayname="DisplayAuthor",
            rating_html='<span class="rating rated-9">★★★★½</span>',
        ),  # 500 chars + missing lang: accepted, rating 4.5
        make_article("d" * 501, data_person="TooLong"),  # 501 chars: rejected
        make_article(None, data_person="NoBody"),  # missing .body-text: skipped
        make_article("Duplicate review text across pages", data_person="First"),
        make_article("Unknown author review clue text"),  # fallback to "Unknown"
        make_article(
            "Check out this <a href='https://example.com'>cool edit</a> I made",
            data_person="HasLink",
        ),  # paragraph <a> rejected
        make_article(
            "Huge plot twist happens in the final act of the film",
            data_person="LiveSpoiler",
            pre_body_html='<p class="body-text js-spoiler-container"><em>This review may contain spoilers.</em></p>',
            body_attrs=' hidden data-js-reveal-on-trigger="spoiler.reveal"',
        ),  # live spoiler markup rejected
        make_article(
            "Wait until you see the ending here really",
            data_person="HiddenSpoiler",
            art_classes="production-viewing hidden-spoilers",
        ),  # hidden-spoilers article rejected
        make_article(
            data_person="CollapsedBody",
            inner_body_html='<div class="collapsed-text"><p>A long essay that got cut off mid sentence here</p></div>',
        ),  # nested collapsed-text rejected
        make_article(
            "w" * 260 + "…",
            data_person="LongEllipsis",
        ),  # long trailing … rejected
    ]
    assert len(page1_articles) == 12

    # Page 2 has < 12 articles so pagination stops; includes duplicate, lang="es", and short ellipses
    page2_articles = [
        make_article("duplicate review text across pages", data_person="Second"),
        make_article(
            "Esta pelicula es realmente muy buena y triste",
            data_person="SpanishLang",
            body_attrs=' lang="es"',
        ),
        make_article("Unique page two review clue text", data_person="PageTwo"),
        make_article(
            "A page-turner. Her and that damn camera…",
            data_person="ShortEllipsis",
        ),
        make_article(
            "she's bound to snap one of these days...",
            data_person="AsciiEllipsis",
        ),
    ]

    page1_dom = BeautifulSoup("".join(page1_articles), "lxml")
    page2_dom = BeautifulSoup("".join(page2_articles), "lxml")
    mock_get = mocker.patch(
        "scraper.Scraper.get_page", side_effect=[page1_dom, page2_dom]
    )

    reviews = MovieProvider.fetch_paginated_reviews("test-slug", max_pages=6)
    assert mock_get.call_count == 2
    by_author = {r["author"]: r for r in reviews}

    assert "TooShort" not in by_author
    assert "TooLong" not in by_author
    assert "NoBody" not in by_author
    assert "Second" not in by_author
    assert "HasLink" not in by_author
    assert "LiveSpoiler" not in by_author
    assert "HiddenSpoiler" not in by_author
    assert "CollapsedBody" not in by_author
    assert "LongEllipsis" not in by_author
    assert "SpanishLang" not in by_author

    assert by_author["MinBound"]["text"] == "b" * 20
    assert by_author["MinBound"]["rank"] == 2
    assert by_author["MinBound"]["likes"] == 5972
    assert by_author["MinBound"]["rating"] == 4.5
    assert by_author["DisplayAuthor"]["text"] == "c" * 500
    assert by_author["DisplayAuthor"]["rating"] == 4.5
    assert by_author["DisplayAuthor"]["likes"] is None
    assert by_author["First"]["text"] == "Duplicate review text across pages"
    assert by_author["Unknown"]["text"] == "Unknown author review clue text"
    assert by_author["PageTwo"]["text"] == "Unique page two review clue text"
    assert by_author["PageTwo"]["rank"] == 15
    assert (
        by_author["ShortEllipsis"]["text"] == "A page-turner. Her and that damn camera…"
    )
    assert (
        by_author["AsciiEllipsis"]["text"] == "she's bound to snap one of these days..."
    )


def test_fetch_paginated_reviews_stops_at_target_count(mocker):
    mocker.patch("scraper.jitter_sleep")

    def make_page(page_num):
        articles = [
            f'<article class="production-viewing" data-person="P{page_num}U{i}">'
            f'<div class="body-text"><p>Distinct valid review from page {page_num} item {i:02d}</p></div>'
            "</article>"
            for i in range(12)
        ]
        return BeautifulSoup("".join(articles), "lxml")

    mock_get = mocker.patch(
        "scraper.Scraper.get_page",
        side_effect=[make_page(p) for p in range(1, 7)],
    )

    reviews = MovieProvider.fetch_paginated_reviews(
        "popular-film", max_pages=6, target_count=20
    )
    assert mock_get.call_count == 2  # 24 collected >= target_count=20
    assert len(reviews) == 24


def test_get_list_slugs_pagination_and_filtering(mocker):
    mocker.patch("scraper.jitter_sleep")
    mocker.patch("scraper.random.sample", return_value=[1, 2])

    page1_html = (
        '<div class="paginate-pages"><a href="/page/1/">1</a><a href="/page/1234/">1,234</a></div>'
        '<div data-target-link="/film/movie-one/"></div>'
        '<div data-target-link="/list/not-a-film/"></div>'
    )
    page2_html = '<div data-target-link="/film/movie-two/"></div>'
    mock_get = mocker.patch(
        "scraper.Scraper.get_page",
        side_effect=[
            BeautifulSoup(page1_html, "lxml"),
            BeautifulSoup(page2_html, "lxml"),
        ],
    )

    slugs = MovieProvider.get_list_slugs("https://letterboxd.com/films/")
    assert mock_get.call_count == 2  # page 1 reused, only page 2 fetched additionally
    assert set(slugs) == {"movie-one", "movie-two"}

    # Non-numeric pagination falls back to max_page=1 and stops when page_slugs == 0
    mocker.patch("scraper.random.sample", return_value=[1])
    bad_page_html = '<div class="paginate-pages"><a href="#">Next</a></div>'
    mocker.patch(
        "scraper.Scraper.get_page", return_value=BeautifulSoup(bad_page_html, "lxml")
    )
    assert MovieProvider.get_list_slugs("https://letterboxd.com/films/") == []


def test_harden_scraper_platform_and_stale_headers(mocker):
    original_headers = dict(Scraper.headers)
    try:
        cases = [
            (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/124.0.0.0 Safari/537.36",
                '"Windows"',
            ),
            (
                "Mozilla/5.0 (X11; Linux x86_64) Chrome/124.0.0.0 Safari/537.36",
                '"Linux"',
            ),
            (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/124.0.0.0 Safari/537.36",
                '"macOS"',
            ),
        ]
        for ua, expected_platform in cases:
            mocker.patch("scraper.random.choice", return_value=ua)
            harden_scraper()
            assert Scraper.headers["Sec-Ch-Ua-Platform"] == expected_platform
            assert "Sec-Ch-Ua" in Scraper.headers

        # Switching to Firefox strips stale Chromium Client Hints
        mocker.patch(
            "scraper.random.choice",
            return_value="Mozilla/5.0 (X11; Linux x86_64; rv:125.0) Gecko/20100101 Firefox/125.0",
        )
        harden_scraper()
        assert "Sec-Ch-Ua" not in Scraper.headers
        assert "Sec-Ch-Ua-Mobile" not in Scraper.headers
        assert "Sec-Ch-Ua-Platform" not in Scraper.headers
    finally:
        Scraper.headers.clear()
        Scraper.headers.update(original_headers)


def test_review_curator_edge_cases(mocker):
    with pytest.raises(RuntimeError, match="GEMINI_API_KEY"):
        ReviewCurator(api_key="")

    mock_genai = mocker.patch("scraper.genai.Client")
    mocker.patch("scraper.time.sleep")
    client = mock_genai.return_value
    curator = ReviewCurator(api_key="fake-key")

    # < 10 valid reviews skips Gemini call entirely
    short_pool = [(f"Distinctive clue number {i}", f"U{i}") for i in range(9)]
    assert curator.curate_reviews("Inception", 2010, short_pool) is None
    assert client.models.generate_content.call_count == 0

    # Negative index -1 rejected; 2 attempts each on primary + 2 fallbacks return None
    neg_resp = mocker.MagicMock()
    neg_resp.text = _clues_payload(
        [
            (-1, 1),
            (0, 2),
            (1, 3),
            (2, 4),
            (3, 5),
            (4, 6),
            (5, 7),
            (6, 8),
            (7, 9),
            (8, 10),
        ]
    )
    empty_resp = mocker.MagicMock()
    empty_resp.text = ""
    client.models.generate_content.side_effect = [
        neg_resp,
        empty_resp,
        RuntimeError("fail 3"),
        RuntimeError("fail 4"),
        empty_resp,
        neg_resp,
    ]
    full_pool = [(f"Valid clue text number {i}", f"U{i}") for i in range(12)]
    assert curator.curate_reviews("Test Movie", 2024, full_pool) is None
    assert client.models.generate_content.call_count == 6
    called_models = [
        c.kwargs["model"] for c in client.models.generate_content.call_args_list
    ]
    assert called_models == (
        [DEFAULT_MODEL] * 2 + [FALLBACK_MODELS[0]] * 2 + [FALLBACK_MODELS[1]] * 2
    )


def test_write_json_atomic_preserves_original_on_error(tmp_path):
    target = tmp_path / "data.json"
    target.write_text('{"ok": true}', encoding="utf-8")

    with pytest.raises(TypeError):
        _write_json_atomic(str(target), {"bad": object()})

    assert target.read_text(encoding="utf-8") == '{"ok": true}'
    assert list(tmp_path.glob("*.tmp")) == []


def test_scraper_app_failure_modes(mocker, tmp_path):
    mocker.patch("scraper.jitter_sleep")
    history_path = tmp_path / "history.json"
    output_path = tmp_path / "movie_data.json"
    history_path.write_text('{"games": [{"id": 1, "slug": "keep"}]}', encoding="utf-8")
    output_path.write_text('{"movies": {"keep": true}}', encoding="utf-8")

    bad_count = ScraperApp(count=0, no_llm=True)
    bad_count.days_mapping = {"monday": "http://fake.url/list"}
    with pytest.raises(RuntimeError, match="count must be >= 1"):
        bad_count.run()

    app = ScraperApp(count=2, no_llm=True)
    app.history_file = str(history_path)
    app.output_file = str(output_path)
    app.history = app._load_history()
    app.days_mapping = {"monday": "http://fake.url/list"}
    mocker.patch.object(app.provider, "get_list_slugs", return_value=["only-one"])
    mocker.patch.object(app.provider, "provide_movie_data", return_value=None)

    with pytest.raises(RuntimeError, match="Failed to collect 2 movies"):
        app.run()

    # Existing files untouched when run fails before save
    assert json.loads(history_path.read_text(encoding="utf-8")) == {
        "games": [{"id": 1, "slug": "keep"}]
    }
    assert json.loads(output_path.read_text(encoding="utf-8")) == {
        "movies": {"keep": True}
    }


def test_python_js_game_id_parity():
    dates = [
        date(2026, 4, 10),  # epoch
        date(2026, 4, 11),  # day 1
        date(2026, 3, 8),  # US DST spring forward
        date(2026, 11, 1),  # US DST fall back
        date(2026, 12, 31),
        date(2027, 1, 1),
        date(2028, 2, 28),
        date(2028, 2, 29),  # leap day
        date(2028, 3, 1),
    ]
    js_dates = json.dumps([[d.year, d.month, d.day] for d in dates])
    script = (
        "const { getGameId } = require('./app.js');"
        f"const ds = {js_dates};"
        "console.log(JSON.stringify(ds.map(([y,m,d]) => getGameId(new Date(y, m - 1, d)))));"
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    js_ids = json.loads(proc.stdout)
    py_ids = [ScraperApp._game_id_for_date(d) for d in dates]
    assert js_ids == py_ids


def test_parse_recurate_ids():
    assert _parse_recurate_ids("200") == [200]
    assert _parse_recurate_ids(" 200 , 256, 42 ") == [200, 256, 42]
    assert _parse_recurate_ids("200,,256,") == [200, 256]

    for bad in ["", " , ", "0", "-5", "abc", "200,bad"]:
        with pytest.raises(ValueError):
            _parse_recurate_ids(bad)


def test_recurate_games_updates_history_and_output(mocker, tmp_path):
    history_path = tmp_path / "history.json"
    output_path = tmp_path / "movie_data.json"

    original_game_200 = {
        "id": 200,
        "date": "2026-10-27",
        "day": "tuesday",
        "slug": "love-of-your-life",
        "title": "Love of Your Life",
        "year": 2026,
        "reviews": [{"text": "old broken review", "author": "old"}],
    }
    untouched_game_201 = {
        "id": 201,
        "date": "2026-10-28",
        "day": "wednesday",
        "slug": "other-film",
        "title": "Other Film",
        "year": 2025,
        "reviews": [{"text": "untouched review", "author": "keep"}],
    }
    history_path.write_text(
        json.dumps({"games": [original_game_200, untouched_game_201]}),
        encoding="utf-8",
    )
    output_path.write_text(
        json.dumps(
            {
                "movies": {
                    "tuesday": [original_game_200],
                    "wednesday": [untouched_game_201],
                }
            }
        ),
        encoding="utf-8",
    )

    app = ScraperApp(count=1, no_llm=True)
    app.history_file = str(history_path)
    app.output_file = str(output_path)
    app.history = app._load_history()

    new_reviews = [
        {"text": f"Fresh curated clue {i}", "author": f"U{i}"} for i in range(10)
    ]
    mocker.patch.object(
        app.provider,
        "provide_movie_data",
        return_value={
            "title": "Love of Your Life",
            "year": 2026,
            "genres": ["Romance", "Drama"],
            "directors": ["Rachel Morrison"],
            "cast": ["Margaret Qualley"],
            "link": "https://letterboxd.com/film/love-of-your-life/",
            "poster": "https://example.com/poster.jpg",
            "reviews": new_reviews,
        },
    )

    app.recurate_games([200])

    saved_history = json.loads(history_path.read_text(encoding="utf-8"))
    by_id = {g["id"]: g for g in saved_history["games"]}
    assert by_id[200]["date"] == "2026-10-27"
    assert by_id[200]["day"] == "tuesday"
    assert by_id[200]["slug"] == "love-of-your-life"
    assert by_id[200]["reviews"] == new_reviews
    assert by_id[201] == untouched_game_201

    saved_output = json.loads(output_path.read_text(encoding="utf-8"))
    assert saved_output["movies"]["tuesday"][0]["reviews"] == new_reviews
    assert saved_output["movies"]["wednesday"][0] == untouched_game_201

    # Missing ID raises RuntimeError
    with pytest.raises(RuntimeError, match="not found"):
        app.recurate_games([999])

    # Curation failure raises RuntimeError
    mocker.patch.object(app.provider, "provide_movie_data", return_value=None)
    with pytest.raises(RuntimeError, match="Failed to re-curate"):
        app.recurate_games([200])


def test_recurate_games_multi_movie_partial_failure(mocker, tmp_path):
    history_path = tmp_path / "history.json"
    output_path = tmp_path / "movie_data.json"

    first_movie = {
        "id": 300,
        "date": "2027-02-04",
        "day": "thursday",
        "slug": "slug-a",
        "title": "Movie A",
        "year": 2024,
        "reviews": [{"text": "old A", "author": "a"}],
    }
    second_movie = {
        "id": 300,
        "date": "2027-02-04",
        "day": "thursday",
        "slug": "slug-b",
        "title": "Movie B",
        "year": 2025,
        "reviews": [{"text": "old B", "author": "b"}],
    }
    history_path.write_text(
        json.dumps({"games": [first_movie, second_movie]}),
        encoding="utf-8",
    )
    output_path.write_text(
        json.dumps({"movies": {"thursday": [first_movie, second_movie]}}),
        encoding="utf-8",
    )

    app = ScraperApp(count=2, no_llm=True)
    app.history_file = str(history_path)
    app.output_file = str(output_path)
    app.history = app._load_history()

    fresh_b = [{"text": f"Fresh B clue {i}", "author": f"B{i}"} for i in range(10)]
    mocker.patch.object(
        app.provider,
        "provide_movie_data",
        side_effect=lambda slug, _curator: (
            None
            if slug == "slug-a"
            else {
                "title": "Movie B",
                "year": 2025,
                "genres": [],
                "directors": [],
                "cast": [],
                "link": "https://letterboxd.com/film/slug-b/",
                "poster": "",
                "reviews": fresh_b,
            }
        ),
    )

    with pytest.raises(RuntimeError, match="Failed to re-curate"):
        app.recurate_games([300])

    saved_history = json.loads(history_path.read_text(encoding="utf-8"))
    hist_by_slug = {g["slug"]: g for g in saved_history["games"]}
    assert hist_by_slug["slug-a"] == first_movie
    assert hist_by_slug["slug-b"]["reviews"] == fresh_b

    saved_output = json.loads(output_path.read_text(encoding="utf-8"))
    out_by_slug = {g["slug"]: g for g in saved_output["movies"]["thursday"]}
    assert out_by_slug["slug-a"] == first_movie
    assert out_by_slug["slug-b"]["reviews"] == fresh_b

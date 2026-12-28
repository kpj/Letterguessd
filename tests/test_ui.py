import functools
import gzip
import json
import os
import re
import threading
from datetime import date, datetime, timedelta
from http.server import HTTPServer, SimpleHTTPRequestHandler

import pytest
from playwright.sync_api import Page, expect


@pytest.fixture(autouse=True)
def fail_on_pageerror(page: Page):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    yield
    assert not errors, f"Uncaught browser page errors: {errors}"


@pytest.fixture(scope="module", autouse=True)
def dev_server(tmp_path_factory):
    # Create an isolated temporary directory for the web server
    tmp_dir = tmp_path_factory.mktemp("letterguessd_test_site")

    # Copy the necessary frontend files into the temp directory
    for filename in ["index.html", "app.js", "style.css"]:
        src_path = os.path.join(os.getcwd(), filename)
        dst_path = tmp_dir / filename
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            dst.write(src.read())

    # Setup: Create a dummy movie_data.json with Today and Tomorrow
    today_date = date.today()
    tomorrow_date = today_date + timedelta(days=1)

    today_name = today_date.strftime("%A").lower()
    tomorrow_name = tomorrow_date.strftime("%A").lower()

    today_movie = {
        "title": "Inception",
        "year": "2010",
        "genres": ["Action", "Sci-Fi"],
        "directors": ["Christopher Nolan"],
        "cast": ["Leo"],
        "link": "https://letterboxd.com/film/inception/",
        "poster": "",
        "reviews": [
            {"text": "A dream within a dream.", "author": "User 1"},
            {"text": "Second review clue.", "author": "User 2"},
            {"text": "Third review clue.", "author": "User 3"},
        ],
    }

    tomorrow_movie = {
        "title": "The Matrix",
        "year": "1999",
        "genres": ["Action", "Sci-Fi"],
        "directors": ["The Wachowskis"],
        "cast": ["Keanu"],
        "link": "https://letterboxd.com/film/the-matrix/",
        "poster": "",
        "reviews": [{"text": "There is no spoon.", "author": "User 2"}],
    }

    days = [
        "monday",
        "tuesday",
        "wednesday",
        "thursday",
        "friday",
        "saturday",
        "sunday",
    ]
    dummy_movies = {}
    for d in days:
        if d == today_name:
            dummy_movies[d] = [today_movie]
        elif d == tomorrow_name:
            dummy_movies[d] = [tomorrow_movie]
        else:
            dummy_movies[d] = [
                {
                    "title": f"Movie for {d.capitalize()}",
                    "year": "2020",
                    "genres": ["Drama"],
                    "directors": ["Director"],
                    "cast": ["Actor"],
                    "link": f"https://letterboxd.com/film/movie-{d}/",
                    "poster": "",
                    "reviews": [{"text": f"Review for {d}.", "author": "Reviewer"}],
                }
            ]

    dummy_data = {"movies": dummy_movies}

    with open(tmp_dir / "movie_data.json", "w") as f:
        json.dump(dummy_data, f)

    # Setup: Create a dummy history.json with archived games
    history_data = {
        "games": [
            {
                "id": 0,
                "date": "2026-04-10",
                "title": "Interstellar",
                "year": "2014",
                "genres": ["Adventure", "Sci-Fi"],
                "directors": ["Christopher Nolan"],
                "cast": ["Matthew McConaughey"],
                "link": "https://letterboxd.com/film/interstellar/",
                "poster": "",
                "reviews": [{"text": "Stay.", "author": "Murph"}],
            },
            {
                "id": 1,
                "date": "2026-04-11",
                "title": "Pride & Prejudice",
                "year": "2005",
                "genres": ["Drama", "Romance"],
                "directors": ["Joe Wright"],
                "cast": ["Keira Knightley"],
                "link": "https://letterboxd.com/film/pride-and-prejudice/",
                "poster": "",
                "reviews": [{"text": "You have bewitched me.", "author": "Darcy"}],
            },
        ]
    }

    with open(tmp_dir / "history.json", "w") as f:
        json.dump(history_data, f)

    # Setup: Create a dummy movie_titles.json catalog for autocomplete
    titles_data = {
        "titles": [
            "Inception",
            "Incendies",
            "The Matrix",
            "The Matrix Reloaded",
            "The Dark Knight",
            "Interstellar",
            "Amélie",
            "It",
            "It Follows",
        ]
    }
    with open(tmp_dir / "movie_titles.json", "w", encoding="utf-8") as f:
        json.dump(titles_data, f, ensure_ascii=False)

    # Configure the handler to serve from the temp directory
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_dir))

    # Start a pure Python HTTP server in a separate thread
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]

    server_thread = threading.Thread(target=httpd.serve_forever)
    server_thread.daemon = True
    server_thread.start()

    yield f"http://127.0.0.1:{port}"

    # Teardown
    httpd.shutdown()
    httpd.server_close()
    server_thread.join()


def test_basic_load(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator("header h1")).to_have_text("Letterguessd")
    expect(page.locator("#game-id-badge")).to_be_visible()


def test_multi_day_selection(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    EPOCH = date(2026, 4, 10)
    tomorrow_id = (date.today() + timedelta(days=1) - EPOCH).days

    page.goto(f"{dev_server}/?id={tomorrow_id}")
    expect(page.locator(".review-text").first).to_have_text("There is no spoon.")
    expect(page.locator("#game-id-badge")).to_have_text(f"Game #{tomorrow_id}")
    expect(page.locator("#replay-notice")).to_contain_text("Previewing game from")


def test_history_load(page: Page, dev_server):
    page.goto(f"{dev_server}/?id=0")
    expect(page.locator(".review-text").first).to_have_text("Stay.")
    expect(page.locator("#replay-notice")).to_be_visible()
    expect(page.locator("#replay-notice")).to_contain_text(
        "Replaying game from Apr 10, 2026"
    )
    expect(page.locator("#game-id-badge")).to_have_text("Game #0")


def test_guess_interaction(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")

    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")

    expect(page.locator(".guess-card.is-wrong")).to_be_visible()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")


def test_skip_interaction(page: Page, dev_server):
    page.goto(dev_server)
    page.click("#skip-button")
    expect(page.locator(".guess-card.is-skip")).to_be_visible()


def test_extra_hint_interaction(page: Page, dev_server):
    page.goto(dev_server)
    page.click("#hint-button")

    expect(page.locator(".guess-card.is-hint")).to_be_visible()
    expect(page.locator(".review-card.hint-card")).to_be_visible()
    expect(page.locator(".review-card.hint-card")).to_contain_text("2010")


def test_guess_matching_robustness(page: Page, dev_server):
    page.goto(dev_server)

    # Reject single letters, substrings, and wrong sequel numbers
    for wrong in ["e", "Incept", "Inception 2"]:
        page.fill("#guess-input", wrong)
        page.click("#guess-button")
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("7")
    expect(page.locator("#end-screen")).to_be_hidden()

    # Accept slight typo ("Incepton" -> "Inception")
    page.fill("#guess-input", "Incepton")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")

    # Accept '&' normalized to 'and'
    page.goto(f"{dev_server}/?id=1")
    page.fill("#guess-input", "pride and prejudice")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")


def test_xss_escaped_in_reviews_and_hints(page: Page, dev_server):
    xss_review = '<img src=x onerror="window.__xss=1">'
    xss_genre = '<img src=x onerror="window.__xss=2">'
    EPOCH = date(2026, 4, 10)
    today_id = (date.today() - EPOCH).days
    today_name = date.today().strftime("%A").lower()

    payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "It",
                    "year": "2017",
                    "genres": [xss_genre],
                    "link": "javascript:alert(1)",
                    "poster": "",
                    "reviews": [{"text": xss_review, "author": "Tester"}],
                }
            ]
        }
    }
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text(xss_review)
    page.click("#hint-button")
    expect(page.locator(".review-card.hint-card")).to_contain_text(xss_genre)
    assert page.evaluate("window.__xss") is None

    # Short title "It" rejects fuzzy mismatch "In"
    page.fill("#guess-input", "In")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_hidden()

    # Winning rejects javascript: link
    page.fill("#guess-input", "It")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#movie-title-link")).not_to_have_attribute(
        "href", re.compile(".+")
    )


def test_loss_and_last_guess_disabled_buttons(page: Page, dev_server):
    page.goto(dev_server)
    for _ in range(9):
        page.fill("#guess-input", "Wrong Movie")
        page.click("#guess-button")

    expect(page.locator("#guesses-remaining .highlight")).to_have_text("1")
    expect(page.locator("#skip-button")).to_be_disabled()
    expect(page.locator("#hint-button")).to_be_disabled()
    expect(page.locator("#guess-prompt")).to_be_visible()
    expect(page.locator("#guess-prompt")).to_contain_text("Final guess")
    expect(page.locator("#guess-input")).to_have_attribute(
        "placeholder", re.compile("Final guess")
    )

    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Game Over")


def test_invalid_and_missing_game_ids(page: Page, dev_server):
    page.goto(f"{dev_server}/?id=abc")
    expect(page.locator(".load-error")).to_be_visible()
    expect(page.locator(".load-error")).to_contain_text("Invalid game ID")
    expect(page.locator("#guess-area")).to_be_hidden()

    page.goto(f"{dev_server}/?id=2")
    expect(page.locator(".load-error")).to_be_visible()
    expect(page.locator(".load-error")).to_contain_text("Game #2 not found")
    expect(page.locator("#guess-area")).to_be_hidden()


def test_missing_titles_catalog_graceful(page: Page, dev_server):
    page.route("**/movie_titles.json", lambda route: route.fulfill(status=404))
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    page.fill("#guess-input", "Inc")
    page.wait_for_timeout(150)
    expect(page.locator("#autocomplete-list")).to_be_hidden()


def test_help_modal_accessibility_and_escape(page: Page, dev_server):
    page.goto(dev_server)
    modal = page.locator("#help-modal")
    expect(modal).to_be_hidden()

    page.click("#help-button")
    expect(modal).to_be_visible()
    page.keyboard.press("Escape")
    expect(modal).to_be_hidden()

    page.click("#help-button")
    expect(modal).to_be_visible()
    page.click(".close-modal")
    expect(modal).to_be_hidden()


def test_autocomplete_click_fills_without_submitting(page: Page, dev_server):
    page.goto(dev_server)

    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")

    guess_input.fill("Inc")
    expect(autocomplete).to_be_visible()
    items = autocomplete.locator(".autocomplete-item")
    expect(items).to_have_text(["Inception", "Incendies"])

    items.first.click()
    expect(guess_input).to_have_value("Inception")
    expect(autocomplete).to_be_hidden()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")
    expect(page.locator("#end-screen")).to_be_hidden()

    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()


def test_autocomplete_keyboard_selection(page: Page, dev_server):
    page.goto(dev_server)

    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")

    guess_input.fill("mat")
    expect(autocomplete).to_be_visible()
    first_item = autocomplete.locator(".autocomplete-item").first
    expect(first_item).to_have_text("The Matrix")

    guess_input.press("ArrowDown")
    expect(first_item).to_have_class("autocomplete-item is-active")

    guess_input.press("Enter")
    expect(guess_input).to_have_value("The Matrix")
    expect(autocomplete).to_be_hidden()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")

    guess_input.press("Enter")
    expect(page.locator(".guess-card.is-wrong")).to_be_visible()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")


def test_autocomplete_diacritics_and_escape(page: Page, dev_server):
    page.goto(dev_server)

    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")

    guess_input.fill("amelie")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-item")).to_have_text(["Amélie"])

    guess_input.press("Escape")
    expect(autocomplete).to_be_hidden()


def test_review_progression_punctuation_and_empty_genres_hint(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator(".review-text")).to_have_count(1)

    # Punctuation-only guess does not consume a guess or reveal a review
    page.fill("#guess-input", "!!!")
    page.click("#guess-button")
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")
    expect(page.locator(".review-text")).to_have_count(1)

    # Wrong guess reveals review #2
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")
    expect(page.locator(".review-text")).to_have_count(2)
    expect(page.locator(".review-text").nth(1)).to_have_text("Second review clue.")

    # Extra hint hides button and does NOT reveal review #3
    page.click("#hint-button")
    expect(page.locator("#hint-button")).to_be_hidden()
    expect(page.locator(".review-text")).to_have_count(2)

    # Skip reveals review #3 (the final review) and prompts user to guess
    page.click("#skip-button")
    expect(page.locator(".review-text")).to_have_count(3)
    expect(page.locator(".review-text").nth(2)).to_have_text("Third review clue.")
    expect(page.locator("#skip-button")).to_be_disabled()
    expect(page.locator("#guess-prompt")).to_be_visible()
    expect(page.locator("#guess-prompt")).to_contain_text("No more reviews")

    # Empty genres array renders N/A cleanly in hint card
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    empty_genres_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "No Genre Film",
                    "year": "2022",
                    "genres": [],
                    "link": "https://letterboxd.com/film/no-genre-film/",
                    "poster": "",
                    "reviews": [{"text": "Mystery clue.", "author": "Anon"}],
                }
            ]
        }
    }
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(empty_genres_payload),
        ),
    )
    page.goto(dev_server)
    page.click("#hint-button")
    expect(page.locator(".review-card.hint-card .hint-value").nth(1)).to_have_text(
        "N/A"
    )


def test_share_output_clipboard_and_mobile_abort(page: Page, browser, dev_server):
    page.add_init_script(
        """
        window.__copied = null;
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: {
                writeText: (text) => {
                    window.__copied = text;
                    return Promise.resolve();
                }
            }
        });
        """
    )

    page.goto(dev_server)
    today_id = (date.today() - date(2026, 4, 10)).days

    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    page.click("#hint-button")
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")

    expect(page.locator("#end-screen")).to_be_visible()
    page.click("#share-button")
    expect(page.locator("#share-toast")).to_be_visible()

    expected = (
        f"Letterguessd #{today_id}: 3/10\n"
        "🟥🔍🟩⬜⬜⬜⬜⬜⬜⬜\n"
        f"{dev_server}/?id={today_id}"
    )
    assert page.evaluate("window.__copied") == expected

    # Mobile navigator.share AbortError must NOT fall back to clipboard.writeText
    ctx = browser.new_context(
        user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"
    )
    try:
        m_page = ctx.new_page()
        m_errors = []
        m_page.on("pageerror", lambda exc: m_errors.append(str(exc)))
        m_page.add_init_script(
            """
            window.__clipboardCalled = false;
            window.__shareCalled = false;
            Object.defineProperty(navigator, 'share', {
                configurable: true,
                value: () => {
                    window.__shareCalled = true;
                    return Promise.reject(new DOMException('cancelled', 'AbortError'));
                }
            });
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: {
                    writeText: () => {
                        window.__clipboardCalled = true;
                        return Promise.resolve();
                    }
                }
            });
            """
        )
        m_page.goto(dev_server)
        m_page.fill("#guess-input", "Inception")
        m_page.click("#guess-button")
        m_page.click("#share-button")
        m_page.wait_for_timeout(100)
        assert m_page.evaluate("window.__shareCalled") is True
        assert m_page.evaluate("window.__clipboardCalled") is False
        assert not m_errors
    finally:
        ctx.close()


def test_midnight_rollover_notice(page: Page, dev_server):
    now_local = datetime.now().replace(hour=23, minute=59, second=58, microsecond=0)
    page.clock.install(time=now_local)
    page.goto(dev_server)
    expect(page.locator("#replay-notice")).to_be_hidden()

    page.clock.fast_forward(5000)
    expect(page.locator("#replay-notice")).to_be_visible()
    expect(page.locator("#replay-notice")).to_contain_text(
        "A new daily movie is available!"
    )
    expect(page.locator("#replay-notice .today-link")).to_have_text("Load Today")


def test_schedule_fallback_to_history_for_today(page: Page, dev_server):
    today_id = (date.today() - date(2026, 4, 10)).days
    history_payload = {
        "games": [
            {
                "id": today_id,
                "date": date.today().isoformat(),
                "title": "Inception",
                "year": "2010",
                "genres": ["Action"],
                "link": "https://letterboxd.com/film/inception/",
                "poster": "",
                "reviews": [{"text": "Fallback from history.", "author": "Archiver"}],
            }
        ]
    }
    page.route("**/movie_data.json", lambda route: route.fulfill(status=500))
    page.route(
        "**/history.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("Fallback from history.")
    expect(page.locator("#replay-notice")).to_be_hidden()


def test_autocomplete_ranking_outside_click_wrap_and_active_title_merge(
    page: Page, dev_server
):
    page.goto(dev_server)
    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")

    guess_input.fill("Inc")
    expect(autocomplete).to_be_visible()
    # ArrowUp wraps to the last item ("Incendies")
    guess_input.press("ArrowUp")
    expect(autocomplete.locator(".autocomplete-item").last).to_have_class(
        "autocomplete-item is-active"
    )
    # Clicking outside closes dropdown
    page.click("header h1")
    expect(autocomplete).to_be_hidden()

    # Active game's obscure title is injected when catalog loaded without it
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    obscure_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Zzyzx Obscure Pick",
                    "year": "2025",
                    "genres": ["Drama"],
                    "link": "https://letterboxd.com/film/zzyzx-obscure-pick/",
                    "poster": "",
                    "reviews": [{"text": "Rare gem clue.", "author": "Cinephile"}],
                }
            ]
        }
    }
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(obscure_payload),
        ),
    )
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("Rare gem clue.")
    guess_input.fill("Zzyzx")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-item")).to_have_text(
        ["Zzyzx Obscure Pick"]
    )


def test_end_to_end_scraper_catalog_to_browser_pipeline(mocker, tmp_path, page: Page):
    from build_titles import build_titles_catalog
    from scraper import MovieProvider, ScraperApp

    mocker.patch("scraper.jitter_sleep")
    today = date.today()
    today_name = today.strftime("%A").lower()
    weekday_idx = today.weekday()  # Mon=0 .. Sun=6
    # Anchor target Monday to today's actual week (if Sunday, use Monday of that week via previous Saturday)
    anchor_date = today - timedelta(days=1) if weekday_idx == 6 else today
    mock_date = mocker.patch("scraper.date")
    mock_date.today.return_value = anchor_date
    mock_date.side_effect = lambda *args, **kwargs: date(*args, **kwargs)

    mock_movie = mocker.patch("scraper.Movie")
    m = mock_movie.return_value
    m.title = "Pipeline Feature"
    m.year = 2025
    m.genres = [
        {"type": "genre", "name": "Mystery"},
        {"type": "theme", "name": "Spoiler theme"},
    ]
    m.crew = {"director": [{"name": "Auteur"}]}
    m.cast = [{"name": "Star"}]
    m.poster = ""

    app = ScraperApp(count=1, no_llm=True)
    app.history_file = str(tmp_path / "history.json")
    app.output_file = str(tmp_path / "movie_data.json")
    app.history = {"games": []}
    app.days_mapping = {today_name: "http://fake.url/list"}

    mocker.patch.object(app.provider, "get_list_slugs", return_value=["pipeline-film"])
    mocker.patch.object(
        MovieProvider,
        "fetch_paginated_reviews",
        return_value=[(f"Pipeline clue {i} text", f"User {i}") for i in range(12)],
    )
    app.run()

    ratings = tmp_path / "ratings.tsv.gz"
    basics = tmp_path / "basics.tsv.gz"
    with gzip.open(ratings, "wt", encoding="utf-8") as f:
        f.write("tconst\tnumVotes\ntt0000001\t5000\n")
    with gzip.open(basics, "wt", encoding="utf-8") as f:
        f.write(
            "tconst\ttitleType\tprimaryTitle\tisAdult\n"
            "tt0000001\tmovie\tOther Catalog Movie\t0\n"
        )

    build_titles_catalog(
        output_path=str(tmp_path / "movie_titles.json"),
        movie_data_path=str(tmp_path / "movie_data.json"),
        history_path=str(tmp_path / "history.json"),
        basics_source=str(basics),
        ratings_source=str(ratings),
    )

    for filename in ["index.html", "app.js", "style.css"]:
        with (
            open(os.path.join(os.getcwd(), filename), "rb") as src,
            open(tmp_path / filename, "wb") as dst,
        ):
            dst.write(src.read())

    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(tmp_path))
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        page.goto(f"http://127.0.0.1:{port}")
        expect(page.locator(".review-text").first).to_have_text("Pipeline clue 0 text")

        # Hint shows genre only (theme filtered out by scraper)
        page.click("#hint-button")
        expect(page.locator(".review-card.hint-card")).to_contain_text("Mystery")
        expect(page.locator(".review-card.hint-card")).not_to_contain_text(
            "Spoiler theme"
        )

        # Autocomplete finds movie merged from scraper output
        page.fill("#guess-input", "Pipeline")
        expect(page.locator("#autocomplete-list")).to_be_visible()
        page.locator(".autocomplete-item", has_text="Pipeline Feature").click()
        page.click("#guess-button")

        expect(page.locator("#end-screen")).to_be_visible()
        expect(page.locator("#movie-title")).to_have_text("Pipeline Feature (2025)")
        expect(page.locator("#share-preview")).to_have_text("🔍🟩⬜⬜⬜⬜⬜⬜⬜⬜")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()

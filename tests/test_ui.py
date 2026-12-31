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

from build_titles import (
    _serialize_v2_catalog,
    _write_meta_shards_atomic,
    shard_index_for_id,
)

SHARE_HEADER = "📅🎭⏳🎬👥"


@pytest.fixture(autouse=True)
def fail_on_pageerror(page: Page):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    yield
    assert not errors, f"Uncaught browser page errors: {errors}"


def _write_v2_catalog(root_dir, movies, shard_count=8):
    _write_meta_shards_atomic(str(root_dir / "movie_meta"), movies, shard_count)
    catalog = _serialize_v2_catalog(movies, shard_count=shard_count)
    with open(root_dir / "movie_titles.json", "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False)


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

    # Deliberately omit runtime & use Letterboxd's "Science Fiction" and short cast list
    # so tests verify auto-enrichment from movie_titles.json + movie_meta/ shards!
    today_movie = {
        "title": "Inception",
        "year": "2010",
        "genres": ["Action", "Science Fiction"],
        "directors": ["Christopher Nolan"],
        "cast": ["Leonardo DiCaprio"],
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
        "genres": ["Action", "Science Fiction"],
        "directors": ["The Wachowskis"],
        "cast": ["Keanu Reeves"],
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
                "genres": ["Adventure", "Science Fiction"],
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

    # Setup: v2 movie catalog + sharded director/cast metadata
    _write_v2_catalog(
        tmp_dir,
        [
            {
                "id": "tt1375666",
                "title": "Inception",
                "year": 2010,
                "runtime": 148,
                "genres": ["Action", "Science Fiction"],
                "directors": ["Christopher Nolan"],
                "cast": ["Leonardo DiCaprio", "Tom Hardy", "Cillian Murphy"],
            },
            {
                "id": "tt1255953",
                "title": "Incendies",
                "year": 2010,
                "runtime": 131,
                "genres": ["Drama", "Mystery"],
                "directors": ["Denis Villeneuve"],
                "cast": ["Lubna Azabal"],
            },
            {
                "id": "tt0133093",
                "title": "The Matrix",
                "year": 1999,
                "runtime": 136,
                "genres": ["Action", "Sci-Fi"],
                "directors": ["Lana Wachowski", "Lilly Wachowski"],
                "cast": ["Keanu Reeves", "Laurence Fishburne"],
            },
            {
                "id": "tt0234215",
                "title": "The Matrix Reloaded",
                "year": 2003,
                "runtime": 138,
                "genres": ["Action", "Sci-Fi"],
                "directors": ["Lana Wachowski", "Lilly Wachowski"],
                "cast": ["Keanu Reeves"],
            },
            {
                "id": "tt0468569",
                "title": "The Dark Knight",
                "year": 2008,
                "runtime": 152,
                "genres": ["Action", "Crime"],
                "directors": ["Christopher Nolan"],
                "cast": ["Christian Bale", "Cillian Murphy"],
            },
            {
                "id": "tt0816692",
                "title": "Interstellar",
                "year": 2014,
                "runtime": 169,
                "genres": ["Adventure", "Sci-Fi"],
                "directors": ["Christopher Nolan"],
                "cast": ["Matthew McConaughey", "Anne Hathaway"],
            },
            {
                "id": "tt1160419",
                "title": "Dune",
                "year": 2021,
                "runtime": 155,
                "genres": ["Adventure", "Science Fiction"],
                "directors": ["Denis Villeneuve"],
                "cast": ["Timothée Chalamet"],
            },
            {
                "id": "tt0087182",
                "title": "Dune",
                "year": 1984,
                "runtime": 137,
                "genres": ["Adventure", "Science Fiction"],
                "directors": ["David Lynch"],
                "cast": ["Kyle MacLachlan"],
            },
            {
                "id": "tt0211915",
                "title": "Amélie",
                "year": 2001,
                "runtime": 122,
                "genres": ["Comedy", "Romance"],
                "directors": ["Jean-Pierre Jeunet"],
                "cast": ["Audrey Tautou"],
            },
            {
                "id": "tt1396484",
                "title": "It",
                "year": 2017,
                "runtime": 135,
                "genres": ["Horror"],
                "directors": ["Andy Muschietti"],
                "cast": ["Bill Skarsgård"],
            },
            {
                "id": "tt3235888",
                "title": "It Follows",
                "year": 2014,
                "runtime": 100,
                "genres": ["Horror", "Mystery"],
                "directors": ["David Robert Mitchell"],
                "cast": ["Maika Monroe"],
            },
            {
                "id": "tt1856101",
                "title": "Blade Runner 2049",
                "year": 2017,
                "runtime": 164,
                "genres": ["Action", "Drama", "Science Fiction"],
                "directors": ["Denis Villeneuve"],
                "cast": ["Ryan Gosling"],
            },
            {
                "id": "tt0910970",
                "title": "WALL·E",
                "year": 2008,
                "runtime": 98,
                "genres": ["Animation", "Adventure", "Family"],
                "directors": ["Andrew Stanton"],
                "cast": ["Ben Burtt"],
            },
        ],
        shard_count=8,
    )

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
    expect(page.locator('link[rel="icon"]')).to_have_count(1)
    expect(page.locator("header h1")).to_have_text("Letterguessd")
    expect(page.locator("header h1")).to_have_attribute("aria-label", "Letterguessd")
    expect(page.locator("#game-id-badge")).to_be_visible()
    expect(page.locator("#next-movie-timer")).to_be_visible()
    expect(page.locator("#hint-button")).to_have_count(0)
    expect(page.locator("#skip-button")).to_have_count(0)
    expect(page.locator("#guess-prompt")).to_have_count(0)


def test_multi_day_selection(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    EPOCH = date(2026, 4, 10)
    tomorrow_id = (date.today() + timedelta(days=1) - EPOCH).days

    page.goto(f"{dev_server}/?id={tomorrow_id}")
    expect(page.locator(".review-text").first).to_have_text("There is no spoon.")
    expect(page.locator("#game-id-badge")).to_have_text(f"Game #{tomorrow_id}")
    expect(page.locator("#next-movie-timer")).to_be_hidden()
    expect(page.locator("#replay-notice")).to_contain_text("Previewing game from")


def test_history_load(page: Page, dev_server):
    page.goto(f"{dev_server}/?id=0")
    expect(page.locator(".review-text").first).to_have_text("Stay.")
    expect(page.locator("#replay-notice")).to_be_visible()
    expect(page.locator("#replay-notice")).to_contain_text(
        "Replaying game from Apr 10, 2026"
    )
    expect(page.locator("#game-id-badge")).to_have_text("Game #0")
    expect(page.locator("#next-movie-timer")).to_be_hidden()


def test_guess_interaction(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")

    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")

    expect(page.locator(".guess-card.is-wrong.has-feedback")).to_be_visible()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")


def test_attribute_feedback_pills_and_target_enrichment(page: Page, dev_server):
    page.goto(dev_server)
    # Wait for catalog load so target movie metadata (runtime + extra cast) is ready
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    page.fill("#guess-input", "The Dark Knight")
    expect(page.locator("#autocomplete-list")).to_be_visible()
    page.locator(".autocomplete-item", has_text="The Dark Knight").click()
    page.click("#guess-button")

    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card).to_be_visible()
    expect(card.locator(".guess-title")).to_have_text("The Dark Knight")

    # Target: Inception (2010, 148m, Action/Science Fiction, Nolan, DiCaprio/Hardy/Cillian Murphy)
    # Guess:  The Dark Knight (2008, 152m, Action/Crime, Nolan, Christian Bale/Cillian Murphy)
    year_pill = card.locator('.feedback-pill[data-attr="year"]')
    expect(year_pill).to_have_class(re.compile("is-close"))
    expect(year_pill).to_contain_text("2008")
    expect(year_pill).to_contain_text("↑ Newer")

    genre_pill = card.locator('.feedback-pill[data-attr="genres"]')
    expect(genre_pill).to_have_class(re.compile("is-close"))
    expect(genre_pill.locator(".genre-chip.is-exact")).to_have_text(["Action"])
    expect(genre_pill.locator(".genre-chip.is-miss")).to_have_text(["Crime"])

    # Runtime works even though movie_data.json omitted runtime for Inception!
    runtime_pill = card.locator('.feedback-pill[data-attr="runtime"]')
    expect(runtime_pill).to_have_class(re.compile("is-exact"))
    expect(runtime_pill).to_contain_text("152m")
    expect(runtime_pill).to_contain_text("↓ Shorter")

    director_pill = card.locator('.feedback-pill[data-attr="director"]')
    expect(director_pill).to_have_class(re.compile("is-exact"))
    expect(director_pill).to_contain_text("Christopher Nolan")

    # Shared cast matches Cillian Murphy discovered from target's metadata shard!
    cast_pill = card.locator('.feedback-pill[data-attr="cast"]')
    expect(cast_pill).to_have_class(re.compile("is-exact"))
    expect(cast_pill).to_contain_text("Cillian Murphy")

    # Also test Sci-Fi alias matching Science Fiction via The Matrix (1999)
    page.fill("#guess-input", "The Matrix")
    page.locator(".autocomplete-item", has_text=re.compile(r"^The Matrix1999$")).click()
    page.click("#guess-button")

    matrix_card = page.locator(".guess-card.is-wrong.has-feedback").nth(1)
    expect(matrix_card.locator('.feedback-pill[data-attr="genres"]')).to_have_class(
        re.compile("is-exact")
    )
    expect(matrix_card.locator('.feedback-pill[data-attr="year"]')).to_have_class(
        re.compile("is-miss")
    )
    expect(matrix_card.locator('.feedback-pill[data-attr="director"]')).to_have_class(
        re.compile("is-miss")
    )
    expect(matrix_card.locator('.feedback-pill[data-attr="cast"]')).to_have_class(
        re.compile("is-miss")
    )
    expect(matrix_card.locator('.feedback-pill[data-attr="cast"]')).to_contain_text(
        "No match"
    )


def test_remake_disambiguation_in_autocomplete_and_guess(page: Page, dev_server):
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    dune_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Dune",
                    "year": 2021,
                    "runtime": 155,
                    "genres": ["Adventure", "Science Fiction"],
                    "directors": ["Denis Villeneuve"],
                    "cast": ["Timothée Chalamet"],
                    "link": "https://letterboxd.com/film/dune-2021/",
                    "poster": "",
                    "reviews": [
                        {"text": "Sandworms and spice.", "author": "Paul"},
                        {"text": "Fear is the mind-killer.", "author": "Jessica"},
                    ],
                }
            ]
        }
    }
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(dune_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("Sandworms and spice.")

    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")
    guess_input.fill("Dune")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(["Dune", "Dune"])
    expect(autocomplete.locator(".autocomplete-year")).to_have_text(["2021", "1984"])

    # Selecting Dune (1984) must be treated as a WRONG guess with feedback
    autocomplete.locator(".autocomplete-item", has_text="1984").click()
    expect(guess_input).to_have_value("Dune (1984)")
    page.click("#guess-button")

    expect(page.locator("#end-screen")).to_be_hidden()
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card.locator(".guess-title")).to_have_text("Dune (1984)")
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("1984")
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("↑ Newer")

    # Selecting Dune (2021) wins!
    guess_input.fill("Dune")
    autocomplete.locator(".autocomplete-item", has_text="2021").click()
    expect(guess_input).to_have_value("Dune (2021)")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")


def test_bare_title_remake_win_vs_explicit_mismatch(page: Page, dev_server):
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    dune_1984_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Dune",
                    "year": 1984,
                    "runtime": 137,
                    "genres": ["Adventure", "Science Fiction"],
                    "directors": ["David Lynch"],
                    "cast": ["Kyle MacLachlan"],
                    "link": "https://letterboxd.com/film/dune/",
                    "poster": "",
                    "reviews": [
                        {"text": "The sleeper must awaken.", "author": "Paul"},
                        {"text": "Blue within blue eyes.", "author": "Chani"},
                    ],
                }
            ]
        }
    }
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(dune_1984_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("The sleeper must awaken.")

    # Picking Dune (2021) explicitly from autocomplete MUST be marked wrong
    page.fill("#guess-input", "Dune")
    page.locator(".autocomplete-item", has_text="2021").click()
    expect(page.locator("#guess-input")).to_have_value("Dune (2021)")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_hidden()
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("2021")
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("↓ Older")

    # Typing bare "Dune" without choosing the 2021 entry must NOT falsely mark it wrong
    page.fill("#guess-input", "Dune")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")


def test_slow_catalog_load_waits_for_feedback(page: Page, dev_server):
    page.add_init_script(
        """
        window.__catalogGate = new Promise((resolve) => {
            window.__releaseCatalog = resolve;
        });
        const origFetch = window.fetch.bind(window);
        window.fetch = (input, init) => {
            const url = typeof input === 'string' ? input : (input && input.url) || '';
            if (url.includes('movie_titles.json')) {
                return window.__catalogGate.then(() => origFetch(input, init));
            }
            return origFetch(input, init);
        };
        """
    )
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    # Submit immediately while movie_titles.json is still pending
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")

    expect(page.locator("#guess-button")).to_be_disabled()
    expect(page.locator(".guess-card")).to_have_count(0)

    # Attempt a concurrent submission while isSubmittingGuess is locked — must be ignored
    page.evaluate(
        """
        document.getElementById('guess-input').value = 'Interstellar';
        document.getElementById('guess-form').dispatchEvent(
            new Event('submit', { bubbles: true, cancelable: true })
        );
        """
    )

    page.evaluate("window.__releaseCatalog()")

    expect(page.locator(".guess-card")).to_have_count(1)
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card).to_be_visible()
    expect(card.locator(".guess-title")).to_have_text("The Dark Knight")
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("2008")
    expect(card.locator('.feedback-pill[data-attr="runtime"]')).to_contain_text("152m")
    expect(card.locator('.feedback-pill[data-attr="director"]')).to_contain_text(
        "Christopher Nolan"
    )
    expect(card.locator('.feedback-pill[data-attr="cast"]')).to_contain_text(
        "Cillian Murphy"
    )
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")
    expect(page.locator("#guess-button")).to_be_enabled()

    # Reload with a fresh pending catalog gate and verify late autocomplete hydration
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    guess_input = page.locator("#guess-input")
    guess_input.focus()
    guess_input.fill("Inc")
    page.wait_for_timeout(120)
    expect(page.locator("#autocomplete-list")).to_be_hidden()

    page.evaluate("window.__releaseCatalog()")
    expect(page.locator("#autocomplete-list")).to_be_visible()
    expect(page.locator("#autocomplete-list .autocomplete-title")).to_have_text(
        ["Inception", "Incendies"]
    )


def test_legacy_v1_catalog_and_missing_shard_graceful(page: Page, dev_server):
    # Legacy v1 catalog loads cleanly without feedback cards
    page.route(
        "**/movie_titles.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps({"titles": ["Inception", "The Dark Knight"]}),
        ),
    )
    page.goto(dev_server)
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")
    expect(page.locator(".guess-card.is-wrong")).to_be_visible()
    expect(page.locator(".guess-card.has-feedback")).to_have_count(0)

    # v2 catalog with 404 metadata shards still renders Year, Genres, Runtime pills
    page.unroute("**/movie_titles.json")
    page.route("**/movie_meta/*.json", lambda route: route.fulfill(status=404))
    page.goto(dev_server)
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card).to_be_visible()
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_be_visible()
    expect(card.locator('.feedback-pill[data-attr="genres"]')).to_be_visible()
    expect(card.locator('.feedback-pill[data-attr="runtime"]')).to_be_visible()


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


def test_trailing_year_no_spoiler_festival_click_and_year_title_highlight(
    page: Page, dev_server
):
    # 1. Typing "Inception (1995)" when target is Inception (2010) must NOT resolve to 2010 and spoil clues
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    page.fill("#guess-input", "Inception (1995)")
    page.click("#guess-button")
    expect(page.locator(".guess-card.is-wrong")).to_be_visible()
    expect(page.locator(".guess-card.has-feedback")).to_have_count(0)

    # 2. Autocomplete highlights full "Blade Runner 2049" match (not truncated at "2049")
    page.fill("#guess-input", "Blade Runner 2049")
    expect(page.locator("#autocomplete-list")).to_be_visible()
    expect(page.locator("#autocomplete-list .autocomplete-match").first).to_have_text(
        "Blade Runner 2049"
    )

    # 3. Clicking a non-duplicate title whose catalog year differs by 3 years (festival gap) still wins
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    festival_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Inception",
                    "year": 2013,
                    "imdb_id": "tt1375666",
                    "genres": ["Action"],
                    "link": "https://letterboxd.com/film/inception/",
                    "poster": "",
                    "reviews": [{"text": "Festival release gap.", "author": "Anon"}],
                }
            ]
        }
    }
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(festival_payload),
        ),
    )
    page.goto(dev_server)
    page.fill("#guess-input", "Inc")
    page.locator(".autocomplete-item", has_text="Inception").click()
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")

    # 4. Festival-gap scenario WITHOUT imdb_id appends Inception (2013) alongside Inception (2010)
    festival_no_imdb = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Inception",
                    "year": 2013,
                    "genres": ["Action"],
                    "link": "https://letterboxd.com/film/inception/",
                    "poster": "",
                    "reviews": [
                        {"text": "Festival release gap no imdb.", "author": "Anon"}
                    ],
                }
            ]
        }
    }
    page.unroute("**/movie_data.json")
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(festival_no_imdb),
        ),
    )
    page.evaluate("localStorage.clear()")
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text(
        "Festival release gap no imdb."
    )
    page.fill("#guess-input", "Inception")
    autocomplete = page.locator("#autocomplete-list")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-year")).to_have_text(["2010", "2013"])

    autocomplete.locator(".autocomplete-item", has_text="2010").click()
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_hidden()
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("2010")
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("↑ Newer")

    page.fill("#guess-input", "Inception")
    autocomplete.locator(".autocomplete-item", has_text="2013").click()
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")


def test_xss_escaped_in_reviews_and_links(page: Page, dev_server):
    xss_review = '<img src=x onerror="window.__xss=1">'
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
                    "genres": ["Horror"],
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


def test_xss_escaped_in_catalog_and_feedback_cards(page: Page, dev_server):
    xss_title = '<img src=x onerror="window.__xss_t=1">'
    xss_genre = '<img src=x onerror="window.__xss_g=1">'
    xss_dir = '<img src=x onerror="window.__xss_d=1">'
    xss_cast = '<img src=x onerror="window.__xss_c=1">'
    shard_idx = shard_index_for_id("tt9990001", 8)

    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    target_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Inception",
                    "year": 2010,
                    "runtime": 148,
                    "genres": ["Action"],
                    "directors": [xss_dir],
                    "cast": [xss_cast],
                    "link": "https://letterboxd.com/film/inception/",
                    "poster": "",
                    "reviews": [{"text": "Safe clue.", "author": "Anon"}],
                }
            ]
        }
    }
    catalog_payload = {
        "v": 2,
        "shards": 8,
        "genres": [xss_genre],
        "movies": [["tt9990001", f"Bad {xss_title}", 2009, 145, [0]]],
    }
    shard_payload = {
        "p": [xss_dir, xss_cast],
        "m": {"tt9990001": [[0], [1]]},
    }

    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(target_payload),
        ),
    )
    page.route(
        "**/movie_titles.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(catalog_payload),
        ),
    )
    page.route(
        f"**/movie_meta/{shard_idx:02x}.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(shard_payload),
        ),
    )

    page.goto(dev_server)
    page.fill("#guess-input", "Bad")
    expect(page.locator("#autocomplete-list")).to_be_visible()
    page.locator(".autocomplete-item").first.click()
    page.click("#guess-button")

    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card).to_be_visible()
    expect(card.locator(".guess-title")).to_contain_text(xss_title)
    expect(card.locator(".genre-chip")).to_contain_text(xss_genre)
    expect(card.locator('.feedback-pill[data-attr="director"]')).to_contain_text(
        xss_dir
    )
    expect(card.locator('.feedback-pill[data-attr="cast"]')).to_contain_text(xss_cast)
    assert page.evaluate(
        "[window.__xss_t, window.__xss_g, window.__xss_d, window.__xss_c]"
    ) == [None, None, None, None]


def test_loss_and_share_output(page: Page, dev_server):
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

    page.fill("#guess-input", "The Dark Knight")
    page.locator(".autocomplete-item", has_text="The Dark Knight").click()
    page.click("#guess-button")
    expect(page.locator(".guess-card.is-wrong.has-feedback")).to_be_visible()

    for _ in range(8):
        page.fill("#guess-input", "Wrong Movie")
        page.click("#guess-button")

    expect(page.locator("#guesses-remaining .highlight")).to_have_text("1")

    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Game Over")

    expected_grid = "\n".join(
        [
            SHARE_HEADER,
            "🟨🟨🟩🟩🟩",
            *(["⬛⬛⬛⬛⬛"] * 9),
        ]
    )
    expect(page.locator("#share-preview")).to_have_text(expected_grid)
    page.click("#share-button")
    expect(page.locator("#share-toast")).to_be_visible()
    assert (
        page.evaluate("window.__copied")
        == f"Letterguessd #{today_id}: X/10\n{expected_grid}\n{dev_server}/?id={today_id}"
    )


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
    expect(modal).to_contain_text("Shared Cast")
    expect(modal).not_to_contain_text("Next review")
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
    stats_bar = page.locator(".stats-bar")

    # Multi-match query hits maxHeight cap and must stay strictly below sticky .stats-bar
    guess_input.fill("e")
    expect(autocomplete).to_be_visible()
    ac_box = autocomplete.bounding_box()
    stats_box = stats_bar.bounding_box()
    assert ac_box is not None and stats_box is not None
    assert ac_box["y"] >= stats_box["y"] + stats_box["height"]

    guess_input.fill("Inc")
    expect(autocomplete).to_be_visible()
    items = autocomplete.locator(".autocomplete-item")
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(
        ["Inception", "Incendies"]
    )
    expect(autocomplete.locator(".autocomplete-year")).to_have_text(["2010", "2010"])
    ac_box = autocomplete.bounding_box()
    stats_box = stats_bar.bounding_box()
    assert ac_box is not None and stats_box is not None
    assert ac_box["y"] >= stats_box["y"] + stats_box["height"]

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
    expect(first_item.locator(".autocomplete-title")).to_have_text("The Matrix")
    expect(first_item.locator(".autocomplete-year")).to_have_text("1999")

    guess_input.press("ArrowDown")
    expect(first_item).to_have_class("autocomplete-item is-active")

    guess_input.press("Enter")
    expect(guess_input).to_have_value("The Matrix")
    expect(autocomplete).to_be_hidden()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")

    guess_input.press("Enter")
    expect(page.locator(".guess-card.is-wrong.has-feedback")).to_be_visible()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")


def test_autocomplete_diacritics_and_escape(page: Page, dev_server):
    page.goto(dev_server)

    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")

    guess_input.fill("amelie")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(["Amélie"])

    guess_input.fill("wall e")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(["WALL·E"])
    expect(autocomplete.locator(".autocomplete-match").first).to_have_text("WALL·E")

    guess_input.press("Escape")
    expect(autocomplete).to_be_hidden()


def test_review_progression_and_punctuation(page: Page, dev_server):
    page.goto(dev_server)
    expect(page.locator(".review-text")).to_have_count(1)
    expect(page.locator(".review-index")).to_have_text(["1 / 3"])
    expect(page.locator(".review-index").first).to_have_attribute(
        "aria-label", "Review 1 of 3"
    )

    # Punctuation-only guess does not consume a guess or reveal a review
    page.fill("#guess-input", "!!!")
    page.click("#guess-button")
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")
    expect(page.locator(".review-text")).to_have_count(1)
    expect(page.locator(".review-index")).to_have_text(["1 / 3"])

    # Wrong guess reveals review #2
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")
    expect(page.locator(".review-text")).to_have_count(2)
    expect(page.locator(".review-text").nth(1)).to_have_text("Second review clue.")
    expect(page.locator(".review-index")).to_have_text(["1 / 3", "2 / 3"])
    expect(page.locator(".review-index").nth(1)).to_have_attribute(
        "aria-label", "Review 2 of 3"
    )

    # Second wrong guess reveals review #3 (the final review)
    page.fill("#guess-input", "The Matrix")
    page.click("#guess-button")
    expect(page.locator(".review-text")).to_have_count(3)
    expect(page.locator(".review-text").nth(2)).to_have_text("Third review clue.")
    expect(page.locator(".review-index")).to_have_text(["1 / 3", "2 / 3", "3 / 3"])
    expect(page.locator(".review-index").nth(2)).to_have_attribute(
        "aria-label", "Review 3 of 3"
    )

    # Third wrong guess keeps review count at 3 cleanly
    page.fill("#guess-input", "Interstellar")
    page.click("#guess-button")
    expect(page.locator(".review-text")).to_have_count(3)
    expect(page.locator(".review-index")).to_have_text(["1 / 3", "2 / 3", "3 / 3"])
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("7")

    # Empty genres array on target movie omits the genres pill gracefully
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
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card).to_be_visible()
    expect(card.locator('.feedback-pill[data-attr="genres"]')).to_have_count(0)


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

    # Guess The Dark Knight -> close year, close genre, exact runtime, exact director, exact shared cast
    page.fill("#guess-input", "The Dark Knight")
    page.locator(".autocomplete-item", has_text="The Dark Knight").click()
    page.click("#guess-button")
    expect(page.locator(".guess-card.is-wrong.has-feedback")).to_be_visible()

    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    expect(page.locator(".guess-card.is-wrong:not(.has-feedback)")).to_be_visible()

    page.fill("#guess-input", "Inception")
    page.click("#guess-button")

    expect(page.locator("#end-screen")).to_be_visible()
    expected_grid = "\n".join(
        [
            SHARE_HEADER,
            "🟨🟨🟩🟩🟩",
            "⬛⬛⬛⬛⬛",
            "🟩🟩🟩🟩🟩",
        ]
    )
    expect(page.locator("#share-preview")).to_have_text(expected_grid)

    page.click("#share-button")
    expect(page.locator("#share-toast")).to_be_visible()

    expected = (
        f"Letterguessd #{today_id}: 3/10\n{expected_grid}\n{dev_server}/?id={today_id}"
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

    # When both navigator.clipboard.writeText and execCommand fail, toast shows clear fallback message
    fail_ctx = browser.new_context()
    try:
        f_page = fail_ctx.new_page()
        f_errors = []
        f_page.on("pageerror", lambda exc: f_errors.append(str(exc)))
        f_page.add_init_script(
            """
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: { writeText: () => Promise.reject(new Error('blocked')) }
            });
            document.execCommand = () => false;
            """
        )
        f_page.goto(dev_server)
        f_page.fill("#guess-input", "Inception")
        f_page.click("#guess-button")
        f_page.click("#share-button")
        expect(f_page.locator("#share-toast")).to_be_visible()
        expect(f_page.locator("#share-toast")).to_have_text(
            "Could not copy automatically."
        )
        assert not f_errors
    finally:
        fail_ctx.close()


def test_share_copy_feedback_ui(page: Page, browser, dev_server):
    page.add_init_script(
        """
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true,
            value: { writeText: () => Promise.resolve() }
        });
        """
    )

    page.goto(dev_server)
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()

    end_screen_before = page.locator("#end-screen").bounding_box()
    assert end_screen_before is not None

    share_btn = page.locator("#share-button")
    share_toast = page.locator("#share-toast")

    expect(share_btn).to_have_text("Copy Result")
    expect(share_btn).not_to_have_class(re.compile(r"\bis-copied\b"))

    share_btn.click()

    expect(share_btn).to_have_class(re.compile(r"\bis-copied\b"))
    expect(share_btn).to_have_text("Copied!")
    expect(share_toast).to_be_visible()
    expect(share_toast).to_have_text("Copied to clipboard!")
    expect(share_toast).not_to_have_class(re.compile(r"\bis-error\b"))

    # Toast is fixed-position inside the viewport and causes zero layout shift
    assert share_toast.evaluate("el => getComputedStyle(el).position") == "fixed"
    toast_box = share_toast.bounding_box()
    viewport = page.viewport_size
    assert toast_box is not None and viewport is not None
    assert toast_box["x"] >= 0
    assert toast_box["y"] >= 0
    assert toast_box["x"] + toast_box["width"] <= viewport["width"]
    assert toast_box["y"] + toast_box["height"] <= viewport["height"]

    end_screen_after = page.locator("#end-screen").bounding_box()
    assert end_screen_after is not None
    assert abs(end_screen_after["height"] - end_screen_before["height"]) < 0.5

    # Auto-hides toast and resets button back to Copy Result
    expect(share_toast).to_be_hidden(timeout=4000)
    expect(share_btn).not_to_have_class(re.compile(r"\bis-copied\b"), timeout=4000)
    expect(share_btn).to_have_text("Copy Result")

    # Failure state shows error toast styling and leaves button un-copied
    fail_ctx = browser.new_context()
    try:
        f_page = fail_ctx.new_page()
        f_page.add_init_script(
            """
            Object.defineProperty(navigator, 'clipboard', {
                configurable: true,
                value: { writeText: () => Promise.reject(new Error('blocked')) }
            });
            document.execCommand = () => false;
            """
        )
        f_page.goto(dev_server)
        f_page.fill("#guess-input", "Inception")
        f_page.click("#guess-button")
        expect(f_page.locator("#end-screen")).to_be_visible()

        f_btn = f_page.locator("#share-button")
        f_toast = f_page.locator("#share-toast")
        f_btn.click()

        expect(f_toast).to_be_visible()
        expect(f_toast).to_have_text("Could not copy automatically.")
        expect(f_toast).to_have_class(re.compile(r"\bis-error\b"))
        expect(f_btn).not_to_have_class(re.compile(r"\bis-copied\b"))
        expect(f_btn).to_have_text("Copy Result")
    finally:
        fail_ctx.close()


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

    page.evaluate("window.__spaMarker = 'kept'")
    history_len = page.evaluate("window.history.length")
    tomorrow_id = (date.today() + timedelta(days=1) - date(2026, 4, 10)).days
    page.click("#replay-notice .today-link")
    expect(page.locator(".review-text").first).to_have_text("There is no spoon.")
    expect(page.locator("#game-id-badge")).to_have_text(f"Game #{tomorrow_id}")
    expect(page.locator("#replay-notice")).to_be_hidden()
    assert page.evaluate("window.__spaMarker") == "kept"
    assert page.evaluate("window.history.length") == history_len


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
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(
        ["Zzyzx Obscure Pick"]
    )


def test_end_to_end_scraper_catalog_to_browser_pipeline(mocker, tmp_path, page: Page):
    from build_titles import build_titles_catalog
    from scraper import MovieProvider, ScraperApp

    mocker.patch("scraper.jitter_sleep")
    today = date.today()
    today_name = today.strftime("%A").lower()
    weekday_idx = today.weekday()  # Mon=0 .. Sun=6
    anchor_date = today - timedelta(days=1) if weekday_idx == 6 else today
    mock_date = mocker.patch("scraper.date")
    mock_date.today.return_value = anchor_date
    mock_date.side_effect = lambda *args, **kwargs: date(*args, **kwargs)

    mock_movie = mocker.patch("scraper.Movie")
    m = mock_movie.return_value
    m.title = "Pipeline Feature"
    m.year = 2025
    m.runtime = 112
    m.imdb_id = "tt7777777"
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
            "tconst\ttitleType\tprimaryTitle\tisAdult\tstartYear\truntimeMinutes\tgenres\n"
            "tt0000001\tmovie\tOther Catalog Movie\t0\t2023\t120\tMystery,Drama\n"
        )

    build_titles_catalog(
        output_path=str(tmp_path / "movie_titles.json"),
        meta_dir=str(tmp_path / "movie_meta"),
        shard_count=4,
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

        # Scraper filtered out theme from movie_data.json
        with open(tmp_path / "movie_data.json", encoding="utf-8") as f:
            scraped = json.load(f)
        assert scraped["movies"][today_name][0]["genres"] == ["Mystery"]

        # Wrong catalog guess shows attribute feedback from scraper -> build_titles pipeline
        page.fill("#guess-input", "Other Catalog")
        page.locator(".autocomplete-item", has_text="Other Catalog Movie").click()
        page.click("#guess-button")
        fb = page.locator(".guess-card.is-wrong.has-feedback").first
        expect(fb.locator('.feedback-pill[data-attr="year"]')).to_have_class(
            re.compile("is-close")
        )
        expect(fb.locator('.feedback-pill[data-attr="runtime"]')).to_have_class(
            re.compile("is-exact")
        )
        expect(fb.locator('.feedback-pill[data-attr="genres"]')).to_contain_text(
            "Mystery"
        )
        expect(fb.locator('.feedback-pill[data-attr="genres"]')).not_to_contain_text(
            "Spoiler theme"
        )

        # Autocomplete finds movie merged from scraper output and wins
        page.fill("#guess-input", "Pipeline")
        expect(page.locator("#autocomplete-list")).to_be_visible()
        page.locator(".autocomplete-item", has_text="Pipeline Feature").click()
        page.click("#guess-button")

        expect(page.locator("#end-screen")).to_be_visible()
        expect(page.locator("#movie-title")).to_have_text("Pipeline Feature (2025)")
        expected_grid = "\n".join(
            [
                SHARE_HEADER,
                "🟨🟨🟩⬛⬛",
                "🟩🟩🟩🟩🟩",
            ]
        )
        expect(page.locator("#share-preview")).to_have_text(expected_grid)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def test_feedback_exact_no_arrows_longer_partial_director_and_overflow_badges(
    page: Page, dev_server
):
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    target_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Target Epic",
                    "year": 2010,
                    "runtime": 150,
                    "genres": ["Action", "Drama"],
                    "directors": ["Dir A", "Dir B", "Dir C"],
                    "cast": ["Star 1", "Star 2", "Star 3", "Star 4"],
                    "link": "https://letterboxd.com/film/target-epic/",
                    "poster": "",
                    "reviews": [
                        {"text": "Ensemble clue.", "author": "Anon"},
                        {"text": "Second clue.", "author": "Anon"},
                        {"text": "Third clue.", "author": "Anon"},
                    ],
                }
            ]
        }
    }
    catalog_movies = [
        {
            "id": "tt9000001",
            "title": "Exact Overflow Guess",
            "year": 2010,
            "runtime": 150,
            "genres": ["Action", "Drama"],
            "directors": ["Dir A", "Dir B", "Dir C"],
            "cast": ["Star 1", "Star 2", "Star 3", "Star 4"],
        },
        {
            "id": "tt9000002",
            "title": "Shorter Partial Guess",
            "year": 2000,
            "runtime": 110,
            "genres": ["Action"],
            "directors": ["Dir A", "Other Dir"],
            "cast": ["Star 4"],
        },
    ]
    catalog_payload = _serialize_v2_catalog(catalog_movies, shard_count=1)
    shard_payload = {
        "p": [
            "Dir A",
            "Dir B",
            "Dir C",
            "Other Dir",
            "Star 1",
            "Star 2",
            "Star 3",
            "Star 4",
        ],
        "m": {
            "tt9000001": [[0, 1, 2], [4, 5, 6, 7]],
            "tt9000002": [[0, 3], [7]],
        },
    }

    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(target_payload),
        ),
    )
    page.route(
        "**/movie_titles.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(catalog_payload),
        ),
    )
    page.route(
        "**/movie_meta/00.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(shard_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("Ensemble clue.")

    # Guess 1: exact year/runtime with no directional arrows, +1 director & +2 cast overflow badges
    page.fill("#guess-input", "Exact Overflow Guess")
    page.locator(".autocomplete-item", has_text="Exact Overflow Guess").click()
    page.click("#guess-button")

    card1 = page.locator(".guess-card.is-wrong.has-feedback").nth(0)
    expect(card1.locator('.feedback-pill[data-attr="year"]')).to_have_class(
        re.compile("is-exact")
    )
    expect(
        card1.locator('.feedback-pill[data-attr="year"] .feedback-dir')
    ).to_have_count(0)
    expect(card1.locator('.feedback-pill[data-attr="runtime"]')).to_have_class(
        re.compile("is-exact")
    )
    expect(
        card1.locator('.feedback-pill[data-attr="runtime"] .feedback-dir')
    ).to_have_count(0)

    dir_pill1 = card1.locator('.feedback-pill[data-attr="director"]')
    expect(dir_pill1).to_have_class(re.compile("is-exact"))
    expect(dir_pill1.locator(".person-chip.is-exact")).to_have_text(["Dir A", "Dir B"])
    expect(dir_pill1.locator(".person-more")).to_have_text("+1")

    cast_pill1 = card1.locator('.feedback-pill[data-attr="cast"]')
    expect(cast_pill1).to_have_class(re.compile("is-exact"))
    expect(cast_pill1.locator(".person-chip.is-exact")).to_have_text(
        ["Star 1", "Star 2"]
    )
    expect(cast_pill1.locator(".person-more")).to_have_text("+2")

    # Guess 2: ↑ Longer runtime miss and partial co-director match
    page.fill("#guess-input", "Shorter Partial Guess")
    page.locator(".autocomplete-item", has_text="Shorter Partial Guess").click()
    page.click("#guess-button")

    card2 = page.locator(".guess-card.is-wrong.has-feedback").nth(1)
    rt_pill2 = card2.locator('.feedback-pill[data-attr="runtime"]')
    expect(rt_pill2).to_have_class(re.compile("is-miss"))
    expect(rt_pill2).to_contain_text("110m")
    expect(rt_pill2).to_contain_text("↑ Longer")

    dir_pill2 = card2.locator('.feedback-pill[data-attr="director"]')
    expect(dir_pill2).to_have_class(re.compile("is-close"))
    expect(dir_pill2.locator(".person-chip.is-exact")).to_have_text(["Dir A"])
    expect(dir_pill2.locator(".person-chip")).to_have_text(["Dir A", "Other Dir"])


def test_archive_empty_metadata_recovery_and_corrupt_shard_resilience(
    page: Page, dev_server
):
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    empty_meta_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Inception",
                    "year": 2009,
                    "genres": [],
                    "directors": [],
                    "cast": [],
                    "link": "https://letterboxd.com/film/inception/",
                    "poster": "",
                    "reviews": [{"text": "Sparse archived clue.", "author": "Anon"}],
                }
            ]
        }
    }
    # Sub-case A: near-year (±1) catalog + shard recovery fills all 5 attributes without imdb_id
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(empty_meta_payload),
        ),
    )
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("Sparse archived clue.")
    page.fill("#guess-input", "The Dark Knight")
    page.locator(".autocomplete-item", has_text="The Dark Knight").click()
    page.click("#guess-button")

    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_have_class(
        re.compile("is-close")
    )
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("↑ Newer")
    expect(card.locator('.feedback-pill[data-attr="genres"]')).to_have_class(
        re.compile("is-close")
    )
    expect(
        card.locator('.feedback-pill[data-attr="genres"] .genre-chip.is-exact')
    ).to_have_text(["Action"])
    expect(card.locator('.feedback-pill[data-attr="runtime"]')).to_have_class(
        re.compile("is-exact")
    )
    expect(card.locator('.feedback-pill[data-attr="runtime"]')).to_contain_text("152m")
    expect(card.locator('.feedback-pill[data-attr="runtime"]')).to_contain_text(
        "↓ Shorter"
    )
    expect(card.locator('.feedback-pill[data-attr="director"]')).to_have_class(
        re.compile("is-exact")
    )
    expect(card.locator('.feedback-pill[data-attr="director"]')).to_contain_text(
        "Christopher Nolan"
    )
    expect(card.locator('.feedback-pill[data-attr="cast"]')).to_have_class(
        re.compile("is-exact")
    )
    expect(card.locator('.feedback-pill[data-attr="cast"]')).to_contain_text(
        "Cillian Murphy"
    )

    # Sub-case B: invalid JSON and malformed shard object degrade gracefully with no pageerror
    page.unroute("**/movie_data.json")

    def _make_shard_handler(text):
        def _handle(route):
            route.fulfill(
                status=200,
                content_type="application/json",
                body=text,
            )

        return _handle

    for body in ["{not valid json", '{"bad": true}']:
        page.unroute("**/movie_meta/*.json")
        page.route("**/movie_meta/*.json", _make_shard_handler(body))
        page.goto(dev_server)
        expect(page.locator(".review-text").first).to_have_text(
            "A dream within a dream."
        )
        page.fill("#guess-input", "The Dark Knight")
        page.click("#guess-button")
        degraded = page.locator(".guess-card.is-wrong.has-feedback").first
        expect(degraded.locator('.feedback-pill[data-attr="year"]')).to_be_visible()
        expect(degraded.locator('.feedback-pill[data-attr="genres"]')).to_be_visible()
        expect(degraded.locator('.feedback-pill[data-attr="runtime"]')).to_be_visible()


def test_autocomplete_year_fallback_highlight_clear_and_enter_submit(
    page: Page, dev_server
):
    page.goto(dev_server)
    guess_input = page.locator("#guess-input")
    autocomplete = page.locator("#autocomplete-list")

    guess_input.fill("dune 1984")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(["Dune"])
    expect(autocomplete.locator(".autocomplete-year")).to_have_text(["1984"])
    expect(autocomplete.locator(".autocomplete-match").first).to_have_text("Dune")

    guess_input.fill("")
    page.wait_for_timeout(100)
    expect(autocomplete).to_be_hidden()

    guess_input.fill("The Dark Knight")
    expect(autocomplete).to_be_visible()
    guess_input.press("Enter")
    expect(autocomplete).to_be_hidden()
    expect(page.locator(".guess-card.is-wrong.has-feedback")).to_be_visible()
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")


def test_alternate_imdb_title_autocomplete_and_win(page: Page, dev_server):
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    star_wars_payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Star Wars",
                    "year": 1977,
                    "imdb_id": "tt0076759",
                    "runtime": 121,
                    "genres": ["Science Fiction"],
                    "directors": ["George Lucas"],
                    "cast": ["Mark Hamill"],
                    "link": "https://letterboxd.com/film/star-wars/",
                    "poster": "",
                    "reviews": [{"text": "A long time ago.", "author": "Fan"}],
                }
            ]
        }
    }
    catalog_payload = _serialize_v2_catalog(
        [
            {
                "id": "tt0076759",
                "title": "Star Wars: Episode IV - A New Hope",
                "year": 1977,
                "runtime": 121,
                "genres": ["Science Fiction"],
                "directors": ["George Lucas"],
                "cast": ["Mark Hamill"],
            }
        ],
        shard_count=0,
    )
    page.route(
        "**/movie_data.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(star_wars_payload),
        ),
    )
    page.route(
        "**/movie_titles.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(catalog_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A long time ago.")
    page.fill("#guess-input", "Star Wars")
    autocomplete = page.locator("#autocomplete-list")
    expect(autocomplete).to_be_visible()
    expect(autocomplete.locator(".autocomplete-title")).to_have_text(
        ["Star Wars", "Star Wars: Episode IV - A New Hope"]
    )
    autocomplete.locator(
        ".autocomplete-item", has_text="Star Wars: Episode IV - A New Hope"
    ).click()
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")

    # Reload and verify picking the Letterboxd title also wins
    page.evaluate("localStorage.clear()")
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A long time ago.")
    page.fill("#guess-input", "Star Wars")
    autocomplete.locator(
        ".autocomplete-item", has_text=re.compile(r"^Star Wars1977$")
    ).click()
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-title")).to_have_text("Excellent!")


def test_shard_prefetch_on_autocomplete_and_optimistic_hydration(
    page: Page, dev_server
):
    shard_hex = f"{shard_index_for_id('tt0468569', 8):02x}.json"
    page.add_init_script(
        """
        window.__shardRequests = [];
        window.__shardGate = new Promise((resolve) => {
            window.__releaseShards = resolve;
        });
        const origFetch = window.fetch.bind(window);
        window.fetch = (input, init) => {
            const url = typeof input === 'string' ? input : (input && input.url) || '';
            if (url.includes('movie_meta/')) {
                window.__shardRequests.push(url);
                return window.__shardGate.then(() => origFetch(input, init));
            }
            return origFetch(input, init);
        };
        """
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    page.fill("#guess-input", "The Dark Knight")
    expect(page.locator("#autocomplete-list")).to_be_visible()
    page.locator(".autocomplete-item", has_text="The Dark Knight").click()

    # Selecting the suggestion triggers shard prefetch BEFORE clicking Guess
    assert any(shard_hex in url for url in page.evaluate("window.__shardRequests")), (
        page.evaluate("window.__shardRequests")
    )

    # Submitting while shards are still pending renders Year/Genres/Runtime + next review immediately
    page.click("#guess-button")
    card = page.locator(".guess-card.is-wrong.has-feedback").first
    expect(card).to_be_visible()
    expect(card.locator('.feedback-pill[data-attr="year"]')).to_contain_text("2008")
    expect(card.locator('.feedback-pill[data-attr="genres"]')).to_contain_text("Action")
    expect(card.locator('.feedback-pill[data-attr="runtime"]')).to_contain_text("152m")
    expect(card.locator(".feedback-pill.is-loading")).to_have_count(2)
    expect(page.locator(".review-text").nth(1)).to_have_text("Second review clue.")
    expect(page.locator("#guess-button")).to_be_enabled()

    # Win immediately while shards are still pending, then release shards to verify in-place hydration
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()

    page.evaluate("window.__releaseShards()")
    expect(card.locator(".feedback-pill.is-loading")).to_have_count(0)
    expect(card.locator('.feedback-pill[data-attr="director"]')).to_contain_text(
        "Christopher Nolan"
    )
    expect(card.locator('.feedback-pill[data-attr="cast"]')).to_contain_text(
        "Cillian Murphy"
    )
    expected_grid = "\n".join(
        [
            SHARE_HEADER,
            "🟨🟨🟩🟩🟩",
            "🟩🟩🟩🟩🟩",
        ]
    )
    expect(page.locator("#share-preview")).to_have_text(expected_grid)

    # Reload Today and confirm the hydrated grid was persisted to localStorage
    page.reload()
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#share-preview")).to_have_text(expected_grid)


def test_review_index_badge_ten_reviews_and_layout(page: Page, dev_server):
    today_name = date.today().strftime("%A").lower()
    today_id = (date.today() - date(2026, 4, 10)).days
    # Provide 12 reviews to also confirm denominator caps at MAX_GUESSES (10)
    payload = {
        "movies": {
            today_name: [
                {
                    "id": today_id,
                    "date": date.today().isoformat(),
                    "title": "Inception",
                    "year": 2010,
                    "genres": ["Action", "Science Fiction"],
                    "link": "https://letterboxd.com/film/inception/",
                    "poster": "",
                    "reviews": [
                        {
                            "text": f"Curated clue number {i + 1}.",
                            "author": (
                                "VeryLongReviewerUsernameWithoutSpacesForMobileWrapCheck"
                                if i == 0
                                else f"Reviewer {i + 1}"
                            ),
                        }
                        for i in range(12)
                    ],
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
    expect(page.locator(".review-text").first).to_have_text("Curated clue number 1.")
    expect(page.locator(".review-index")).to_have_text(["1 / 10"])
    expect(page.locator(".review-index").first).to_have_attribute(
        "aria-label", "Review 1 of 10"
    )

    # Subtlety check: index text is smaller and lower-opacity than review quote
    styles = page.evaluate(
        """() => {
            const idx = document.querySelector('.review-index');
            const text = document.querySelector('.review-text');
            const is = getComputedStyle(idx);
            const ts = getComputedStyle(text);
            return {
                indexFontSize: parseFloat(is.fontSize),
                textFontSize: parseFloat(ts.fontSize),
                indexOpacity: parseFloat(is.opacity),
            };
        }"""
    )
    assert styles["indexFontSize"] < styles["textFontSize"]
    assert styles["indexOpacity"] < 1.0

    # Desktop & mobile non-overlap checks
    for viewport in ({"width": 1280, "height": 720}, {"width": 375, "height": 667}):
        page.set_viewport_size(viewport)
        idx_el = page.locator(".review-index").first
        author_el = page.locator(".review-author").first
        expect(idx_el).to_be_visible()
        expect(author_el).to_be_visible()
        idx_box = idx_el.bounding_box()
        author_box = author_el.bounding_box()
        assert idx_box is not None and author_box is not None
        assert idx_box["x"] + idx_box["width"] <= author_box["x"] + 0.5, (
            f"Footer elements overlapped at {viewport}: index={idx_box}, author={author_box}"
        )

    # Advancing reveals 2 / 10
    page.fill("#guess-input", "The Dark Knight")
    page.click("#guess-button")
    expect(page.locator(".review-index")).to_have_text(["1 / 10", "2 / 10"])
    expect(page.locator(".review-index").nth(1)).to_have_attribute(
        "aria-label", "Review 2 of 10"
    )


def _archive_fixture_history():
    epoch = date(2026, 4, 10)
    today = date.today()
    today_id = (today - epoch).days
    past_ids = [1, 2, max(3, today_id - 2), max(4, today_id - 1)]
    # Keep strictly distinct IDs <= today_id - 1
    unique_past = sorted({gid for gid in past_ids if 1 <= gid < today_id})
    tomorrow_id = today_id + 1

    games = [
        {
            "id": 0,
            "date": epoch.isoformat(),
            "title": "Prelaunch Film",
            "year": "2020",
            "genres": ["Drama"],
            "directors": ["Dir"],
            "cast": ["Actor"],
            "link": "https://letterboxd.com/film/prelaunch/",
            "poster": "",
            "reviews": [{"text": "Before launch.", "author": "Anon"}],
        }
    ]
    for idx, gid in enumerate(unique_past):
        gdate = epoch + timedelta(days=gid)
        games.append(
            {
                "id": gid,
                "date": gdate.isoformat(),
                "title": f"Archive Movie {gid}" if idx > 0 else "Pride & Prejudice",
                "year": "2005" if idx == 0 else str(2000 + idx),
                "genres": ["Drama", "Romance"],
                "directors": ["Joe Wright" if idx == 0 else f"Director {gid}"],
                "cast": ["Keira Knightley" if idx == 0 else f"Cast {gid}"],
                "link": f"https://letterboxd.com/film/archive-{gid}/",
                "poster": "",
                "reviews": [
                    {
                        "text": f"Archive clue {gid} first.",
                        "author": f"Archiver {gid}",
                    },
                    {
                        "text": f"Archive clue {gid} second.",
                        "author": f"Archiver {gid}",
                    },
                ],
            }
        )
    # Include a future entry in history.json to verify calendar disables it
    games.append(
        {
            "id": tomorrow_id,
            "date": (epoch + timedelta(days=tomorrow_id)).isoformat(),
            "title": "Future Spoiler",
            "year": "2027",
            "genres": ["Sci-Fi"],
            "directors": ["Future Dir"],
            "cast": ["Future Actor"],
            "link": "https://letterboxd.com/film/future/",
            "poster": "",
            "reviews": [{"text": "Tomorrow clue.", "author": "Time"}],
        }
    )
    return {"games": games}, unique_past, today_id, tomorrow_id


def test_archive_calendar_lazy_load_navigation_and_dismissal(page: Page, dev_server):
    history_payload, past_ids, today_id, tomorrow_id = _archive_fixture_history()
    history_requests = []

    def _handle_history(route):
        history_requests.append(route.request.url)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        )

    page.route("**/history.json", _handle_history)
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    assert len(history_requests) == 0

    modal = page.locator("#archive-modal")
    expect(modal).to_be_hidden()

    # Open modal via stats bar icon -> lazy loads history.json once
    page.click("#archive-button")
    expect(modal).to_be_visible()
    expect(page.locator("#calendar-grid")).to_be_visible()
    assert len(history_requests) == 1

    # Mon-Sun headers
    expect(page.locator(".calendar-weekdays span")).to_have_text(
        ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    )

    # Current month cannot advance forward; future day disabled; today active
    expect(page.locator("#calendar-next-month")).to_be_disabled()
    today_cell = page.locator(f'.calendar-day[data-game-id="{today_id}"]')
    expect(today_cell).to_be_enabled()
    expect(today_cell).to_have_class(re.compile(r"\bis-today\b"))
    expect(today_cell).to_have_class(re.compile(r"\bis-active\b"))
    expect(today_cell).to_have_attribute(
        "title", re.compile(rf"Game #{today_id} · Unplayed")
    )

    tomorrow_cell = page.locator(f'.calendar-day[data-game-id="{tomorrow_id}"]')
    if tomorrow_cell.count() > 0:
        expect(tomorrow_cell).to_be_disabled()
        expect(tomorrow_cell).to_have_class(re.compile(r"\bis-unavailable\b"))

    # Played counter covers past_ids + today
    expected_total = len(past_ids) + 1
    expect(page.locator("#calendar-played-count")).to_have_text(
        f"0 / {expected_total} played"
    )

    # Navigate back to April 2026 (Game #1 launch month)
    for _ in range(24):
        if page.locator("#calendar-prev-month").is_disabled():
            break
        page.click("#calendar-prev-month")
    expect(page.locator("#calendar-month-label")).to_have_text("April 2026")
    expect(page.locator("#calendar-prev-month")).to_be_disabled()

    # April 10 (id 0) is disabled; April 11 (id 1) is enabled; gap day (id 3) is disabled
    expect(page.locator('.calendar-day[data-game-id="0"]')).to_be_disabled()
    expect(page.locator('.calendar-day[data-game-id="1"]')).to_be_enabled()
    expect(page.locator('.calendar-day[data-game-id="3"]')).to_be_disabled()

    # Close via close button, reopen (uses cache, zero extra fetch), close via Escape & backdrop
    page.click("#close-archive-btn")
    expect(modal).to_be_hidden()

    page.click("#archive-button")
    expect(modal).to_be_visible()
    assert len(history_requests) == 1
    page.keyboard.press("Escape")
    expect(modal).to_be_hidden()

    page.click("#archive-button")
    expect(modal).to_be_visible()
    page.mouse.click(5, 5)
    expect(modal).to_be_hidden()


def test_archive_spa_switching_history_and_noop_active_day(page: Page, dev_server):
    history_payload, past_ids, today_id, _ = _archive_fixture_history()
    recent_id = past_ids[-1]
    page.route(
        "**/history.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    page.evaluate("window.__spaMarker = 'kept'")

    # Clicking already-active day is a no-op that closes the modal
    page.click("#archive-button")
    page.locator(f'.calendar-day[data-game-id="{today_id}"]').click()
    expect(page.locator("#archive-modal")).to_be_hidden()
    assert page.evaluate("window.__spaMarker") == "kept"

    # Navigate to Game #1 (April 2026) in-place
    page.click("#archive-button")
    for _ in range(24):
        if page.locator("#calendar-prev-month").is_disabled():
            break
        page.click("#calendar-prev-month")
    page.locator('.calendar-day[data-game-id="1"]').click()

    expect(page.locator(".review-text").first).to_have_text("Archive clue 1 first.")
    expect(page.locator("#game-id-badge")).to_have_text("Game #1")
    expect(page.locator("#replay-notice")).to_contain_text(
        "Replaying game from Apr 11, 2026"
    )
    expect(page.locator("#next-movie-timer")).to_be_hidden()
    assert page.url.endswith("/?id=1")
    assert page.evaluate("window.__spaMarker") == "kept"

    # Reopening calendar defaults to the active game's month (April 2026)
    page.click("#archive-button")
    expect(page.locator("#calendar-month-label")).to_have_text("April 2026")
    expect(page.locator('.calendar-day[data-game-id="1"]')).to_have_class(
        re.compile(r"\bis-active\b")
    )
    page.keyboard.press("Escape")

    # Clicking Play Today in replay banner switches back in-place
    page.click("#replay-notice .today-link")
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    expect(page.locator("#next-movie-timer")).to_be_visible()
    expect(page.locator("#replay-notice")).to_be_hidden()
    assert "?id=" not in page.url
    assert page.evaluate("window.__spaMarker") == "kept"

    # Browser Back / Forward work cleanly via popstate
    page.go_back()
    expect(page.locator(".review-text").first).to_have_text("Archive clue 1 first.")
    expect(page.locator("#game-id-badge")).to_have_text("Game #1")
    page.go_forward()
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    assert page.evaluate("window.__spaMarker") == "kept"

    # Switch to a recent game and verify it works too
    page.click("#archive-button")
    expect(page.locator(f'.calendar-day[data-game-id="{recent_id}"]')).to_be_visible()
    page.locator(f'.calendar-day[data-game-id="{recent_id}"]').click()
    expect(page.locator(".review-text").first).to_have_text(
        f"Archive clue {recent_id} first."
    )


def test_archive_midgame_confirmation_prompt(page: Page, dev_server):
    history_payload, past_ids, today_id, _ = _archive_fixture_history()
    recent_id = past_ids[-1]
    page.route(
        "**/history.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    # Make one wrong guess so game is unfinished with guessesMade = 1
    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")

    page.click("#archive-button")
    page.locator(f'.calendar-day[data-game-id="{recent_id}"]').click()

    confirm = page.locator("#confirm-modal")
    expect(confirm).to_be_visible()
    expect(page.locator("#confirm-modal-message")).to_have_text(
        f"Your 1 guess on Game #{today_id} won't be saved."
    )

    # Cancel keeps current game and guesses intact
    page.click("#confirm-cancel-btn")
    expect(confirm).to_be_hidden()
    expect(page.locator("#archive-modal")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("9")
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    # Confirming switches cleanly
    page.click("#archive-button")
    page.locator(f'.calendar-day[data-game-id="{recent_id}"]').click()
    expect(confirm).to_be_visible()
    page.click("#confirm-switch-btn")
    expect(confirm).to_be_hidden()
    expect(page.locator("#archive-modal")).to_be_hidden()
    expect(page.locator(".review-text").first).to_have_text(
        f"Archive clue {recent_id} first."
    )
    expect(page.locator("#guesses-remaining .highlight")).to_have_text("10")


def test_persistence_hybrid_revisit_and_first_result_preserved(page: Page, dev_server):
    history_payload, past_ids, today_id, _ = _archive_fixture_history()
    loss_id = past_ids[-1]
    page.route(
        "**/history.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    # Win Today in 2 guesses
    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-archive-button")).to_be_visible()
    expect(page.locator("#end-today-button")).to_be_hidden()
    expect(page.locator("#play-again-button")).to_be_hidden()

    # Reload Today -> immediately restores full end screen with Play Again
    page.reload()
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#completed-summary")).to_be_hidden()
    expect(page.locator("#movie-title")).to_have_text("Inception (2010)")
    expect(page.locator("#end-stats")).to_contain_text("2 guesses out of 10")
    expect(page.locator("#play-again-button")).to_be_visible()

    # Replay Today and win in 1 guess -> first recorded score (2) stays in localStorage
    page.click("#play-again-button")
    expect(page.locator("#end-screen")).to_be_hidden()
    expect(page.locator("#guess-area")).to_be_visible()
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")
    expect(page.locator("#end-stats")).to_contain_text("1 guess out of 10")

    stored_today = page.evaluate(
        f"JSON.parse(localStorage.getItem('letterguessd_results_v1'))['{today_id}']"
    )
    assert stored_today["won"] is True
    assert stored_today["guesses"] == 2

    # Open Game #1 via end-screen Previous Games button and win in 1 guess
    page.click("#end-archive-button")
    expect(page.locator("#archive-modal")).to_be_visible()
    for _ in range(24):
        if page.locator("#calendar-prev-month").is_disabled():
            break
        page.click("#calendar-prev-month")
    page.locator('.calendar-day[data-game-id="1"]').click()
    page.fill("#guess-input", "Pride & Prejudice")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#end-today-button")).to_be_visible()

    # Revisit Game #1 -> shows spoiler-free summary card (movie title hidden!)
    page.goto(f"{dev_server}/?id=1")
    expect(page.locator("#completed-summary")).to_be_visible()
    expect(page.locator("#end-screen")).to_be_hidden()
    expect(page.locator("#completed-summary-meta")).to_have_text(
        "Solved in 1 / 10 guess"
    )
    expect(page.locator("#movie-title")).to_have_text("")

    # Show Result reveals full end screen with Copy Result, Previous Games, Play Today, Play Again
    page.click("#summary-show-result-button")
    expect(page.locator("#completed-summary")).to_be_hidden()
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#movie-title")).to_have_text("Pride & Prejudice (2005)")
    expect(page.locator("#share-button")).to_be_visible()
    expect(page.locator("#end-archive-button")).to_be_visible()
    expect(page.locator("#end-today-button")).to_be_visible()
    expect(page.locator("#play-again-button")).to_be_visible()

    # Play Again starts fresh replay while preserving first result (1 guess win)
    page.click("#play-again-button")
    expect(page.locator("#end-screen")).to_be_hidden()
    expect(page.locator("#replay-notice")).to_be_visible()
    expect(page.locator(".review-text").first).to_have_text("Archive clue 1 first.")
    for _ in range(10):
        page.fill("#guess-input", "Wrong Movie")
        page.click("#guess-button")
    expect(page.locator("#end-title")).to_have_text("Game Over")
    stored_one = page.evaluate(
        "JSON.parse(localStorage.getItem('letterguessd_results_v1'))['1']"
    )
    assert stored_one["won"] is True
    assert stored_one["guesses"] == 1

    # Lose on a separate archived game -> verify lost badge and played counter in calendar
    page.goto(f"{dev_server}/?id={loss_id}")
    for _ in range(10):
        page.fill("#guess-input", "Wrong Movie")
        page.click("#guess-button")
    expect(page.locator("#end-title")).to_have_text("Game Over")

    page.click("#end-archive-button")
    expect(page.locator(f'.calendar-day[data-game-id="{today_id}"]')).to_have_class(
        re.compile(r"\bis-won\b")
    )
    expect(page.locator(f'.calendar-day[data-game-id="{today_id}"]')).to_have_attribute(
        "title", re.compile(r"Won in 2/10")
    )
    expect(page.locator(f'.calendar-day[data-game-id="{loss_id}"]')).to_have_class(
        re.compile(r"\bis-lost\b")
    )
    expect(page.locator(f'.calendar-day[data-game-id="{loss_id}"]')).to_have_attribute(
        "title", re.compile(r"Lost \(X/10\)")
    )
    expect(page.locator("#calendar-played-count")).to_have_text(
        f"3 / {len(past_ids) + 1} played"
    )


def test_archive_retry_and_mobile_layout(page: Page, dev_server):
    history_payload, _, today_id, _ = _archive_fixture_history()
    attempts = {"count": 0}

    def _flaky_history(route):
        attempts["count"] += 1
        if attempts["count"] == 1:
            route.fulfill(status=500, body="boom")
        else:
            route.fulfill(
                status=200,
                content_type="application/json",
                body=json.dumps(history_payload),
            )

    page.route("**/history.json", _flaky_history)
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")

    # Mobile stats-bar buttons stay inside viewport and do not overlap each other
    archive_box = page.locator("#archive-button").bounding_box()
    help_box = page.locator("#help-button").bounding_box()
    guesses_box = page.locator("#guesses-remaining").bounding_box()
    assert archive_box and help_box and guesses_box
    assert archive_box["x"] + archive_box["width"] <= help_box["x"] + 0.5
    assert guesses_box["x"] + guesses_box["width"] <= archive_box["x"] + 0.5
    assert help_box["x"] + help_box["width"] <= 375

    # Open archive -> first fetch fails -> Retry succeeds
    page.click("#archive-button")
    expect(page.locator("#calendar-status")).to_contain_text(
        "Could not load previous games."
    )
    page.click(".calendar-retry-btn")
    expect(page.locator("#calendar-grid")).to_be_visible()
    expect(page.locator(f'.calendar-day[data-game-id="{today_id}"]')).to_be_visible()

    # Archive modal fits inside 375px width with no horizontal overflow
    modal_content = page.locator(".archive-modal-content")
    overflow = modal_content.evaluate("el => el.scrollWidth > el.clientWidth + 1")
    assert overflow is False
    modal_box = modal_content.bounding_box()
    assert modal_box is not None
    assert modal_box["x"] >= 0 and modal_box["x"] + modal_box["width"] <= 375


def test_restored_share_copy_lost_summary_and_confirm_escape(page: Page, dev_server):
    history_payload, past_ids, today_id, _ = _archive_fixture_history()
    loss_id = past_ids[-1]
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
    page.route(
        "**/history.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        ),
    )

    # Win Today in 2 guesses, reload, and verify Copy Result on restored Today screen
    page.goto(dev_server)
    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()

    expected_today_grid = "\n".join([SHARE_HEADER, "⬛⬛⬛⬛⬛", "🟩🟩🟩🟩🟩"])
    page.reload()
    expect(page.locator("#end-screen")).to_be_visible()
    page.click("#share-button")
    expect(page.locator("#share-toast")).to_be_visible()
    assert (
        page.evaluate("window.__copied")
        == f"Letterguessd #{today_id}: 2/10\n{expected_today_grid}\n{dev_server}/?id={today_id}"
    )

    # Escape dismisses confirm-modal while keeping archive-modal open on unfinished game
    page.click("#play-again-button")
    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    page.click("#archive-button")
    page.locator(f'.calendar-day[data-game-id="{loss_id}"]').click()
    expect(page.locator("#confirm-modal")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#confirm-modal")).to_be_hidden()
    expect(page.locator("#archive-modal")).to_be_visible()

    # Switch to loss_id, lose in 10 guesses, reload, check lost summary + Copy Result on Show Result
    page.locator(f'.calendar-day[data-game-id="{loss_id}"]').click()
    page.click("#confirm-switch-btn")
    expect(page.locator(".review-text").first).to_have_text(
        f"Archive clue {loss_id} first."
    )
    for _ in range(10):
        page.fill("#guess-input", "Wrong Movie")
        page.click("#guess-button")
    expect(page.locator("#end-title")).to_have_text("Game Over")

    expected_loss_grid = "\n".join([SHARE_HEADER, *(["⬛⬛⬛⬛⬛"] * 10)])
    page.goto(f"{dev_server}/?id={loss_id}")
    expect(page.locator("#completed-summary")).to_be_visible()
    meta = page.locator("#completed-summary-meta")
    expect(meta).to_have_text("Missed (X / 10)")
    expect(meta).to_have_class(re.compile(r"\bis-lost\b"))

    # Copy Result on restored Past screen after Show Result
    page.click("#summary-show-result-button")
    expect(page.locator("#end-screen")).to_be_visible()
    page.click("#share-button")
    assert (
        page.evaluate("window.__copied")
        == f"Letterguessd #{loss_id}: X/10\n{expected_loss_grid}\n{dev_server}/?id={loss_id}"
    )

    # Revisit lost summary -> Play Again starts fresh -> replay banner Play Today triggers confirm modal
    page.goto(f"{dev_server}/?id={loss_id}")
    page.click("#summary-play-again-button")
    expect(page.locator("#completed-summary")).to_be_hidden()
    expect(page.locator(".review-text").first).to_have_text(
        f"Archive clue {loss_id} first."
    )
    page.fill("#guess-input", "Wrong Movie")
    page.click("#guess-button")
    page.click("#replay-notice .today-link")
    expect(page.locator("#confirm-modal")).to_be_visible()
    expect(page.locator("#confirm-modal-message")).to_have_text(
        f"Your 1 guess on Game #{loss_id} won't be saved."
    )
    page.click("#confirm-cancel-btn")
    expect(page.locator("#confirm-modal")).to_be_hidden()

    # Revisit lost summary -> summary Play Today button returns to Today directly
    page.goto(f"{dev_server}/?id={loss_id}")
    expect(page.locator("#completed-summary")).to_be_visible()
    page.click("#summary-today-button")
    expect(page.locator("#end-screen")).to_be_visible()
    expect(page.locator("#movie-title")).to_have_text("Inception (2010)")


def test_restricted_local_storage_graceful_and_in_memory_badges(page: Page, dev_server):
    history_payload, past_ids, today_id, _ = _archive_fixture_history()
    page.add_init_script(
        """
        Object.defineProperty(window, 'localStorage', {
            configurable: true,
            get() {
                throw new DOMException('Storage disabled', 'SecurityError');
            }
        });
        """
    )
    page.route(
        "**/history.json",
        lambda route: route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(history_payload),
        ),
    )

    page.goto(dev_server)
    expect(page.locator(".review-text").first).to_have_text("A dream within a dream.")
    page.fill("#guess-input", "Inception")
    page.click("#guess-button")
    expect(page.locator("#end-screen")).to_be_visible()

    # In-memory fallback preserves played badge and count for this session
    page.click("#end-archive-button")
    today_cell = page.locator(f'.calendar-day[data-game-id="{today_id}"]')
    expect(today_cell).to_have_class(re.compile(r"\bis-won\b"))
    expect(page.locator("#calendar-played-count")).to_have_text(
        f"1 / {len(past_ids) + 1} played"
    )

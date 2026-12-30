import gzip
import io
import json
import os
import stat
import subprocess
import sys

import pytest

from build_titles import (
    DEFAULT_SHARD_COUNT,
    _fetch_imdb_catalog_with_retry,
    _normalize_genres,
    _normalize_people,
    _write_json_atomic,
    _write_meta_shards_atomic,
    build_titles_catalog,
    extract_game_movies,
    extract_imdb_movies,
    load_existing_catalog,
    load_imdb_cast,
    load_imdb_directors,
    load_imdb_names,
    load_votes,
    main,
    merge_catalog_movies,
    normalize_genre_name,
    parse_runtime,
    parse_year,
    shard_index_for_id,
)


def _write_tsv_gz(path, rows: list[str]):
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for row in rows:
            f.write(row + "\n")


def test_python_js_shard_index_parity():
    ids = [
        "tt1375666",
        "tt0816692",
        "tt0087182",
        "tt1160419",
        "game:custom-obscure-film",
        "game:0",
        "legacy:42",
        "tt99999999",
    ]
    script = (
        "const { shardIndexForId } = require('./app.js');"
        f"const ids = {json.dumps(ids)};"
        f"console.log(JSON.stringify(ids.map(id => shardIndexForId(id, {DEFAULT_SHARD_COUNT}))));"
    )
    proc = subprocess.run(
        ["node", "-e", script],
        capture_output=True,
        text=True,
        check=True,
    )
    js_shards = json.loads(proc.stdout)
    py_shards = [shard_index_for_id(mid, DEFAULT_SHARD_COUNT) for mid in ids]
    assert js_shards == py_shards
    assert all(0 <= s < DEFAULT_SHARD_COUNT for s in py_shards)


def test_load_votes_filters_min_votes(tmp_path):
    ratings = tmp_path / "title.ratings.tsv.gz"
    _write_tsv_gz(
        ratings,
        [
            "tconst\taverageRating\tnumVotes",
            "tt0000001\t8.8\t10000",
            "tt0000002\t6.0\t499",
            "tt0000003\t7.5\t500",
            "tt0000004\t7.0\tnot_a_number",
        ],
    )

    votes = load_votes(str(ratings), min_votes=500)
    assert votes == {"tt0000001": 10000, "tt0000003": 500}


def test_normalize_genre_name():
    assert normalize_genre_name("Sci-Fi") == "Science Fiction"
    assert normalize_genre_name("Musical") == "Music"
    assert normalize_genre_name("  Drama ") == "Drama"
    assert normalize_genre_name(r"\N") == ""
    assert normalize_genre_name("") == ""
    assert normalize_genre_name(123) == ""

    assert _normalize_genres("Action, , \\N, Sci-Fi, action") == [
        "Action",
        "Science Fiction",
    ]
    assert _normalize_people(
        ["  ", r"\N", 42, "Chris Nolan", "chris nolan", "Denis Villeneuve"], limit=1
    ) == ["Chris Nolan"]

    assert parse_year(1850) == 1850
    assert parse_year(2100) == 2100
    assert parse_year(1849) is None
    assert parse_year(2101) is None
    assert parse_year("abc") is None
    assert parse_year(True) is None
    assert parse_year(None) is None

    assert parse_runtime(1) == 1
    assert parse_runtime("120") == 120
    assert parse_runtime(0) is None
    assert parse_runtime(-5) is None
    assert parse_runtime("abc") is None
    assert parse_runtime(True) is None
    assert parse_runtime(None) is None


def test_extract_imdb_movies_preserves_remakes_and_normalizes_genres(tmp_path):
    basics = tmp_path / "title.basics.tsv.gz"
    _write_tsv_gz(
        basics,
        [
            "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
            "tt0000001\tmovie\tInception\tInception\t0\t2010\t\\N\t148\tAction,Sci-Fi",
            "tt0000002\ttvSeries\tBreaking Bad\tBreaking Bad\t0\t2008\t2013\t49\tDrama",
            "tt0000003\tmovie\tAdult Film\tAdult Film\t1\t2020\t\\N\t90\tAdult",
            "tt0000004\ttvMovie\tNormal Heart\tNormal Heart\t0\t2014\t\\N\t132\tDrama",
            "tt0000005\tmovie\tinception\tinception\t0\t2020\t\\N\t95\tDrama",
            "tt0000006\tmovie\t\\N\tUnknown\t0\t2010\t\\N\t90\tDrama",
            "tt0000007\tshort\tShort Film\tShort Film\t0\t2019\t\\N\t10\tDrama",
            "tt0000008\tmovie\tParasite\tGisaengchung\t0\t2019\t\\N\t132\tThriller,Musical",
            "tt0000009\tmovie\tInception\tInception\t0\t2010\t\\N\t148\tDrama",
        ],
    )
    votes_by_id = {
        "tt0000001": 2500000,
        "tt0000002": 3000000,
        "tt0000003": 900000,
        "tt0000004": 50000,
        "tt0000005": 100000,
        "tt0000006": 200000,
        "tt0000007": 500000,
        "tt0000008": 1000000,
        "tt0000009": 1000,
    }

    top_two = extract_imdb_movies(str(basics), votes_by_id, limit=2)
    assert [m["title"] for m in top_two] == ["Inception", "Parasite"]

    movies = extract_imdb_movies(str(basics), votes_by_id, limit=10)
    assert [m["id"] for m in movies] == [
        "tt0000001",
        "tt0000008",
        "tt0000005",
        "tt0000004",
    ]
    assert movies[0]["genres"] == ["Action", "Science Fiction"]
    assert movies[0]["runtime"] == 148
    assert movies[1]["genres"] == ["Thriller", "Music"]


def test_extract_game_movies_and_merge_backfill(tmp_path):
    movie_data = tmp_path / "movie_data.json"
    movie_data.write_text(
        json.dumps(
            {
                "movies": {
                    "monday": [
                        {
                            "slug": "the-debut",
                            "title": "The Debut",
                            "year": 2026,
                            "runtime": 102,
                            "genres": [
                                "Drama",
                                "Brutal, violent prison drama",
                                "Bravery in War",
                                "Passion and romance",
                                "Epic heroes",
                            ],
                            "directors": ["Jane Doe"],
                            "cast": ["Star A"],
                        }
                    ],
                    "tuesday": [
                        {
                            "slug": "inception",
                            "title": "Inception",
                            "year": 2010,
                            "runtime": 148,
                            "imdb_id": "tt1375666",
                            "genres": ["Action", "Sci-Fi"],
                            "directors": ["Christopher Nolan"],
                            "cast": ["Leo", "Tom Hardy"],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    history = tmp_path / "history.json"
    history.write_text(
        json.dumps(
            {
                "games": [
                    {"title": "Pyaasa", "year": 1957, "slug": "pyaasa"},
                    {"title": "  "},
                    {"title": "inception", "year": 2010},
                ]
            }
        ),
        encoding="utf-8",
    )

    game_movies = extract_game_movies(str(movie_data), str(history))
    assert [m["title"] for m in game_movies] == [
        "The Debut",
        "Inception",
        "Pyaasa",
        "inception",
    ]
    assert game_movies[0]["genres"] == ["Drama"]

    primary = [
        {
            "id": "tt1375666",
            "title": "Inception",
            "year": 2010,
            "runtime": None,
            "genres": [],
            "directors": [],
            "cast": ["Leo", "Joseph Gordon-Levitt"],
        },
        {
            "id": "tt0050870",
            "title": "Pyaasa",
            "year": None,
            "runtime": 146,
            "genres": ["Drama"],
            "directors": ["Guru Dutt"],
            "cast": [],
        },
    ]
    merged = merge_catalog_movies(primary, game_movies)
    assert [m["title"] for m in merged] == [
        "Inception",
        "Pyaasa",
        "The Debut",
        "Pyaasa",
    ]
    assert merged[0]["runtime"] == 148
    assert merged[0]["genres"] == ["Action", "Science Fiction"]
    assert merged[0]["directors"] == ["Christopher Nolan"]
    assert merged[0]["cast"] == ["Leo", "Joseph Gordon-Levitt", "Tom Hardy"]
    assert merged[2]["id"] == "game:the-debut"

    # Year backfill registers (title, year) in by_title_year so duplicates don't append
    primary_with_year = [
        {
            "id": "tt0050870",
            "title": "Pyaasa",
            "year": None,
            "runtime": 146,
            "genres": ["Drama"],
            "directors": ["Guru Dutt"],
            "cast": [],
        }
    ]
    dup_game_movies = [
        {
            "imdb_id": "tt0050870",
            "slug": "pyaasa",
            "title": "Pyaasa",
            "year": 1957,
            "runtime": None,
            "genres": [],
            "directors": [],
            "cast": [],
        },
        {
            "imdb_id": None,
            "slug": "pyaasa-dup",
            "title": "Pyaasa",
            "year": 1957,
            "runtime": None,
            "genres": [],
            "directors": [],
            "cast": [],
        },
    ]
    merged_year = merge_catalog_movies(primary_with_year, dup_game_movies)
    assert len(merged_year) == 1
    assert merged_year[0]["year"] == 1957


def test_build_titles_catalog_full_5_tsv_pipeline(tmp_path):
    ratings = tmp_path / "title.ratings.tsv.gz"
    basics = tmp_path / "title.basics.tsv.gz"
    crew = tmp_path / "title.crew.tsv.gz"
    principals = tmp_path / "title.principals.tsv.gz"
    names = tmp_path / "name.basics.tsv.gz"
    movie_data = tmp_path / "movie_data.json"
    history = tmp_path / "history.json"
    output = tmp_path / "movie_titles.json"
    meta_dir = tmp_path / "movie_meta"

    _write_tsv_gz(
        ratings,
        [
            "tconst\taverageRating\tnumVotes",
            "tt1375666\t8.8\t2500000",
            "tt0816692\t8.7\t2100000",
            "tt1160419\t8.0\t900000",
            "tt0087182\t6.3\t180000",
        ],
    )
    _write_tsv_gz(
        basics,
        [
            "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
            "tt1375666\tmovie\tInception\tInception\t0\t2010\t\\N\t148\tAction,Sci-Fi",
            "tt0816692\tmovie\tInterstellar\tInterstellar\t0\t2014\t\\N\t169\tAdventure,Sci-Fi",
            "tt1160419\tmovie\tDune\tDune\t0\t2021\t\\N\t155\tAdventure,Sci-Fi",
            "tt0087182\tmovie\tDune\tDune\t0\t1984\t\\N\t137\tAdventure,Sci-Fi",
        ],
    )
    _write_tsv_gz(
        crew,
        [
            "tconst\tdirectors\twriters",
            "tt1375666\tnm0634240\tnm0634240",
            "tt0816692\tnm0634240\tnm0634240",
            "tt1160419\tnm0898288\t\\N",
            "tt0087182\tnm0000186\t\\N",
        ],
    )
    cast_rows = [
        "tconst\tordering\tnconst\tcategory\tjob\tcharacters",
        "tt1375666\t2\tnm0330687\tactor\t\\N\tArthur",
        "tt1375666\t1\tnm0000138\tactor\t\\N\tCobb",
        "tt1375666\t3\tnm0000001\tcomposer\t\\N\t\\N",
    ]
    for i in range(1, 13):
        cast_rows.append(f"tt0816692\t{13 - i}\tnm90000{i:02d}\tactor\t\\N\tRole {i}")
    _write_tsv_gz(principals, cast_rows)

    name_rows = [
        "nconst\tprimaryName",
        "nm0634240\tChristopher Nolan",
        "nm0898288\tDenis Villeneuve",
        "nm0000186\tDavid Lynch",
        "nm0000138\tLeonardo DiCaprio",
        "nm0330687\tJoseph Gordon-Levitt",
    ]
    for i in range(1, 13):
        name_rows.append(f"nm90000{i:02d}\tActor {i}")
    _write_tsv_gz(names, name_rows)

    movie_data.write_text(
        json.dumps(
            {
                "movies": {
                    "monday": [
                        {
                            "slug": "obscure-pick",
                            "title": "Obscure Pick",
                            "year": 2025,
                            "runtime": 98,
                            "genres": ["Mystery"],
                            "directors": ["Auteur"],
                            "cast": ["Lead Actor"],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )
    history.write_text(
        json.dumps({"games": [{"title": "Amélie", "year": 2001, "slug": "amelie"}]}),
        encoding="utf-8",
    )

    titles = build_titles_catalog(
        output_path=str(output),
        meta_dir=str(meta_dir),
        shard_count=8,
        limit=10,
        min_votes=500,
        movie_data_path=str(movie_data),
        history_path=str(history),
        basics_source=str(basics),
        ratings_source=str(ratings),
        crew_source=str(crew),
        principals_source=str(principals),
        names_source=str(names),
    )

    assert titles == [
        "Inception",
        "Interstellar",
        "Dune",
        "Dune",
        "Obscure Pick",
        "Amélie",
    ]

    catalog = json.loads(output.read_text(encoding="utf-8"))
    assert catalog["v"] == 2
    assert catalog["shards"] == 8
    assert "Science Fiction" in catalog["genres"]
    assert "Sci-Fi" not in catalog["genres"]
    assert len(list(meta_dir.glob("*.json"))) == 8
    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".movie_meta_*")) == []

    loaded = load_existing_catalog(str(output), meta_dir=str(meta_dir))
    by_id = {m["id"]: m for m in loaded}
    assert by_id["tt1375666"]["directors"] == ["Christopher Nolan"]
    assert by_id["tt1375666"]["cast"] == [
        "Leonardo DiCaprio",
        "Joseph Gordon-Levitt",
    ]
    assert len(by_id["tt0816692"]["cast"]) == 10
    assert by_id["tt0816692"]["cast"][0] == "Actor 12"
    assert by_id["tt1160419"]["year"] == 2021
    assert by_id["tt0087182"]["year"] == 1984
    assert by_id["game:obscure-pick"]["directors"] == ["Auteur"]
    assert by_id["game:obscure-pick"]["cast"] == ["Lead Actor"]


def test_build_titles_catalog_fallback_on_failure_v2_and_legacy(mocker, tmp_path):
    output = tmp_path / "movie_titles.json"
    meta_dir = tmp_path / "movie_meta"
    output.write_text(
        json.dumps(
            {
                "v": 2,
                "shards": 4,
                "genres": ["Drama"],
                "movies": [["tt0000001", "Cached Movie", 2020, 110, [0]]],
            }
        ),
        encoding="utf-8",
    )
    meta_dir.mkdir()
    shard_idx = shard_index_for_id("tt0000001", 4)
    (meta_dir / f"{shard_idx:02x}.json").write_text(
        json.dumps({"p": ["Dir One", "Act One"], "m": {"tt0000001": [[0], [1]]}}),
        encoding="utf-8",
    )
    movie_data = tmp_path / "movie_data.json"
    movie_data.write_text(
        json.dumps({"movies": {"monday": [{"title": "New Daily Movie"}]}}),
        encoding="utf-8",
    )

    mocker.patch(
        "build_titles._fetch_imdb_catalog_with_retry",
        side_effect=RuntimeError("network down"),
    )

    titles = build_titles_catalog(
        output_path=str(output),
        meta_dir=str(meta_dir),
        shard_count=4,
        movie_data_path=str(movie_data),
        history_path=str(tmp_path / "missing_history.json"),
    )
    assert titles == ["Cached Movie", "New Daily Movie"]
    reloaded = load_existing_catalog(str(output), meta_dir=str(meta_dir))
    assert reloaded[0]["directors"] == ["Dir One"]
    assert reloaded[0]["cast"] == ["Act One"]

    legacy_out = tmp_path / "legacy.json"
    legacy_out.write_text(json.dumps({"titles": ["Old Cached"]}), encoding="utf-8")
    legacy_titles = build_titles_catalog(
        output_path=str(legacy_out),
        meta_dir=str(tmp_path / "legacy_meta"),
        movie_data_path=str(movie_data),
        history_path=str(tmp_path / "missing_history.json"),
    )
    assert legacy_titles == ["Old Cached", "New Daily Movie"]


def test_build_titles_catalog_removes_stale_meta_dir_when_shards_zero(tmp_path):
    ratings = tmp_path / "ratings.tsv.gz"
    basics = tmp_path / "basics.tsv.gz"
    output = tmp_path / "movie_titles.json"
    meta_dir = tmp_path / "movie_meta"
    meta_dir.mkdir()
    (meta_dir / "00.json").write_text('{"p":["Old"],"m":{}}', encoding="utf-8")

    _write_tsv_gz(ratings, ["tconst\tnumVotes", "tt0000001\t1000"])
    _write_tsv_gz(
        basics,
        ["tconst\ttitleType\tprimaryTitle\tisAdult", "tt0000001\tmovie\tSolo\t0"],
    )

    build_titles_catalog(
        output_path=str(output),
        meta_dir=str(meta_dir),
        basics_source=str(basics),
        ratings_source=str(ratings),
        movie_data_path=None,
        history_path=None,
    )
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["shards"] == 0
    assert not meta_dir.exists()


def test_build_titles_catalog_raises_without_cache(mocker, tmp_path):
    output = tmp_path / "missing_titles.json"
    mocker.patch(
        "build_titles._fetch_imdb_catalog_with_retry",
        side_effect=RuntimeError("network down"),
    )

    with pytest.raises(RuntimeError, match="network down"):
        build_titles_catalog(
            output_path=str(output),
            movie_data_path=str(tmp_path / "missing_movie_data.json"),
            history_path=str(tmp_path / "missing_history.json"),
        )


def test_fetch_imdb_catalog_with_retry_remote_vs_local(mocker):
    mock_sleep = mocker.patch("build_titles.time.sleep")
    mock_load_votes = mocker.patch(
        "build_titles.load_votes", side_effect=RuntimeError("boom")
    )

    with pytest.raises(RuntimeError, match="boom"):
        _fetch_imdb_catalog_with_retry(
            basics_source="https://example.com/basics.tsv.gz",
            ratings_source="https://example.com/ratings.tsv.gz",
            limit=10,
            min_votes=500,
        )
    assert mock_load_votes.call_count == 3
    assert mock_sleep.call_count == 2

    mock_load_votes.reset_mock()
    mock_sleep.reset_mock()

    with pytest.raises(RuntimeError, match="boom"):
        _fetch_imdb_catalog_with_retry(
            basics_source="/tmp/basics.tsv.gz",
            ratings_source="/tmp/ratings.tsv.gz",
            limit=10,
            min_votes=500,
        )
    assert mock_load_votes.call_count == 1
    assert mock_sleep.call_count == 0


def test_corrupt_game_files_legacy_cache_and_empty_tsv(tmp_path):
    bad_movie_data = tmp_path / "movie_data.json"
    bad_movie_data.write_text("{corrupt", encoding="utf-8")
    bad_history = tmp_path / "history.json"
    bad_history.write_text("{corrupt", encoding="utf-8")
    assert extract_game_movies(str(bad_movie_data), str(bad_history)) == []

    legacy_cache = tmp_path / "legacy_titles.json"
    legacy_cache.write_text(
        json.dumps(["Legacy One", "  ", "Legacy Two"]), encoding="utf-8"
    )
    assert [m["title"] for m in load_existing_catalog(str(legacy_cache))] == [
        "Legacy One",
        "Legacy Two",
    ]

    empty_gz = tmp_path / "empty.tsv.gz"
    _write_tsv_gz(empty_gz, [])
    with pytest.raises(ValueError, match="Empty ratings dataset"):
        load_votes(str(empty_gz))
    with pytest.raises(ValueError, match="Empty basics dataset"):
        extract_imdb_movies(str(empty_gz), {})

    ratings = tmp_path / "ratings.tsv.gz"
    basics = tmp_path / "basics.tsv.gz"
    output = tmp_path / "out_titles.json"
    _write_tsv_gz(ratings, ["tconst\tnumVotes", "tt0000001\t1000"])
    _write_tsv_gz(
        basics,
        [
            "tconst\ttitleType\tprimaryTitle\tisAdult",
            "tt0000001\tmovie\tSolo\t0",
        ],
    )
    build_titles_catalog(
        output_path=str(output),
        basics_source=str(basics),
        ratings_source=str(ratings),
        movie_data_path=None,
        history_path=None,
    )
    assert list(tmp_path.glob("*.tmp")) == []
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["v"] == 2
    assert saved["shards"] == 0
    assert saved["movies"] == [["tt0000001", "Solo", None, None, []]]


def test_meta_shards_are_deterministic_and_world_readable(tmp_path):
    movies_a = [
        {
            "id": "tt0000002",
            "title": "Movie B",
            "year": 2020,
            "runtime": 100,
            "genres": ["Drama"],
            "directors": ["Zoe Dir"],
            "cast": ["Charlie", "Alice"],
        },
        {
            "id": "tt0000001",
            "title": "Movie A",
            "year": 2021,
            "runtime": 110,
            "genres": ["Drama"],
            "directors": ["Adam Dir"],
            "cast": ["Bob", "Alice"],
        },
    ]
    movies_b = list(reversed(movies_a))

    dir_a = tmp_path / "meta_a"
    dir_b = tmp_path / "meta_b"
    _write_meta_shards_atomic(str(dir_a), movies_a, shard_count=1)
    _write_meta_shards_atomic(str(dir_b), movies_b, shard_count=1)

    shard_a_path = dir_a / "00.json"
    shard_b_path = dir_b / "00.json"
    raw_a = shard_a_path.read_text(encoding="utf-8")
    raw_b = shard_b_path.read_text(encoding="utf-8")
    assert raw_a == raw_b

    parsed = json.loads(raw_a)
    assert parsed["p"] == sorted(parsed["p"])
    assert list(parsed["m"].keys()) == ["tt0000001", "tt0000002"]
    assert stat.S_IMODE(shard_a_path.stat().st_mode) == 0o644

    json_out = tmp_path / "catalog.json"
    _write_json_atomic(str(json_out), {"ok": True})
    assert stat.S_IMODE(json_out.stat().st_mode) == 0o644


def test_tsv_streamers_handle_reordered_id_columns(tmp_path):
    basics = tmp_path / "basics_reordered.tsv.gz"
    crew = tmp_path / "crew_reordered.tsv.gz"
    principals = tmp_path / "principals_reordered.tsv.gz"
    names = tmp_path / "names_reordered.tsv.gz"

    _write_tsv_gz(
        basics,
        [
            "titleType\ttconst\tprimaryTitle\tisAdult\tstartYear",
            "short\ttt0000001",
            "movie\ttt9999999\tIgnored Film\t0\t2015",
            "movie\ttt0000001\tReordered Film\t0\t2015",
        ],
    )
    _write_tsv_gz(
        crew,
        [
            "directors\ttconst",
            "nm0000001\ttt0000001",
        ],
    )
    _write_tsv_gz(
        principals,
        [
            "ordering\tcategory\tnconst\ttconst",
            "1\tactor\tnm0000002\ttt0000001",
        ],
    )
    _write_tsv_gz(
        names,
        [
            "primaryName\tnconst",
            "Dir One\tnm0000001",
            "Act Two\tnm0000002",
        ],
    )

    movies = extract_imdb_movies(str(basics), {"tt0000001": 5000})
    assert [m["title"] for m in movies] == ["Reordered Film"]
    assert load_imdb_directors(str(crew), {"tt0000001"}) == {"tt0000001": ["nm0000001"]}
    assert load_imdb_cast(str(principals), {"tt0000001"}) == {
        "tt0000001": ["nm0000002"]
    }
    assert load_imdb_names(str(names), {"nm0000001", "nm0000002"}) == {
        "nm0000001": "Dir One",
        "nm0000002": "Act Two",
    }


def test_remote_tsv_streaming_and_people_edge_cases(mocker, tmp_path):
    gz_payload = gzip.compress(b"tconst\tnumVotes\ntt0000001\t900\n")

    class FakeResponse:
        def __init__(self, body: bytes):
            self.raw = io.BytesIO(body)
            self.checked = False

        def raise_for_status(self):
            self.checked = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    fake_resp = FakeResponse(gz_payload)
    mock_get = mocker.patch("build_titles.requests.get", return_value=fake_resp)
    votes = load_votes("https://example.com/ratings.tsv.gz", min_votes=500)
    assert votes == {"tt0000001": 900}
    assert fake_resp.checked is True
    mock_get.assert_called_once()

    assert load_imdb_directors("unused.tsv.gz", set()) == {}
    assert load_imdb_cast("unused.tsv.gz", set()) == {}
    assert load_imdb_names("unused.tsv.gz", set()) == {}

    crew = tmp_path / "crew_edge.tsv.gz"
    _write_tsv_gz(
        crew,
        [
            "tconst\tdirectors",
            "tt0000001\t\\N",
            "tt0000002\t\\N, ,nm1,nm1,nm2,nm3",
        ],
    )
    assert load_imdb_directors(
        str(crew), {"tt0000001", "tt0000002"}, max_directors=2
    ) == {"tt0000002": ["nm1", "nm2"]}

    principals = tmp_path / "principals_edge.tsv.gz"
    _write_tsv_gz(
        principals,
        [
            "tconst\tordering\tnconst\tcategory",
            "tt0000002\t\\N\tnm9\tactor",
            "tt0000002\t2\t\\N\tactor",
            "tt0000002\t1\tnm1\tactor",
            "tt0000002\t3\tnm1\tactress",
        ],
    )
    assert load_imdb_cast(str(principals), {"tt0000002"}) == {
        "tt0000002": ["nm1", "nm9"]
    }


def test_merge_catalog_movies_near_year_and_edge_cases(tmp_path):
    movie_data = tmp_path / "movie_data.json"
    movie_data.write_text(
        json.dumps(
            {
                "movies": {
                    "bad_day": "not-a-list",
                    "monday": [{"title": "Valid Entry", "year": 2024}],
                }
            }
        ),
        encoding="utf-8",
    )
    extracted = extract_game_movies(str(movie_data), None)
    assert [m["title"] for m in extracted] == ["Valid Entry"]

    primary = [
        "not-a-dict",
        {"id": "tt000", "title": "   ", "year": 2020},
        {"id": "tt100", "title": "Festival Film", "year": 2010, "runtime": None},
        {"id": "tt100", "title": "Festival Film Dup ID", "year": 2011},
        {"id": "tt200", "title": "Twin Film", "year": 2019, "runtime": 100},
        {"id": "tt201", "title": "Twin Film", "year": 2021, "runtime": 110},
    ]
    game_movies = [
        {
            "imdb_id": None,
            "slug": None,
            "title": "Festival Film",
            "year": 2009,
            "runtime": 124,
            "genres": [],
            "directors": [],
            "cast": [],
        },
        {
            "imdb_id": None,
            "slug": None,
            "title": "Twin Film",
            "year": 2020,
            "runtime": 105,
            "genres": [],
            "directors": [],
            "cast": [],
        },
        {
            "imdb_id": "tt9990001",
            "slug": "with-imdb",
            "title": "With IMDb",
            "year": 2023,
            "runtime": 95,
            "genres": ["Drama"],
            "directors": [],
            "cast": [],
        },
        {
            "imdb_id": None,
            "slug": None,
            "title": "No Slug Two",
            "year": 2024,
            "runtime": 90,
            "genres": [],
            "directors": [],
            "cast": [],
        },
    ]
    merged = merge_catalog_movies(primary, game_movies)
    assert [m["id"] for m in merged] == [
        "tt100",
        "tt200",
        "tt201",
        "game:0",
        "tt9990001",
        "game:1",
    ]
    assert merged[0]["runtime"] == 124
    assert merged[1]["runtime"] == 100
    assert merged[2]["runtime"] == 110

    # Punctuation, en-dash, and diacritic variants merge into primary entries without duplicates
    punct_primary = [
        {"id": "tt1022603", "title": "500 Days of Summer", "year": 2009, "runtime": 95},
        {
            "id": "tt1951266",
            "title": "The Hunger Games: Mockingjay - Part 2",
            "year": 2015,
            "runtime": 137,
        },
        {
            "id": "tt0117905",
            "title": "Comrades: Almost a Love Story",
            "year": 1996,
            "runtime": 118,
        },
    ]
    punct_games = [
        {
            "imdb_id": None,
            "slug": "500-days-of-summer",
            "title": "(500) Days of Summer",
            "year": 2009,
            "runtime": None,
            "genres": ["Romance"],
            "directors": [],
            "cast": [],
        },
        {
            "imdb_id": None,
            "slug": "mockingjay-2",
            "title": "The Hunger Games: Mockingjay – Part 2",
            "year": 2015,
            "runtime": None,
            "genres": ["Action"],
            "directors": [],
            "cast": [],
        },
        {
            "imdb_id": None,
            "slug": "comrades",
            "title": "Comrades, Almost a Love Story",
            "year": 1996,
            "runtime": None,
            "genres": ["Drama"],
            "directors": [],
            "cast": [],
        },
    ]
    merged_punct = merge_catalog_movies(punct_primary, punct_games)
    assert [m["id"] for m in merged_punct] == ["tt1022603", "tt1951266", "tt0117905"]
    assert [m["genres"] for m in merged_punct] == [["Romance"], ["Action"], ["Drama"]]


def test_load_existing_catalog_corrupt_and_malformed_inputs(tmp_path):
    bad_catalog = tmp_path / "bad.json"
    bad_catalog.write_text("{not-json", encoding="utf-8")
    assert load_existing_catalog(str(bad_catalog)) == []

    catalog = tmp_path / "v2.json"
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    catalog.write_text(
        json.dumps(
            {
                "v": 2,
                "shards": 3,
                "genres": ["Drama"],
                "movies": [
                    "bad",
                    ["only_id"],
                    ["", "No ID"],
                    ["tt1", "   "],
                    ["tt0000001", "Valid One", 2020, 100, [0]],
                    ["tt0000002", "Valid Two", 2021, 105, [0]],
                ],
            }
        ),
        encoding="utf-8",
    )
    shard_bad = shard_index_for_id("tt0000001", 3)
    shard_malformed = shard_index_for_id("tt0000002", 3)
    if shard_bad == shard_malformed:
        # Pick an ID guaranteed to land in a different shard
        other_id = next(
            f"tt00000{i}"
            for i in range(10, 50)
            if shard_index_for_id(f"tt00000{i}", 3) != shard_bad
        )
        catalog_data = json.loads(catalog.read_text(encoding="utf-8"))
        catalog_data["movies"][-1][0] = other_id
        catalog.write_text(json.dumps(catalog_data), encoding="utf-8")
        shard_malformed = shard_index_for_id(other_id, 3)
    else:
        other_id = "tt0000002"

    (meta_dir / f"{shard_bad:02x}.json").write_text("{corrupt", encoding="utf-8")
    (meta_dir / f"{shard_malformed:02x}.json").write_text(
        json.dumps({"p": ["Dir"], "m": {other_id: [0]}}), encoding="utf-8"
    )
    loaded = load_existing_catalog(str(catalog), meta_dir=str(meta_dir))
    assert [m["id"] for m in loaded] == ["tt0000001", other_id]
    assert loaded[0]["directors"] == []
    assert loaded[1]["directors"] == []


def test_atomic_writers_cleanup_and_rollback_on_failure(mocker, tmp_path):
    target_json = tmp_path / "catalog.json"
    _write_json_atomic(str(target_json), {"version": 1})

    mocker.patch("build_titles.os.replace", side_effect=OSError("disk full"))
    with pytest.raises(OSError, match="disk full"):
        _write_json_atomic(str(target_json), {"version": 2})
    assert json.loads(target_json.read_text(encoding="utf-8")) == {"version": 1}
    assert list(tmp_path.glob("*.tmp")) == []

    mocker.stopall()

    meta_dir = tmp_path / "movie_meta"
    initial_movies = [
        {
            "id": "tt0000001",
            "title": "Movie A",
            "year": 2020,
            "runtime": 100,
            "genres": ["Drama"],
            "directors": ["Original Dir"],
            "cast": [],
        }
    ]
    _write_meta_shards_atomic(str(meta_dir), initial_movies, shard_count=1)

    real_replace = os.replace
    calls = {"count": 0}

    def flaky_replace(src, dst):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("swap failed")
        return real_replace(src, dst)

    mocker.patch("build_titles.os.replace", side_effect=flaky_replace)
    updated_movies = [{**initial_movies[0], "directors": ["New Dir"]}]
    with pytest.raises(OSError, match="swap failed"):
        _write_meta_shards_atomic(str(meta_dir), updated_movies, shard_count=1)

    saved_shard = json.loads((meta_dir / "00.json").read_text(encoding="utf-8"))
    assert saved_shard["p"] == ["Original Dir"]
    assert list(tmp_path.glob(".movie_meta_*")) == []


def test_cli_main_default_and_no_people(monkeypatch, tmp_path):
    ratings = tmp_path / "ratings.tsv.gz"
    basics = tmp_path / "basics.tsv.gz"
    crew = tmp_path / "crew.tsv.gz"
    principals = tmp_path / "principals.tsv.gz"
    names = tmp_path / "names.tsv.gz"
    output = tmp_path / "movie_titles.json"
    meta_dir = tmp_path / "movie_meta"
    missing_data = tmp_path / "missing_movie_data.json"
    missing_history = tmp_path / "missing_history.json"

    _write_tsv_gz(ratings, ["tconst\tnumVotes", "tt0000001\t2000"])
    _write_tsv_gz(
        basics,
        [
            "tconst\ttitleType\tprimaryTitle\tisAdult\tstartYear\truntimeMinutes\tgenres",
            "tt0000001\tmovie\tCLI Film\t0\t2022\t110\tDrama",
        ],
    )
    _write_tsv_gz(crew, ["tconst\tdirectors", "tt0000001\tnm0000001"])
    _write_tsv_gz(
        principals,
        ["tconst\tordering\tnconst\tcategory", "tt0000001\t1\tnm0000002\tactor"],
    )
    _write_tsv_gz(
        names,
        [
            "nconst\tprimaryName",
            "nm0000001\tCLI Director",
            "nm0000002\tCLI Actor",
        ],
    )

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_titles.py",
            "--output",
            str(output),
            "--meta-dir",
            str(meta_dir),
            "--shards",
            "2",
            "--movie-data",
            str(missing_data),
            "--history",
            str(missing_history),
            "--basics-file",
            str(basics),
            "--ratings-file",
            str(ratings),
            "--crew-file",
            str(crew),
            "--principals-file",
            str(principals),
            "--names-file",
            str(names),
        ],
    )
    main()
    saved = json.loads(output.read_text(encoding="utf-8"))
    assert saved["shards"] == 2
    loaded = load_existing_catalog(str(output), meta_dir=str(meta_dir))
    assert loaded[0]["directors"] == ["CLI Director"]
    assert loaded[0]["cast"] == ["CLI Actor"]

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_titles.py",
            "--output",
            str(output),
            "--meta-dir",
            str(meta_dir),
            "--shards",
            "2",
            "--movie-data",
            str(missing_data),
            "--history",
            str(missing_history),
            "--basics-file",
            str(basics),
            "--ratings-file",
            str(ratings),
            "--no-people",
        ],
    )
    main()
    saved_no_people = json.loads(output.read_text(encoding="utf-8"))
    assert saved_no_people["shards"] == 0
    assert not meta_dir.exists()

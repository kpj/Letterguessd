import gzip
import json

import pytest

from build_titles import (
    build_titles_catalog,
    extract_game_titles,
    extract_imdb_titles,
    load_votes,
    merge_titles,
)


def _write_tsv_gz(path, rows: list[str]):
    with gzip.open(path, "wt", encoding="utf-8") as f:
        for row in rows:
            f.write(row + "\n")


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


def test_extract_imdb_titles_filters_sorts_and_deduplicates(tmp_path):
    basics = tmp_path / "title.basics.tsv.gz"
    _write_tsv_gz(
        basics,
        [
            "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
            "tt0000001\tmovie\tInception\tInception\t0\t2010\t\\N\t148\tAction",
            "tt0000002\ttvSeries\tBreaking Bad\tBreaking Bad\t0\t2008\t2013\t49\tDrama",
            "tt0000003\tmovie\tAdult Film\tAdult Film\t1\t2020\t\\N\t90\tAdult",
            "tt0000004\ttvMovie\tNormal Heart\tNormal Heart\t0\t2014\t\\N\t132\tDrama",
            "tt0000005\tmovie\tinception\tinception\t0\t2020\t\\N\t95\tDrama",
            "tt0000006\tmovie\t\\N\tUnknown\t0\t2010\t\\N\t90\tDrama",
            "tt0000007\tshort\tShort Film\tShort Film\t0\t2019\t\\N\t10\tDrama",
            "tt0000008\tmovie\tParasite\tGisaengchung\t0\t2019\t\\N\t132\tThriller",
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
    }

    titles = extract_imdb_titles(str(basics), votes_by_id, limit=2)
    assert titles == ["Inception", "Parasite"]

    all_titles = extract_imdb_titles(str(basics), votes_by_id, limit=10)
    assert all_titles == ["Inception", "Parasite", "Normal Heart"]


def test_extract_game_titles_and_merge(tmp_path):
    movie_data = tmp_path / "movie_data.json"
    movie_data.write_text(
        json.dumps(
            {
                "movies": {
                    "monday": [{"title": "The Debut"}],
                    "tuesday": [{"title": "Inception"}],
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
                    {"title": "Pyaasa"},
                    {"title": "  "},
                    {"title": "inception"},
                ]
            }
        ),
        encoding="utf-8",
    )

    game_titles = extract_game_titles(str(movie_data), str(history))
    assert game_titles == ["The Debut", "Inception", "Pyaasa", "inception"]

    merged = merge_titles(["Inception", "The Matrix"], game_titles)
    assert merged == ["Inception", "The Matrix", "The Debut", "Pyaasa"]


def test_build_titles_catalog_end_to_end(tmp_path):
    ratings = tmp_path / "title.ratings.tsv.gz"
    basics = tmp_path / "title.basics.tsv.gz"
    movie_data = tmp_path / "movie_data.json"
    history = tmp_path / "history.json"
    output = tmp_path / "movie_titles.json"

    _write_tsv_gz(
        ratings,
        [
            "tconst\taverageRating\tnumVotes",
            "tt0000001\t8.8\t2500",
            "tt0000002\t8.7\t2000",
        ],
    )
    _write_tsv_gz(
        basics,
        [
            "tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres",
            "tt0000001\tmovie\tInception\tInception\t0\t2010\t\\N\t148\tAction",
            "tt0000002\tmovie\tThe Matrix\tThe Matrix\t0\t1999\t\\N\t136\tSci-Fi",
        ],
    )
    movie_data.write_text(
        json.dumps({"movies": {"monday": [{"title": "Obscure Pick"}]}}),
        encoding="utf-8",
    )
    history.write_text(
        json.dumps({"games": [{"title": "Amélie"}]}),
        encoding="utf-8",
    )

    titles = build_titles_catalog(
        output_path=str(output),
        limit=10,
        min_votes=500,
        movie_data_path=str(movie_data),
        history_path=str(history),
        basics_source=str(basics),
        ratings_source=str(ratings),
    )

    assert titles == ["Inception", "The Matrix", "Obscure Pick", "Amélie"]
    data = json.loads(output.read_text(encoding="utf-8"))
    assert data == {"titles": ["Inception", "The Matrix", "Obscure Pick", "Amélie"]}


def test_build_titles_catalog_fallback_on_failure(mocker, tmp_path):
    output = tmp_path / "movie_titles.json"
    output.write_text(json.dumps({"titles": ["Cached Movie"]}), encoding="utf-8")
    movie_data = tmp_path / "movie_data.json"
    movie_data.write_text(
        json.dumps({"movies": {"monday": [{"title": "New Daily Movie"}]}}),
        encoding="utf-8",
    )

    mocker.patch(
        "build_titles._fetch_imdb_titles_with_retry",
        side_effect=RuntimeError("network down"),
    )

    titles = build_titles_catalog(
        output_path=str(output),
        movie_data_path=str(movie_data),
        history_path=str(tmp_path / "missing_history.json"),
    )
    assert titles == ["Cached Movie", "New Daily Movie"]


def test_build_titles_catalog_raises_without_cache(mocker, tmp_path):
    output = tmp_path / "missing_titles.json"
    mocker.patch(
        "build_titles._fetch_imdb_titles_with_retry",
        side_effect=RuntimeError("network down"),
    )

    with pytest.raises(RuntimeError, match="network down"):
        build_titles_catalog(
            output_path=str(output),
            movie_data_path=str(tmp_path / "missing_movie_data.json"),
            history_path=str(tmp_path / "missing_history.json"),
        )


def test_fetch_imdb_titles_with_retry_remote_vs_local(mocker):
    from build_titles import _fetch_imdb_titles_with_retry

    mock_sleep = mocker.patch("build_titles.time.sleep")
    mock_load_votes = mocker.patch(
        "build_titles.load_votes", side_effect=RuntimeError("boom")
    )

    with pytest.raises(RuntimeError, match="boom"):
        _fetch_imdb_titles_with_retry(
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
        _fetch_imdb_titles_with_retry(
            basics_source="/tmp/basics.tsv.gz",
            ratings_source="/tmp/ratings.tsv.gz",
            limit=10,
            min_votes=500,
        )
    assert mock_load_votes.call_count == 1
    assert mock_sleep.call_count == 0


def test_corrupt_game_files_legacy_cache_and_empty_tsv(tmp_path):
    from build_titles import load_existing_titles

    bad_movie_data = tmp_path / "movie_data.json"
    bad_movie_data.write_text("{corrupt", encoding="utf-8")
    bad_history = tmp_path / "history.json"
    bad_history.write_text("{corrupt", encoding="utf-8")
    assert extract_game_titles(str(bad_movie_data), str(bad_history)) == []

    legacy_cache = tmp_path / "legacy_titles.json"
    legacy_cache.write_text(
        json.dumps(["Legacy One", "  ", "Legacy Two"]), encoding="utf-8"
    )
    assert load_existing_titles(str(legacy_cache)) == ["Legacy One", "Legacy Two"]

    empty_gz = tmp_path / "empty.tsv.gz"
    _write_tsv_gz(empty_gz, [])
    with pytest.raises(ValueError, match="Empty ratings dataset"):
        load_votes(str(empty_gz))
    with pytest.raises(ValueError, match="Empty basics dataset"):
        extract_imdb_titles(str(empty_gz), {})

    # End-to-end atomic write leaves no stray .tmp files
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

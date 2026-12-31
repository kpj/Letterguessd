const test = require('node:test');
const assert = require('node:assert/strict');
const app = require('../app.js');

const {
    MAX_GUESSES,
    SHARE_GRID_HEADER,
    FIRST_GAME_ID,
    getGameId,
    getDateForGameId,
    getGameIdFromYMD,
    formatShortDateFromISO,
    clampCalendarMonth,
    parseStoredResults,
    recordFirstResult,
    updateRecordedGrid,
    findMovieDataEntry,
    collectAvailableArchiveGames,
    buildCalendarMonth,
    countPlayedAvailable,
    shardIndexForId,
    parseYear,
    parseRuntime,
    extractTrailingYear,
    normalizeTitle,
    normalizeGenreKey,
    filterComparableGenres,
    normalizePersonName,
    stripLeadingArticle,
    extractSequelTokens,
    levenshteinDistance,
    isFuzzyMatch,
    isCorrectGuess,
    buildCatalogEntries,
    parseCatalogPayload,
    searchCatalogEntries,
    searchCatalog,
    resolveCatalogGuess,
    compareMovieAttributes,
    findHighlightRange,
    buildShareGrid,
} = app;

test('sequel and Roman-numeral boundaries', () => {
    assert.equal(isCorrectGuess('The Godfather Part II', 'The Godfather Part III'), false);
    assert.equal(isCorrectGuess('The Godfather Part III', 'The Godfather Part II'), false);
    assert.equal(isCorrectGuess('Mortal Kombat', 'Mortal Kombat II'), false);
    assert.equal(isCorrectGuess('Kill Bill: Vol. 1', 'Kill Bill: Vol. 2'), false);
    assert.equal(isCorrectGuess('Shrek', 'Shrek 2'), false);

    // Single "I" is NOT treated as a sequel numeral
    assert.equal(extractSequelTokens(normalizeTitle('I, Tonya')), '');
    assert.equal(isCorrectGuess('I Tonya', 'I, Tonya'), true);
    assert.equal(extractSequelTokens(normalizeTitle('Kill Bill: Vol. 2')), '2');
    assert.equal(extractSequelTokens(normalizeTitle('Mortal Kombat II')), 'ii');
});

test('length-threshold fuzzy matching boundaries', () => {
    // len <= 4: exact only
    assert.equal(isFuzzyMatch('it', 'in'), false);
    assert.equal(isFuzzyMatch('up', 'us'), false);
    assert.equal(isFuzzyMatch('her', 'he'), false);
    assert.equal(isFuzzyMatch('jaws', 'paws'), false);
    assert.equal(isCorrectGuess('In', 'It'), false);
    assert.equal(isCorrectGuess('Us', 'Up'), false);
    assert.equal(isCorrectGuess('He', 'Her'), false);
    assert.equal(isCorrectGuess('Paws', 'Jaws'), false);
    assert.equal(isCorrectGuess('Jaws', 'Jaws'), true);

    // len 5-8: maxDist = 1
    assert.equal(isFuzzyMatch('shrek', 'shrk'), true);
    assert.equal(isFuzzyMatch('shrek', 'shr'), false);
    assert.equal(isCorrectGuess('Shrk', 'Shrek'), true);
    assert.equal(isCorrectGuess('Shr', 'Shrek'), false);

    // len 9+: min(3, floor(maxLen * 0.2))
    assert.equal(isCorrectGuess('interstelar', 'Interstellar'), true); // 1 edit
    assert.equal(isCorrectGuess('interstelr', 'Interstellar'), true); // 2 edits
    assert.equal(isCorrectGuess('interstlr', 'Interstellar'), false); // 3 edits

    // "the shawshank redemption" len=24 -> maxDist capped at 3
    assert.equal(isCorrectGuess('the shawshnk redemptn', 'The Shawshank Redemption'), true); // 3 edits
    assert.equal(isCorrectGuess('the shwshnk redemptn', 'The Shawshank Redemption'), false); // 4 edits
    assert.equal(levenshteinDistance('kitten', 'sitting'), 3);
    assert.equal(levenshteinDistance('same', 'same'), 0);
});

test('remake year disambiguation in isCorrectGuess', () => {
    // Picking the 1984 remake when target is 2021 must NOT count as correct
    assert.equal(isCorrectGuess('Dune (1984)', 'Dune', { targetYear: 2021 }), false);
    assert.equal(isCorrectGuess('Dune', 'Dune', { guessYear: 1984, targetYear: 2021 }), false);
    // Exact or festival release year (+/- 1 or 2) matches
    assert.equal(isCorrectGuess('Dune (2021)', 'Dune', { targetYear: 2021 }), true);
    assert.equal(isCorrectGuess('Dune (2020)', 'Dune', { targetYear: 2021 }), true);
    assert.equal(isCorrectGuess('Dune (2019)', 'Dune', { targetYear: 2021 }), true);
    assert.equal(isCorrectGuess('Dune (2018)', 'Dune', { targetYear: 2021 }), false);
    // Without guess year, plain title still matches
    assert.equal(isCorrectGuess('Dune', 'Dune', { targetYear: 2021 }), true);
});

test('article stripping, ampersand, diacritics, unicode, and punctuation-only guesses', () => {
    assert.equal(isCorrectGuess('Matrix', 'The Matrix'), true);
    assert.equal(isCorrectGuess('Matrx', 'The Matrix'), true);
    assert.equal(isCorrectGuess('Clockwork Orange', 'A Clockwork Orange'), true);
    assert.equal(isCorrectGuess('Pride and Prejudice', 'Pride & Prejudice'), true);
    assert.equal(isCorrectGuess('Amelie', 'Amélie'), true);
    assert.equal(isCorrectGuess('wall e', 'WALL·E'), true);

    assert.equal(normalizeTitle('千と千尋'), '千と千尋');
    assert.equal(isCorrectGuess('千と千尋', '千と千尋'), true);
    assert.equal(isCorrectGuess('もののけ姫', '千と千尋'), false);

    assert.equal(isCorrectGuess('', 'Inception'), false);
    assert.equal(isCorrectGuess('   ', 'Inception'), false);
    assert.equal(isCorrectGuess('!!!', 'Inception'), false);
    assert.equal(isCorrectGuess('!!!', '???'), false);
});

test('all-pairs real corpus matching invariant', () => {
    const corpus = [
        'WALL·E',
        '(500) Days of Summer',
        'C/o Kancharapalem',
        'Kill Bill: Vol. 1',
        'Kill Bill: Vol. 2',
        '3 Women',
        'It',
        'It Follows',
        'Her',
        'Up',
        'Us',
        'Jaws',
        'Shrek',
        'Shrek 2',
        'The Matrix',
        'The Matrix Reloaded',
        'Spider-Man',
        'Spider-Man: Homecoming',
        'Spider-Man: No Way Home',
        'Spider-Man: Into the Spider-Verse',
        'Pride & Prejudice',
        'Amélie',
        'Inception',
        'Interstellar',
        'The Godfather',
        'The Godfather Part II',
        'The Godfather Part III',
        'Mortal Kombat',
        'Mortal Kombat II',
        'I, Tonya',
        '2001: A Space Odyssey',
        'Inglourious Basterds',
        'Pyaasa',
        'Akira',
        'Hereditary',
    ];

    const singleChars = 'abcdefghijklmnopqrstuvwxyz0123456789'.split('');
    const bareArticles = ['the', 'a', 'an'];

    for (let i = 0; i < corpus.length; i++) {
        const title = corpus[i];
        const ascii = title.normalize('NFD').replace(/[\u0300-\u036f]/g, '');
        const noArt = stripLeadingArticle(normalizeTitle(title));

        assert.equal(isCorrectGuess(title, title), true, `self: ${title}`);
        assert.equal(isCorrectGuess(title.toLowerCase(), title), true, `lower: ${title}`);
        assert.equal(isCorrectGuess(title.toUpperCase(), title), true, `upper: ${title}`);
        assert.equal(isCorrectGuess(ascii, title), true, `diacritic-stripped: ${title}`);
        assert.equal(isCorrectGuess(noArt, title), true, `article-stripped: ${title}`);

        for (const ch of singleChars) {
            assert.equal(isCorrectGuess(ch, title), false, `single char "${ch}" vs "${title}"`);
        }
        for (const art of bareArticles) {
            assert.equal(isCorrectGuess(art, title), false, `article "${art}" vs "${title}"`);
        }

        for (let j = 0; j < corpus.length; j++) {
            if (i === j) continue;
            assert.equal(
                isCorrectGuess(corpus[i], corpus[j]),
                false,
                `false positive: "${corpus[i]}" matched "${corpus[j]}"`,
            );
        }
    }
});

test('shardIndexForId is deterministic and bounded', () => {
    const idx1 = shardIndexForId('tt1375666', 64);
    const idx2 = shardIndexForId('tt1375666', 64);
    assert.equal(idx1, idx2);
    assert.equal(idx1 >= 0 && idx1 < 64, true);
    assert.equal(shardIndexForId('', 64), 0);
    assert.equal(shardIndexForId('game:custom-movie', 64) >= 0, true);
    assert.equal(shardIndexForId('game:custom-movie', 64) < 64, true);
});

test('genre and person normalization helpers', () => {
    assert.equal(normalizeGenreKey('Sci-Fi'), 'science fiction');
    assert.equal(normalizeGenreKey('Science Fiction'), 'science fiction');
    assert.equal(normalizeGenreKey('Musical'), 'music');
    assert.equal(normalizeGenreKey('  Drama  '), 'drama');

    assert.deepEqual(
        filterComparableGenres([
            'Action',
            'Brutal, violent prison drama and revenge',
            'Bloody vampire horror',
            'Bravery in War',
            'Epic heroes',
            'Faith and religion',
            'Passion and romance',
            'Relationship comedy',
            'Song and dance',
            'Spooky, scary comedy',
            'Sci-Fi',
        ]),
        ['Action', 'Sci-Fi'],
    );
    // Keeps entries if every label is custom/non-standard so fixtures aren't wiped completely
    assert.deepEqual(
        filterComparableGenres(['Long descriptive theme phrase here']),
        ['Long descriptive theme phrase here'],
    );

    assert.equal(normalizePersonName('Denis Villeneuve'), 'denis villeneuve');
    assert.equal(normalizePersonName('Timothée Chalamet'), 'timothee chalamet');
    assert.equal(normalizePersonName('Robert Downey Jr.'), 'robert downey jr');
});

test('parseCatalogPayload supports v2 and legacy v1 formats while preserving remakes', () => {
    const v2 = parseCatalogPayload({
        v: 2,
        shards: 64,
        genres: ['Adventure', 'Drama', 'Science Fiction'],
        movies: [
            ['tt1160419', 'Dune', 2021, 155, [0, 1, 2]],
            ['tt0087182', 'Dune', 1984, 137, [0, 2]],
        ],
    });
    assert.equal(v2.shardCount, 64);
    assert.equal(v2.entries.length, 2);
    assert.equal(v2.entries[0].hasDuplicateTitle, true);
    assert.equal(v2.entries[1].hasDuplicateTitle, true);
    assert.deepEqual(v2.entries[0].genres, ['Adventure', 'Drama', 'Science Fiction']);
    assert.equal(v2.entries[1].year, 1984);

    // Search with trailing year narrows to the right remake
    const hits1984 = searchCatalogEntries(v2.entries, 'dune 1984', 5);
    assert.equal(hits1984.length, 1);
    assert.equal(hits1984[0].id, 'tt0087182');

    // Legacy v1 object and plain array
    const v1 = parseCatalogPayload({ titles: ['Inception', 'Interstellar'] });
    assert.equal(v1.shardCount, 0);
    assert.deepEqual(v1.entries.map(e => e.title), ['Inception', 'Interstellar']);
    assert.equal(v1.entries[0].hasDuplicateTitle, false);

    const arr = parseCatalogPayload(['Matrix']);
    assert.equal(arr.shardCount, 0);
    assert.deepEqual(arr.entries.map(e => e.title), ['Matrix']);
});

test('resolveCatalogGuess handles selected entry, trailing year, fuzzy, and unmatched text', () => {
    const { entries } = buildCatalogEntries([
        { id: 'tt1160419', title: 'Dune', year: 2021, runtime: 155, genres: ['Science Fiction'] },
        { id: 'tt0087182', title: 'Dune', year: 1984, runtime: 137, genres: ['Science Fiction'] },
        { id: 'tt1375666', title: 'Inception', year: 2010, runtime: 148, genres: ['Action', 'Sci-Fi'] },
    ]);

    assert.equal(resolveCatalogGuess('Dune (1984)', entries).id, 'tt0087182');
    assert.equal(resolveCatalogGuess('Dune', entries).id, 'tt1160419'); // first/most-popular
    assert.equal(resolveCatalogGuess('Dune (1984)', entries, entries[1]).id, 'tt0087182');
    assert.equal(resolveCatalogGuess('Inception (2010)', entries).id, 'tt1375666');
    assert.equal(resolveCatalogGuess('Inception (2009)', entries).id, 'tt1375666');
    assert.equal(resolveCatalogGuess('Inception (1995)', entries), null);
    assert.equal(resolveCatalogGuess('Incepton', entries).id, 'tt1375666');
    assert.equal(resolveCatalogGuess('Totally Made Up Film', entries), null);
});

test('compareMovieAttributes covers exact, close, miss, and unknown states', () => {
    const target = {
        title: 'Inception',
        year: 2010,
        runtime: 148,
        genres: ['Action', 'Science Fiction', 'Adventure'],
        directors: ['Christopher Nolan'],
        cast: ['Leonardo DiCaprio', 'Joseph Gordon-Levitt', 'Elliot Page', 'Tom Hardy'],
    };

    // Exact match on Year, Runtime (+/-10), Director, Shared Cast; close on Genres (Sci-Fi == Science Fiction)
    const exactish = compareMovieAttributes(
        {
            year: 2010,
            runtime: 155,
            genres: ['Sci-Fi', 'Drama'],
            directors: ['Christopher Nolan'],
            cast: ['Tom Hardy', 'Matthew McConaughey'],
        },
        target,
    );
    assert.equal(exactish.hasAny, true);
    assert.deepEqual(exactish.year, { status: 'exact', value: 2010, direction: null });
    assert.deepEqual(exactish.genres, {
        status: 'close',
        items: [
            { name: 'Sci-Fi', matched: true },
            { name: 'Drama', matched: false },
        ],
    });
    assert.deepEqual(exactish.runtime, { status: 'exact', value: 155, direction: 'lower' });
    assert.deepEqual(exactish.director, {
        status: 'exact',
        items: [{ name: 'Christopher Nolan', matched: true }],
    });
    assert.deepEqual(exactish.cast, { status: 'exact', shared: ['Tom Hardy'] });

    // Close year (+4 => higher), close runtime (-21 => higher), exact genre set, co-director partial match
    const partial = compareMovieAttributes(
        {
            year: 2014,
            runtime: 169,
            genres: ['Adventure', 'Action', 'Sci-Fi'],
            directors: ['Christopher Nolan', 'Someone Else'],
            cast: ['Matthew McConaughey'],
        },
        target,
    );
    assert.deepEqual(partial.year, { status: 'close', value: 2014, direction: 'lower' });
    assert.equal(partial.genres.status, 'exact');
    assert.deepEqual(partial.runtime, { status: 'close', value: 169, direction: 'lower' });
    assert.equal(partial.director.status, 'close');
    assert.deepEqual(partial.cast, { status: 'miss', shared: [] });

    // Far misses pointing higher/newer/longer
    const misses = compareMovieAttributes(
        {
            year: 1995,
            runtime: 95,
            genres: ['Comedy'],
            directors: ['Wes Anderson'],
            cast: ['Bill Murray'],
        },
        target,
    );
    assert.deepEqual(misses.year, { status: 'miss', value: 1995, direction: 'higher' });
    assert.equal(misses.genres.status, 'miss');
    assert.deepEqual(misses.runtime, { status: 'miss', value: 95, direction: 'higher' });
    assert.equal(misses.director.status, 'miss');
    assert.equal(misses.cast.status, 'miss');

    // All missing -> hasAny false
    const empty = compareMovieAttributes({}, {});
    assert.equal(empty.hasAny, false);
    assert.equal(empty.year.status, 'unknown');
    assert.equal(empty.genres.status, 'unknown');
    assert.equal(empty.runtime.status, 'unknown');
    assert.equal(empty.director.status, 'unknown');
    assert.equal(empty.cast.status, 'unknown');
});

test('searchCatalog ranking precedence and maxResults cap', () => {
    const { entries } = buildCatalogEntries([
        'Superheat',
        'In the Heat of the Night',
        'The Heat',
        'Heat Wave',
        'Heat',
        'heat', // duplicate should be deduped
        'Heaters 1',
        'Heaters 2',
        'Heaters 3',
        'Heaters 4',
    ]);

    const results = searchCatalog(entries, 'heat', 5);
    assert.deepEqual(results, ['The Heat', 'Heat', 'Heat Wave', 'Heaters 1', 'Heaters 2']);
    assert.equal(results.length, 5);

    const all = searchCatalog(entries, 'heat', 20);
    assert.equal(all.indexOf('Heat') < all.indexOf('Heat Wave'), true);
    assert.equal(all.indexOf('Heat Wave') < all.indexOf('In the Heat of the Night'), true);
    assert.equal(all.indexOf('In the Heat of the Night') < all.indexOf('Superheat'), true);
    assert.deepEqual(searchCatalog(entries, '   '), []);
});

test('findHighlightRange handles ASCII, diacritics, and non-match', () => {
    assert.deepEqual(findHighlightRange('Inception', 'cep'), { start: 2, end: 5 });
    assert.deepEqual(findHighlightRange('Amélie', 'amelie'), { start: 0, end: 6 });
    assert.equal(findHighlightRange('Inception', 'xyz'), null);
    assert.equal(findHighlightRange('Inception', '   '), null);
});

test('buildShareGrid renders Wordle-style multi-row grid', () => {
    const grid = buildShareGrid([
        {
            type: 'wrong',
            feedback: {
                hasAny: true,
                year: { status: 'close' },
                genres: { status: 'close' },
                runtime: { status: 'miss' },
                director: { status: 'exact' },
                cast: { status: 'unknown' },
            },
        },
        { type: 'wrong', feedback: null },
        { type: 'correct' },
    ]);
    assert.equal(
        grid,
        [
            SHARE_GRID_HEADER,
            '🟨🟨⬛🟩⬛',
            '⬛⬛⬛⬛⬛',
            '🟩🟩🟩🟩🟩',
        ].join('\n'),
    );

    const fullLoss = Array.from({ length: MAX_GUESSES }, () => ({ type: 'wrong', feedback: null }));
    assert.equal(
        buildShareGrid(fullLoss),
        [SHARE_GRID_HEADER, ...Array(MAX_GUESSES).fill('⬛⬛⬛⬛⬛')].join('\n'),
    );
});

test('getGameId handles epoch, day 1, year boundary, and leap day', () => {
    assert.equal(getGameId(new Date(2026, 3, 10)), 0);
    assert.equal(getGameId(new Date(2026, 3, 11)), 1);
    assert.equal(getGameId(new Date(2027, 0, 1)) - getGameId(new Date(2026, 11, 31)), 1);
    assert.equal(getGameId(new Date(2028, 1, 29)) - getGameId(new Date(2028, 1, 28)), 1);
    assert.equal(getGameId(new Date(2028, 2, 1)) - getGameId(new Date(2028, 1, 29)), 1);
});

test('parseYear, parseRuntime, and extractTrailingYear boundaries', () => {
    assert.equal(parseYear(2010), 2010);
    assert.equal(parseYear('1850'), 1850);
    assert.equal(parseYear('2100'), 2100);
    assert.equal(parseYear(1849), null);
    assert.equal(parseYear(2101), null);
    assert.equal(parseYear('1849'), null);
    assert.equal(parseYear(2010.5), null);
    assert.equal(parseYear(true), null);
    assert.equal(parseYear(null), null);
    assert.equal(parseYear('201'), null);
    assert.equal(parseYear('abcd'), null);

    assert.equal(parseRuntime(148), 148);
    assert.equal(parseRuntime('148'), 148);
    assert.equal(parseRuntime(' 90 '), 90);
    assert.equal(parseRuntime(0), null);
    assert.equal(parseRuntime(-10), null);
    assert.equal(parseRuntime('0'), null);
    assert.equal(parseRuntime('abc'), null);
    assert.equal(parseRuntime(12.5), null);
    assert.equal(parseRuntime(true), null);
    assert.equal(parseRuntime(null), null);

    assert.deepEqual(extractTrailingYear('Dune (1984)'), { title: 'Dune', year: 1984 });
    assert.deepEqual(extractTrailingYear('Movie (1234)'), { title: 'Movie (1234)', year: null });
    assert.deepEqual(extractTrailingYear('Plain'), { title: 'Plain', year: null });
    assert.deepEqual(extractTrailingYear(''), { title: '', year: null });
    assert.deepEqual(extractTrailingYear(null), { title: '', year: null });
});

test('resolveCatalogGuess fuzzy+year, ambiguity, edited selectedEntry, and year-in-title search', () => {
    const { entries } = buildCatalogEntries([
        { id: 'tt1160419', title: 'Dune', year: 2021, runtime: 155, genres: ['Science Fiction'] },
        { id: 'tt0087182', title: 'Dune', year: 1984, runtime: 137, genres: ['Science Fiction'] },
        { id: 'tt0087182-dup', title: 'Dune', year: 1984, runtime: 137, genres: ['Science Fiction'] },
        { id: 'tt1375666', title: 'Inception', year: 2010, runtime: 148, genres: ['Action', 'Sci-Fi'] },
        { id: 'tt0126029', title: 'Shrek', year: 2001, runtime: 90, genres: ['Animation'] },
        { id: 'tt0000999', title: 'Shrew', year: 2001, runtime: 95, genres: ['Drama'] },
        { id: 'tt1856101', title: 'Blade Runner 2049', year: 2017, runtime: 164, genres: ['Science Fiction'] },
    ]);

    // Identical (title, year) duplicate is deduped while distinct remake years remain
    assert.equal(entries.filter(e => e.title === 'Dune').length, 2);

    // Fuzzy match with trailing year hint
    assert.equal(resolveCatalogGuess('Incepton (2009)', entries).id, 'tt1375666');
    assert.equal(resolveCatalogGuess('Incepton (1995)', entries), null);

    // Ambiguous multiple fuzzy matches return null
    assert.equal(resolveCatalogGuess('Shred', entries), null);

    // Edited rawGuess ignores stale selectedEntry
    const dune1984 = entries.find(e => e.id === 'tt0087182');
    assert.equal(resolveCatalogGuess('Inception', entries, dune1984).id, 'tt1375666');

    // Trailing-year search falls back to full title match when no film matches that release year
    const brHits = searchCatalogEntries(entries, 'Blade Runner 2049', 5);
    assert.equal(brHits.length, 1);
    assert.equal(brHits[0].id, 'tt1856101');
});

test('compareMovieAttributes aliases, diacritics, exact zero-diff runtime, and boundary tolerances', () => {
    const target = {
        title: 'Target',
        year: 2010,
        runtime: 148,
        genres: ['Music'],
        directors: ['Alfonso Cuarón'],
        cast: ['Robert Downey Jr.', 'Timothée Chalamet', 'Tom Hardy'],
    };

    // Alias Musical <-> Music, diacritic/punctuation-insensitive people, 0-diff runtime, multiple shared cast
    const match = compareMovieAttributes(
        {
            year: 2015,
            runtime: 148,
            genres: ['Musical'],
            directors: ['Alfonso Cuaron'],
            cast: ['Robert Downey Jr', 'Timothee Chalamet', 'robert downey jr.'],
        },
        target,
    );
    assert.deepEqual(match.year, { status: 'close', value: 2015, direction: 'lower' });
    assert.equal(match.genres.status, 'exact');
    assert.deepEqual(match.runtime, { status: 'exact', value: 148, direction: null });
    assert.equal(match.director.status, 'exact');
    assert.deepEqual(match.cast, {
        status: 'exact',
        shared: ['Robert Downey Jr', 'Timothee Chalamet'],
    });

    // Boundary tolerances: year ±6 miss; runtime ±10 exact, ±11 close, ±25 close, ±26 miss
    assert.equal(compareMovieAttributes({ year: 2004 }, target).year.status, 'miss');
    assert.equal(compareMovieAttributes({ year: 2005 }, target).year.status, 'close');
    assert.equal(compareMovieAttributes({ runtime: 138 }, target).runtime.status, 'exact');
    assert.equal(compareMovieAttributes({ runtime: 137 }, target).runtime.status, 'close');
    assert.equal(compareMovieAttributes({ runtime: 123 }, target).runtime.status, 'close');
    assert.equal(compareMovieAttributes({ runtime: 122 }, target).runtime.status, 'miss');
});

test('hyphen, interpunct, and spaceless autocomplete matching and highlight', () => {
    const { entries } = buildCatalogEntries([
        { id: 'tt0910970', title: 'WALL·E', year: 2008 },
        { id: 'tt0145487', title: 'Spider-Man', year: 2002 },
        { id: 'tt4633694', title: 'Spider-Man: Into the Spider-Verse', year: 2018 },
    ]);

    for (const q of ['wall e', 'wall-e', 'walle']) {
        assert.equal(searchCatalog(entries, q, 5)[0], 'WALL·E', `search: ${q}`);
        assert.equal(resolveCatalogGuess(q, entries).id, 'tt0910970', `resolve: ${q}`);
    }
    for (const q of ['spider man', 'spider-man', 'spiderman']) {
        const hits = searchCatalog(entries, q, 5);
        assert.equal(hits[0], 'Spider-Man', `search first: ${q}`);
        assert.equal(hits.includes('Spider-Man: Into the Spider-Verse'), true, `search verse: ${q}`);
        assert.equal(resolveCatalogGuess(q, entries).id, 'tt0145487', `resolve: ${q}`);
    }

    assert.deepEqual(findHighlightRange('WALL·E', 'wall e'), { start: 0, end: 6 });
    assert.deepEqual(findHighlightRange('WALL·E', 'wall-e'), { start: 0, end: 6 });
    assert.deepEqual(findHighlightRange('Spider-Man', 'spider man'), { start: 0, end: 10 });
});

test('getDateForGameId, getGameIdFromYMD, formatShortDateFromISO, and clampCalendarMonth', () => {
    assert.deepEqual(getDateForGameId(FIRST_GAME_ID), {
        year: 2026,
        month: 3,
        day: 11,
        iso: '2026-04-11',
    });
    assert.equal(getGameIdFromYMD(2026, 3, 11), 1);
    assert.equal(getGameIdFromYMD(2026, 3, 10), 0);
    assert.equal(getGameIdFromYMD(2026, 11, 30), getDateForGameId(getGameIdFromYMD(2026, 11, 30)).iso === '2026-12-30' ? 264 : -1);
    assert.equal(formatShortDateFromISO('2026-04-11'), 'Apr 11, 2026');

    const min = { year: 2026, month: 3 };
    const max = { year: 2026, month: 11 };
    assert.deepEqual(clampCalendarMonth(2025, 0, min, max), min);
    assert.deepEqual(clampCalendarMonth(2026, 2, min, max), min);
    assert.deepEqual(clampCalendarMonth(2026, 7, min, max), { year: 2026, month: 7 });
    assert.deepEqual(clampCalendarMonth(2027, 1, min, max), max);
    // Safely handle min > max (e.g. clock set before launch)
    assert.deepEqual(clampCalendarMonth(2026, 1, min, { year: 2026, month: 1 }), { year: 2026, month: 1 });
});

test('parseStoredResults, recordFirstResult, and updateRecordedGrid', () => {
    assert.deepEqual(parseStoredResults(null), {});
    assert.deepEqual(parseStoredResults('{bad json'), {});
    assert.deepEqual(parseStoredResults('[]'), {});
    assert.deepEqual(parseStoredResults('{"1": null, "abc": {"won": true, "guesses": 2}, "2": {"won": "yes", "guesses": 2}, "3": {"won": true, "guesses": 0}, "4": {"won": true, "guesses": 11}}'), {});

    const parsed = parseStoredResults(JSON.stringify({
        1: { won: true, guesses: 3, grid: 'abc' },
        2: { won: false, guesses: 10 },
    }));
    assert.deepEqual(parsed, {
        1: { won: true, guesses: 3, grid: 'abc' },
        2: { won: false, guesses: 10, grid: '' },
    });

    // Reject invalid gameIds and normalize out-of-range guesses to MAX_GUESSES
    assert.equal(recordFirstResult({}, -1, { won: true, guesses: 2 }).recorded, false);
    assert.equal(recordFirstResult({}, 1.5, { won: true, guesses: 2 }).recorded, false);
    assert.equal(recordFirstResult({}, '5', { won: true, guesses: 2 }).recorded, false);
    assert.equal(recordFirstResult({}, 10, { won: true, guesses: 0 }).results['10'].guesses, MAX_GUESSES);
    assert.equal(recordFirstResult({}, 11, { won: true, guesses: 99 }).results['11'].guesses, MAX_GUESSES);

    // Record first result strictly preserves original entry on subsequent replay
    const first = recordFirstResult({}, 42, { won: false, guesses: MAX_GUESSES, grid: 'loss-grid' });
    assert.equal(first.recorded, true);
    assert.deepEqual(first.results['42'], { won: false, guesses: MAX_GUESSES, grid: 'loss-grid' });

    const second = recordFirstResult(first.results, 42, { won: true, guesses: 1, grid: 'win-grid' });
    assert.equal(second.recorded, false);
    assert.deepEqual(second.results['42'], { won: false, guesses: MAX_GUESSES, grid: 'loss-grid' });

    // updateRecordedGrid updates only existing keys
    const hydrated = updateRecordedGrid(first.results, 42, 'hydrated-grid');
    assert.deepEqual(hydrated['42'], { won: false, guesses: MAX_GUESSES, grid: 'hydrated-grid' });
    assert.deepEqual(updateRecordedGrid(first.results, 99, 'missing'), first.results);
});

test('findMovieDataEntry handles explicit id, weekday fallback, past exclusion, and id mismatch', () => {
    const todayId = getGameIdFromYMD(2026, 11, 31); // Thursday
    const schedule = {
        movies: {
            wednesday: [{ id: todayId - 1, title: 'Yesterday Explicit' }],
            thursday: [{ title: 'Today No ID' }],
            friday: [{ id: todayId + 1, title: 'Tomorrow Explicit' }],
            saturday: [{ id: 999, title: 'Wrong Week' }],
        },
    };
    assert.equal(findMovieDataEntry(schedule, todayId - 1, todayId).title, 'Yesterday Explicit');
    const todayFallback = findMovieDataEntry(schedule, todayId, todayId);
    assert.equal(todayFallback.title, 'Today No ID');
    assert.equal(todayFallback.id, todayId);
    assert.equal(todayFallback.date, '2026-12-31');
    // Does not mutate source object
    assert.equal(schedule.movies.thursday[0].id, undefined);
    // Past day without explicit ID does not fall back by weekday
    assert.equal(findMovieDataEntry({ movies: { wednesday: [{ title: 'Past No ID' }] } }, todayId - 1, todayId), null);
    // Explicit ID mismatch on weekday slot is rejected
    assert.equal(findMovieDataEntry(schedule, todayId + 2, todayId), null);
    assert.equal(findMovieDataEntry(null, todayId, todayId), null);
});

test('collectAvailableArchiveGames filters to [1, todayId] and merges extraEntries', () => {
    const historyPayload = {
        games: [
            { id: 0, title: 'Prelaunch' },
            { id: 1, title: 'Day 1' },
            { id: 2, title: 'Day 2' },
            { id: 20, title: 'Future in history' },
        ],
    };
    const movieDataPayload = {
        movies: {
            monday: [{ id: 10, title: 'Today' }],
            tuesday: [{ id: 11, title: 'Tomorrow' }],
            wednesday: [{ title: 'No ID' }],
        },
    };
    const map = collectAvailableArchiveGames(movieDataPayload, historyPayload, 10, [{ id: 9, title: 'Extra' }]);
    assert.deepEqual([...map.keys()].sort((a, b) => a - b), [1, 2, 9, 10]);
});

test('buildCalendarMonth handles Monday-first offsets, leap years, statuses, flags, and countPlayedAvailable', () => {
    // April 2026 starts on Wednesday -> Mon=0, Tue=1, Wed=2 => leadingBlanks = 2
    // Game #1 is April 11 2026; days 1..10 are pre-launch
    const april = buildCalendarMonth(2026, 3, {
        todayId: 5, // April 15
        activeGameId: 2, // April 12
        availableIds: new Set([1, 2, 4, 5, 6]), // #3 is a gap day, #6 is future
        resultsMap: {
            1: { won: true, guesses: 3, grid: '' },
            4: { won: false, guesses: 10, grid: '' },
            99: { won: true, guesses: 1, grid: '' }, // unavailable/future shouldn't count
        },
    });
    assert.equal(april.leadingBlanks, 2);
    assert.equal(april.days.length, 30);

    // Pre-launch day (April 10, id 0)
    assert.equal(april.days[9].id, 0);
    assert.equal(april.days[9].isBeforeLaunch, true);
    assert.equal(april.days[9].isAvailable, false);
    assert.equal(april.days[9].status, 'unavailable');

    // Won day (April 11, id 1)
    assert.equal(april.days[10].id, 1);
    assert.equal(april.days[10].status, 'won');
    assert.equal(april.days[10].result.guesses, 3);

    // Active unplayed day (April 12, id 2)
    assert.equal(april.days[11].id, 2);
    assert.equal(april.days[11].isActive, true);
    assert.equal(april.days[11].status, 'unplayed');

    // Gap day (April 13, id 3)
    assert.equal(april.days[12].id, 3);
    assert.equal(april.days[12].isAvailable, false);
    assert.equal(april.days[12].status, 'unavailable');

    // Lost day (April 14, id 4)
    assert.equal(april.days[13].id, 4);
    assert.equal(april.days[13].status, 'lost');

    // Today (April 15, id 5)
    assert.equal(april.days[14].id, 5);
    assert.equal(april.days[14].isToday, true);
    assert.equal(april.days[14].isAvailable, true);
    assert.equal(april.days[14].status, 'unplayed');

    // Future day even though in availableIds (April 16, id 6)
    assert.equal(april.days[15].id, 6);
    assert.equal(april.days[15].isFuture, true);
    assert.equal(april.days[15].isAvailable, false);

    // Verify Monday-first offsets across other months and leap-year February
    // June 2026 starts on Monday -> leadingBlanks = 0
    assert.equal(buildCalendarMonth(2026, 5, { todayId: 100 }).leadingBlanks, 0);
    // November 2026 starts on Sunday -> leadingBlanks = 6
    assert.equal(buildCalendarMonth(2026, 10, { todayId: 300 }).leadingBlanks, 6);
    assert.equal(buildCalendarMonth(2027, 1, { todayId: 400 }).days.length, 28);
    assert.equal(buildCalendarMonth(2028, 1, { todayId: 800 }).days.length, 29);

    // countPlayedAvailable counts only played IDs in available set
    assert.equal(countPlayedAvailable(new Set([1, 2, 4, 5]), { 1: {}, 4: {}, 99: {} }), 2);
});

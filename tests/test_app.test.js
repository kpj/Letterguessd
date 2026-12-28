const test = require('node:test');
const assert = require('node:assert/strict');
const app = require('../app.js');

const {
    MAX_GUESSES,
    getGameId,
    normalizeTitle,
    stripLeadingArticle,
    extractSequelTokens,
    levenshteinDistance,
    isFuzzyMatch,
    isCorrectGuess,
    buildCatalogEntries,
    searchCatalog,
    findHighlightRange,
    buildSquares,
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
    // "interstellar" len=12 -> maxDist=2
    assert.equal(isCorrectGuess('interstelar', 'Interstellar'), true); // 1 edit
    assert.equal(isCorrectGuess('interstelr', 'Interstellar'), true); // 2 edits
    assert.equal(isCorrectGuess('interstlr', 'Interstellar'), false); // 3 edits

    // "the shawshank redemption" len=24 -> maxDist capped at 3
    assert.equal(isCorrectGuess('the shawshnk redemptn', 'The Shawshank Redemption'), true); // 3 edits
    assert.equal(isCorrectGuess('the shwshnk redemptn', 'The Shawshank Redemption'), false); // 4 edits
    assert.equal(levenshteinDistance('kitten', 'sitting'), 3);
    assert.equal(levenshteinDistance('same', 'same'), 0);
});

test('article stripping, ampersand, diacritics, unicode, and punctuation-only guesses', () => {
    assert.equal(isCorrectGuess('Matrix', 'The Matrix'), true);
    assert.equal(isCorrectGuess('Matrx', 'The Matrix'), true);
    assert.equal(isCorrectGuess('Clockwork Orange', 'A Clockwork Orange'), true);
    assert.equal(isCorrectGuess('Pride and Prejudice', 'Pride & Prejudice'), true);
    assert.equal(isCorrectGuess('Amelie', 'Amélie'), true);
    assert.equal(isCorrectGuess('wall e', 'WALL·E'), true);

    // Non-Latin titles preserve characters rather than normalizing to ""
    assert.equal(normalizeTitle('千と千尋'), '千と千尋');
    assert.equal(isCorrectGuess('千と千尋', '千と千尋'), true);
    assert.equal(isCorrectGuess('もののけ姫', '千と千尋'), false);

    // Empty / whitespace / punctuation-only never match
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

    // exact (including article-stripped) > prefix > word-start > substring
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

test('buildSquares renders mixed win, skip, and full loss grids', () => {
    const mixedWin = [
        { type: 'wrong' },
        { type: 'hint' },
        { type: 'skip' },
        { type: 'correct' },
    ];
    assert.equal(buildSquares(mixedWin, MAX_GUESSES), '🟥🔍🟥🟩⬜⬜⬜⬜⬜⬜');

    const fullLoss = Array.from({ length: MAX_GUESSES }, () => ({ type: 'wrong' }));
    assert.equal(buildSquares(fullLoss, MAX_GUESSES), '🟥🟥🟥🟥🟥🟥🟥🟥🟥🟥');
});

test('getGameId handles epoch, day 1, year boundary, and leap day', () => {
    assert.equal(getGameId(new Date(2026, 3, 10)), 0);
    assert.equal(getGameId(new Date(2026, 3, 11)), 1);
    assert.equal(getGameId(new Date(2027, 0, 1)) - getGameId(new Date(2026, 11, 31)), 1);
    assert.equal(getGameId(new Date(2028, 1, 29)) - getGameId(new Date(2028, 1, 28)), 1);
    assert.equal(getGameId(new Date(2028, 2, 1)) - getGameId(new Date(2028, 1, 29)), 1);
});

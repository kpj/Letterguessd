(function (exported) {
    const MAX_GUESSES = 10;
    const MAX_SUGGESTIONS = 8;
    const DEFAULT_SHARD_COUNT = 64;
    const YEAR_CLOSE_THRESHOLD = 5;
    const RUNTIME_EXACT_THRESHOLD = 10;
    const RUNTIME_CLOSE_THRESHOLD = 25;
    const REMAKE_YEAR_DIFF_THRESHOLD = 3;
    const SHARE_GRID_HEADER = '📅🎭⏳🎬👥';

    const GENRE_ALIASES = {
        'sci-fi': 'science fiction',
        'musical': 'music'
    };

    // Game ID system — epoch = 2026-04-10, so ID 1 = April 11 2026
    const EPOCH = new Date(Date.UTC(2026, 3, 10)); // month is 0-indexed
    const MS_PER_DAY = 24 * 60 * 60 * 1000;

    function getGameId(forDate) {
        const d = Date.UTC(forDate.getFullYear(), forDate.getMonth(), forDate.getDate());
        return Math.floor((d - EPOCH) / MS_PER_DAY);
    }

    function shardIndexForId(id, shardCount = DEFAULT_SHARD_COUNT) {
        if (!id || !shardCount) return 0;
        let h = 0;
        for (let i = 0; i < id.length; i++) {
            h = (Math.imul(h, 31) + id.charCodeAt(i)) & 0x7fffffff;
        }
        return h % shardCount;
    }

    function parseYear(val) {
        if (typeof val === 'boolean' || val === null || val === undefined) return null;
        if (typeof val === 'number') {
            return Number.isInteger(val) && val >= 1850 && val <= 2100 ? val : null;
        }
        const s = String(val).trim();
        if (!/^\d{4}$/.test(s)) return null;
        const n = parseInt(s, 10);
        return n >= 1850 && n <= 2100 ? n : null;
    }

    function parseRuntime(val) {
        if (typeof val === 'boolean' || val === null || val === undefined) return null;
        if (typeof val === 'number') {
            return Number.isInteger(val) && val > 0 ? val : null;
        }
        const s = String(val).trim();
        if (!/^\d+$/.test(s)) return null;
        const n = parseInt(s, 10);
        return n > 0 ? n : null;
    }

    function extractTrailingYear(raw) {
        if (!raw || typeof raw !== 'string') return { title: '', year: null };
        const match = raw.match(/\s*\((\d{4})\)\s*$/);
        if (!match) return { title: raw.trim(), year: null };
        const year = parseYear(match[1]);
        if (year === null) return { title: raw.trim(), year: null };
        return {
            title: raw.slice(0, match.index).trim(),
            year
        };
    }

    function normalizeTitle(title) {
        if (!title) return '';
        return title
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .replace(/&/g, ' and ')
            .toLowerCase()
            .replace(/[^\p{L}\p{N}\s]/gu, '')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function normalizeGenreKey(genre) {
        if (!genre || typeof genre !== 'string') return '';
        const cleaned = genre.trim().replace(/\s+/g, ' ').toLowerCase();
        if (!cleaned) return '';
        return GENRE_ALIASES[cleaned] || cleaned;
    }

    function filterComparableGenres(genres) {
        if (!Array.isArray(genres)) return [];
        const clean = genres
            .filter(g => typeof g === 'string')
            .map(g => g.trim().replace(/\s+/g, ' '))
            .filter(Boolean);
        if (clean.length === 0) return [];
        const concise = clean.filter(g => g.length <= 25 && g.split(/\s+/).length <= 3);
        return concise.length > 0 ? concise : clean;
    }

    function normalizePersonName(name) {
        if (!name || typeof name !== 'string') return '';
        return name
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toLowerCase()
            .replace(/[^\p{L}\p{N}\s]/gu, ' ')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function stripLeadingArticle(norm) {
        return norm.replace(/^(the|a|an)\s+/, '');
    }

    function extractSequelTokens(norm) {
        if (!norm) return '';
        return norm
            .split(' ')
            .filter(tok => /^\d+$/.test(tok) || /^(ii|iii|iv|v|vi|vii|viii|ix|x)$/.test(tok))
            .join(' ');
    }

    function levenshteinDistance(a, b) {
        if (a === b) return 0;
        if (a.length > b.length) [a, b] = [b, a];
        const m = a.length;
        const n = b.length;
        let prev = new Array(m + 1);
        let curr = new Array(m + 1);
        for (let i = 0; i <= m; i++) prev[i] = i;
        for (let j = 1; j <= n; j++) {
            curr[0] = j;
            for (let i = 1; i <= m; i++) {
                const cost = a[i - 1] === b[j - 1] ? 0 : 1;
                curr[i] = Math.min(curr[i - 1] + 1, prev[i] + 1, prev[i - 1] + cost);
            }
            [prev, curr] = [curr, prev];
        }
        return prev[m];
    }

    function isFuzzyMatch(a, b) {
        const maxLen = Math.max(a.length, b.length);
        if (maxLen <= 4) return false;
        const maxDist = maxLen <= 8 ? 1 : Math.min(3, Math.floor(maxLen * 0.2));
        return Math.abs(a.length - b.length) <= maxDist && levenshteinDistance(a, b) <= maxDist;
    }

    function isCorrectGuess(guess, target, options = {}) {
        const parsed = extractTrailingYear(guess);
        const g = normalizeTitle(parsed.title || guess);
        const t = normalizeTitle(target);
        if (!g || !t) return false;

        const gNoArt = stripLeadingArticle(g);
        const tNoArt = stripLeadingArticle(t);
        const exactMatch = g === t || (gNoArt && gNoArt === tNoArt);
        const fuzzyOk = !exactMatch
            && extractSequelTokens(g) === extractSequelTokens(t)
            && (isFuzzyMatch(g, t) || (gNoArt !== g || tNoArt !== t ? isFuzzyMatch(gNoArt, tNoArt) : false));

        if (!exactMatch && !fuzzyOk) return false;

        const guessYear = parseYear(options.guessYear !== undefined ? options.guessYear : parsed.year);
        const targetYear = parseYear(options.targetYear);
        if (guessYear !== null && targetYear !== null && Math.abs(guessYear - targetYear) >= REMAKE_YEAR_DIFF_THRESHOLD) {
            return false;
        }

        return true;
    }

    function refreshDuplicateTitleFlags(entries) {
        const counts = new Map();
        for (let i = 0; i < entries.length; i++) {
            const norm = entries[i].norm;
            counts.set(norm, (counts.get(norm) || 0) + 1);
        }
        for (let i = 0; i < entries.length; i++) {
            entries[i].hasDuplicateTitle = counts.get(entries[i].norm) > 1;
        }
    }

    function normalizeCatalogMovie(raw, index = 0) {
        if (typeof raw === 'string') {
            const cleaned = raw.trim();
            if (!cleaned) return null;
            return {
                id: null,
                title: cleaned,
                year: null,
                runtime: null,
                genres: [],
                directors: null,
                cast: null,
                _idx: index
            };
        }
        if (!raw || typeof raw !== 'object' || typeof raw.title !== 'string') return null;
        const cleaned = raw.title.trim();
        if (!cleaned) return null;
        return {
            id: typeof raw.id === 'string' && raw.id.trim() ? raw.id.trim() : null,
            title: cleaned,
            year: parseYear(raw.year),
            runtime: parseRuntime(raw.runtime),
            genres: filterComparableGenres(raw.genres),
            directors: Array.isArray(raw.directors) ? raw.directors.filter(d => typeof d === 'string' && d.trim()) : null,
            cast: Array.isArray(raw.cast) ? raw.cast.filter(c => typeof c === 'string' && c.trim()) : null,
            _idx: index
        };
    }

    function appendCatalogEntry(entries, normSet, rawMovie, dedupeSet = null) {
        const movie = normalizeCatalogMovie(rawMovie, entries.length);
        if (!movie) return null;
        const norm = normalizeTitle(movie.title);
        if (!norm) return null;

        const yearKey = movie.year === null ? '' : String(movie.year);
        const dedupeKey = `${norm}\0${yearKey}`;
        if (dedupeSet) {
            if (dedupeSet.has(dedupeKey)) return null;
            dedupeSet.add(dedupeKey);
        } else if (entries.some(e => e.norm === norm && (e.year === null ? '' : String(e.year)) === yearKey)) {
            return null;
        }

        const entry = {
            id: movie.id,
            title: movie.title,
            norm,
            normNoArticle: stripLeadingArticle(norm),
            year: movie.year,
            runtime: movie.runtime,
            genres: movie.genres,
            directors: movie.directors,
            cast: movie.cast,
            hasDuplicateTitle: false
        };
        normSet.add(norm);
        entries.push(entry);
        return entry;
    }

    function buildCatalogEntries(input) {
        const entries = [];
        const normSet = new Set();
        const dedupeSet = new Set();
        if (Array.isArray(input)) {
            for (let i = 0; i < input.length; i++) {
                appendCatalogEntry(entries, normSet, input[i], dedupeSet);
            }
        }
        refreshDuplicateTitleFlags(entries);
        return { entries, normSet };
    }

    function parseCatalogPayload(data) {
        if (data && typeof data === 'object' && !Array.isArray(data) && data.v === 2 && Array.isArray(data.movies)) {
            const genreTable = Array.isArray(data.genres) ? data.genres : [];
            const movies = [];
            for (let i = 0; i < data.movies.length; i++) {
                const row = data.movies[i];
                if (!Array.isArray(row) || row.length < 2) continue;
                const genreIdxs = Array.isArray(row[4]) ? row[4] : [];
                const genres = genreIdxs
                    .map(idx => (Number.isInteger(idx) && idx >= 0 && idx < genreTable.length ? genreTable[idx] : null))
                    .filter(Boolean);
                movies.push({
                    id: row[0],
                    title: row[1],
                    year: row[2],
                    runtime: row[3],
                    genres,
                    directors: null,
                    cast: null
                });
            }
            const built = buildCatalogEntries(movies);
            return {
                entries: built.entries,
                normSet: built.normSet,
                shardCount: Number.isInteger(data.shards) && data.shards > 0 ? data.shards : 0
            };
        }

        const titles = Array.isArray(data)
            ? data
            : (data && Array.isArray(data.titles) ? data.titles : []);
        const built = buildCatalogEntries(titles);
        return {
            entries: built.entries,
            normSet: built.normSet,
            shardCount: 0
        };
    }

    function rankCatalogEntries(entries, query, yearFilter, maxResults) {
        const q = normalizeTitle(query);
        if (!q || !entries || entries.length === 0) return [];

        const exact = [];
        const prefix = [];
        const wordStart = [];
        const substring = [];
        const spaceQuery = ' ' + q;

        for (let i = 0; i < entries.length; i++) {
            const entry = entries[i];
            if (yearFilter !== null && entry.year !== yearFilter) continue;

            if (entry.norm === q || entry.normNoArticle === q) {
                if (exact.length < maxResults) exact.push(entry);
            } else if (entry.norm.startsWith(q) || entry.normNoArticle.startsWith(q)) {
                if (prefix.length < maxResults) prefix.push(entry);
            } else if (entry.norm.includes(spaceQuery)) {
                if (wordStart.length < maxResults) wordStart.push(entry);
            } else if (entry.norm.includes(q)) {
                if (substring.length < maxResults) substring.push(entry);
            }
        }

        return [...exact, ...prefix, ...wordStart, ...substring].slice(0, maxResults);
    }

    function searchCatalogEntries(entries, rawQuery, maxResults = MAX_SUGGESTIONS) {
        if (!rawQuery || !entries || entries.length === 0) return [];
        const trimmed = rawQuery.trim();
        if (!trimmed) return [];

        const yearSuffixMatch = trimmed.match(/^(.*?)(?:\s+|\s*\()((?:18|19|20|21)\d{2})\)?\s*$/);
        if (yearSuffixMatch && yearSuffixMatch[1].trim()) {
            const qTitle = yearSuffixMatch[1].trim();
            const qYear = parseYear(yearSuffixMatch[2]);
            if (qYear !== null) {
                const filtered = rankCatalogEntries(entries, qTitle, qYear, maxResults);
                if (filtered.length > 0) return filtered;
            }
        }

        return rankCatalogEntries(entries, trimmed, null, maxResults);
    }

    function searchCatalog(entries, rawQuery, maxResults = MAX_SUGGESTIONS) {
        return searchCatalogEntries(entries, rawQuery, maxResults).map(entry => entry.title);
    }

    function resolveCatalogGuess(rawGuess, entries, selectedEntry = null) {
        if (!rawGuess || !entries || entries.length === 0) return null;

        if (selectedEntry) {
            const trimmed = rawGuess.trim();
            const formatted = selectedEntry.year ? `${selectedEntry.title} (${selectedEntry.year})` : selectedEntry.title;
            if (trimmed === selectedEntry.title || trimmed === formatted) {
                return selectedEntry;
            }
        }

        const parsed = extractTrailingYear(rawGuess);
        const g = normalizeTitle(parsed.title || rawGuess);
        if (!g) return null;
        const gNoArt = stripLeadingArticle(g);
        const gSeq = extractSequelTokens(g);
        const yearHint = parsed.year;

        const pickPreferred = (candidates) => {
            if (candidates.length === 0) return null;
            if (yearHint !== null) {
                const exactYear = candidates.find(e => e.year === yearHint);
                if (exactYear) return exactYear;
            }
            return candidates[0];
        };

        const exactNorm = entries.filter(e => e.norm === g);
        const exactMatch = pickPreferred(exactNorm);
        if (exactMatch) return exactMatch;

        const noArtMatches = entries.filter(e => e.normNoArticle && e.normNoArticle === gNoArt);
        const noArtMatch = pickPreferred(noArtMatches);
        if (noArtMatch) return noArtMatch;

        const fuzzyMatches = entries.filter(e => {
            if (extractSequelTokens(e.norm) !== gSeq) return false;
            return isFuzzyMatch(g, e.norm) || (gNoArt !== g || e.normNoArticle !== e.norm ? isFuzzyMatch(gNoArt, e.normNoArticle) : false);
        });
        if (yearHint !== null) {
            const fuzzyExactYear = fuzzyMatches.filter(e => e.year === yearHint);
            if (fuzzyExactYear.length === 1) return fuzzyExactYear[0];
        }
        return fuzzyMatches.length === 1 ? fuzzyMatches[0] : null;
    }

    function compareMovieAttributes(guessMeta, targetMeta) {
        const g = guessMeta || {};
        const t = targetMeta || {};

        // 1. Year
        const gYear = parseYear(g.year);
        const tYear = parseYear(t.year);
        let year;
        if (gYear === null || tYear === null) {
            year = { status: 'unknown', value: gYear, direction: null };
        } else {
            const diff = tYear - gYear;
            const status = diff === 0 ? 'exact' : (Math.abs(diff) <= YEAR_CLOSE_THRESHOLD ? 'close' : 'miss');
            year = {
                status,
                value: gYear,
                direction: diff > 0 ? 'higher' : (diff < 0 ? 'lower' : null)
            };
        }

        // 2. Genres
        const gGenres = filterComparableGenres(g.genres);
        const tGenres = filterComparableGenres(t.genres);
        let genres;
        if (gGenres.length === 0 || tGenres.length === 0) {
            genres = { status: 'unknown', items: [] };
        } else {
            const targetKeys = new Set(tGenres.map(normalizeGenreKey).filter(Boolean));
            const seenGuess = new Set();
            const items = [];
            let matchedCount = 0;
            for (const name of gGenres) {
                const key = normalizeGenreKey(name);
                if (!key || seenGuess.has(key)) continue;
                seenGuess.add(key);
                const matched = targetKeys.has(key);
                if (matched) matchedCount++;
                items.push({ name, matched });
            }
            let status = 'miss';
            if (matchedCount > 0 && matchedCount === items.length && items.length === targetKeys.size) {
                status = 'exact';
            } else if (matchedCount > 0) {
                status = 'close';
            }
            genres = { status, items };
        }

        // 3. Runtime
        const gRuntime = parseRuntime(g.runtime);
        const tRuntime = parseRuntime(t.runtime);
        let runtime;
        if (gRuntime === null || tRuntime === null) {
            runtime = { status: 'unknown', value: gRuntime, direction: null };
        } else {
            const diff = tRuntime - gRuntime;
            const absDiff = Math.abs(diff);
            const status = absDiff <= RUNTIME_EXACT_THRESHOLD
                ? 'exact'
                : (absDiff <= RUNTIME_CLOSE_THRESHOLD ? 'close' : 'miss');
            runtime = {
                status,
                value: gRuntime,
                direction: diff > 0 ? 'higher' : (diff < 0 ? 'lower' : null)
            };
        }

        // 4. Director
        const gDirs = Array.isArray(g.directors) ? g.directors.filter(d => typeof d === 'string' && d.trim()) : [];
        const tDirs = Array.isArray(t.directors) ? t.directors.filter(d => typeof d === 'string' && d.trim()) : [];
        let director;
        if (gDirs.length === 0 || tDirs.length === 0) {
            director = { status: 'unknown', items: [] };
        } else {
            const targetKeys = new Set(tDirs.map(normalizePersonName).filter(Boolean));
            const seenGuess = new Set();
            const items = [];
            let matchedCount = 0;
            for (const name of gDirs) {
                const cleaned = name.trim();
                const key = normalizePersonName(cleaned);
                if (!key || seenGuess.has(key)) continue;
                seenGuess.add(key);
                const matched = targetKeys.has(key);
                if (matched) matchedCount++;
                items.push({ name: cleaned, matched });
            }
            let status = 'miss';
            if (matchedCount > 0 && matchedCount === items.length && items.length === targetKeys.size) {
                status = 'exact';
            } else if (matchedCount > 0) {
                status = 'close';
            }
            director = { status, items };
        }

        // 5. Shared Cast
        const gCast = Array.isArray(g.cast) ? g.cast.filter(c => typeof c === 'string' && c.trim()) : [];
        const tCast = Array.isArray(t.cast) ? t.cast.filter(c => typeof c === 'string' && c.trim()) : [];
        let cast;
        if (gCast.length === 0 || tCast.length === 0) {
            cast = { status: 'unknown', shared: [] };
        } else {
            const targetKeys = new Set(tCast.map(normalizePersonName).filter(Boolean));
            const seenShared = new Set();
            const shared = [];
            for (const name of gCast) {
                const cleaned = name.trim();
                const key = normalizePersonName(cleaned);
                if (!key || seenShared.has(key)) continue;
                if (targetKeys.has(key)) {
                    seenShared.add(key);
                    shared.push(cleaned);
                }
            }
            cast = {
                status: shared.length > 0 ? 'exact' : 'miss',
                shared
            };
        }

        const hasAny = [year, genres, runtime, director, cast].some(attr => attr.status !== 'unknown');
        return { hasAny, year, genres, runtime, director, cast };
    }

    function findHighlightRange(title, rawQuery) {
        const cleanQuery = rawQuery
            .trim()
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .toLowerCase();
        if (!cleanQuery) return null;

        let mapped = '';
        const origIndices = [];
        for (let i = 0; i < title.length; i++) {
            const normalizedChar = title[i]
                .normalize('NFD')
                .replace(/[\u0300-\u036f]/g, '')
                .toLowerCase();
            for (let j = 0; j < normalizedChar.length; j++) {
                mapped += normalizedChar[j];
                origIndices.push(i);
            }
        }

        const startIdx = mapped.indexOf(cleanQuery);
        if (startIdx === -1) return null;
        const endMappedIdx = startIdx + cleanQuery.length - 1;
        return {
            start: origIndices[startIdx],
            end: origIndices[endMappedIdx] + 1
        };
    }

    function statusToEmoji(status) {
        if (status === 'exact') return '🟩';
        if (status === 'close') return '🟨';
        return '⬛';
    }

    function buildShareGrid(history) {
        const rows = [SHARE_GRID_HEADER];
        for (let i = 0; i < history.length; i++) {
            const h = history[i];
            if (!h) continue;
            if (h.type === 'correct') {
                rows.push('🟩🟩🟩🟩🟩');
            } else if (h.type === 'skip') {
                rows.push('⏭️⬛⬛⬛⬛');
            } else if (h.type === 'hint') {
                rows.push('🔍⬛⬛⬛⬛');
            } else if (h.type === 'wrong') {
                const fb = h.feedback;
                if (fb && fb.hasAny) {
                    rows.push([
                        statusToEmoji(fb.year && fb.year.status),
                        statusToEmoji(fb.genres && fb.genres.status),
                        statusToEmoji(fb.runtime && fb.runtime.status),
                        statusToEmoji(fb.director && fb.director.status),
                        statusToEmoji(fb.cast && fb.cast.status)
                    ].join(''));
                } else {
                    rows.push('⬛⬛⬛⬛⬛');
                }
            }
        }
        return rows.join('\n');
    }

    function buildSquares(history, maxGuesses = MAX_GUESSES) {
        const squares = [];
        for (let i = 0; i < maxGuesses; i++) {
            const h = history[i];
            if (h) {
                if (h.type === 'correct') squares.push('🟩');
                else if (h.type === 'hint') squares.push('🔍');
                else if (h.type === 'wrong' || h.type === 'skip') squares.push('🟥');
            } else {
                squares.push('⬜');
            }
        }
        return squares.join('');
    }

    function initApp() {
        const reviewsContainer = document.getElementById('reviews-container');
        const guessForm = document.getElementById('guess-form');
        const guessInput = document.getElementById('guess-input');
        const autocompleteList = document.getElementById('autocomplete-list');
        const autocompleteWrapper = document.querySelector('.autocomplete-wrapper');
        const skipButton = document.getElementById('skip-button');
        const guessPrompt = document.getElementById('guess-prompt');
        const defaultPlaceholder = guessInput ? guessInput.placeholder : 'Guess a movie...';
        const guessesRemainingEl = document.querySelector('#guesses-remaining .highlight');

        const endScreen = document.getElementById('end-screen');
        const endTitle = document.getElementById('end-title');
        const movieTitleLink = document.getElementById('movie-title-link');
        const movieTitleName = document.getElementById('movie-title');
        const moviePoster = document.getElementById('movie-poster');
        const guessArea = document.getElementById('guess-area');
        const shareButton = document.getElementById('share-button');
        const shareToast = document.getElementById('share-toast');
        const sharePreview = document.getElementById('share-preview');
        const endStats = document.getElementById('end-stats');
        const timerCountdownEl = document.getElementById('timer-countdown');
        const gameIdBadge = document.getElementById('game-id-badge');
        const replayNotice = document.getElementById('replay-notice');

        // Help Modal elements
        const helpButton = document.getElementById('help-button');
        const helpModal = document.getElementById('help-modal');
        const closeHelpBtn = document.getElementById('close-help-btn');
        const closeModalX = document.querySelector('.close-modal');
        const hintButton = document.getElementById('hint-button');

        let gameData = null;       // the selected movie object
        let currentReviewIndex = 0;
        let guessesMade = 0;
        let guessHistory = [];     // { type, title, feedback? }
        let isGameOver = false;
        let hasWon = false;
        let hintRevealed = false;
        let activeGameId = null;   // the game ID currently being played

        // Autocomplete catalog state
        let catalogEntries = [];
        let catalogNormSet = new Set();
        let catalogShardCount = 0;
        const metaShardCache = new Map();
        let currentMatches = [];
        let activeSuggestionIndex = -1;
        let selectedCatalogEntry = null;
        let isSubmittingGuess = false;
        let targetEnrichedMeta = null;
        let targetEnrichPromise = null;
        let autocompleteTimer = null;
        let rolloverShown = false;

        // Data URLs
        const isGitHubPages = window.location.hostname.endsWith('.github.io');
        const pathSegments = window.location.pathname.split('/').filter(Boolean);
        const repoOwner = isGitHubPages ? window.location.hostname.split('.')[0] : '';
        const repoName = isGitHubPages ? pathSegments[0] : '';
        const repoSlug = repoOwner && repoName ? `${repoOwner}/${repoName}` : 'kpj/Letterguessd';
        const DATA_BASE = `https://raw.githubusercontent.com/${repoSlug}/data/`;
        const DATA_URL = isGitHubPages ? `${DATA_BASE}movie_data.json` : 'movie_data.json';
        const HISTORY_URL = isGitHubPages ? `${DATA_BASE}history.json` : 'history.json';
        const TITLES_URL = isGitHubPages ? `${DATA_BASE}movie_titles.json` : 'movie_titles.json';
        const META_BASE = isGitHubPages ? `${DATA_BASE}movie_meta/` : 'movie_meta/';

        // Parse requested game ID from URL (?id=N), falling back to today
        const todayId = getGameId(new Date());
        const urlParams = new URLSearchParams(window.location.search);
        const rawId = urlParams.get('id');
        const hasValidIdParam = !urlParams.has('id') || (rawId !== null && /^\d+$/.test(rawId));
        const requestedId = urlParams.has('id') ? (hasValidIdParam ? parseInt(rawId, 10) : null) : todayId;

        function setGameIdBadge(id) {
            if (gameIdBadge && Number.isInteger(id)) gameIdBadge.textContent = `Game #${id}`;
        }

        function showNotice(text, linkText = 'Play Today') {
            if (!replayNotice) return;
            replayNotice.textContent = '';

            const span = document.createElement('span');
            span.textContent = text;
            const link = document.createElement('a');
            link.href = window.location.pathname;
            link.className = 'today-link';
            link.textContent = linkText;

            replayNotice.appendChild(span);
            replayNotice.appendChild(link);
            replayNotice.classList.remove('hidden');
        }

        function setReplayNotice(gameEntry) {
            const d = new Date(gameEntry.date + 'T00:00:00Z');
            const label = d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
            const prefix = (gameEntry.id ?? requestedId) > todayId ? 'Previewing game from' : 'Replaying game from';
            showNotice(`${prefix} ${label}`);
        }

        function getBaseTargetMeta() {
            if (!gameData) {
                return { title: '', year: null, runtime: null, genres: [], directors: [], cast: [] };
            }
            return {
                title: gameData.title || '',
                year: parseYear(gameData.year),
                runtime: parseRuntime(gameData.runtime),
                genres: filterComparableGenres(gameData.genres),
                directors: Array.isArray(gameData.directors) ? gameData.directors.filter(d => typeof d === 'string' && d.trim()) : [],
                cast: Array.isArray(gameData.cast) ? gameData.cast.filter(c => typeof c === 'string' && c.trim()) : []
            };
        }

        function mergeUniquePeople(primary, secondary, limit = 12) {
            const result = [];
            const seen = new Set();
            for (const list of [primary, secondary]) {
                if (!Array.isArray(list)) continue;
                for (const name of list) {
                    if (typeof name !== 'string' || !name.trim()) continue;
                    const cleaned = name.trim();
                    const key = normalizePersonName(cleaned);
                    if (!key || seen.has(key)) continue;
                    seen.add(key);
                    result.push(cleaned);
                    if (result.length >= limit) return result;
                }
            }
            return result;
        }

        function findTargetCatalogMatch() {
            if (!gameData || catalogEntries.length === 0) return null;
            if (typeof gameData.imdb_id === 'string' && gameData.imdb_id.trim()) {
                const byImdb = catalogEntries.find(e => e.id === gameData.imdb_id.trim());
                if (byImdb) return byImdb;
            }
            const tNorm = normalizeTitle(gameData.title);
            const tYear = parseYear(gameData.year);
            if (!tNorm) return null;

            const exactYear = catalogEntries.find(e => e.norm === tNorm && e.year === tYear);
            if (exactYear) return exactYear;

            if (tYear !== null) {
                const near = catalogEntries.filter(
                    e => e.norm === tNorm && e.year !== null && Math.abs(e.year - tYear) <= 1
                );
                if (near.length === 1) return near[0];
            }
            return catalogEntries.find(e => e.norm === tNorm && e.year === null) || null;
        }

        function fetchMoviePeopleMeta(movieId) {
            if (!movieId || !catalogShardCount) return Promise.resolve(null);
            const hex = shardIndexForId(movieId, catalogShardCount).toString(16).padStart(2, '0');
            if (!metaShardCache.has(hex)) {
                const promise = fetch(`${META_BASE}${hex}.json`)
                    .then(res => {
                        if (!res.ok) return null;
                        return res.json();
                    })
                    .catch(err => {
                        console.warn(`Metadata shard ${hex} unavailable:`, err);
                        return null;
                    });
                metaShardCache.set(hex, promise);
            }
            return metaShardCache.get(hex).then(shard => {
                if (!shard || !Array.isArray(shard.p) || !shard.m || typeof shard.m !== 'object') {
                    return null;
                }
                const pair = shard.m[movieId];
                if (!Array.isArray(pair) || pair.length !== 2) return null;
                const resolve = (idxs) => (Array.isArray(idxs)
                    ? idxs.map(i => (Number.isInteger(i) && i >= 0 && i < shard.p.length ? shard.p[i] : null)).filter(Boolean)
                    : []);
                return {
                    directors: resolve(pair[0]),
                    cast: resolve(pair[1])
                };
            });
        }

        function enrichTargetMovieMeta() {
            const base = getBaseTargetMeta();
            targetEnrichedMeta = base;
            const match = findTargetCatalogMatch();
            if (!match) {
                targetEnrichPromise = Promise.resolve(base);
                return targetEnrichPromise;
            }
            if (base.runtime === null && match.runtime !== null) {
                base.runtime = match.runtime;
            }
            if (base.genres.length === 0 && match.genres.length > 0) {
                base.genres = [...match.genres];
            }
            targetEnrichPromise = fetchMoviePeopleMeta(match.id).then(people => {
                if (people) {
                    if (base.directors.length === 0 && people.directors.length > 0) {
                        base.directors = people.directors;
                    }
                    if (people.cast.length > 0) {
                        base.cast = mergeUniquePeople(base.cast, people.cast, 12);
                    }
                }
                targetEnrichedMeta = base;
                return base;
            });
            return targetEnrichPromise;
        }

        function initFromData(entry) {
            gameData = entry;
            activeGameId = entry.id ?? requestedId;
            setGameIdBadge(activeGameId);
            ensureActiveGameTitleInCatalog();
            enrichTargetMovieMeta();
            initGame();
        }

        function showLoadError(msg) {
            console.error('Game Load Error:', msg);
            if (guessArea) guessArea.classList.add('hidden');
            if (!reviewsContainer) return;

            reviewsContainer.textContent = '';
            const box = document.createElement('div');
            box.className = 'load-error';

            const p = document.createElement('p');
            p.textContent = msg;
            const link = document.createElement('a');
            link.href = window.location.pathname;
            link.className = 'today-link';
            link.textContent = 'Play Today';

            box.appendChild(p);
            box.appendChild(link);
            reviewsContainer.appendChild(box);
        }

        // Two-phase data lookup:
        // 1. Current / upcoming game: check movie_data.json for a matching entry by ID.
        // 2. Past game (or unmapped ID): look up in history.json by ID.
        loadTitleCatalog();
        if (!hasValidIdParam) {
            showLoadError('Invalid game ID.');
        } else {
            loadGame(requestedId);
        }

        function loadGame(id) {
            fetch(DATA_URL)
                .then(res => {
                    if (!res.ok) throw new Error(`HTTP ${res.status}`);
                    return res.json();
                })
                .then(data => {
                    let entry = null;

                    if (data && data.movies) {
                        // Search for an explicit matching ID across all scheduled days
                        for (const day of Object.keys(data.movies)) {
                            const match = data.movies[day].find(m => m.id === id);
                            if (match) {
                                entry = match;
                                break;
                            }
                        }

                        // Fallback for fixtures or un-dated entries:
                        // Only match by weekday if this is today or a future day (not past replay)
                        if (!entry && id >= todayId) {
                            const targetDate = new Date(EPOCH.getTime() + (id * MS_PER_DAY));
                            const dayName = new Intl.DateTimeFormat('en-US', { weekday: 'long', timeZone: 'UTC' }).format(targetDate).toLowerCase();
                            const dayMovies = data.movies[dayName];
                            if (dayMovies && dayMovies.length > 0) {
                                const candidate = dayMovies[0];
                                if (candidate.id === undefined || candidate.id === id) {
                                    entry = candidate;
                                    entry.id = id;
                                    entry.date = targetDate.toISOString().split('T')[0];
                                }
                            }
                        }
                    }

                    if (entry) {
                        if (id !== todayId) setReplayNotice(entry);
                        initFromData(entry);
                    } else {
                        loadFromHistory(id);
                    }
                })
                .catch(err => {
                    console.error('Schedule load failed:', err);
                    loadFromHistory(id);
                });
        }

        function loadFromHistory(id) {
            setGameIdBadge(id);
            fetch(HISTORY_URL)
                .then(res => {
                    if (!res.ok) throw new Error(`HTTP ${res.status}`);
                    return res.json();
                })
                .then(data => {
                    const games = data.games || [];
                    const entry = games.find(g => g.id === id);
                    if (!entry) throw new Error(`Game #${id} not found.`);
                    if (id !== todayId) setReplayNotice(entry);
                    initFromData(entry);
                })
                .catch(err => {
                    console.error('History fetch failed:', err);
                    showLoadError(`Game #${id} not found. Past games are added to the archive after they have been played.`);
                });
        }

        function startTimer() {
            function updateTimer() {
                const now = new Date();
                if (!rolloverShown && requestedId === todayId && getGameId(now) !== todayId) {
                    rolloverShown = true;
                    showNotice('A new daily movie is available!', 'Load Today');
                }
                // Next midnight in local time
                const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
                const diff = tomorrow - now;

                if (diff <= 0) {
                    timerCountdownEl.textContent = '00:00:00';
                    return;
                }

                const h = Math.floor(diff / (1000 * 60 * 60));
                const m = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
                const s = Math.floor((diff % (1000 * 60)) / 1000);

                const display = [h, m, s].map(v => v.toString().padStart(2, '0')).join(':');
                if (timerCountdownEl) {
                    timerCountdownEl.textContent = display;
                }
            }

            updateTimer();
            setInterval(updateTimer, 1000);
        }

        startTimer();

        function scrollToBottom(el) {
            if (!el) return;
            // We use a slight timeout to ensure the DOM has updated and style reflows are done
            setTimeout(() => {
                el.scrollIntoView({
                    behavior: 'smooth',
                    block: 'end'
                });
            }, 50);
        }

        function initGame() {
            updateGuessesDisplay();
            revealNextReview();
        }

        function revealNextReview() {
            if (currentReviewIndex < gameData.reviews.length) {
                const review = gameData.reviews[currentReviewIndex];

                const card = document.createElement('div');
                card.className = 'review-card';

                const textEl = document.createElement('div');
                textEl.className = 'review-text';
                textEl.textContent = review.text;

                const authorEl = document.createElement('div');
                authorEl.className = 'review-author';
                authorEl.textContent = review.author;

                card.appendChild(textEl);
                card.appendChild(authorEl);
                reviewsContainer.appendChild(card);

                scrollToBottom(card);

                currentReviewIndex++;
                updateActionControls();
            }
        }

        function ensureActiveGameTitleInCatalog() {
            // Only append when the broader catalog loaded so a 404 never leaks a 1-item spoiler list.
            if (!gameData || !gameData.title || catalogEntries.length === 0) return;
            if (findTargetCatalogMatch()) return;

            appendCatalogEntry(catalogEntries, catalogNormSet, {
                id: gameData.imdb_id || null,
                title: gameData.title,
                year: gameData.year,
                runtime: gameData.runtime,
                genres: gameData.genres,
                directors: gameData.directors,
                cast: gameData.cast
            });
            refreshDuplicateTitleFlags(catalogEntries);
        }

        function loadTitleCatalog() {
            fetch(TITLES_URL)
                .then(res => {
                    if (!res.ok) throw new Error(`HTTP ${res.status}`);
                    return res.json();
                })
                .then(data => {
                    const parsed = parseCatalogPayload(data);
                    catalogEntries = parsed.entries;
                    catalogNormSet = parsed.normSet;
                    catalogShardCount = parsed.shardCount;
                    ensureActiveGameTitleInCatalog();
                    if (gameData) {
                        enrichTargetMovieMeta();
                    }
                    if (guessInput && document.activeElement === guessInput && guessInput.value.trim()) {
                        renderAutocomplete(searchMovieTitleEntries(guessInput.value), guessInput.value);
                    }
                })
                .catch(err => {
                    console.warn('Title catalog unavailable; autocomplete disabled:', err);
                });
        }

        function searchMovieTitleEntries(rawQuery, maxResults = MAX_SUGGESTIONS) {
            return searchCatalogEntries(catalogEntries, rawQuery, maxResults);
        }

        function closeAutocomplete() {
            if (autocompleteTimer) {
                clearTimeout(autocompleteTimer);
                autocompleteTimer = null;
            }
            currentMatches = [];
            activeSuggestionIndex = -1;
            if (autocompleteList) {
                autocompleteList.classList.add('hidden');
                autocompleteList.textContent = '';
            }
            if (guessInput) {
                guessInput.setAttribute('aria-expanded', 'false');
                guessInput.removeAttribute('aria-activedescendant');
            }
        }

        function setActiveSuggestion(index) {
            if (!autocompleteList || currentMatches.length === 0) return;
            const items = autocompleteList.querySelectorAll('.autocomplete-item');
            items.forEach((item, idx) => {
                const isActive = idx === index;
                item.classList.toggle('is-active', isActive);
                item.setAttribute('aria-selected', isActive ? 'true' : 'false');
            });
            activeSuggestionIndex = index;
            if (index >= 0 && items[index]) {
                guessInput.setAttribute('aria-activedescendant', items[index].id);
                items[index].scrollIntoView({ block: 'nearest' });
            } else {
                guessInput.removeAttribute('aria-activedescendant');
            }
        }

        function selectSuggestion(entry) {
            selectedCatalogEntry = entry;
            guessInput.value = entry.hasDuplicateTitle && entry.year
                ? `${entry.title} (${entry.year})`
                : entry.title;
            closeAutocomplete();
            guessInput.focus();
        }

        function renderAutocomplete(matches, rawQuery) {
            if (!autocompleteList) return;
            if (isGameOver || !matches || matches.length === 0) {
                closeAutocomplete();
                return;
            }

            currentMatches = matches;
            activeSuggestionIndex = -1;
            autocompleteList.textContent = '';

            const yearStrip = rawQuery.trim().match(/^(.*?)(?:\s+|\s*\()((?:18|19|20|21)\d{2})\)?\s*$/);
            const highlightQuery = yearStrip && yearStrip[1].trim() ? yearStrip[1].trim() : rawQuery;

            matches.forEach((entry, idx) => {
                const title = entry.title;
                const li = document.createElement('li');
                li.id = `autocomplete-option-${idx}`;
                li.className = 'autocomplete-item';
                li.setAttribute('role', 'option');
                li.setAttribute('aria-selected', 'false');

                const titleSpan = document.createElement('span');
                titleSpan.className = 'autocomplete-title';
                const range = findHighlightRange(title, highlightQuery);
                if (range) {
                    if (range.start > 0) {
                        titleSpan.appendChild(document.createTextNode(title.slice(0, range.start)));
                    }
                    const mark = document.createElement('span');
                    mark.className = 'autocomplete-match';
                    mark.textContent = title.slice(range.start, range.end);
                    titleSpan.appendChild(mark);
                    if (range.end < title.length) {
                        titleSpan.appendChild(document.createTextNode(title.slice(range.end)));
                    }
                } else {
                    titleSpan.textContent = title;
                }
                li.appendChild(titleSpan);

                if (entry.year !== null) {
                    const yearSpan = document.createElement('span');
                    yearSpan.className = 'autocomplete-year';
                    yearSpan.textContent = String(entry.year);
                    li.appendChild(yearSpan);
                }

                li.addEventListener('mousedown', e => {
                    // Keep focus on the input when clicking a suggestion
                    e.preventDefault();
                });
                li.addEventListener('click', () => {
                    selectSuggestion(entry);
                });

                autocompleteList.appendChild(li);
            });

            autocompleteList.classList.remove('hidden');
            guessInput.setAttribute('aria-expanded', 'true');
            guessInput.removeAttribute('aria-activedescendant');
        }

        function createFeedbackPill(attrKey, status, labelText) {
            const pill = document.createElement('div');
            pill.className = `feedback-pill is-${status}`;
            pill.setAttribute('data-attr', attrKey);

            const label = document.createElement('span');
            label.className = 'feedback-label';
            label.textContent = labelText;
            pill.appendChild(label);

            return pill;
        }

        function createDirectionSpan(direction, higherText, lowerText) {
            const dir = document.createElement('span');
            dir.className = 'feedback-dir';
            dir.textContent = direction === 'higher' ? higherText : lowerText;
            return dir;
        }

        function createFeedbackGrid(feedback) {
            const grid = document.createElement('div');
            grid.className = 'feedback-grid';

            if (feedback.year && feedback.year.status !== 'unknown') {
                const pill = createFeedbackPill('year', feedback.year.status, 'Year');
                const valWrap = document.createElement('div');
                valWrap.className = 'feedback-value';
                const num = document.createElement('span');
                num.textContent = String(feedback.year.value);
                valWrap.appendChild(num);
                if (feedback.year.direction) {
                    valWrap.appendChild(createDirectionSpan(feedback.year.direction, '↑ Newer', '↓ Older'));
                }
                pill.appendChild(valWrap);
                grid.appendChild(pill);
            }

            if (feedback.genres && feedback.genres.status !== 'unknown') {
                const pill = createFeedbackPill('genres', feedback.genres.status, 'Genres');
                const chips = document.createElement('div');
                chips.className = 'genre-chips';
                for (const item of feedback.genres.items) {
                    const chip = document.createElement('span');
                    chip.className = `genre-chip is-${item.matched ? 'exact' : 'miss'}`;
                    chip.textContent = item.name;
                    chips.appendChild(chip);
                }
                pill.appendChild(chips);
                grid.appendChild(pill);
            }

            if (feedback.runtime && feedback.runtime.status !== 'unknown') {
                const pill = createFeedbackPill('runtime', feedback.runtime.status, 'Runtime');
                const valWrap = document.createElement('div');
                valWrap.className = 'feedback-value';
                const num = document.createElement('span');
                num.textContent = `${feedback.runtime.value}m`;
                valWrap.appendChild(num);
                if (feedback.runtime.direction) {
                    valWrap.appendChild(createDirectionSpan(feedback.runtime.direction, '↑ Longer', '↓ Shorter'));
                }
                pill.appendChild(valWrap);
                grid.appendChild(pill);
            }

            if (feedback.director && feedback.director.status !== 'unknown') {
                const pill = createFeedbackPill('director', feedback.director.status, 'Director');
                const chips = document.createElement('div');
                chips.className = 'person-chips';
                const visible = feedback.director.items.slice(0, 2);
                for (const item of visible) {
                    const chip = document.createElement('span');
                    chip.className = `person-chip${item.matched ? ' is-exact' : ''}`;
                    chip.textContent = item.name;
                    chips.appendChild(chip);
                }
                const extra = feedback.director.items.length - visible.length;
                if (extra > 0) {
                    const more = document.createElement('span');
                    more.className = 'person-more';
                    more.textContent = `+${extra}`;
                    chips.appendChild(more);
                }
                pill.appendChild(chips);
                grid.appendChild(pill);
            }

            if (feedback.cast && feedback.cast.status !== 'unknown') {
                const pill = createFeedbackPill('cast', feedback.cast.status, 'Shared Cast');
                if (feedback.cast.shared.length > 0) {
                    const chips = document.createElement('div');
                    chips.className = 'person-chips';
                    const visible = feedback.cast.shared.slice(0, 2);
                    for (const name of visible) {
                        const chip = document.createElement('span');
                        chip.className = 'person-chip is-exact';
                        chip.textContent = name;
                        chips.appendChild(chip);
                    }
                    const extra = feedback.cast.shared.length - visible.length;
                    if (extra > 0) {
                        const more = document.createElement('span');
                        more.className = 'person-more';
                        more.textContent = `+${extra}`;
                        chips.appendChild(more);
                    }
                    pill.appendChild(chips);
                } else {
                    const val = document.createElement('div');
                    val.className = 'feedback-value is-muted';
                    val.textContent = 'No match';
                    pill.appendChild(val);
                }
                grid.appendChild(pill);
            }

            return grid;
        }

        function appendGuessCard(isSkip, displayTitle, feedback) {
            const guessCard = document.createElement('div');

            if (!isSkip && feedback && feedback.hasAny) {
                guessCard.className = 'guess-card is-wrong has-feedback';

                const header = document.createElement('div');
                header.className = 'guess-card-header';

                const statusIcon = document.createElement('span');
                statusIcon.className = 'guess-status';
                statusIcon.textContent = '❌';

                const guessText = document.createElement('span');
                guessText.className = 'guess-title';
                guessText.textContent = displayTitle;

                header.appendChild(statusIcon);
                header.appendChild(guessText);
                guessCard.appendChild(header);
                guessCard.appendChild(createFeedbackGrid(feedback));
            } else {
                guessCard.className = `guess-card is-${isSkip ? 'skip' : 'wrong'}`;

                const statusIcon = document.createElement('span');
                statusIcon.className = 'guess-status';
                statusIcon.textContent = isSkip ? '⏭️' : '❌';

                const guessText = document.createElement('span');
                guessText.textContent = isSkip ? 'Skipped' : displayTitle;

                guessCard.appendChild(statusIcon);
                guessCard.appendChild(guessText);
            }

            reviewsContainer.appendChild(guessCard);
            scrollToBottom(guessCard);
        }

        function finishWrongOrSkipTurn(isSkip, displayTitle, feedback) {
            guessHistory.push({
                type: isSkip ? 'skip' : 'wrong',
                title: isSkip ? 'Skipped' : displayTitle,
                feedback: feedback || null
            });
            updateGuessesDisplay();
            appendGuessCard(isSkip, displayTitle, feedback);

            if (guessesMade >= MAX_GUESSES) {
                endGame(false);
                return;
            }

            if (currentReviewIndex < gameData.reviews.length) {
                revealNextReview();
            }
        }

        async function handleGuess(isSkip = false) {
            if (isGameOver || !gameData || isSubmittingGuess) return;
            if (isSkip && (guessesMade >= MAX_GUESSES - 1 || currentReviewIndex >= gameData.reviews.length)) return;

            closeAutocomplete();
            const guess = guessInput.value.trim();
            if (!isSkip && !normalizeTitle(guess)) return; // ignore empty or punctuation-only submit

            const matchedEntry = isSkip ? null : resolveCatalogGuess(guess, catalogEntries, selectedCatalogEntry);
            const parsedInput = isSkip ? { year: null } : extractTrailingYear(guess);
            const guessYear = matchedEntry && matchedEntry.year !== null ? matchedEntry.year : parsedInput.year;
            const targetYear = parseYear(gameData.year);

            guessesMade++;
            guessInput.value = '';
            selectedCatalogEntry = null;

            const correct = !isSkip && isCorrectGuess(guess, gameData.title, { guessYear, targetYear });

            if (correct) {
                guessHistory.push({
                    type: 'correct',
                    title: matchedEntry ? matchedEntry.title : guess
                });
                updateGuessesDisplay();
                endGame(true);
                return;
            }

            const displayTitle = isSkip
                ? 'Skipped'
                : (matchedEntry
                    ? (matchedEntry.hasDuplicateTitle && matchedEntry.year !== null
                        ? `${matchedEntry.title} (${matchedEntry.year})`
                        : matchedEntry.title)
                    : guess);

            if (isSkip || !matchedEntry) {
                finishWrongOrSkipTurn(isSkip, displayTitle, null);
                return;
            }

            const needsPeopleFetch = matchedEntry.directors === null && matchedEntry.cast === null && Boolean(matchedEntry.id && catalogShardCount > 0);
            if (!needsPeopleFetch && targetEnrichedMeta) {
                const guessMeta = {
                    title: matchedEntry.title,
                    year: matchedEntry.year,
                    runtime: matchedEntry.runtime,
                    genres: matchedEntry.genres,
                    directors: matchedEntry.directors || [],
                    cast: matchedEntry.cast || []
                };
                const feedback = compareMovieAttributes(guessMeta, targetEnrichedMeta);
                finishWrongOrSkipTurn(false, displayTitle, feedback);
                return;
            }

            isSubmittingGuess = true;
            let feedback = null;
            try {
                const [targetMeta, people] = await Promise.all([
                    targetEnrichPromise || Promise.resolve(getBaseTargetMeta()),
                    needsPeopleFetch
                        ? fetchMoviePeopleMeta(matchedEntry.id)
                        : Promise.resolve({ directors: matchedEntry.directors || [], cast: matchedEntry.cast || [] })
                ]);
                const guessMeta = {
                    title: matchedEntry.title,
                    year: matchedEntry.year,
                    runtime: matchedEntry.runtime,
                    genres: matchedEntry.genres,
                    directors: (people && people.directors) || [],
                    cast: (people && people.cast) || []
                };
                feedback = compareMovieAttributes(guessMeta, targetMeta);
            } finally {
                isSubmittingGuess = false;
            }

            finishWrongOrSkipTurn(false, displayTitle, feedback);
        }

        function createHintItem(labelText, valueText) {
            const item = document.createElement('div');
            item.className = 'hint-item';

            const label = document.createElement('span');
            label.className = 'hint-label';
            label.textContent = labelText;

            const value = document.createElement('span');
            value.className = 'hint-value';
            value.textContent = String(valueText);

            item.appendChild(label);
            item.appendChild(value);
            return item;
        }

        function handleHint() {
            if (isGameOver || !gameData || hintRevealed || guessesMade >= MAX_GUESSES - 1) return;

            guessesMade++;
            hintRevealed = true;
            updateGuessesDisplay();

            guessHistory.push({
                type: 'hint',
                title: 'Extra Hint'
            });

            const genres = (gameData.genres || []).slice(0, 3).join(', ') || 'N/A';
            const year = gameData.year || 'N/A';

            // 1. Action Card (Small pill)
            const statusCard = document.createElement('div');
            statusCard.className = 'guess-card is-hint';
            const statusIcon = document.createElement('span');
            statusIcon.className = 'guess-status';
            statusIcon.textContent = '💡';
            const statusLabel = document.createElement('span');
            statusLabel.textContent = 'Extra Hint';
            statusCard.appendChild(statusIcon);
            statusCard.appendChild(statusLabel);
            reviewsContainer.appendChild(statusCard);

            // 2. Content Card (Main boxed layout)
            const contentCard = document.createElement('div');
            contentCard.className = 'review-card hint-card';
            const hintDisplay = document.createElement('div');
            hintDisplay.className = 'hint-display';
            hintDisplay.appendChild(createHintItem('Release Year', year));
            hintDisplay.appendChild(createHintItem('Genres', genres));
            contentCard.appendChild(hintDisplay);
            reviewsContainer.appendChild(contentCard);

            hintButton.classList.add('hidden'); // Only one hint allowed

            scrollToBottom(contentCard);
        }

        function updateActionControls() {
            const remaining = MAX_GUESSES - guessesMade;
            const onLastGuess = remaining <= 1;
            const noMoreReviews = Boolean(gameData && currentReviewIndex >= gameData.reviews.length);

            if (skipButton) {
                skipButton.disabled = onLastGuess || noMoreReviews || isGameOver;
                skipButton.title = onLastGuess
                    ? 'Final guess — submit a movie title'
                    : (noMoreReviews ? 'No more reviews left — submit a movie title' : '');
            }
            if (hintButton) {
                hintButton.disabled = onLastGuess || hintRevealed || isGameOver;
                hintButton.title = onLastGuess ? 'Final guess — submit a movie title' : '';
            }

            if (guessPrompt && guessInput) {
                if (!isGameOver && onLastGuess) {
                    guessPrompt.textContent = 'Final guess — enter a movie title to submit!';
                    guessPrompt.classList.remove('hidden');
                    guessInput.placeholder = 'Final guess — enter a movie title...';
                } else if (!isGameOver && noMoreReviews) {
                    guessPrompt.textContent = 'No more reviews — enter a movie title to guess!';
                    guessPrompt.classList.remove('hidden');
                    guessInput.placeholder = 'Enter a movie title...';
                } else {
                    guessPrompt.classList.add('hidden');
                    guessInput.placeholder = defaultPlaceholder;
                }
            }
        }

        function updateGuessesDisplay() {
            const remaining = MAX_GUESSES - guessesMade;
            guessesRemainingEl.textContent = remaining;
            updateActionControls();
        }

        function endGame(won) {
            isGameOver = true;
            hasWon = won;
            closeAutocomplete();
            updateGuessesDisplay();
            guessArea.classList.add('hidden');
            endScreen.classList.remove('hidden');

            if (won) {
                endTitle.textContent = 'Excellent!';
                endTitle.style.color = 'var(--lb-green)';
            } else {
                endTitle.textContent = 'Game Over';
                endTitle.style.color = 'var(--error-color)';
            }

            movieTitleName.textContent = `${gameData.title} (${gameData.year})`;
            if (typeof gameData.link === 'string' && /^https?:\/\//i.test(gameData.link)) {
                movieTitleLink.href = gameData.link;
            } else {
                movieTitleLink.removeAttribute('href');
            }

            // Show movie poster if available
            if (gameData.poster) {
                moviePoster.src = gameData.poster;
                moviePoster.classList.remove('hidden');
            }

            const guessWord = guessesMade === 1 ? 'guess' : 'guesses';
            endStats.textContent = '';
            const statsP = document.createElement('p');
            statsP.textContent = `You used ${guessesMade} ${guessWord} out of ${MAX_GUESSES}.`;
            endStats.appendChild(statsP);

            // Render the Wordle-style emoji grid inline in the end screen
            sharePreview.textContent = buildShareGrid(guessHistory);

            // Scroll so the top of the result is visible
            setTimeout(() => {
                endScreen.scrollIntoView({
                    behavior: 'smooth',
                    block: 'start'
                });
            }, 100);
        }

        function generateShareText() {
            const score = hasWon ? guessesMade : 'X';
            const id = activeGameId ?? requestedId;
            const base = window.location.origin + window.location.pathname;
            const shareUrl = `${base}?id=${id}`;
            return `Letterguessd #${id}: ${score}/${MAX_GUESSES}\n${buildShareGrid(guessHistory)}\n${shareUrl}`;
        }

        guessInput.addEventListener('input', () => {
            selectedCatalogEntry = null;
            if (autocompleteTimer) {
                clearTimeout(autocompleteTimer);
                autocompleteTimer = null;
            }
            const val = guessInput.value;
            if (!val.trim()) {
                closeAutocomplete();
                return;
            }
            autocompleteTimer = setTimeout(() => {
                autocompleteTimer = null;
                renderAutocomplete(searchMovieTitleEntries(guessInput.value), guessInput.value);
            }, 60);
        });

        guessInput.addEventListener('keydown', e => {
            const isOpen = autocompleteList && !autocompleteList.classList.contains('hidden') && currentMatches.length > 0;
            if (!isOpen) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                const nextIndex = activeSuggestionIndex >= currentMatches.length - 1 ? 0 : activeSuggestionIndex + 1;
                setActiveSuggestion(nextIndex);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                const prevIndex = activeSuggestionIndex <= 0 ? currentMatches.length - 1 : activeSuggestionIndex - 1;
                setActiveSuggestion(prevIndex);
            } else if (e.key === 'Enter') {
                if (activeSuggestionIndex >= 0) {
                    e.preventDefault();
                    selectSuggestion(currentMatches[activeSuggestionIndex]);
                } else {
                    closeAutocomplete();
                }
            } else if (e.key === 'Escape') {
                e.preventDefault();
                closeAutocomplete();
            }
        });

        document.addEventListener('click', e => {
            if (autocompleteWrapper && !autocompleteWrapper.contains(e.target)) {
                closeAutocomplete();
            }
        });

        guessForm.addEventListener('submit', e => {
            e.preventDefault();
            handleGuess(false);
        });

        skipButton.addEventListener('click', e => {
            e.preventDefault();
            handleGuess(true);
        });

        hintButton.addEventListener('click', e => {
            e.preventDefault();
            handleHint();
        });

        shareButton.addEventListener('click', async () => {
            const text = generateShareText();
            const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);

            if (isMobile && navigator.share) {
                try {
                    await navigator.share({ text: text });
                    return;
                } catch (err) {
                    if (err && err.name === 'AbortError') return;
                    // Fallback to clipboard if share fails
                }
            }

            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(text)
                    .then(() => {
                        shareToast.classList.remove('hidden');
                        setTimeout(() => shareToast.classList.add('hidden'), 2500);
                    })
                    .catch(err => {
                        console.warn('Clipboard copy failed:', err);
                    });
            }
        });

        // Help Modal Logic
        if (helpButton && helpModal) {
            helpButton.addEventListener('click', () => {
                helpModal.classList.remove('hidden');
            });
        }

        const closeHelp = () => {
            if (helpModal) helpModal.classList.add('hidden');
        };
        closeHelpBtn.addEventListener('click', closeHelp);
        closeModalX.addEventListener('click', closeHelp);
        window.addEventListener('click', (e) => {
            if (e.target === helpModal) closeHelp();
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && helpModal && !helpModal.classList.contains('hidden')) {
                closeHelp();
            }
        });
    }

    if (exported) {
        Object.assign(exported, {
            EPOCH,
            MS_PER_DAY,
            MAX_GUESSES,
            MAX_SUGGESTIONS,
            DEFAULT_SHARD_COUNT,
            SHARE_GRID_HEADER,
            getGameId,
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
            buildSquares
        });
    }

    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') {
            document.addEventListener('DOMContentLoaded', initApp);
        } else {
            initApp();
        }
    }
})(typeof module !== 'undefined' && module.exports ? module.exports : null);

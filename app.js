(function (exported) {
    const MAX_GUESSES = 10;
    const MAX_SUGGESTIONS = 8;
    const DEFAULT_SHARD_COUNT = 64;
    const YEAR_CLOSE_THRESHOLD = 5;
    const RUNTIME_EXACT_THRESHOLD = 10;
    const RUNTIME_CLOSE_THRESHOLD = 25;
    const REMAKE_YEAR_DIFF_THRESHOLD = 3;
    const SHARE_GRID_HEADER = '📅🎭⏳🎬👥';
    const HAS_NON_ASCII = /[^\x00-\x7f]/;

    const GENRE_ALIASES = {
        'sci-fi': 'science fiction',
        'musical': 'music'
    };

    const STANDARD_MOVIE_GENRES = new Set([
        'action', 'adventure', 'animation', 'biography', 'comedy', 'crime',
        'documentary', 'drama', 'family', 'fantasy', 'film-noir', 'history',
        'horror', 'music', 'musical', 'mystery', 'romance', 'sci-fi',
        'science fiction', 'sport', 'tv movie', 'thriller', 'war', 'western'
    ]);

    // Game ID system — epoch = 2026-04-10, so ID 1 = April 11 2026
    const EPOCH = new Date(Date.UTC(2026, 3, 10)); // month is 0-indexed
    const MS_PER_DAY = 24 * 60 * 60 * 1000;
    const STORAGE_KEY = 'letterguessd_results_v1';
    const FIRST_GAME_ID = 1;

    function getGameId(forDate) {
        const d = Date.UTC(forDate.getFullYear(), forDate.getMonth(), forDate.getDate());
        return Math.floor((d - EPOCH) / MS_PER_DAY);
    }

    function getDateForGameId(id) {
        const d = new Date(EPOCH.getTime() + (id * MS_PER_DAY));
        const year = d.getUTCFullYear();
        const month = d.getUTCMonth();
        const day = d.getUTCDate();
        const iso = `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
        return { year, month, day, iso };
    }

    function getGameIdFromYMD(year, month, day) {
        return Math.floor((Date.UTC(year, month, day) - EPOCH) / MS_PER_DAY);
    }

    function formatShortDateFromISO(iso) {
        const d = new Date(iso + 'T00:00:00Z');
        return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' });
    }

    function clampCalendarMonth(year, month, minYM, maxYM) {
        const minTotal = (minYM.year * 12) + minYM.month;
        const maxTotal = (maxYM.year * 12) + maxYM.month;
        if (minTotal > maxTotal) {
            return { year: maxYM.year, month: maxYM.month };
        }
        const total = (year * 12) + month;
        const clamped = Math.min(Math.max(total, minTotal), maxTotal);
        return { year: Math.floor(clamped / 12), month: clamped % 12 };
    }

    function parseStoredResults(rawJson) {
        if (!rawJson || typeof rawJson !== 'string') return {};
        let parsed;
        try {
            parsed = JSON.parse(rawJson);
        } catch (_err) {
            return {};
        }
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
        const clean = {};
        for (const key of Object.keys(parsed)) {
            if (!/^\d+$/.test(key)) continue;
            const val = parsed[key];
            if (!val || typeof val !== 'object' || Array.isArray(val)) continue;
            if (typeof val.won !== 'boolean') continue;
            if (!Number.isInteger(val.guesses) || val.guesses < 1 || val.guesses > MAX_GUESSES) continue;
            clean[key] = {
                won: val.won,
                guesses: val.guesses,
                grid: typeof val.grid === 'string' ? val.grid : ''
            };
        }
        return clean;
    }

    function recordFirstResult(resultsMap, gameId, entry) {
        const base = resultsMap && typeof resultsMap === 'object' ? resultsMap : {};
        if (!Number.isInteger(gameId) || gameId < 0) {
            return { results: base, recorded: false };
        }
        const key = String(gameId);
        if (Object.prototype.hasOwnProperty.call(base, key)) {
            return { results: base, recorded: false };
        }
        const rawGuesses = entry && entry.guesses;
        const guesses = Number.isInteger(rawGuesses) && rawGuesses >= 1 && rawGuesses <= MAX_GUESSES
            ? rawGuesses
            : MAX_GUESSES;
        const next = {
            ...base,
            [key]: {
                won: Boolean(entry && entry.won),
                guesses,
                grid: entry && typeof entry.grid === 'string' ? entry.grid : ''
            }
        };
        return { results: next, recorded: true };
    }

    function updateRecordedGrid(resultsMap, gameId, grid) {
        const base = resultsMap && typeof resultsMap === 'object' ? resultsMap : {};
        const key = String(gameId);
        if (!Object.prototype.hasOwnProperty.call(base, key)) return base;
        return {
            ...base,
            [key]: {
                ...base[key],
                grid: typeof grid === 'string' ? grid : ''
            }
        };
    }

    function findMovieDataEntry(movieDataPayload, id, todayId) {
        if (!movieDataPayload || !movieDataPayload.movies || typeof movieDataPayload.movies !== 'object') {
            return null;
        }
        for (const day of Object.keys(movieDataPayload.movies)) {
            const list = movieDataPayload.movies[day];
            if (!Array.isArray(list)) continue;
            const match = list.find(m => m && m.id === id);
            if (match) return match;
        }
        if (Number.isInteger(id) && id >= todayId) {
            const targetDate = new Date(EPOCH.getTime() + (id * MS_PER_DAY));
            const dayName = new Intl.DateTimeFormat('en-US', { weekday: 'long', timeZone: 'UTC' }).format(targetDate).toLowerCase();
            const dayMovies = movieDataPayload.movies[dayName];
            if (Array.isArray(dayMovies) && dayMovies.length > 0) {
                const candidate = dayMovies[0];
                if (candidate && (candidate.id === undefined || candidate.id === id)) {
                    return {
                        ...candidate,
                        id,
                        date: getDateForGameId(id).iso
                    };
                }
            }
        }
        return null;
    }

    function collectAvailableArchiveGames(movieDataPayload, historyPayload, todayId, extraEntries = []) {
        const games = new Map();
        const add = (entry) => {
            if (!entry || typeof entry !== 'object') return;
            const id = entry.id;
            if (!Number.isInteger(id) || id < FIRST_GAME_ID || id > todayId) return;
            games.set(id, entry);
        };

        if (historyPayload && Array.isArray(historyPayload.games)) {
            for (const entry of historyPayload.games) add(entry);
        }
        if (movieDataPayload && movieDataPayload.movies && typeof movieDataPayload.movies === 'object') {
            for (const dayKey of Object.keys(movieDataPayload.movies)) {
                const list = movieDataPayload.movies[dayKey];
                if (!Array.isArray(list)) continue;
                for (const entry of list) add(entry);
            }
        }
        if (Array.isArray(extraEntries)) {
            for (const entry of extraEntries) add(entry);
        }
        return games;
    }

    function buildCalendarMonth(year, month, { todayId, activeGameId, availableIds, resultsMap } = {}) {
        const firstWeekdayUtc = new Date(Date.UTC(year, month, 1)).getUTCDay();
        const leadingBlanks = (firstWeekdayUtc + 6) % 7; // Monday = 0 .. Sunday = 6
        const daysInMonth = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
        const hasId = (id) => {
            if (!availableIds) return false;
            if (availableIds instanceof Set || availableIds instanceof Map) return availableIds.has(id);
            if (Array.isArray(availableIds)) return availableIds.includes(id);
            return false;
        };
        const results = resultsMap && typeof resultsMap === 'object' ? resultsMap : {};

        const days = [];
        for (let day = 1; day <= daysInMonth; day++) {
            const id = getGameIdFromYMD(year, month, day);
            const iso = `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
            const isToday = id === todayId;
            const isActive = id === activeGameId;
            const isFuture = id > todayId;
            const isBeforeLaunch = id < FIRST_GAME_ID;
            const isAvailable = !isFuture && !isBeforeLaunch && hasId(id);
            const result = isAvailable && Object.prototype.hasOwnProperty.call(results, String(id))
                ? results[String(id)]
                : null;
            const status = !isAvailable
                ? 'unavailable'
                : (result ? (result.won ? 'won' : 'lost') : 'unplayed');

            days.push({
                day,
                id,
                iso,
                isToday,
                isActive,
                isFuture,
                isBeforeLaunch,
                isAvailable,
                result,
                status
            });
        }

        return { year, month, leadingBlanks, days };
    }

    function countPlayedAvailable(availableIds, resultsMap) {
        const results = resultsMap && typeof resultsMap === 'object' ? resultsMap : {};
        let count = 0;
        const ids = availableIds instanceof Map
            ? availableIds.keys()
            : (availableIds instanceof Set || Array.isArray(availableIds) ? availableIds : []);
        for (const id of ids) {
            if (Object.prototype.hasOwnProperty.call(results, String(id))) {
                count++;
            }
        }
        return count;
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
        return { title: raw.slice(0, match.index).trim(), year };
    }

    function normalizeTitle(title) {
        if (!title) return '';
        if (!HAS_NON_ASCII.test(title)) {
            return title
                .replace(/&/g, ' and ')
                .replace(/-/g, ' ')
                .toLowerCase()
                .replace(/[^a-z0-9\s]/g, '')
                .replace(/\s+/g, ' ')
                .trim();
        }
        return title
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .replace(/&/g, ' and ')
            .replace(/[-–—·]/g, ' ')
            .toLowerCase()
            .replace(/[^\p{L}\p{N}\s]/gu, '')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function normalizeGenreKey(genre) {
        if (!genre || typeof genre !== 'string') return '';
        const cleaned = genre.trim().replace(/\s+/g, ' ').toLowerCase();
        return cleaned ? (GENRE_ALIASES[cleaned] || cleaned) : '';
    }

    function filterComparableGenres(genres) {
        if (!Array.isArray(genres)) return [];
        const clean = genres
            .filter(g => typeof g === 'string')
            .map(g => g.trim().replace(/\s+/g, ' '))
            .filter(Boolean);
        if (clean.length === 0) return [];
        const standard = clean.filter(g => STANDARD_MOVIE_GENRES.has(g.toLowerCase()));
        return standard.length > 0 ? standard : clean;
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
        if (norm.startsWith('the ')) return norm.slice(4);
        if (norm.startsWith('an ')) return norm.slice(3);
        if (norm.startsWith('a ')) return norm.slice(2);
        return norm;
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

    function makeCatalogEntry(id, title, year, runtime, genres, directors, cast, entries, dedupeSet, genresPreFiltered = false) {
        if (typeof title !== 'string') return null;
        const cleaned = title.trim();
        if (!cleaned) return null;
        const norm = normalizeTitle(cleaned);
        if (!norm) return null;
        const parsedYear = parseYear(year);
        const dedupeKey = `${norm}\0${parsedYear === null ? '' : parsedYear}`;
        if (dedupeSet) {
            if (dedupeSet.has(dedupeKey)) return null;
            dedupeSet.add(dedupeKey);
        } else if (entries.some(e => e.norm === norm && e.year === parsedYear)) {
            return null;
        }
        const entry = {
            id: typeof id === 'string' && id.trim() ? id.trim() : null,
            title: cleaned,
            norm,
            normNoArticle: stripLeadingArticle(norm),
            normNoSpace: norm.indexOf(' ') === -1 ? norm : norm.replace(/ /g, ''),
            year: parsedYear,
            runtime: parseRuntime(runtime),
            genres: genresPreFiltered ? genres : filterComparableGenres(genres),
            directors: Array.isArray(directors) ? directors.filter(d => typeof d === 'string' && d.trim()) : null,
            cast: Array.isArray(cast) ? cast.filter(c => typeof c === 'string' && c.trim()) : null,
            hasDuplicateTitle: false
        };
        entries.push(entry);
        return entry;
    }

    function buildCatalogEntries(input) {
        const entries = [];
        const dedupeSet = new Set();
        if (Array.isArray(input)) {
            for (let i = 0; i < input.length; i++) {
                const raw = input[i];
                if (typeof raw === 'string') {
                    makeCatalogEntry(null, raw, null, null, [], null, null, entries, dedupeSet);
                } else if (raw && typeof raw === 'object') {
                    makeCatalogEntry(raw.id, raw.title, raw.year, raw.runtime, raw.genres, raw.directors, raw.cast, entries, dedupeSet);
                }
            }
        }
        refreshDuplicateTitleFlags(entries);
        return { entries };
    }

    function parseCatalogPayload(data) {
        if (data && typeof data === 'object' && !Array.isArray(data) && data.v === 2 && Array.isArray(data.movies)) {
            const genreTable = Array.isArray(data.genres) ? data.genres : [];
            const cleanedGenres = new Array(genreTable.length);
            const isStandardGenre = new Array(genreTable.length);
            for (let i = 0; i < genreTable.length; i++) {
                const g = genreTable[i];
                const clean = typeof g === 'string' ? g.trim().replace(/\s+/g, ' ') : '';
                cleanedGenres[i] = clean;
                isStandardGenre[i] = Boolean(clean && STANDARD_MOVIE_GENRES.has(clean.toLowerCase()));
            }
            const entries = [];
            const dedupeSet = new Set();
            for (let i = 0; i < data.movies.length; i++) {
                const row = data.movies[i];
                if (!Array.isArray(row) || row.length < 2) continue;
                const genreIdxs = Array.isArray(row[4]) ? row[4] : [];
                let genres = [];
                if (genreIdxs.length > 0) {
                    let hasStandard = false;
                    for (let j = 0; j < genreIdxs.length; j++) {
                        const idx = genreIdxs[j];
                        if (Number.isInteger(idx) && idx >= 0 && idx < cleanedGenres.length && isStandardGenre[idx]) {
                            hasStandard = true;
                            break;
                        }
                    }
                    for (let j = 0; j < genreIdxs.length; j++) {
                        const idx = genreIdxs[j];
                        if (!Number.isInteger(idx) || idx < 0 || idx >= cleanedGenres.length) continue;
                        if (hasStandard ? isStandardGenre[idx] : Boolean(cleanedGenres[idx])) {
                            genres.push(cleanedGenres[idx]);
                        }
                    }
                }
                makeCatalogEntry(row[0], row[1], row[2], row[3], genres, null, null, entries, dedupeSet, true);
            }
            refreshDuplicateTitleFlags(entries);
            return {
                entries,
                shardCount: Number.isInteger(data.shards) && data.shards > 0 ? data.shards : 0
            };
        }

        const titles = Array.isArray(data)
            ? data
            : (data && Array.isArray(data.titles) ? data.titles : []);
        return { entries: buildCatalogEntries(titles).entries, shardCount: 0 };
    }

    function rankCatalogEntries(entries, query, yearFilter, maxResults) {
        const q = normalizeTitle(query);
        if (!q || !entries || entries.length === 0) return [];
        const qNoSpace = q.indexOf(' ') === -1 ? q : q.replace(/ /g, '');
        const allowNoSpace = qNoSpace.length >= 4;

        const exact = [];
        const prefix = [];
        const wordStart = [];
        const substring = [];
        const spaceQuery = ' ' + q;

        for (let i = 0; i < entries.length; i++) {
            const entry = entries[i];
            if (yearFilter !== null && entry.year !== yearFilter) continue;

            if (entry.norm === q || entry.normNoArticle === q || (allowNoSpace && entry.normNoSpace === qNoSpace)) {
                if (exact.length < maxResults) exact.push(entry);
            } else if (entry.norm.startsWith(q) || entry.normNoArticle.startsWith(q) || (allowNoSpace && entry.normNoSpace.startsWith(qNoSpace))) {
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
            const qYear = parseYear(yearSuffixMatch[2]);
            if (qYear !== null) {
                const filtered = rankCatalogEntries(entries, yearSuffixMatch[1].trim(), qYear, maxResults);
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
                const near = candidates.filter(e => e.year !== null && Math.abs(e.year - yearHint) <= 1);
                return near.length === 1 ? near[0] : null;
            }
            return candidates[0];
        };

        const exactMatch = pickPreferred(entries.filter(e => e.norm === g));
        if (exactMatch) return exactMatch;

        const noArtMatch = pickPreferred(entries.filter(e => e.normNoArticle && e.normNoArticle === gNoArt));
        if (noArtMatch) return noArtMatch;

        const fuzzyMatches = entries.filter(e => {
            const checkNoArt = gNoArt !== g || e.normNoArticle !== e.norm;
            if (Math.abs(g.length - e.norm.length) > 3 && (!checkNoArt || Math.abs(gNoArt.length - e.normNoArticle.length) > 3)) {
                return false;
            }
            const fuzzy = isFuzzyMatch(g, e.norm) || (checkNoArt ? isFuzzyMatch(gNoArt, e.normNoArticle) : false);
            return fuzzy && extractSequelTokens(e.norm) === gSeq;
        });
        if (yearHint !== null) {
            const nearFuzzy = fuzzyMatches.filter(e => e.year !== null && Math.abs(e.year - yearHint) <= 1);
            return nearFuzzy.length === 1 ? nearFuzzy[0] : null;
        }
        return fuzzyMatches.length === 1 ? fuzzyMatches[0] : null;
    }

    function compareNumeric(gVal, tVal, exactTol, closeTol) {
        if (gVal === null || tVal === null) {
            return { status: 'unknown', value: gVal, direction: null };
        }
        const diff = tVal - gVal;
        const absDiff = Math.abs(diff);
        return {
            status: absDiff <= exactTol ? 'exact' : (absDiff <= closeTol ? 'close' : 'miss'),
            value: gVal,
            direction: diff > 0 ? 'higher' : (diff < 0 ? 'lower' : null)
        };
    }

    function compareTaggedSet(guessList, targetList, keyFn) {
        if (guessList.length === 0 || targetList.length === 0) {
            return { status: 'unknown', items: [] };
        }
        const targetKeys = new Set(targetList.map(keyFn).filter(Boolean));
        const seen = new Set();
        const items = [];
        let matchedCount = 0;
        for (const raw of guessList) {
            const name = raw.trim();
            const key = keyFn(name);
            if (!key || seen.has(key)) continue;
            seen.add(key);
            const matched = targetKeys.has(key);
            if (matched) matchedCount++;
            items.push({ name, matched });
        }
        const status = matchedCount > 0 && matchedCount === items.length && items.length === targetKeys.size
            ? 'exact'
            : (matchedCount > 0 ? 'close' : 'miss');
        return { status, items };
    }

    function nonEmptyStrings(list) {
        return Array.isArray(list) ? list.filter(s => typeof s === 'string' && s.trim()) : [];
    }

    function compareMovieAttributes(guessMeta, targetMeta) {
        const g = guessMeta || {};
        const t = targetMeta || {};

        const year = compareNumeric(parseYear(g.year), parseYear(t.year), 0, YEAR_CLOSE_THRESHOLD);
        const genres = compareTaggedSet(filterComparableGenres(g.genres), filterComparableGenres(t.genres), normalizeGenreKey);
        const runtime = compareNumeric(parseRuntime(g.runtime), parseRuntime(t.runtime), RUNTIME_EXACT_THRESHOLD, RUNTIME_CLOSE_THRESHOLD);
        const director = compareTaggedSet(nonEmptyStrings(g.directors), nonEmptyStrings(t.directors), normalizePersonName);
        const castSet = compareTaggedSet(nonEmptyStrings(g.cast), nonEmptyStrings(t.cast), normalizePersonName);
        const cast = castSet.status === 'unknown'
            ? { status: 'unknown', shared: [] }
            : (() => {
                const shared = castSet.items.filter(item => item.matched).map(item => item.name);
                return { status: shared.length > 0 ? 'exact' : 'miss', shared };
            })();

        const hasAny = [year, genres, runtime, director, cast].some(attr => attr.status !== 'unknown');
        return { hasAny, year, genres, runtime, director, cast };
    }

    function findHighlightRange(title, rawQuery) {
        const cleanQuery = rawQuery
            .trim()
            .normalize('NFD')
            .replace(/[\u0300-\u036f]/g, '')
            .replace(/[-–—·]/g, ' ')
            .toLowerCase();
        if (!cleanQuery) return null;

        let mapped = '';
        const origIndices = [];
        for (let i = 0; i < title.length; i++) {
            const normalizedChar = title[i]
                .normalize('NFD')
                .replace(/[\u0300-\u036f]/g, '')
                .replace(/[-–—·]/g, ' ')
                .toLowerCase();
            for (let j = 0; j < normalizedChar.length; j++) {
                mapped += normalizedChar[j];
                origIndices.push(i);
            }
        }

        const startIdx = mapped.indexOf(cleanQuery);
        if (startIdx === -1) return null;
        return {
            start: origIndices[startIdx],
            end: origIndices[startIdx + cleanQuery.length - 1] + 1
        };
    }

    function statusToEmoji(status) {
        return status === 'exact' ? '🟩' : (status === 'close' ? '🟨' : '⬛');
    }

    function buildShareGrid(history) {
        const rows = [SHARE_GRID_HEADER];
        for (let i = 0; i < history.length; i++) {
            const h = history[i];
            if (!h) continue;
            if (h.type === 'correct') {
                rows.push('🟩🟩🟩🟩🟩');
            } else if (h.type === 'wrong') {
                const fb = h.feedback;
                rows.push(fb && fb.hasAny
                    ? [fb.year, fb.genres, fb.runtime, fb.director, fb.cast]
                        .map(attr => statusToEmoji(attr && attr.status))
                        .join('')
                    : '⬛⬛⬛⬛⬛');
            }
        }
        return rows.join('\n');
    }

    function initApp() {
        const reviewsContainer = document.getElementById('reviews-container');
        const guessForm = document.getElementById('guess-form');
        const guessInput = document.getElementById('guess-input');
        const guessButton = document.getElementById('guess-button');
        const autocompleteList = document.getElementById('autocomplete-list');
        const autocompleteWrapper = document.querySelector('.autocomplete-wrapper');
        const statsBar = document.querySelector('.stats-bar');
        const guessesRemainingEl = document.querySelector('#guesses-remaining .highlight');

        const endScreen = document.getElementById('end-screen');
        const endTitle = document.getElementById('end-title');
        const movieTitleLink = document.getElementById('movie-title-link');
        const movieTitleName = document.getElementById('movie-title');
        const moviePoster = document.getElementById('movie-poster');
        const guessArea = document.getElementById('guess-area');
        const shareButton = document.getElementById('share-button');
        const shareButtonLabel = shareButton ? shareButton.querySelector('.share-button-label') : null;
        const shareToast = document.getElementById('share-toast');
        const sharePreview = document.getElementById('share-preview');
        const endStats = document.getElementById('end-stats');
        const timerCountdownEl = document.getElementById('timer-countdown');
        const nextMovieTimer = document.getElementById('next-movie-timer');
        const gameIdBadge = document.getElementById('game-id-badge');
        const replayNotice = document.getElementById('replay-notice');

        // Completed summary & end-screen action elements
        const completedSummary = document.getElementById('completed-summary');
        const completedSummaryMeta = document.getElementById('completed-summary-meta');
        const summaryPlayAgainButton = document.getElementById('summary-play-again-button');
        const summaryShowResultButton = document.getElementById('summary-show-result-button');
        const summaryArchiveButton = document.getElementById('summary-archive-button');
        const summaryTodayButton = document.getElementById('summary-today-button');
        const endArchiveButton = document.getElementById('end-archive-button');
        const endTodayButton = document.getElementById('end-today-button');
        const playAgainButton = document.getElementById('play-again-button');

        // Help Modal elements
        const helpButton = document.getElementById('help-button');
        const helpModal = document.getElementById('help-modal');
        const closeHelpBtn = document.getElementById('close-help-btn');
        const closeModalX = document.querySelector('.close-modal');

        // Archive Calendar Modal elements
        const archiveButton = document.getElementById('archive-button');
        const archiveModal = document.getElementById('archive-modal');
        const closeArchiveBtn = document.getElementById('close-archive-btn');
        const calendarPrevMonth = document.getElementById('calendar-prev-month');
        const calendarNextMonth = document.getElementById('calendar-next-month');
        const calendarMonthLabel = document.getElementById('calendar-month-label');
        const calendarStatus = document.getElementById('calendar-status');
        const calendarGrid = document.getElementById('calendar-grid');
        const calendarPlayedCount = document.getElementById('calendar-played-count');

        // Mid-game Switch Confirmation Modal elements
        const confirmModal = document.getElementById('confirm-modal');
        const confirmModalMessage = document.getElementById('confirm-modal-message');
        const confirmCancelBtn = document.getElementById('confirm-cancel-btn');
        const confirmSwitchBtn = document.getElementById('confirm-switch-btn');

        const launchDate = getDateForGameId(FIRST_GAME_ID);
        let gameData = null;
        let currentReviewIndex = 0;
        let guessesMade = 0;
        let guessHistory = [];
        let isGameOver = false;
        let hasWon = false;
        let activeGameId = null;

        // Persistence & archive state
        let loadGeneration = 0;
        let roundGeneration = 0;
        let archiveLoadGeneration = 0;
        let timerIntervalId = null;
        let movieDataCache = null;
        let movieDataPromise = null;
        let historyDataCache = null;
        let historyDataPromise = null;
        let resolvedTodayEntry = null;
        let storageWritable = true;
        let savedResults = {};
        let isRestoredResult = false;
        let didRecordFirstResult = false;
        let restoredGrid = null;
        let calendarYear = launchDate.year;
        let calendarMonth = launchDate.month;
        let pendingSwitchAction = null;

        // Autocomplete catalog state
        let catalogEntries = [];
        let catalogShardCount = 0;
        let catalogLoaded = false;
        let catalogLoadPromise = null;
        const metaShardCache = new Map();
        const metaShardData = new Map();
        let currentMatches = [];
        let activeSuggestionIndex = -1;
        let selectedCatalogEntry = null;
        let isSubmittingGuess = false;
        let targetEnrichedMeta = null;
        let targetEnrichDone = false;
        let targetEnrichPromise = null;
        let autocompleteTimer = null;
        let rolloverShown = false;
        let shareToastTimer = null;
        let shareToastHideTimer = null;
        let shareButtonTimer = null;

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

        function readSavedResults(fallback = savedResults) {
            if (!storageWritable) return fallback;
            try {
                if (!window.localStorage) {
                    storageWritable = false;
                    return fallback;
                }
                return parseStoredResults(window.localStorage.getItem(STORAGE_KEY));
            } catch (err) {
                console.warn('Unable to read saved results:', err);
                storageWritable = false;
                return fallback;
            }
        }

        function writeSavedResults(results) {
            try {
                if (!window.localStorage) {
                    storageWritable = false;
                    return;
                }
                window.localStorage.setItem(STORAGE_KEY, JSON.stringify(results));
            } catch (err) {
                console.warn('Unable to save results:', err);
                storageWritable = false;
            }
        }

        savedResults = readSavedResults({});

        function parseGameIdFromSearch(search, fallbackTodayId) {
            const params = new URLSearchParams(search);
            const raw = params.get('id');
            const valid = !params.has('id') || (raw !== null && /^\d+$/.test(raw));
            return {
                hasValidIdParam: valid,
                requestedId: params.has('id') ? (valid ? parseInt(raw, 10) : null) : fallbackTodayId
            };
        }

        function refreshTodayId() {
            todayId = getGameId(new Date());
            return todayId;
        }

        // Parse requested game ID from URL (?id=N), falling back to today
        let todayId = getGameId(new Date());
        const initialRoute = parseGameIdFromSearch(window.location.search, todayId);
        let requestedId = initialRoute.requestedId;

        function setGameIdBadge(id) {
            if (gameIdBadge && Number.isInteger(id)) gameIdBadge.textContent = `Game #${id}`;
        }

        function createTodayLink(linkText, { forceRefreshToday = false } = {}) {
            const link = document.createElement('a');
            link.href = window.location.pathname;
            link.className = 'today-link';
            link.textContent = linkText;
            link.addEventListener('click', e => {
                if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
                e.preventDefault();
                requestGameSwitch(refreshTodayId(), { forceRefreshToday });
            });
            return link;
        }

        function showNotice(text, linkText = 'Play Today', { forceRefreshToday = false } = {}) {
            if (!replayNotice) return;
            replayNotice.textContent = '';

            const span = document.createElement('span');
            span.textContent = text;

            replayNotice.appendChild(span);
            replayNotice.appendChild(createTodayLink(linkText, { forceRefreshToday }));
            replayNotice.classList.remove('hidden');
        }

        function setReplayNotice(gameEntry) {
            const iso = typeof gameEntry.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(gameEntry.date)
                ? gameEntry.date
                : getDateForGameId(gameEntry.id ?? requestedId).iso;
            const label = formatShortDateFromISO(iso);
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
                directors: nonEmptyStrings(gameData.directors),
                cast: nonEmptyStrings(gameData.cast)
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

        function extractPeopleFromShard(shard, movieId) {
            if (!shard || !Array.isArray(shard.p) || !shard.m || typeof shard.m !== 'object') {
                return null;
            }
            const pair = shard.m[movieId];
            if (!Array.isArray(pair) || pair.length !== 2) return null;
            const resolve = (idxs) => (Array.isArray(idxs)
                ? idxs.map(i => (Number.isInteger(i) && i >= 0 && i < shard.p.length ? shard.p[i] : null)).filter(Boolean)
                : []);
            return { directors: resolve(pair[0]), cast: resolve(pair[1]) };
        }

        function getCachedMoviePeopleMeta(movieId) {
            if (!movieId || !catalogShardCount) return { ready: true, people: null };
            const hex = shardIndexForId(movieId, catalogShardCount).toString(16).padStart(2, '0');
            if (!metaShardData.has(hex)) return { ready: false, people: null };
            return { ready: true, people: extractPeopleFromShard(metaShardData.get(hex), movieId) };
        }

        function fetchMoviePeopleMeta(movieId) {
            if (!movieId || !catalogShardCount) return Promise.resolve(null);
            const hex = shardIndexForId(movieId, catalogShardCount).toString(16).padStart(2, '0');
            if (!metaShardCache.has(hex)) {
                const promise = fetch(`${META_BASE}${hex}.json`)
                    .then(res => (res.ok ? res.json() : null))
                    .catch(err => {
                        console.warn(`Metadata shard ${hex} unavailable:`, err);
                        return null;
                    })
                    .then(shard => {
                        metaShardData.set(hex, shard);
                        return shard;
                    });
                metaShardCache.set(hex, promise);
            }
            return metaShardCache.get(hex).then(shard => extractPeopleFromShard(shard, movieId));
        }

        function enrichTargetMovieMeta() {
            const targetEntry = gameData;
            const base = getBaseTargetMeta();
            targetEnrichedMeta = base;
            targetEnrichDone = false;
            const match = findTargetCatalogMatch();
            if (!match) {
                targetEnrichDone = true;
                targetEnrichPromise = Promise.resolve(base);
                return targetEnrichPromise;
            }
            if (base.runtime === null && match.runtime !== null) base.runtime = match.runtime;
            if (base.genres.length === 0 && match.genres.length > 0) base.genres = [...match.genres];

            targetEnrichPromise = fetchMoviePeopleMeta(match.id).then(people => {
                if (gameData !== targetEntry) return base;
                if (people) {
                    if (base.directors.length === 0 && people.directors.length > 0) {
                        base.directors = people.directors;
                    }
                    if (people.cast.length > 0) {
                        base.cast = mergeUniquePeople(base.cast, people.cast, 12);
                    }
                }
                targetEnrichedMeta = base;
                targetEnrichDone = true;
                return base;
            });
            return targetEnrichPromise;
        }

        function populateMovieReveal() {
            movieTitleName.textContent = `${gameData.title} (${gameData.year})`;
            if (typeof gameData.link === 'string' && /^https?:\/\//i.test(gameData.link)) {
                movieTitleLink.href = gameData.link;
            } else {
                movieTitleLink.removeAttribute('href');
            }

            if (gameData.poster) {
                moviePoster.src = gameData.poster;
                moviePoster.classList.remove('hidden');
            } else {
                moviePoster.removeAttribute('src');
                moviePoster.classList.add('hidden');
            }
        }

        function updateEndScreenActions({ showPlayAgain }) {
            if (endArchiveButton) endArchiveButton.classList.remove('hidden');
            if (endTodayButton) endTodayButton.classList.toggle('hidden', activeGameId === todayId);
            if (playAgainButton) playAgainButton.classList.toggle('hidden', !showPlayAgain);
        }

        function renderEndScreen({ won, guesses, grid, showPlayAgain, scroll }) {
            closeAutocomplete();
            updateGuessesDisplay();
            if (guessArea) guessArea.classList.add('hidden');
            if (completedSummary) completedSummary.classList.add('hidden');
            if (endScreen) endScreen.classList.remove('hidden');

            endTitle.textContent = won ? 'Excellent!' : 'Game Over';
            endTitle.style.color = won ? 'var(--lb-green)' : 'var(--error-color)';
            populateMovieReveal();

            const guessWord = guesses === 1 ? 'guess' : 'guesses';
            endStats.textContent = '';
            const statsP = document.createElement('p');
            statsP.textContent = `You used ${guesses} ${guessWord} out of ${MAX_GUESSES}.`;
            endStats.appendChild(statsP);

            sharePreview.textContent = grid;
            updateEndScreenActions({ showPlayAgain });

            if (scroll && endScreen) {
                setTimeout(() => {
                    endScreen.scrollIntoView({ behavior: 'smooth', block: 'start' });
                }, 100);
            }
        }

        function showRestoredEndScreen(saved, { scroll = false } = {}) {
            isGameOver = true;
            hasWon = Boolean(saved.won);
            guessesMade = saved.guesses;
            isRestoredResult = true;
            didRecordFirstResult = false;
            restoredGrid = typeof saved.grid === 'string' ? saved.grid : '';
            renderEndScreen({
                won: hasWon,
                guesses: saved.guesses,
                grid: restoredGrid,
                showPlayAgain: true,
                scroll
            });
        }

        function showCompletedSummary(saved) {
            isGameOver = true;
            hasWon = Boolean(saved.won);
            guessesMade = saved.guesses;
            isRestoredResult = true;
            didRecordFirstResult = false;
            restoredGrid = typeof saved.grid === 'string' ? saved.grid : '';
            closeAutocomplete();
            updateGuessesDisplay();
            if (guessArea) guessArea.classList.add('hidden');
            if (endScreen) endScreen.classList.add('hidden');

            if (movieTitleName) movieTitleName.textContent = '';
            if (movieTitleLink) movieTitleLink.removeAttribute('href');
            if (moviePoster) {
                moviePoster.removeAttribute('src');
                moviePoster.classList.add('hidden');
            }
            if (sharePreview) sharePreview.textContent = '';

            if (completedSummaryMeta) {
                completedSummaryMeta.className = `completed-summary-meta ${saved.won ? 'is-won' : 'is-lost'}`;
                if (saved.won) {
                    const guessWord = saved.guesses === 1 ? 'guess' : 'guesses';
                    completedSummaryMeta.textContent = `Solved in ${saved.guesses} / ${MAX_GUESSES} ${guessWord}`;
                } else {
                    completedSummaryMeta.textContent = `Missed (X / ${MAX_GUESSES})`;
                }
            }
            if (completedSummary) completedSummary.classList.remove('hidden');
        }

        function initFromData(entry, gen) {
            if (gen !== undefined && gen !== loadGeneration) return;
            gameData = entry;
            activeGameId = entry.id ?? requestedId;
            if (activeGameId === todayId) {
                resolvedTodayEntry = { ...entry, id: activeGameId };
            }
            setGameIdBadge(activeGameId);
            ensureActiveGameTitleInCatalog();
            enrichTargetMovieMeta();

            savedResults = readSavedResults();
            const saved = Object.prototype.hasOwnProperty.call(savedResults, String(activeGameId))
                ? savedResults[String(activeGameId)]
                : null;
            if (!saved) {
                initGame();
            } else if (activeGameId === todayId) {
                showRestoredEndScreen(saved, { scroll: false });
            } else {
                showCompletedSummary(saved);
            }
        }

        function showLoadError(msg) {
            console.error('Game Load Error:', msg);
            if (guessArea) guessArea.classList.add('hidden');
            if (endScreen) endScreen.classList.add('hidden');
            if (completedSummary) completedSummary.classList.add('hidden');
            if (!reviewsContainer) return;

            reviewsContainer.textContent = '';
            const box = document.createElement('div');
            box.className = 'load-error';

            const p = document.createElement('p');
            p.textContent = msg;

            box.appendChild(p);
            box.appendChild(createTodayLink('Play Today'));
            reviewsContainer.appendChild(box);
        }

        function fetchMovieData({ forceRefresh = false } = {}) {
            if (!forceRefresh && movieDataCache) return Promise.resolve(movieDataCache);
            if (!forceRefresh && movieDataPromise) return movieDataPromise;
            movieDataPromise = fetch(DATA_URL)
                .then(res => {
                    if (!res.ok) throw new Error(`HTTP ${res.status}`);
                    return res.json();
                })
                .then(data => {
                    movieDataCache = data;
                    return data;
                })
                .catch(err => {
                    movieDataPromise = null;
                    throw err;
                });
            return movieDataPromise;
        }

        function fetchHistoryData({ forceRefresh = false } = {}) {
            if (!forceRefresh && historyDataCache) return Promise.resolve(historyDataCache);
            if (!forceRefresh && historyDataPromise) return historyDataPromise;
            historyDataPromise = fetch(HISTORY_URL)
                .then(res => {
                    if (!res.ok) throw new Error(`HTTP ${res.status}`);
                    return res.json();
                })
                .then(data => {
                    historyDataCache = data;
                    return data;
                })
                .catch(err => {
                    historyDataPromise = null;
                    throw err;
                });
            return historyDataPromise;
        }

        function stopTimer() {
            if (timerIntervalId !== null) {
                clearInterval(timerIntervalId);
                timerIntervalId = null;
            }
        }

        function startTimer() {
            stopTimer();
            function updateTimer() {
                const now = new Date();
                if (!rolloverShown && (activeGameId ?? requestedId) === todayId && getGameId(now) !== todayId) {
                    rolloverShown = true;
                    showNotice('A new daily movie is available!', 'Load Today', { forceRefreshToday: true });
                }
                const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
                const diff = tomorrow - now;

                if (diff <= 0) {
                    if (timerCountdownEl) timerCountdownEl.textContent = '00:00:00';
                    return;
                }

                const h = Math.floor(diff / (1000 * 60 * 60));
                const m = Math.floor((diff % (1000 * 60 * 60)) / (1000 * 60));
                const s = Math.floor((diff % (1000 * 60)) / 1000);

                if (timerCountdownEl) {
                    timerCountdownEl.textContent = [h, m, s].map(v => v.toString().padStart(2, '0')).join(':');
                }
            }

            updateTimer();
            timerIntervalId = setInterval(updateTimer, 1000);
        }

        function applyModeHeader(targetId) {
            if (targetId === todayId) {
                if (nextMovieTimer) nextMovieTimer.classList.remove('hidden');
                if (statsBar) statsBar.classList.remove('is-replay');
                startTimer();
            } else {
                stopTimer();
                if (nextMovieTimer) nextMovieTimer.classList.add('hidden');
                if (statsBar) statsBar.classList.add('is-replay');
            }
        }

        function resetRoundUI() {
            currentReviewIndex = 0;
            guessesMade = 0;
            guessHistory = [];
            isGameOver = false;
            hasWon = false;
            isRestoredResult = false;
            didRecordFirstResult = false;
            restoredGrid = null;
            isSubmittingGuess = false;
            selectedCatalogEntry = null;
            closeAutocomplete();
            if (guessInput) guessInput.value = '';
            if (reviewsContainer) reviewsContainer.textContent = '';
            if (endScreen) endScreen.classList.add('hidden');
            if (completedSummary) completedSummary.classList.add('hidden');
            if (guessArea) guessArea.classList.remove('hidden');
            if (moviePoster) {
                moviePoster.removeAttribute('src');
                moviePoster.classList.add('hidden');
            }
            if (movieTitleName) movieTitleName.textContent = '';
            if (movieTitleLink) movieTitleLink.removeAttribute('href');
            if (sharePreview) sharePreview.textContent = '';
            if (endStats) endStats.textContent = '';
            setShareButtonCopied(false);
        }

        function resetBoardState(targetId) {
            gameData = null;
            activeGameId = null;
            requestedId = targetId;
            targetEnrichedMeta = null;
            targetEnrichDone = false;
            targetEnrichPromise = null;
            rolloverShown = false;
            resetRoundUI();
            if (replayNotice) {
                replayNotice.classList.add('hidden');
                replayNotice.textContent = '';
            }
            setGameIdBadge(targetId);
            updateGuessesDisplay();
            applyModeHeader(targetId);
        }

        function startFreshReplay() {
            if (!gameData) return;
            roundGeneration++;
            resetRoundUI();
            initGame();
            if (typeof window.scrollTo === 'function') {
                window.scrollTo({ top: 0, behavior: 'smooth' });
            }
        }

        function loadFromSchedule(id, gen, { forceRefreshToday = false } = {}) {
            fetchMovieData({ forceRefresh: forceRefreshToday })
                .then(data => {
                    if (gen !== loadGeneration) return;
                    const entry = findMovieDataEntry(data, id, todayId);
                    if (entry) {
                        if (id !== todayId) setReplayNotice(entry);
                        initFromData(entry, gen);
                    } else {
                        loadFromHistory(id, gen, { forceRefresh: forceRefreshToday });
                    }
                })
                .catch(err => {
                    if (gen !== loadGeneration) return;
                    console.error('Schedule load failed:', err);
                    loadFromHistory(id, gen, { forceRefresh: forceRefreshToday });
                });
        }

        function loadFromHistory(id, gen, { forceRefresh = false } = {}) {
            setGameIdBadge(id);
            fetchHistoryData({ forceRefresh })
                .then(data => {
                    if (gen !== loadGeneration) return;
                    const games = (data && Array.isArray(data.games)) ? data.games : [];
                    const entry = games.find(g => g.id === id);
                    if (!entry) throw new Error(`Game #${id} not found.`);
                    if (id !== todayId) setReplayNotice(entry);
                    initFromData(entry, gen);
                })
                .catch(err => {
                    if (gen !== loadGeneration) return;
                    console.error('History fetch failed:', err);
                    showLoadError(`Game #${id} not found. Past games are added to the archive after they have been played.`);
                });
        }

        function startLoadingGame(id, { forceRefreshToday = false, scrollTop = false } = {}) {
            refreshTodayId();
            const gen = ++loadGeneration;
            roundGeneration++;
            resetBoardState(id);
            if (scrollTop && typeof window.scrollTo === 'function') {
                window.scrollTo({ top: 0, behavior: 'auto' });
            }

            if (!forceRefreshToday) {
                const cachedScheduleEntry = movieDataCache ? findMovieDataEntry(movieDataCache, id, todayId) : null;
                if (cachedScheduleEntry) {
                    if (id !== todayId) setReplayNotice(cachedScheduleEntry);
                    initFromData(cachedScheduleEntry, gen);
                    return;
                }
                if (id < todayId && historyDataCache && Array.isArray(historyDataCache.games)) {
                    const cachedHistoryEntry = historyDataCache.games.find(g => g.id === id);
                    if (cachedHistoryEntry) {
                        setReplayNotice(cachedHistoryEntry);
                        initFromData(cachedHistoryEntry, gen);
                        return;
                    }
                }
            }
            loadFromSchedule(id, gen, { forceRefreshToday });
        }

        function navigateToGame(targetId, { pushHistory = true, forceRefreshToday = false } = {}) {
            refreshTodayId();
            if (pushHistory && window.history && typeof window.history.pushState === 'function') {
                const targetUrl = targetId === todayId
                    ? window.location.pathname
                    : `${window.location.pathname}?id=${targetId}`;
                const currentUrl = `${window.location.pathname}${window.location.search}`;
                if (targetUrl !== currentUrl) {
                    window.history.pushState({ gameId: targetId }, '', targetUrl);
                }
            }
            startLoadingGame(targetId, { forceRefreshToday, scrollTop: true });
        }

        // Two-phase data lookup: movie_data.json first, then history.json.
        loadTitleCatalog();
        if (!initialRoute.hasValidIdParam) {
            applyModeHeader(null);
            showLoadError('Invalid game ID.');
        } else {
            startLoadingGame(requestedId);
        }

        function scrollToBottom(el) {
            if (!el) return;
            setTimeout(() => {
                el.scrollIntoView({ behavior: 'smooth', block: 'end' });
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

                const reviewNumber = currentReviewIndex + 1;
                const totalReviews = Math.max(reviewNumber, Math.min(gameData.reviews.length, MAX_GUESSES));

                const footerEl = document.createElement('div');
                footerEl.className = 'review-footer';

                const indexEl = document.createElement('span');
                indexEl.className = 'review-index';
                indexEl.textContent = `${reviewNumber} / ${totalReviews}`;
                indexEl.setAttribute('aria-label', `Review ${reviewNumber} of ${totalReviews}`);

                const authorEl = document.createElement('div');
                authorEl.className = 'review-author';
                authorEl.textContent = review.author;

                footerEl.appendChild(indexEl);
                footerEl.appendChild(authorEl);

                card.appendChild(textEl);
                card.appendChild(footerEl);
                reviewsContainer.appendChild(card);

                scrollToBottom(card);

                currentReviewIndex++;
            }
        }

        function ensureActiveGameTitleInCatalog() {
            // Only append when the broader catalog loaded so a 404 never leaks a 1-item spoiler list.
            if (!gameData || !gameData.title || catalogEntries.length === 0) return;
            const match = findTargetCatalogMatch();
            if (match && isCorrectGuess(match.title, gameData.title)) return;

            makeCatalogEntry(
                match ? null : (gameData.imdb_id || null),
                gameData.title,
                gameData.year,
                gameData.runtime,
                gameData.genres,
                gameData.directors,
                gameData.cast,
                catalogEntries,
                null
            );
            refreshDuplicateTitleFlags(catalogEntries);
        }

        function loadTitleCatalog() {
            catalogLoadPromise = fetch(TITLES_URL)
                .then(res => {
                    if (!res.ok) throw new Error(`HTTP ${res.status}`);
                    return res.json();
                })
                .then(data => {
                    const parsed = parseCatalogPayload(data);
                    catalogEntries = parsed.entries;
                    catalogShardCount = parsed.shardCount;
                    ensureActiveGameTitleInCatalog();
                    if (gameData) enrichTargetMovieMeta();
                    if (guessInput && document.activeElement === guessInput && guessInput.value.trim()) {
                        renderAutocomplete(searchCatalogEntries(catalogEntries, guessInput.value), guessInput.value);
                    }
                })
                .catch(err => {
                    console.warn('Title catalog unavailable; autocomplete disabled:', err);
                })
                .finally(() => {
                    catalogLoaded = true;
                });
            return catalogLoadPromise;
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
                autocompleteList.style.maxHeight = '';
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
            if (entry && entry.id && entry.directors === null && entry.cast === null && catalogShardCount > 0) {
                fetchMoviePeopleMeta(entry.id);
            }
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
            const fallbackQuery = yearStrip && yearStrip[1].trim() ? yearStrip[1].trim() : null;

            matches.forEach((entry, idx) => {
                const title = entry.title;
                const li = document.createElement('li');
                li.id = `autocomplete-option-${idx}`;
                li.className = 'autocomplete-item';
                li.setAttribute('role', 'option');
                li.setAttribute('aria-selected', 'false');

                const titleSpan = document.createElement('span');
                titleSpan.className = 'autocomplete-title';
                const range = findHighlightRange(title, rawQuery)
                    || (fallbackQuery ? findHighlightRange(title, fallbackQuery) : null);
                if (range) {
                    if (range.start > 0) titleSpan.appendChild(document.createTextNode(title.slice(0, range.start)));
                    const mark = document.createElement('span');
                    mark.className = 'autocomplete-match';
                    mark.textContent = title.slice(range.start, range.end);
                    titleSpan.appendChild(mark);
                    if (range.end < title.length) titleSpan.appendChild(document.createTextNode(title.slice(range.end)));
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

                li.addEventListener('mousedown', e => e.preventDefault());
                li.addEventListener('click', () => selectSuggestion(entry));
                autocompleteList.appendChild(li);
            });

            const inputRect = guessInput.getBoundingClientRect();
            const statsRect = statsBar ? statsBar.getBoundingClientRect() : null;
            const topBound = statsRect ? Math.max(8, statsRect.bottom + 6) : 8;
            const availAbove = Math.floor(inputRect.top - topBound - 6);
            autocompleteList.style.maxHeight = `${Math.max(120, Math.min(260, availAbove))}px`;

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

        function createNumericFeedbackPill(attrKey, attr, labelText, displayValue, higherText, lowerText) {
            const pill = createFeedbackPill(attrKey, attr.status, labelText);
            const valWrap = document.createElement('div');
            valWrap.className = 'feedback-value';
            const num = document.createElement('span');
            num.textContent = displayValue;
            valWrap.appendChild(num);
            if (attr.direction) {
                const dir = document.createElement('span');
                dir.className = 'feedback-dir';
                dir.textContent = attr.direction === 'higher' ? higherText : lowerText;
                valWrap.appendChild(dir);
            }
            pill.appendChild(valWrap);
            return pill;
        }

        function createChipsContainer(containerClass, items, chipClass, maxVisible = items.length) {
            const chips = document.createElement('div');
            chips.className = containerClass;
            const visible = items.slice(0, maxVisible);
            for (const item of visible) {
                const chip = document.createElement('span');
                chip.className = typeof item.className === 'string' ? item.className : chipClass;
                chip.textContent = item.name;
                chips.appendChild(chip);
            }
            const extra = items.length - visible.length;
            if (extra > 0) {
                const more = document.createElement('span');
                more.className = 'person-more';
                more.textContent = `+${extra}`;
                chips.appendChild(more);
            }
            return chips;
        }

        function createLoadingPill(attrKey, labelText) {
            const pill = createFeedbackPill(attrKey, 'loading', labelText);
            const val = document.createElement('div');
            val.className = 'feedback-value is-muted';
            val.textContent = 'Loading…';
            pill.appendChild(val);
            return pill;
        }

        function createFeedbackGrid(feedback, { peopleLoading = false } = {}) {
            const grid = document.createElement('div');
            grid.className = 'feedback-grid';

            if (feedback && feedback.year && feedback.year.status !== 'unknown') {
                grid.appendChild(createNumericFeedbackPill(
                    'year', feedback.year, 'Year', String(feedback.year.value), '↑ Newer', '↓ Older'
                ));
            }
            if (feedback && feedback.genres && feedback.genres.status !== 'unknown') {
                const pill = createFeedbackPill('genres', feedback.genres.status, 'Genres');
                const items = feedback.genres.items.map(item => ({
                    name: item.name,
                    className: `genre-chip is-${item.matched ? 'exact' : 'miss'}`
                }));
                pill.appendChild(createChipsContainer('genre-chips', items, 'genre-chip'));
                grid.appendChild(pill);
            }
            if (feedback && feedback.runtime && feedback.runtime.status !== 'unknown') {
                grid.appendChild(createNumericFeedbackPill(
                    'runtime', feedback.runtime, 'Runtime', `${feedback.runtime.value}m`, '↑ Longer', '↓ Shorter'
                ));
            }
            if (peopleLoading) {
                grid.appendChild(createLoadingPill('director', 'Director'));
                grid.appendChild(createLoadingPill('cast', 'Shared Cast'));
                return grid;
            }
            if (feedback && feedback.director && feedback.director.status !== 'unknown') {
                const pill = createFeedbackPill('director', feedback.director.status, 'Director');
                const items = feedback.director.items.map(item => ({
                    name: item.name,
                    className: `person-chip${item.matched ? ' is-exact' : ''}`
                }));
                pill.appendChild(createChipsContainer('person-chips', items, 'person-chip', 2));
                grid.appendChild(pill);
            }
            if (feedback && feedback.cast && feedback.cast.status !== 'unknown') {
                const pill = createFeedbackPill('cast', feedback.cast.status, 'Shared Cast');
                if (feedback.cast.shared.length > 0) {
                    const items = feedback.cast.shared.map(name => ({ name, className: 'person-chip is-exact' }));
                    pill.appendChild(createChipsContainer('person-chips', items, 'person-chip', 2));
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

        function populateGuessCard(guessCard, displayTitle, feedback, { peopleLoading = false } = {}) {
            guessCard.textContent = '';

            if ((feedback && feedback.hasAny) || peopleLoading) {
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
                guessCard.appendChild(createFeedbackGrid(feedback, { peopleLoading }));
            } else {
                guessCard.className = 'guess-card is-wrong';

                const statusIcon = document.createElement('span');
                statusIcon.className = 'guess-status';
                statusIcon.textContent = '❌';

                const guessText = document.createElement('span');
                guessText.textContent = displayTitle;

                guessCard.appendChild(statusIcon);
                guessCard.appendChild(guessText);
            }
        }

        function appendGuessCard(displayTitle, feedback, options) {
            const guessCard = document.createElement('div');
            populateGuessCard(guessCard, displayTitle, feedback, options);
            reviewsContainer.appendChild(guessCard);
            scrollToBottom(guessCard);
            return guessCard;
        }

        function updateGuessCardFeedback(guessCard, displayTitle, fullFeedback) {
            if (!guessCard) return;
            if (fullFeedback && fullFeedback.hasAny && guessCard.classList.contains('has-feedback')) {
                const oldGrid = guessCard.querySelector('.feedback-grid');
                const newGrid = createFeedbackGrid(fullFeedback);
                if (oldGrid) {
                    oldGrid.replaceWith(newGrid);
                    return;
                }
            }
            populateGuessCard(guessCard, displayTitle, fullFeedback);
        }

        function finishWrongTurn(displayTitle, feedback, options) {
            const historyEntry = {
                type: 'wrong',
                title: displayTitle,
                feedback: feedback || null
            };
            guessHistory.push(historyEntry);
            updateGuessesDisplay();
            const cardEl = appendGuessCard(displayTitle, feedback, options);

            if (guessesMade >= MAX_GUESSES) {
                endGame(false);
                return { cardEl, historyEntry };
            }
            if (currentReviewIndex < gameData.reviews.length) {
                revealNextReview();
            }
            return { cardEl, historyEntry };
        }

        async function handleGuess() {
            if (isGameOver || !gameData || isSubmittingGuess) return;

            const guessRound = roundGeneration;
            closeAutocomplete();
            const guess = guessInput.value.trim();
            if (!normalizeTitle(guess)) return;

            const pickedEntry = selectedCatalogEntry;
            guessInput.value = '';
            selectedCatalogEntry = null;

            isSubmittingGuess = true;
            updateActionControls();
            let displayTitle = guess;
            let feedback = null;
            let peopleLoading = false;
            let pendingHydration = null;
            try {
                if (!catalogLoaded && catalogLoadPromise) {
                    await catalogLoadPromise;
                    if (guessRound !== roundGeneration || isGameOver || !gameData) return;
                }

                const matchedEntry = resolveCatalogGuess(guess, catalogEntries, pickedEntry);
                const parsedInput = extractTrailingYear(guess);
                const hasExplicitDuplicatePick = Boolean(
                    pickedEntry && pickedEntry.hasDuplicateTitle &&
                    (guess === pickedEntry.title ||
                        (pickedEntry.year !== null && guess === `${pickedEntry.title} (${pickedEntry.year})`))
                );
                const explicitGuessYear = hasExplicitDuplicatePick ? pickedEntry.year : parsedInput.year;
                const targetYear = parseYear(gameData.year);

                const targetImdbId = typeof gameData.imdb_id === 'string' ? gameData.imdb_id.trim() : '';
                const sameImdbId = Boolean(targetImdbId && matchedEntry && matchedEntry.id === targetImdbId);

                guessesMade++;
                if (sameImdbId || isCorrectGuess(guess, gameData.title, { guessYear: explicitGuessYear, targetYear })) {
                    guessHistory.push({
                        type: 'correct',
                        title: matchedEntry ? matchedEntry.title : guess
                    });
                    updateGuessesDisplay();
                    endGame(true);
                    return;
                }

                displayTitle = matchedEntry
                    ? (matchedEntry.hasDuplicateTitle && matchedEntry.year !== null
                        ? `${matchedEntry.title} (${matchedEntry.year})`
                        : matchedEntry.title)
                    : guess;

                if (matchedEntry) {
                    const needsPeopleFetch = matchedEntry.directors === null
                        && matchedEntry.cast === null
                        && Boolean(matchedEntry.id && catalogShardCount > 0);
                    const cachedGuessPeople = needsPeopleFetch
                        ? getCachedMoviePeopleMeta(matchedEntry.id)
                        : {
                            ready: true,
                            people: { directors: matchedEntry.directors || [], cast: matchedEntry.cast || [] }
                        };
                    const peopleReady = targetEnrichDone && Boolean(targetEnrichedMeta) && cachedGuessPeople.ready;

                    if (peopleReady) {
                        const ppl = cachedGuessPeople.people || {};
                        feedback = compareMovieAttributes({
                            title: matchedEntry.title,
                            year: matchedEntry.year,
                            runtime: matchedEntry.runtime,
                            genres: matchedEntry.genres,
                            directors: ppl.directors || [],
                            cast: ppl.cast || []
                        }, targetEnrichedMeta);
                    } else {
                        peopleLoading = true;
                        feedback = compareMovieAttributes({
                            title: matchedEntry.title,
                            year: matchedEntry.year,
                            runtime: matchedEntry.runtime,
                            genres: matchedEntry.genres,
                            directors: [],
                            cast: []
                        }, targetEnrichedMeta || getBaseTargetMeta());
                        pendingHydration = { matchedEntry, needsPeopleFetch };
                    }
                }
            } finally {
                isSubmittingGuess = false;
                updateActionControls();
            }

            const { cardEl, historyEntry } = finishWrongTurn(
                displayTitle,
                feedback,
                { peopleLoading }
            );

            if (pendingHydration) {
                const { matchedEntry, needsPeopleFetch } = pendingHydration;
                Promise.all([
                    targetEnrichPromise || Promise.resolve(getBaseTargetMeta()),
                    needsPeopleFetch
                        ? fetchMoviePeopleMeta(matchedEntry.id)
                        : Promise.resolve({ directors: matchedEntry.directors || [], cast: matchedEntry.cast || [] })
                ]).then(([targetMeta, people]) => {
                    if (guessRound !== roundGeneration) return;
                    const fullFeedback = compareMovieAttributes({
                        title: matchedEntry.title,
                        year: matchedEntry.year,
                        runtime: matchedEntry.runtime,
                        genres: matchedEntry.genres,
                        directors: (people && people.directors) || [],
                        cast: (people && people.cast) || []
                    }, targetMeta);
                    historyEntry.feedback = fullFeedback;
                    updateGuessCardFeedback(cardEl, displayTitle, fullFeedback);
                    if (isGameOver) {
                        const updatedGrid = buildShareGrid(guessHistory);
                        if (sharePreview) {
                            sharePreview.textContent = updatedGrid;
                        }
                        if (didRecordFirstResult) {
                            savedResults = updateRecordedGrid(savedResults, activeGameId, updatedGrid);
                            writeSavedResults(savedResults);
                        }
                    }
                });
            }
        }

        function updateActionControls() {
            if (guessButton) {
                guessButton.disabled = isSubmittingGuess || isGameOver;
                guessButton.textContent = isSubmittingGuess ? 'Checking…' : 'Guess';
            }
        }

        function updateGuessesDisplay() {
            guessesRemainingEl.textContent = MAX_GUESSES - guessesMade;
            updateActionControls();
        }

        function endGame(won) {
            isGameOver = true;
            hasWon = won;
            isRestoredResult = false;
            restoredGrid = null;

            const grid = buildShareGrid(guessHistory);
            const recordOutcome = recordFirstResult(savedResults, activeGameId, {
                won,
                guesses: guessesMade,
                grid
            });
            didRecordFirstResult = recordOutcome.recorded;
            if (recordOutcome.recorded) {
                savedResults = recordOutcome.results;
                writeSavedResults(savedResults);
            }
            renderEndScreen({
                won,
                guesses: guessesMade,
                grid,
                showPlayAgain: false,
                scroll: true
            });
        }

        function generateShareText() {
            const score = hasWon ? guessesMade : 'X';
            const id = activeGameId ?? requestedId;
            const shareUrl = `${window.location.origin}${window.location.pathname}?id=${id}`;
            const grid = isRestoredResult ? (restoredGrid || '') : buildShareGrid(guessHistory);
            return grid
                ? `Letterguessd #${id}: ${score}/${MAX_GUESSES}\n${grid}\n${shareUrl}`
                : `Letterguessd #${id}: ${score}/${MAX_GUESSES}\n${shareUrl}`;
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
                renderAutocomplete(searchCatalogEntries(catalogEntries, guessInput.value), guessInput.value);
            }, 60);
        });

        guessInput.addEventListener('keydown', e => {
            const isOpen = autocompleteList && !autocompleteList.classList.contains('hidden') && currentMatches.length > 0;
            if (!isOpen) return;

            if (e.key === 'ArrowDown') {
                e.preventDefault();
                setActiveSuggestion(activeSuggestionIndex >= currentMatches.length - 1 ? 0 : activeSuggestionIndex + 1);
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                setActiveSuggestion(activeSuggestionIndex <= 0 ? currentMatches.length - 1 : activeSuggestionIndex - 1);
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
            handleGuess();
        });

        function showShareToast(message, { isError = false } = {}) {
            if (!shareToast) return;
            if (shareToastTimer) {
                clearTimeout(shareToastTimer);
                shareToastTimer = null;
            }
            if (shareToastHideTimer) {
                clearTimeout(shareToastHideTimer);
                shareToastHideTimer = null;
            }
            shareToast.textContent = message;
            shareToast.classList.toggle('is-error', Boolean(isError));
            shareToast.classList.remove('is-leaving', 'hidden');
            shareToast.style.animation = 'none';
            void shareToast.offsetWidth;
            shareToast.style.animation = '';
            shareToastTimer = setTimeout(() => {
                shareToast.classList.add('is-leaving');
                shareToastTimer = null;
                shareToastHideTimer = setTimeout(() => {
                    shareToast.classList.add('hidden');
                    shareToast.classList.remove('is-leaving');
                    shareToastHideTimer = null;
                }, 180);
            }, 2300);
        }

        function setShareButtonCopied(copied) {
            if (!shareButton) return;
            if (shareButtonTimer) {
                clearTimeout(shareButtonTimer);
                shareButtonTimer = null;
            }
            if (copied) {
                shareButton.classList.add('is-copied');
                if (shareButtonLabel) shareButtonLabel.textContent = 'Copied!';
                shareButtonTimer = setTimeout(() => {
                    shareButton.classList.remove('is-copied');
                    if (shareButtonLabel) shareButtonLabel.textContent = 'Copy Result';
                    shareButtonTimer = null;
                }, 2500);
            } else {
                shareButton.classList.remove('is-copied');
                if (shareButtonLabel) shareButtonLabel.textContent = 'Copy Result';
            }
        }

        function copyWithExecCommand(text) {
            try {
                const ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.top = '-9999px';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.select();
                const ok = typeof document.execCommand === 'function' && document.execCommand('copy');
                document.body.removeChild(ta);
                return Boolean(ok);
            } catch (err) {
                console.warn('Fallback copy failed:', err);
                return false;
            }
        }

        shareButton.addEventListener('click', async () => {
            const text = generateShareText();
            const isMobile = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);

            if (isMobile && navigator.share) {
                try {
                    await navigator.share({ text });
                    return;
                } catch (err) {
                    if (err && err.name === 'AbortError') return;
                }
            }

            let copied = false;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                try {
                    await navigator.clipboard.writeText(text);
                    copied = true;
                } catch (err) {
                    console.warn('Clipboard copy failed:', err);
                }
            }
            if (!copied) {
                copied = copyWithExecCommand(text);
            }
            setShareButtonCopied(copied);
            showShareToast(
                copied ? 'Copied to clipboard!' : 'Could not copy automatically.',
                { isError: !copied },
            );
        });

        const closeHelp = () => {
            if (helpModal) helpModal.classList.add('hidden');
        };
        const closeArchiveModal = () => {
            if (archiveModal) archiveModal.classList.add('hidden');
        };
        const closeConfirmModal = () => {
            pendingSwitchAction = null;
            if (confirmModal) confirmModal.classList.add('hidden');
        };

        function getMonthBounds() {
            const todayDate = getDateForGameId(todayId);
            return {
                min: { year: launchDate.year, month: launchDate.month },
                max: { year: todayDate.year, month: todayDate.month }
            };
        }

        function getAvailableArchiveGames() {
            const extras = [];
            if (resolvedTodayEntry) {
                extras.push(resolvedTodayEntry);
            } else if (movieDataCache) {
                const todayEntry = findMovieDataEntry(movieDataCache, todayId, todayId);
                if (todayEntry) extras.push(todayEntry);
            }
            return collectAvailableArchiveGames(movieDataCache, historyDataCache, todayId, extras);
        }

        function updateCalendarHeader() {
            const bounds = getMonthBounds();
            const clamped = clampCalendarMonth(calendarYear, calendarMonth, bounds.min, bounds.max);
            calendarYear = clamped.year;
            calendarMonth = clamped.month;

            if (calendarMonthLabel) {
                const labelDate = new Date(Date.UTC(calendarYear, calendarMonth, 1));
                calendarMonthLabel.textContent = labelDate.toLocaleDateString('en-US', {
                    month: 'long',
                    year: 'numeric',
                    timeZone: 'UTC'
                });
            }
            const curTotal = (calendarYear * 12) + calendarMonth;
            const minTotal = (bounds.min.year * 12) + bounds.min.month;
            const maxTotal = (bounds.max.year * 12) + bounds.max.month;
            if (calendarPrevMonth) calendarPrevMonth.disabled = curTotal <= minTotal;
            if (calendarNextMonth) calendarNextMonth.disabled = curTotal >= maxTotal;
        }

        function showCalendarStatus(message, { showRetry = false } = {}) {
            if (calendarGrid) calendarGrid.classList.add('hidden');
            if (!calendarStatus) return;
            calendarStatus.textContent = '';

            const p = document.createElement('p');
            p.textContent = message;
            calendarStatus.appendChild(p);

            if (showRetry) {
                const retryBtn = document.createElement('button');
                retryBtn.type = 'button';
                retryBtn.className = 'calendar-retry-btn';
                retryBtn.textContent = 'Retry';
                retryBtn.addEventListener('click', () => loadArchiveAndRender({ forceRefresh: true }));
                calendarStatus.appendChild(retryBtn);
            }
            calendarStatus.classList.remove('hidden');
        }

        function renderCalendar() {
            savedResults = readSavedResults();
            updateCalendarHeader();
            if (!calendarGrid) return;
            if (calendarStatus) calendarStatus.classList.add('hidden');
            calendarGrid.classList.remove('hidden');
            calendarGrid.textContent = '';

            const availableGames = getAvailableArchiveGames();
            const model = buildCalendarMonth(calendarYear, calendarMonth, {
                todayId,
                activeGameId,
                availableIds: availableGames,
                resultsMap: savedResults
            });

            for (let i = 0; i < model.leadingBlanks; i++) {
                const blank = document.createElement('div');
                blank.className = 'calendar-day-blank';
                blank.setAttribute('aria-hidden', 'true');
                calendarGrid.appendChild(blank);
            }

            for (const day of model.days) {
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'calendar-day';
                btn.textContent = String(day.day);
                btn.setAttribute('data-game-id', String(day.id));
                btn.setAttribute('data-date', day.iso);

                if (day.isToday) btn.classList.add('is-today');
                if (day.isActive) btn.classList.add('is-active');

                const dateLabel = formatShortDateFromISO(day.iso);
                if (day.isAvailable) {
                    let statusLabel = 'Unplayed';
                    if (day.status === 'won') {
                        btn.classList.add('is-won');
                        statusLabel = `Won in ${day.result.guesses}/${MAX_GUESSES}`;
                    } else if (day.status === 'lost') {
                        btn.classList.add('is-lost');
                        statusLabel = `Lost (X/${MAX_GUESSES})`;
                    }
                    const tooltip = `${dateLabel} · Game #${day.id} · ${statusLabel}`;
                    btn.title = tooltip;
                    btn.setAttribute('aria-label', tooltip);
                    btn.addEventListener('click', () => requestGameSwitch(day.id));
                } else {
                    btn.disabled = true;
                    btn.classList.add('is-unavailable');
                    const tooltip = day.id >= FIRST_GAME_ID
                        ? `${dateLabel} · Game #${day.id} · Unavailable`
                        : `${dateLabel} · Unavailable`;
                    btn.title = tooltip;
                    btn.setAttribute('aria-label', tooltip);
                }

                calendarGrid.appendChild(btn);
            }

            if (calendarPlayedCount) {
                const played = countPlayedAvailable(availableGames, savedResults);
                calendarPlayedCount.textContent = `${played} / ${availableGames.size} played`;
            }
        }

        function loadArchiveAndRender({ forceRefresh = false } = {}) {
            const reqGen = ++archiveLoadGeneration;
            updateCalendarHeader();
            if (!forceRefresh && historyDataCache) {
                renderCalendar();
                return;
            }
            if (calendarPlayedCount) calendarPlayedCount.textContent = '';
            showCalendarStatus('Loading previous games…');
            Promise.all([
                fetchMovieData().catch(() => null),
                fetchHistoryData({ forceRefresh })
            ])
                .then(() => {
                    if (reqGen === archiveLoadGeneration && archiveModal && !archiveModal.classList.contains('hidden')) {
                        renderCalendar();
                    }
                })
                .catch(err => {
                    console.error('Archive load failed:', err);
                    if (reqGen === archiveLoadGeneration && archiveModal && !archiveModal.classList.contains('hidden')) {
                        showCalendarStatus('Could not load previous games.', { showRetry: true });
                    }
                });
        }

        function stepCalendarMonth(delta) {
            calendarMonth += delta;
            while (calendarMonth < 0) {
                calendarMonth += 12;
                calendarYear--;
            }
            while (calendarMonth > 11) {
                calendarMonth -= 12;
                calendarYear++;
            }
            if (historyDataCache) {
                renderCalendar();
            } else {
                updateCalendarHeader();
            }
        }

        function openArchiveModal() {
            refreshTodayId();
            const anchorId = Number.isInteger(activeGameId) ? activeGameId : todayId;
            const anchorDate = getDateForGameId(anchorId);
            const bounds = getMonthBounds();
            const clamped = clampCalendarMonth(anchorDate.year, anchorDate.month, bounds.min, bounds.max);
            calendarYear = clamped.year;
            calendarMonth = clamped.month;
            if (archiveModal) archiveModal.classList.remove('hidden');
            loadArchiveAndRender();
        }

        function requestGameSwitch(targetId, options = {}) {
            refreshTodayId();
            if (targetId === activeGameId && !options.forceRefreshToday) {
                closeArchiveModal();
                return;
            }
            if (!isGameOver && guessesMade > 0 && confirmModal && confirmModalMessage) {
                const guessWord = guessesMade === 1 ? 'guess' : 'guesses';
                const label = Number.isInteger(activeGameId) ? `Game #${activeGameId}` : 'this game';
                confirmModalMessage.textContent = `Your ${guessesMade} ${guessWord} on ${label} won't be saved.`;
                pendingSwitchAction = () => navigateToGame(targetId, options);
                confirmModal.classList.remove('hidden');
                return;
            }
            closeArchiveModal();
            navigateToGame(targetId, options);
        }

        if (helpButton && helpModal) {
            helpButton.addEventListener('click', () => helpModal.classList.remove('hidden'));
        }
        if (closeHelpBtn) closeHelpBtn.addEventListener('click', closeHelp);
        if (closeModalX) closeModalX.addEventListener('click', closeHelp);

        if (archiveButton) archiveButton.addEventListener('click', openArchiveModal);
        if (endArchiveButton) endArchiveButton.addEventListener('click', openArchiveModal);
        if (summaryArchiveButton) summaryArchiveButton.addEventListener('click', openArchiveModal);
        if (closeArchiveBtn) closeArchiveBtn.addEventListener('click', closeArchiveModal);

        if (calendarPrevMonth) {
            calendarPrevMonth.addEventListener('click', () => stepCalendarMonth(-1));
        }
        if (calendarNextMonth) {
            calendarNextMonth.addEventListener('click', () => stepCalendarMonth(1));
        }

        if (endTodayButton) {
            endTodayButton.addEventListener('click', () => requestGameSwitch(refreshTodayId()));
        }
        if (summaryTodayButton) {
            summaryTodayButton.addEventListener('click', () => requestGameSwitch(refreshTodayId()));
        }
        if (summaryPlayAgainButton) {
            summaryPlayAgainButton.addEventListener('click', startFreshReplay);
        }
        if (playAgainButton) {
            playAgainButton.addEventListener('click', startFreshReplay);
        }
        if (summaryShowResultButton) {
            summaryShowResultButton.addEventListener('click', () => {
                const saved = savedResults[String(activeGameId)];
                if (saved) showRestoredEndScreen(saved, { scroll: true });
            });
        }

        if (confirmCancelBtn) confirmCancelBtn.addEventListener('click', closeConfirmModal);
        if (confirmSwitchBtn) {
            confirmSwitchBtn.addEventListener('click', () => {
                const action = pendingSwitchAction;
                closeConfirmModal();
                closeArchiveModal();
                if (typeof action === 'function') action();
            });
        }

        window.addEventListener('click', e => {
            if (e.target === confirmModal) closeConfirmModal();
            else if (e.target === archiveModal) closeArchiveModal();
            else if (e.target === helpModal) closeHelp();
        });
        document.addEventListener('keydown', e => {
            if (e.key !== 'Escape') return;
            if (confirmModal && !confirmModal.classList.contains('hidden')) {
                closeConfirmModal();
            } else if (archiveModal && !archiveModal.classList.contains('hidden')) {
                closeArchiveModal();
            } else if (helpModal && !helpModal.classList.contains('hidden')) {
                closeHelp();
            }
        });

        window.addEventListener('popstate', () => {
            closeConfirmModal();
            closeArchiveModal();
            closeHelp();
            refreshTodayId();
            const route = parseGameIdFromSearch(window.location.search, todayId);
            if (!route.hasValidIdParam) {
                loadGeneration++;
                roundGeneration++;
                resetBoardState(null);
                applyModeHeader(null);
                showLoadError('Invalid game ID.');
            } else {
                startLoadingGame(route.requestedId, { scrollTop: true });
            }
        });
    }

    if (exported) {
        Object.assign(exported, {
            EPOCH,
            MS_PER_DAY,
            STORAGE_KEY,
            FIRST_GAME_ID,
            MAX_GUESSES,
            MAX_SUGGESTIONS,
            DEFAULT_SHARD_COUNT,
            SHARE_GRID_HEADER,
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
            buildShareGrid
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

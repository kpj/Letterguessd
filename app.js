(function (exported) {
    const MAX_GUESSES = 10;
    const MAX_SUGGESTIONS = 8;

    // Game ID system — epoch = 2026-04-10, so ID 1 = April 11 2026
    const EPOCH = new Date(Date.UTC(2026, 3, 10)); // month is 0-indexed
    const MS_PER_DAY = 24 * 60 * 60 * 1000;

    function getGameId(forDate) {
        const d = Date.UTC(forDate.getFullYear(), forDate.getMonth(), forDate.getDate());
        return Math.floor((d - EPOCH) / MS_PER_DAY);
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

    function isCorrectGuess(guess, target) {
        const g = normalizeTitle(guess);
        const t = normalizeTitle(target);
        if (!g || !t) return false;

        const gNoArt = stripLeadingArticle(g);
        const tNoArt = stripLeadingArticle(t);
        if (g === t || (gNoArt && gNoArt === tNoArt)) return true;

        if (extractSequelTokens(g) !== extractSequelTokens(t)) return false;

        return isFuzzyMatch(g, t) || (gNoArt !== g || tNoArt !== t ? isFuzzyMatch(gNoArt, tNoArt) : false);
    }

    function appendCatalogTitle(entries, normSet, title) {
        if (!title || typeof title !== 'string') return;
        const cleaned = title.trim();
        const norm = normalizeTitle(cleaned);
        if (!norm || normSet.has(norm)) return;
        normSet.add(norm);
        entries.push({
            title: cleaned,
            norm: norm,
            normNoArticle: stripLeadingArticle(norm)
        });
    }

    function buildCatalogEntries(titles) {
        const entries = [];
        const normSet = new Set();
        for (let i = 0; i < titles.length; i++) {
            appendCatalogTitle(entries, normSet, titles[i]);
        }
        return { entries, normSet };
    }

    function searchCatalog(entries, rawQuery, maxResults = MAX_SUGGESTIONS) {
        const q = normalizeTitle(rawQuery);
        if (!q || !entries || entries.length === 0) return [];

        const exact = [];
        const prefix = [];
        const wordStart = [];
        const substring = [];
        const spaceQuery = ' ' + q;

        for (let i = 0; i < entries.length; i++) {
            const entry = entries[i];
            if (entry.norm === q || entry.normNoArticle === q) {
                if (exact.length < maxResults) exact.push(entry.title);
                if (exact.length >= maxResults) break;
            } else if (entry.norm.startsWith(q) || entry.normNoArticle.startsWith(q)) {
                if (prefix.length < maxResults) prefix.push(entry.title);
            } else if (entry.norm.includes(spaceQuery)) {
                if (wordStart.length < maxResults) wordStart.push(entry.title);
            } else if (entry.norm.includes(q)) {
                if (substring.length < maxResults) substring.push(entry.title);
            }
        }

        return [...exact, ...prefix, ...wordStart, ...substring].slice(0, maxResults);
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
    let guessHistory = [];     // 'correct', 'wrong', 'skip'
    let isGameOver = false;
    let hasWon = false;
    let hintRevealed = false;
    let activeGameId = null;   // the game ID currently being played

    // Autocomplete catalog state
    let catalogEntries = [];
    let catalogNormSet = new Set();
    let currentMatches = [];
    let activeSuggestionIndex = -1;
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

    function initFromData(entry) {
        gameData = entry;
        activeGameId = entry.id ?? requestedId;
        setGameIdBadge(activeGameId);
        ensureActiveGameTitleInCatalog();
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

    function addCatalogTitle(title) {
        appendCatalogTitle(catalogEntries, catalogNormSet, title);
    }

    function ensureActiveGameTitleInCatalog() {
        // Only append when the broader catalog loaded so a 404 never leaks a 1-item spoiler list.
        if (gameData && gameData.title && catalogEntries.length > 0) {
            addCatalogTitle(gameData.title);
        }
    }

    function loadTitleCatalog() {
        fetch(TITLES_URL)
            .then(res => {
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                return res.json();
            })
            .then(data => {
                const titles = Array.isArray(data) ? data : (data && Array.isArray(data.titles) ? data.titles : []);
                const built = buildCatalogEntries(titles);
                catalogEntries = built.entries;
                catalogNormSet = built.normSet;
                ensureActiveGameTitleInCatalog();
                if (guessInput && document.activeElement === guessInput && guessInput.value.trim()) {
                    renderAutocomplete(searchMovieTitles(guessInput.value), guessInput.value);
                }
            })
            .catch(err => {
                console.warn('Title catalog unavailable; autocomplete disabled:', err);
            });
    }

    function searchMovieTitles(rawQuery, maxResults = MAX_SUGGESTIONS) {
        return searchCatalog(catalogEntries, rawQuery, maxResults);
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

    function selectSuggestion(title) {
        guessInput.value = title;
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

        matches.forEach((title, idx) => {
            const li = document.createElement('li');
            li.id = `autocomplete-option-${idx}`;
            li.className = 'autocomplete-item';
            li.setAttribute('role', 'option');
            li.setAttribute('aria-selected', 'false');

            const range = findHighlightRange(title, rawQuery);
            if (range) {
                if (range.start > 0) {
                    li.appendChild(document.createTextNode(title.slice(0, range.start)));
                }
                const mark = document.createElement('span');
                mark.className = 'autocomplete-match';
                mark.textContent = title.slice(range.start, range.end);
                li.appendChild(mark);
                if (range.end < title.length) {
                    li.appendChild(document.createTextNode(title.slice(range.end)));
                }
            } else {
                li.appendChild(document.createTextNode(title));
            }

            li.addEventListener('mousedown', e => {
                // Keep focus on the input when clicking a suggestion
                e.preventDefault();
            });
            li.addEventListener('click', () => {
                selectSuggestion(title);
            });

            autocompleteList.appendChild(li);
        });

        autocompleteList.classList.remove('hidden');
        guessInput.setAttribute('aria-expanded', 'true');
        guessInput.removeAttribute('aria-activedescendant');
    }

    function handleGuess(isSkip = false) {
        if (isGameOver || !gameData) return;
        if (isSkip && (guessesMade >= MAX_GUESSES - 1 || currentReviewIndex >= gameData.reviews.length)) return;

        closeAutocomplete();
        const guess = guessInput.value.trim();
        if (!isSkip && !normalizeTitle(guess)) return; // ignore empty or punctuation-only submit

        guessesMade++;
        guessInput.value = '';

        const correct = !isSkip && isCorrectGuess(guess, gameData.title);

        guessHistory.push({
            type: correct ? 'correct' : isSkip ? 'skip' : 'wrong',
            title: isSkip ? 'Skipped' : guess
        });
        updateGuessesDisplay();

        if (correct) {
            endGame(true);
            return;
        }

        // Add a guess card to the board (if not correct)
        const guessCard = document.createElement('div');
        guessCard.className = `guess-card is-${isSkip ? 'skip' : 'wrong'}`;

        const statusIcon = document.createElement('span');
        statusIcon.className = 'guess-status';
        statusIcon.textContent = isSkip ? '⏭️' : '❌';

        const guessText = document.createElement('span');
        guessText.textContent = isSkip ? 'Skipped' : guess;

        guessCard.appendChild(statusIcon);
        guessCard.appendChild(guessText);
        reviewsContainer.appendChild(guessCard);

        scrollToBottom(guessCard);

        if (guessesMade >= MAX_GUESSES) {
            endGame(false);
            return;
        }

        if (currentReviewIndex < gameData.reviews.length) {
            revealNextReview();
        }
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

        // Render the emoji grid inline in the end screen
        sharePreview.textContent = buildSquares(guessHistory, MAX_GUESSES);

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
        return `Letterguessd #${id}: ${score}/${MAX_GUESSES}\n${buildSquares(guessHistory, MAX_GUESSES)}\n${shareUrl}`;
    }

    guessInput.addEventListener('input', () => {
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
            renderAutocomplete(searchMovieTitles(guessInput.value), guessInput.value);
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

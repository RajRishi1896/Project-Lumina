/* ── Shared Lumina Dashboard JS ────────────────────────────────────────── */

/* ── Helpers ─────────────────────────────────────────────────────────────── */

/**
 * Escape HTML special characters in a string to prevent XSS.
 * Handles &, ", ', <, >, and backtick.
 * @param {*} str - Value to escape (converted to string)
 * @returns {string} Escaped string safe for innerHTML
 */
function esc(str) {
    return String(str).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/'/g,'&#39;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/`/g,'&#96;');
}

/* ── Resource types: shared metadata, badges, icon dropdown ─────────────── */

/**
 * Canonical learning-resource types shared by the content manager and the
 * course resource picker. `value` is the stored type string, `tint` selects
 * the icon-chip palette in lumina.css, `badge` the table badge class, and
 * `labelKey` the translated option label (existing content.upload_option_*
 * keys: no new strings needed).
 */
const RESOURCE_TYPE_META = [
    { value: 'textbook', tint: 'textbook', badge: 'type-textbook', labelKey: 'content.upload_option_textbook', icon: 'book' },
    { value: 'khan', tint: 'videos', badge: 'type-videos', labelKey: 'content.upload_option_video', icon: 'play' },
    { value: 'pyq', tint: 'pyq', badge: 'type-pyq', labelKey: 'content.upload_option_pyq', icon: 'file' },
    { value: 'kiwix', tint: 'kiwix', badge: 'type-kiwix', labelKey: 'content.upload_option_zim', icon: 'archive' },
    { value: 'notes', tint: 'notes', badge: 'type-notes', labelKey: 'content.upload_option_notes', icon: 'note' },
    { value: 'quiz', tint: 'quiz', badge: 'type-quiz', labelKey: 'content.upload_option_quiz', icon: 'quiz' }
];

/**
 * Small stroke icon for a resource type (14px, currentColor, no text).
 * @param {string} name - Icon name from RESOURCE_TYPE_META
 * @returns {string} Inline SVG string
 */
function resourceTypeIcon(name) {
    const open = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">';
    switch (name) {
        case 'book':
            return open + '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>';
        case 'play':
            return open + '<circle cx="12" cy="12" r="10"/><polygon points="10 8 16 12 10 16 10 8"/></svg>';
        case 'file':
            return open + '<path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg>';
        case 'archive':
            return open + '<rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></svg>';
        case 'note':
            return open + '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>';
        case 'quiz':
            return open + '<circle cx="12" cy="12" r="10"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>';
        default:
            return open + '<circle cx="12" cy="12" r="10"/></svg>';
    }
}

/**
 * Map any stored/legacy type string onto a canonical RESOURCE_TYPE_META value.
 * @param {*} raw - Stored type (e.g. 'video', 'pastPaper', 'document')
 * @returns {string} Canonical value ('khan', 'pyq', 'textbook', ...)
 */
function normalizeResourceType(raw) {
    const v = (raw === null || raw === undefined) ? '' : String(raw).toLowerCase();
    if (v === 'video' || v === 'videos' || v === 'khan') return 'khan';
    if (v === 'pastpaper' || v === 'past_paper') return 'pyq';
    if (v === 'document' || v === 'image' || v === 'archive') return 'textbook';
    return v;
}

/**
 * Find the metadata row for a stored type string.
 * @param {*} raw - Stored type string
 * @returns {Object|null} Meta row or null when unknown
 */
function resourceTypeMeta(raw) {
    const v = normalizeResourceType(raw);
    for (let i = 0; i < RESOURCE_TYPE_META.length; i++) {
        if (RESOURCE_TYPE_META[i].value === v) return RESOURCE_TYPE_META[i];
    }
    return null;
}

/**
 * Render a coloured type badge (icon + uppercase translated label).
 * @param {*} raw - Stored type string
 * @returns {string} HTML span string
 */
function typeBadgeHtml(raw) {
    const m = resourceTypeMeta(raw);
    if (!m) {
        const fallback = raw === null || raw === undefined ? '' : String(raw).toUpperCase();
        return '<span class="type-badge type-default">' + esc(fallback) + '</span>';
    }
    return '<span class="type-badge ' + m.badge + '">' + resourceTypeIcon(m.icon) +
        '<span>' + esc(__(m.labelKey)) + '</span></span>';
}

/** Registry of icon-dropdown instances by hidden-input id. */
const _iconDropdowns = {};

/** Whether the shared click-outside closer is bound. */
let _tdropDocBound = false;

/** Chevron shown at the end of every dropdown trigger. */
const TDROP_CHEV = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>';

/**
 * Render one dropdown trigger (icon chip + translated label + chevron).
 * @param {Object} inst - Dropdown instance from _iconDropdowns
 */
function renderTdropTrigger(inst) {
    const m = resourceTypeMeta(inst.input.value) || inst.metas[0];
    inst.trigger.innerHTML =
        '<span class="tdrop-ico tint-' + m.tint + '">' + resourceTypeIcon(m.icon) + '</span>' +
        '<span class="tdrop-label">' + esc(__(m.labelKey)) + '</span>' +
        '<span class="tdrop-chev">' + TDROP_CHEV + '</span>';
}

/**
 * Refresh one dropdown's trigger, option labels, and selected states.
 * Never touches the hidden input value.
 * @param {Object} inst - Dropdown instance from _iconDropdowns
 */
function renderTdropOptions(inst) {
    const current = normalizeResourceType(inst.input.value);
    const btns = inst.list.querySelectorAll('.tdrop-option');
    for (let i = 0; i < btns.length; i++) {
        const btn = btns[i];
        const m = resourceTypeMeta(btn.getAttribute('data-value'));
        if (!m) continue;
        btn.innerHTML =
            '<span class="tdrop-ico tint-' + m.tint + '">' + resourceTypeIcon(m.icon) + '</span>' +
            '<span class="tdrop-label">' + esc(__(m.labelKey)) + '</span>';
        const selected = normalizeResourceType(btn.getAttribute('data-value')) === current;
        btn.setAttribute('aria-selected', selected ? 'true' : 'false');
        const li = btn.parentElement;
        if (li) li.setAttribute('aria-selected', selected ? 'true' : 'false');
    }
}

/**
 * Open or close one dropdown.
 * @param {Object} inst - Dropdown instance from _iconDropdowns
 * @param {boolean} open - True to open, false to close
 */
function setTdropOpen(inst, open) {
    if (open) {
        for (const id in _iconDropdowns) {
            if (_iconDropdowns[id] !== inst) setTdropOpen(_iconDropdowns[id], false);
        }
        inst.wrap.classList.add('open');
        inst.list.classList.remove('hidden');
        inst.trigger.setAttribute('aria-expanded', 'true');
    } else {
        inst.wrap.classList.remove('open');
        inst.list.classList.add('hidden');
        inst.trigger.setAttribute('aria-expanded', 'false');
    }
}

/**
 * Focus the option at an offset from the focused one (arrow-key navigation).
 * @param {Object} inst - Dropdown instance from _iconDropdowns
 * @param {number} dir - +1 (down) or -1 (up)
 */
function tdropMoveFocus(inst, dir) {
    const btns = inst.list.querySelectorAll('.tdrop-option');
    if (btns.length === 0) return;
    let idx = -1;
    for (let i = 0; i < btns.length; i++) {
        if (btns[i] === document.activeElement) { idx = i; break; }
    }
    const next = idx === -1 ? (dir > 0 ? 0 : btns.length - 1) : (idx + dir + btns.length) % btns.length;
    btns[next].focus();
}

/**
 * Choose a value: update the hidden input, refresh the UI, close, refocus
 * the trigger, and fire a bubbling change event so existing page listeners
 * (e.g. the upload form's type toggle) keep working.
 * @param {string} inputId - Hidden input id
 * @param {string} value - Canonical type value
 */
function selectIconOption(inputId, value) {
    const inst = _iconDropdowns[inputId];
    if (!inst) return;
    inst.input.value = value;
    renderTdropTrigger(inst);
    renderTdropOptions(inst);
    setTdropOpen(inst, false);
    inst.trigger.focus();
    inst.input.dispatchEvent(new Event('change', { bubbles: true }));
}

/**
 * Turn a hidden input into an icon dropdown (trigger button + listbox).
 * Labels render via __() on every sync, so language switches only need
 * refreshIconDropdowns(). Safe to call twice (second call is a no-op).
 * Keyboard: arrows move between options, Escape closes and refocuses the
 * trigger, Tab closes. The trigger is a real button (44px+, focusable).
 * @param {string} inputId - Id of the hidden input holding the value
 * @param {Array<string>} values - Canonical type values in display order
 */
function initIconDropdown(inputId, values) {
    const input = document.getElementById(inputId);
    if (!input || input.dataset.tdropInit || typeof values === 'undefined') return;
    const metas = [];
    for (let i = 0; i < values.length; i++) {
        const m = resourceTypeMeta(values[i]);
        if (m && metas.indexOf(m) === -1) metas.push(m);
    }
    if (metas.length === 0) return;
    input.dataset.tdropInit = '1';
    const start = resourceTypeMeta(input.value);
    input.value = start ? start.value : metas[0].value;

    const wrap = document.createElement('div');
    wrap.className = 'tdrop';
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'tdrop-trigger';
    trigger.id = inputId + '-trigger';
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    const lab = document.querySelector('label[for="' + inputId + '-trigger"]');
    if (lab && lab.textContent.trim()) trigger.setAttribute('aria-label', lab.textContent.trim());
    const list = document.createElement('ul');
    list.className = 'tdrop-list hidden';
    list.setAttribute('role', 'listbox');
    list.id = inputId + '-listbox';
    trigger.setAttribute('aria-controls', list.id);
    for (let i = 0; i < metas.length; i++) {
        const m = metas[i];
        const li = document.createElement('li');
        li.setAttribute('role', 'option');
        li.dataset.value = m.value;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'tdrop-option';
        btn.tabIndex = -1;
        btn.setAttribute('data-value', m.value);
        btn.setAttribute('aria-selected', 'false');
        btn.addEventListener('click', function() { selectIconOption(inputId, m.value); });
        li.appendChild(btn);
        list.appendChild(li);
    }
    const inst = { input: input, metas: metas, wrap: wrap, trigger: trigger, list: list };
    _iconDropdowns[inputId] = inst;
    renderTdropTrigger(inst);
    renderTdropOptions(inst);

    trigger.addEventListener('click', function() {
        setTdropOpen(inst, !wrap.classList.contains('open'));
    });
    trigger.addEventListener('keydown', function(e) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            setTdropOpen(inst, true);
            tdropMoveFocus(inst, e.key === 'ArrowDown' ? 1 : -1);
        } else if (e.key === 'Tab') {
            setTdropOpen(inst, false);
        } else if (e.key === 'Escape' && wrap.classList.contains('open')) {
            // Swallow so page-level Escape handlers (modal close) don't fire.
            e.preventDefault();
            e.stopPropagation();
            setTdropOpen(inst, false);
        }
    });
    list.addEventListener('keydown', function(e) {
        if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
            e.preventDefault();
            tdropMoveFocus(inst, e.key === 'ArrowDown' ? 1 : -1);
        } else if (e.key === 'Home') {
            e.preventDefault();
            const btns = list.querySelectorAll('.tdrop-option');
            if (btns.length > 0) btns[0].focus();
        } else if (e.key === 'End') {
            e.preventDefault();
            const btns = list.querySelectorAll('.tdrop-option');
            if (btns.length > 0) btns[btns.length - 1].focus();
        } else if (e.key === 'Escape') {
            e.preventDefault();
            e.stopPropagation();
            setTdropOpen(inst, false);
            trigger.focus();
        } else if (e.key === 'Tab') {
            setTdropOpen(inst, false);
        }
    });
    if (input.parentElement) input.parentElement.insertBefore(wrap, input.nextSibling);
    wrap.appendChild(trigger);
    wrap.appendChild(list);

    if (!_tdropDocBound) {
        _tdropDocBound = true;
        document.addEventListener('click', function(e) {
            for (const id in _iconDropdowns) {
                const other = _iconDropdowns[id];
                if (!other.wrap.contains(e.target)) setTdropOpen(other, false);
            }
        });
        document.addEventListener('languageChanged', function() { refreshIconDropdowns(); });
    }
}

/**
 * Re-render one icon dropdown from its hidden input value. Call after
 * programmatic value changes (modals set .value directly, which fires no
 * events). Never fires change itself.
 * @param {string} inputId - Hidden input id
 */
function syncIconDropdown(inputId) {
    const inst = _iconDropdowns[inputId];
    if (!inst) return;
    renderTdropTrigger(inst);
    renderTdropOptions(inst);
}

/**
 * Re-render every registered icon dropdown (labels follow the active
 * language). Runs automatically on the global languageChanged event.
 */
function refreshIconDropdowns() {
    for (const id in _iconDropdowns) {
        if (Object.prototype.hasOwnProperty.call(_iconDropdowns, id)) syncIconDropdown(id);
    }
}

/**
 * Debounce a function call.
 * @param {Function} fn - Function to debounce
 * @param {number} delay - Delay in milliseconds
 * @returns {Function} Debounced function
 */
function debounce(fn, delay) {
    let timer;
    return function() {
        clearTimeout(timer);
        const ctx = this, args = arguments;
        timer = setTimeout(function() { fn.apply(ctx, args); }, delay);
    };
}

/**
 * Convert an ISO date string to a human-friendly relative time label.
 * @param {string|null} iso - ISO date string or null
 * @returns {string} Relative time string (e.g. "5 minutes ago")
 */
function timeAgo(iso) {
    if (!iso) return __('students.never');
    const diff = Math.floor((Date.now() - new Date(iso).getTime()) / 1000);
    if (diff < 60) return __('students.just_now');
    if (diff < 3600) return __('students.minutes_ago', {n: Math.floor(diff / 60)});
    if (diff < 86400) return __('students.hours_ago', {n: Math.floor(diff / 3600)});
    if (diff < 172800) return __('students.yesterday');
    if (diff < 2592000) return __('students.days_ago', {n: Math.floor(diff / 86400)});
    return new Date(iso).toLocaleDateString(currentLang);
}

/**
 * Return the SVG markup for the given subject icon symbol, falling
 * back to the folder icon for unknown keys.
 * @param {string} symbol - The symbol key (e.g. 'calculator')
 * @returns {string} SVG markup
 */
function getSymbolSvg(symbol) {
    const svgs = {
        calculator: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="16" height="20" x="4" y="2" rx="2"/><line x1="8" x2="16" y1="6" y2="6"/><line x1="8" x2="8.01" y1="10" y2="10"/><line x1="12" x2="12.01" y1="10" y2="10"/><line x1="16" x2="16.01" y1="10" y2="10"/><line x1="8" x2="8.01" y1="14" y2="14"/><line x1="12" x2="12.01" y1="14" y2="14"/><line x1="16" x2="16.01" y1="14" y2="14"/><line x1="8" x2="8.01" y1="18" y2="18"/><line x1="12" x2="16" y1="18" y2="18"/></svg>',
        atom: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="1"/><ellipse cx="12" cy="12" rx="11" ry="4" transform="rotate(30 12 12)"/><ellipse cx="12" cy="12" rx="11" ry="4" transform="rotate(90 12 12)"/><ellipse cx="12" cy="12" rx="11" ry="4" transform="rotate(150 12 12)"/></svg>',
        globe: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" x2="22" y1="12" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>',
        book: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v18H6.5a2.5 2.5 0 0 1-2.5-2.5Z"/><path d="M6 5h10"/><path d="M6 9h10"/></svg>',
        laptop: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="12" x="3" y="4" rx="2" ry="2"/><line x1="2" x2="22" y1="20" y2="20"/></svg>',
        microscope: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M6 18h8"/><path d="M3 22h18"/><path d="M14 22a7 7 0 1 0 0-14h-1"/><path d="M9 14h2"/><path d="M9 12a2 2 0 0 1-2-2V6h6v4a2 2 0 0 1-2 2Z"/><path d="M12 6V3a1 1 0 0 0-1-1H9a1 1 0 0 0-1 1v3"/></svg>',
        compass: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76"/></svg>',
        code: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
        folder: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/></svg>'
    };
    return svgs[symbol] || svgs.folder;
}

/**
 * Update a table's pagination controls: page info text, prev/next disabled
 * state, and row visibility. Element ids follow {key}Pagination,
 * {key}PageInfo, btn-{key}PrevPage, btn-{key}NextPage.
 * @param {string} key - Table key used to build element ids
 * @param {number} page - Current page
 * @param {number} totalPages - Total page count
 * @param {number} total - Total row count (0 hides the pagination row)
 * @returns {void}
 */
function updatePagination(key, page, totalPages, total) {
    const el = document.getElementById(key + 'Pagination');
    const pageInfo = document.getElementById(key + 'PageInfo');
    const prevBtn = document.getElementById('btn-' + key + 'PrevPage');
    const nextBtn = document.getElementById('btn-' + key + 'NextPage');
    if (el) {
        el.classList.toggle('hidden', total <= 0);
        el.style.display = total > 0 ? 'flex' : 'none';
    }
    if (pageInfo) pageInfo.textContent = __('settings.page_of', {current: page, total: totalPages});
    if (prevBtn) { prevBtn.disabled = page <= 1; prevBtn.style.opacity = page <= 1 ? '0.4' : '1'; }
    if (nextBtn) { nextBtn.disabled = page >= totalPages; nextBtn.style.opacity = page >= totalPages ? '0.4' : '1'; }
}


/* ── i18n / Language ──────────────────────────────────────────────────────── */

/** @type {Array<{code:string, name:string, native:string}>} Available languages */
const LANGUAGES = [
    { code: 'en', name: 'English', native: 'English' },
    { code: 'hi', name: 'Hindi', native: 'हिन्दी' },
    { code: 'kn', name: 'Kannada', native: 'ಕನ್ನಡ' },
    { code: 'fr', name: 'French', native: 'Français' },
    { code: 'ta', name: 'Tamil', native: 'தமிழ்' },
    { code: 'te', name: 'Telugu', native: 'తెలుగు' },
];

/** @type {string} Current language code, persisted to localStorage */
let currentLang = localStorage.getItem('lumina-lang') || 'en';

/**
 * Translations are loaded from /static/lang/{code}.json into window._translations
 * (see loadTranslations). There is no inline fallback table; a missing key
 * renders as the key name itself as a debug signal.
 */

/**
 * Look up a translated string for the current language.
 * Falls back to English (window._translations.en) if no translation exists.
 * @param {string} key - Dot-notation key (e.g. 'sidebar.home')
 * @param {Object} [params] - Optional interpolation values, using {name} syntax
 * @returns {string}
 */
function __(key, params) {
    const t = window._translations;
    let val = (t && t[currentLang] && t[currentLang][key]) || (t && t.en && t.en[key]) || key;
    if (params) {
        for (const k in params) {
            val = val.replace('{' + k + '}', params[k]);
        }
    }
    return val;
}

/**
 * Fetch translations from an external JSON file into window._translations.
 *
 * ## i18n source pattern
 * Called once on page load for the current language. English (en.json) is
 * ALWAYS fetched on every call so the fallback table is never stale; do not
 * reintroduce an early return for 'en'. If a file is missing, lookups fall
 * back to English, then to the raw key name.
 *
 * @param {string} code - Language code to load
 * @returns {Promise<void>}
 */
async function loadTranslations(code) {
    if (window._translations && window._translations[code] && code !== 'en') { applyLanguage(); return; }
    const t = window._translations || (window._translations = {});
    try {
        const res = await fetch('/static/lang/' + code + '.json', { credentials: 'include' });
        if (res.ok) {
            t[code] = await res.json();
        }
        const enRes = await fetch('/static/lang/en.json', { credentials: 'include' });
        if (enRes.ok) {
            t.en = await enRes.json();
        }
    } catch (e) {
        // File not found: key names are shown as-is
    }
    applyLanguage();
}

/**
 * Apply the current language to the document.
 * Sets the lang attribute on <html> and updates any element with data-i18n attribute.
 * Also updates input placeholders and meta tags.
 */
function applyLanguage() {
    document.documentElement.setAttribute('lang', currentLang);
    document.querySelectorAll('[data-i18n]').forEach(function(el) {
        const key = el.getAttribute('data-i18n');
        const translated = __(key);
        if (translated !== key) {
            if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') {
                el.setAttribute('placeholder', translated);
            } else if (el.tagName === 'META') {
                el.setAttribute('content', translated);
            } else if (el.children.length > 0) {
                // Has child elements (e.g. SVG icons): find and update the trailing text node
                const last = el.lastChild;
                if (last && last.nodeType === 3) {
                    last.textContent = ' ' + translated;
                } else {
                    el.appendChild(document.createTextNode(' ' + translated));
                }
            } else {
                el.textContent = translated;
            }
        }
    });
    document.querySelectorAll('[data-i18n-title]').forEach(function(el) {
        const key = el.getAttribute('data-i18n-title');
        const translated = __(key);
        if (translated !== key) {
            el.setAttribute('title', translated);
        }
    });
    document.querySelectorAll('[data-i18n-aria-label]').forEach(function(el) {
        const key = el.getAttribute('data-i18n-aria-label');
        const translated = __(key);
        if (translated !== key) {
            el.setAttribute('aria-label', translated);
        }
    });
    document.querySelectorAll('[data-i18n-body]').forEach(function(el) {
        const key = el.getAttribute('data-i18n-body');
        const translated = __(key);
        if (translated !== key) {
            el.innerHTML = translated;
        }
    });
    document.querySelectorAll('[data-i18n-placeholder]').forEach(function(el) {
        const key = el.getAttribute('data-i18n-placeholder');
        const translated = __(key);
        if (translated !== key) {
            el.setAttribute('placeholder', translated);
        }
    });
    document.querySelectorAll('[data-i18n-data-label]').forEach(function(el) {
        const key = el.getAttribute('data-i18n-data-label');
        const translated = __(key);
        if (translated !== key) {
            el.setAttribute('data-label', translated);
        }
    });
    document.documentElement.setAttribute('data-i18n-ready', '');
    const label = document.getElementById('langPickerLabel');
    if (label) {
        const langObj = LANGUAGES.find(function(l){ return l.code === currentLang; });
        if (langObj) label.textContent = langObj.native;
    }
    document.dispatchEvent(new CustomEvent('languageChanged', {detail: {lang: currentLang}}));
}

/**
 * Switch the active language. Loads remote translations if not yet cached.
 * @param {string} code - Language code ('en', 'hi', 'kn', etc.)
 * @returns {Promise<void>}
 */
async function setLanguage(code) {
    if (code === currentLang) return;
    currentLang = code;
    localStorage.setItem('lumina-lang', code);
    if (!window._translations || !window._translations[code] || code === 'en') {
        await loadTranslations(code);
    } else {
        applyLanguage();
    }
    closeLangPicker();
}

/**
 * Build and inject the language picker button in the top-right corner.
 *
 * ## Language switching flow
 * Creates a fixed-position button that opens a searchable dropdown of LANGUAGES.
 * The dropdown is built entirely in JS and appended to document.body. Selecting
 * a language calls setLanguage(), which triggers loadTranslations() + applyLanguage().
 * An overlay element behind the dropdown handles click-outside-to-close.
 * Only one instance is created (guarded by id check).
 */
function initLangPicker() {
    const existing = document.getElementById('langPickerWrap');
    if (existing) return;

    const wrap = document.createElement('div');
    wrap.id = 'langPickerWrap';
    wrap.style.cssText = 'position:fixed;top:0.75rem;right:0.75rem;z-index:500;display:flex;align-items:center;gap:0.5rem;';
    const style = document.createElement('style');
    style.textContent = '.lang-option:hover{background:var(--outline)!important}.lang-option.active-lang,.lang-option.active-lang:hover{background:var(--teal)!important;color:#fff!important}';
    document.head.appendChild(style);

    const themeBtn = document.createElement('button');
    themeBtn.id = 'themeToggleBtn';
    themeBtn.setAttribute('data-i18n-aria-label', 'nav.theme');
    themeBtn.style.cssText = 'height:36px;width:36px;border-radius:18px;border:1px solid var(--outline);background:var(--bg-surface);color:var(--text-primary);cursor:pointer;display:flex;align-items:center;justify-content:center;box-shadow:0 1px 3px rgba(0,0,0,0.08);transition:all 0.2s;';
    function updateThemeIcon() {
        const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
        themeBtn.innerHTML = isDark
            ? '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="5"/><line x1="12" y1="1" x2="12" y2="3"/><line x1="12" y1="21" x2="12" y2="23"/><line x1="4.22" y1="4.22" x2="5.64" y2="5.64"/><line x1="18.36" y1="18.36" x2="19.78" y2="19.78"/><line x1="1" y1="12" x2="3" y2="12"/><line x1="21" y1="12" x2="23" y2="12"/><line x1="4.22" y1="19.78" x2="5.64" y2="18.36"/><line x1="18.36" y1="5.64" x2="19.78" y2="4.22"/></svg>'
            : '<svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z"/></svg>';
    }
    updateThemeIcon();
    themeBtn.addEventListener('click', function() { toggleTheme(); updateThemeIcon(); });
    themeBtn.addEventListener('mouseenter', function(){ themeBtn.style.background = 'var(--outline)'; });
    themeBtn.addEventListener('mouseleave', function(){ themeBtn.style.background = 'var(--bg-surface)'; });

    const btn = document.createElement('button');
    btn.id = 'langPickerBtn';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-controls', 'langDropdown');
    btn.setAttribute('data-i18n-aria-label', 'nav.language');
    btn.style.cssText = 'height:36px;border-radius:18px;border:1px solid var(--outline);background:var(--bg-surface);color:var(--text-primary);cursor:pointer;display:flex;align-items:center;gap:0.4rem;padding:0 0.75rem;box-shadow:0 1px 3px rgba(0,0,0,0.08);font-family:inherit;font-size:0.8rem;font-weight:700;transition:all 0.2s;';
    const initialLang = LANGUAGES.find(function(l){ return l.code === currentLang; }) || LANGUAGES[0];
    btn.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="width:16px;height:16px;flex-shrink:0;"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg><span id="langPickerLabel">' + esc(initialLang.native) + '</span>';
    btn.addEventListener('mouseenter', function(){ btn.style.background = 'var(--outline)'; });
    btn.addEventListener('mouseleave', function(){ btn.style.background = 'var(--bg-surface)'; });
    btn.addEventListener('click', function(e) { e.stopPropagation(); toggleLangPicker(); });

    wrap.appendChild(btn);
    wrap.appendChild(themeBtn);
    document.body.appendChild(wrap);

    const overlay = document.createElement('div');
    overlay.id = 'langOverlay';
    overlay.addEventListener('click', closeLangPicker);
    document.body.appendChild(overlay);

    const dd = document.createElement('div');
    dd.id = 'langDropdown';
    dd.setAttribute('role', 'listbox');
    dd.setAttribute('data-i18n-aria-label', 'nav.available_languages');
    dd.style.cssText = 'display:none;position:fixed;top:3.75rem;right:1rem;width:220px;background:var(--bg-surface);border:1px solid var(--outline);border-radius:10px;box-shadow:0 8px 24px rgba(0,0,0,0.2);z-index:1000;overflow:hidden;';
    dd.innerHTML = '<div style="padding:0.5rem;border-bottom:1px solid var(--outline);"><input id="langSearch" type="text" data-i18n-placeholder="sidebar.lang_search_placeholder" placeholder="' + __('sidebar.lang_search_placeholder') + '" style="width:100%;padding:0.4rem 0.6rem;font-size:0.8rem;font-family:inherit;border:1px solid var(--outline);border-radius:6px;background:var(--bg-surface);color:var(--text-primary);outline:none;box-sizing:border-box;"></div><div id="langList" style="overflow-y:auto;max-height:220px;"></div>';
    document.body.appendChild(dd);
    document.getElementById('langList').addEventListener('click', function _langClick(e) {
        const opt = e.target.closest('.lang-option');
        if (opt) setLanguage(opt.getAttribute('data-code'));
    });

    renderLangList('');

    let _langDebounce;
    document.getElementById('langSearch').addEventListener('input', function() {
        clearTimeout(_langDebounce);
        const val = this.value.toLowerCase();
        _langDebounce = setTimeout(() => renderLangList(val), 200);
    });
}

/**
 * Render the language list inside the dropdown, filtered by search query.
 * Highlights the active language with teal background.
 * @param {string} query - Lowercased search filter string
 * @returns {void}
 */
function renderLangList(query) {
    const list = document.getElementById('langList');
    if (!list) return;
    const filtered = query ? LANGUAGES.filter(function(l){ return l.name.toLowerCase().indexOf(query) !== -1 || l.native.indexOf(query) !== -1 || l.code.indexOf(query) !== -1; }) : LANGUAGES;
    list.innerHTML = filtered.map(function(l) {
        const active = l.code === currentLang;
        return '<button type="button" class="lang-option' + (active ? ' active-lang' : '') + '" data-code="' + l.code + '" role="option" aria-selected="' + active + '"><span>' + esc(l.native) + '</span><span>' + esc(l.name) + '</span></button>';
    }).join('');
}

/**
 * Toggle the language picker dropdown open/closed.
 * Shows/hides the dropdown and its backing overlay.
 */
function toggleLangPicker() {
    const dd = document.getElementById('langDropdown');
    try { dd.style.display = dd.style.display === 'block' ? 'none' : 'block'; } catch(e){ return; }
    const ov = document.getElementById('langOverlay');
    if (ov) ov.style.display = dd.style.display;
    if (dd.style.display === 'block') {
        renderLangList('');
        setTimeout(function() { const s = document.getElementById('langSearch'); if(s) s.focus(); }, 50);
    }
}

/** Close the language picker dropdown and overlay. */
function closeLangPicker() {
    const dd = document.getElementById('langDropdown');
    const ov = document.getElementById('langOverlay');
    if (dd) dd.style.display = 'none';
    if (ov) ov.style.display = 'none';
}

/* ── Theme ───────────────────────────────────────────────────────────────── */

/**
 * Get the preferred theme based on localStorage or system preference.
 * Checks localStorage first, then falls back to prefers-color-scheme media query.
 * @returns {string} 'light' or 'dark'
 */
function getPreferredTheme() {
    const stored = localStorage.getItem('lumina-theme');
    if (stored) return stored;
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
}

/**
 * Apply a theme to the document and persist to localStorage.
 * @param {string} theme - 'light' or 'dark'
 * @returns {void}
 */
function setTheme(theme) {
    document.documentElement.setAttribute('data-theme', theme);
    localStorage.setItem('lumina-theme', theme);
}

/** Toggle between light and dark themes based on current preference. */
function toggleTheme() { setTheme(getPreferredTheme() === 'dark' ? 'light' : 'dark'); }

/* ── Notifications ───────────────────────────────────────────────────────── */

/**
 * Show a temporary toast notification at the bottom of the page.
 * Toast auto-dismisses after 3 seconds with a fade-out animation.
 * @param {string} msg - Message text to display
 * @param {boolean} isError - If true, uses danger/red background; otherwise success/green
 * @returns {void}
 */
function showAlert(msg, isError) {
    let container = document.getElementById('globalToastContainer');
    if (!container) {
        container = document.createElement('div');
        container.id = 'globalToastContainer';
        container.className = 'toast-container';
        container.setAttribute('role', 'status');
        container.setAttribute('aria-live', 'polite');
        document.body.appendChild(container);
    } else {
        container.setAttribute('role', 'status');
        container.setAttribute('aria-live', 'polite');
    }
    const toast = document.createElement('div');
    toast.style.cssText = 'background:' + (isError ? 'var(--danger)' : 'var(--success)') + ';color:#fff;padding:0.85rem 1.25rem;border-radius:8px;font-weight:600;font-size:0.85rem;box-shadow:0 4px 12px rgba(0,0,0,0.2);pointer-events:auto;animation:slideIn 0.25s ease;';
    toast.textContent = msg;
    container.appendChild(toast);
    setTimeout(() => { toast.style.opacity = '0'; toast.style.transition = 'opacity 0.3s'; setTimeout(() => toast.remove(), 300); }, 3000);
}

/**
 * Show an inline notification element by id.
 * Shows a pre-existing notification div with success or error styling.
 * Auto-hides after 4 seconds.
 * @param {string} notifId - DOM id of the notification element
 * @param {string} msg - Message text to display
 * @param {boolean} isError - If true, uses danger styling; otherwise success
 * @returns {void}
 */
function showNotification(notifId, msg, isError) {
    const el = document.getElementById(notifId);
    if (!el) return;
    el.setAttribute('role', 'status');
    el.setAttribute('aria-live', 'polite');
    el.textContent = msg;
    el.style.display = 'block';
    el.style.background = isError ? 'rgba(229,62,62,0.08)' : 'rgba(56,161,105,0.08)';
    el.style.color = isError ? 'var(--danger)' : 'var(--success)';
    el.style.borderColor = isError ? 'var(--danger)' : 'var(--success)';
    setTimeout(() => { el.style.display = 'none'; }, 4000);
}

/**
 * Render the logged-in user's role badge in the sidebar.
 * Shared between the synchronous cached render and the async whoami fetch.
 * @param {string} _username - Unused; kept for caller compatibility
 * @param {string} [role] - Optional role (admin/teacher)
 * @returns {void}
 */
function renderUserInfo(_username, role) {
    const el = document.getElementById('userInfo');
    if (!el || !role) return;
    el.innerHTML = '<div style="font-weight: 800; font-size: 1.2rem; color: #fff; letter-spacing: -0.015em;">' + esc(__('role_badge_' + role)) + '</div>';
}

/**
 * Focus trap utility for accessible modals.
 * Traps focus within the given element, handles Escape key, and restores focus on exit.
 * @param {HTMLElement} modal - The modal element to trap focus within
 * @param {HTMLElement} triggerEl - The element that triggered the modal (for focus restoration)
 * @param {Function} [onEscape] - Cancel dismissible dialogs; otherwise retain the trap.
 * @returns {Object} Object with activate(), deactivate() methods
 */
function createFocusTrap(modal, triggerEl, onEscape) {
    const focusableSelectors = 'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])';
    let focusableElements = [];
    let firstFocusable = null;
    let lastFocusable = null;
    let keydownHandler = null;

    function updateFocusableElements() {
        focusableElements = Array.prototype.slice.call(modal.querySelectorAll(focusableSelectors))
            .filter(function(el) { return el.offsetParent !== null && !el.disabled; });
        firstFocusable = focusableElements[0];
        lastFocusable = focusableElements[focusableElements.length - 1];
    }

    function handleKeydown(e) {
        if (e.key === 'Escape') {
            e.preventDefault();
            if (onEscape) onEscape();
            return;
        }
        if (e.key !== 'Tab') return;
        updateFocusableElements();
        if (focusableElements.length === 0) return;
        if (e.shiftKey) {
            if (document.activeElement === firstFocusable) {
                e.preventDefault();
                lastFocusable.focus();
            }
        } else {
            if (document.activeElement === lastFocusable) {
                e.preventDefault();
                firstFocusable.focus();
            }
        }
    }

    function activate() {
        updateFocusableElements();
        if (firstFocusable) firstFocusable.focus();
        keydownHandler = handleKeydown;
        document.addEventListener('keydown', keydownHandler);
    }

    function deactivate() {
        document.removeEventListener('keydown', keydownHandler);
        if (triggerEl && typeof triggerEl.focus === 'function') {
            triggerEl.focus();
        }
    }

    return { activate: activate, deactivate: deactivate };
}

/**
 * Shows a confirmation modal with the given title and message.
 * Returns a promise that resolves to true (confirmed) or false (cancelled).
 * @param {string} title - Modal title
 * @param {string} message - Modal body text
 * @param {boolean} [isDanger=true] - If true, uses danger (red) styling; if false, teal
 * @param {string} [confirmText] - Optional text for the confirm button
 * @param {string} [body] - Optional HTML injected into the modal body (e.g. a
 *     transfer select); replaces the message text when provided
 * @param {{label: string, value: string}} [secondary] - Optional second confirm
 *     button (teal). Clicking it resolves to `secondary.value`; the main
 *     confirm button resolves to true. Use for "transfer then delete" actions.
 * @returns {Promise<boolean|string>}
 */
function showConfirm(title, message, isDanger, confirmText, body, secondary) {
    if (isDanger === undefined) isDanger = true;
    return new Promise(function(resolve) {
        const modal = document.getElementById('globalConfirmModal');
        const titleEl = document.getElementById('confirmModalTitle');
        const textEl = document.getElementById('confirmModalText');
        const confirmBtn = document.getElementById('confirmConfirmBtn');
        const cancelBtn = document.getElementById('confirmCancelBtn');
        const secondaryBtn = document.getElementById('confirmSecondaryBtn');
        const iconEl = document.getElementById('confirmModalIcon');
        if (!modal || !titleEl || !textEl || !confirmBtn || !cancelBtn || !secondaryBtn) { resolve(false); return; }
        titleEl.innerText = title;
        if (body) {
            textEl.innerHTML = body;
        } else {
            textEl.innerText = message;
        }
        if (isDanger) {
            confirmBtn.style.background = 'var(--danger)';
            confirmBtn.style.borderColor = 'var(--danger)';
            iconEl.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" x2="12" y1="9" y2="13"/><line x1="12" x2="12.01" y1="17" y2="17"/></svg>';
            iconEl.style.background = 'transparent';
            iconEl.style.color = 'var(--danger)';
            modal.firstElementChild.style.border = '2px solid var(--danger)';
            titleEl.style.color = 'var(--danger)';
        } else {
            confirmBtn.style.background = 'var(--teal)';
            confirmBtn.style.borderColor = 'var(--teal)';
            iconEl.innerHTML = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><polyline points="12 16 16 12 12 8"></polyline><line x1="8" y1="12" x2="16" y2="12"></line></svg>';
            iconEl.style.background = 'transparent';
            iconEl.style.color = 'var(--teal)';
            modal.firstElementChild.style.border = '2px solid var(--teal)';
            titleEl.style.color = 'var(--on-surface)';
        }
        if (confirmText) confirmBtn.innerText = confirmText;
        if (secondary) {
            secondaryBtn.style.display = '';
            secondaryBtn.innerText = secondary.label;
        } else {
            secondaryBtn.style.display = 'none';
        }

        // Capture the element that triggered the modal for focus restoration
        const triggerEl = document.activeElement;

        modal.classList.remove('hidden');

        const focusTrap = createFocusTrap(modal, triggerEl, function() { cleanup(false); });
        focusTrap.activate();

        const _confirmHandler = function() { cleanup(true); };
        const _cancelHandler = function() { cleanup(false); };
        const _secondaryHandler = function() { cleanup(secondary ? secondary.value : false); };
        confirmBtn.addEventListener('click', _confirmHandler);
        cancelBtn.addEventListener('click', _cancelHandler);
        secondaryBtn.addEventListener('click', _secondaryHandler);

        function cleanup(value) {
            focusTrap.deactivate();
            modal.classList.add('hidden');
            confirmBtn.removeEventListener('click', _confirmHandler);
            cancelBtn.removeEventListener('click', _cancelHandler);
            secondaryBtn.removeEventListener('click', _secondaryHandler);
            resolve(value);
        }
    });
}

/* ── Auth ─────────────────────────────────────────────────────────────────── */
/** @type {string} Username of the currently logged-in user. Defaults to 'admin' until /whoami responds. */
let loggedInUser = 'admin';
/** @type {string} Role of the logged-in user; default to the less-privileged role until /whoami confirms it. */
let userRole = 'teacher';

/**
 * ── Auth / Session Flow & API Conventions ───────────────────────────────────
 *
 * The Lumina Hub uses cookie-based session authentication:
 *  1. Login: POST /token (teacher/admin) or POST /student/token (student)
 *     → Server sets `lumina_session` (httponly) cookie + returns tokens in body.
 *  2. Session persistence: The browser sends the cookie automatically on every
 *     same-origin request (`credentials: 'include'`).
 *  3. WhoAmI: GET /whoami reads the cookie server-side and returns {username, role}.
 *     Called on every dashboard page load to verify the session and role.
 *  4. Cached user: sessionStorage('lumina-user' and 'lumina-role') are set on
 *     every successful /whoami response and rendered immediately by the IIFE
 *     below to eliminate the flash of empty role badge on page navigation.
 *  5. Logout: Delegated click handler clears sessionStorage and navigates to
 *     /logout, which deletes the session row in SQLite and clears the cookie.
 *  6. Session expiry & rate limits: 401 redirects to /static/error?reason=session_expired;
 *     API routes are guarded by RateLimitMiddleware (200 req/60s per IP default).
 *  7. Force password reset: checkSelfResetRequired() queries /teacher/me; when
 *     reset_required=1, the forced password reset modal traps focus until completed.
 */

/**
 * Immediately renders the cached username from sessionStorage on script load.
 * Eliminates the flash of empty userInfo area while loadWhoAmI() is in flight.
 * Runs synchronously as an IIFE before any async fetch.
 */
(function renderCachedUser() {
    const cached = sessionStorage.getItem('lumina-user');
    const cachedRole = sessionStorage.getItem('lumina-role');
    if (cached) {
        loggedInUser = cached;
        userRole = cachedRole || 'teacher';
        renderUserInfo(cached, cachedRole);
    }
})();

/**
 * Fetches the currently logged-in user's info from /whoami.
 * Updates the userInfo sidebar element and caches the username to sessionStorage.
 * Called on DOMContentLoaded by each page that has a sidebar.
 *
 * ## Cached user pattern
 * This async function fetches the server-side session. While it's in flight,
 * the synchronous IIFE above renders the cached username from the previous
 * page load. Once this resolves, it overwrites with fresh data. If the session
 * is expired (non-ok response), the user is redirected to the error page.
 * @returns {Promise<void>}
 */
/** @type {Promise<void>|null} In-flight /whoami fetch; boot and page-init calls share it. */
let _whoamiRequest = null;

async function loadWhoAmI() {
    // Every page's init calls loadWhoAmI() and the DOMContentLoaded boot calls
    // it too: share one in-flight request so a single page load hits /whoami
    // once, while pages that need `.then(function() { ... })` still await it.
    if (_whoamiRequest) return _whoamiRequest;
    _whoamiRequest = _doLoadWhoAmI();
    return _whoamiRequest;
}

async function _doLoadWhoAmI() {
    try {
        const res = await fetch('/whoami', { credentials: 'include' });
        if (!res.ok) {
            window.location.href = '/static/error?reason=session_expired';
            return;
        }
        const data = await res.json();
        loggedInUser = data.username;
        const roleChanged = userRole !== data.role;
        userRole = data.role;
        sessionStorage.setItem('lumina-user', data.username);
        sessionStorage.setItem('lumina-role', data.role);
        renderLayout();
        if (roleChanged) applyLanguage();
        renderUserInfo(data.username, data.role);
    } catch (e) {
        console.error('Error loading whoami info', e);
    }
}

/**
 * Checks whether the current session has reset_required=1.
 * If so, shows the force password reset modal.
 * Sets loggedInUser from /teacher/me response.
 */
async function checkSelfResetRequired() {
    try {
        const res = await fetch('/teacher/me', { credentials: 'same-origin' });
        if (res.ok) {
            const me = await res.json();
            loggedInUser = me.username;
            if (me.reset_required === 1) {
                const resetModal = document.getElementById('forceResetModal');
                resetModal.classList.remove('hidden');
                // Activate focus trap for accessibility
                const focusTrap = createFocusTrap(resetModal, null);
                focusTrap.activate();
                // Store for cleanup on submit
                resetModal._focusTrap = focusTrap;
            }
        }
    } catch (e) {
        console.error("Error checking reset state", e);
    }
}

/**
 * Submits the force password reset. Validates passwords, then
 * sends POST to /teacher/force-change-password. Reloads page on success.
 */
async function submitForcePasswordReset() {
    const newPwd = document.getElementById('forceNewPwd').value;
    const confirmPwd = document.getElementById('forceConfirmPwd').value;
    if (!newPwd || !confirmPwd) {
        return showNotification('forceResetNotif', __('content.notif.pwd_fields_required'), true);
    }
    if (newPwd !== confirmPwd) {
        return showNotification('forceResetNotif', __('content.notif.pwd_mismatch'), true);
    }
    try {
        const res = await fetch('/teacher/force-change-password', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username: loggedInUser || 'admin', new_password: newPwd })
        });
        if (res.ok) {
            showNotification('forceResetNotif', __('content.notif.pwd_updated'), false);
            setTimeout(function() { location.reload(); }, 1500);
        } else {
            const err = await res.json();
            showNotification('forceResetNotif', err.detail || __('content.notif.pwd_update_failed'), true);
        }
    } catch (e) {
        showNotification('forceResetNotif', __('content.notif.connection_error'), true);
    }
}

/* ── Active nav highlighting ─────────────────────────────────────────────── */

/** Path → sidebar/bottom-nav key. Shared by renderLayout, initNav, and highlightNav. */
const NAV_MAP = {
    '/static/index': 'home',
    '/static/courses': 'courses',
    '/static/manage-content': 'content',
    '/static/manage-settings': 'settings',
    '/static/students': 'students',
    '/static/student-detail': 'students',
    '/static/manage-help': 'help',
    '/static/manage-danger': 'danger',
    '/static/flashcards': 'flashcards',
};

/** Path → page-init registry key for initCurrentPage() lookups. */
const PAGE_INIT_MAP = {
    '/static/index': 'home',
    '/static/courses': 'courses',
    '/static/manage-content': 'content',
    '/static/manage-settings': 'settings',
    '/static/students': 'students',
    '/static/student-detail': 'student-detail',
    '/static/manage-help': 'help',
    '/static/manage-danger': 'danger',
    '/static/flashcards': 'flashcards',
};

/**
 * Highlight the current page's sidebar and bottom-nav items.
 * No-op when the path has no nav mapping (e.g. flashcards).
 * @returns {void}
 */
function highlightNav() {
    const key = NAV_MAP[location.pathname.replace(/\/+$/, '')] || '';
    const suffix = (key === 'settings' && location.pathname === '/static/manage-settings') ? 'account' : key;
    if (!suffix) return;
    document.querySelectorAll('.nav-item').forEach(function(el) { el.classList.remove('active'); });
    document.querySelectorAll('.bottom-nav-item').forEach(function(el) { el.classList.remove('active'); });
    const navEl = document.getElementById('nav-' + suffix);
    if (navEl) navEl.classList.add('active');
    const bottomEl = document.getElementById('bottom-nav-' + suffix);
    if (bottomEl) bottomEl.classList.add('active');
}

/**
 * Renders the sidebar (<aside>) and bottom nav (#bottomNav) into their container
 * elements. Rebuilds only when the role or current page changes. Eliminates
 * identical sidebar/nav HTML that was duplicated across dashboard pages.
 */
function renderLayout() {
    if (document.getElementById('welcome-content')) return;
    const aside = document.querySelector('aside');
    let bottomNav = document.getElementById('bottomNav');
    if (!aside) return;
    aside.setAttribute('role', 'navigation');
    aside.setAttribute('data-i18n-aria-label', 'nav.main_navigation');
    // Create bottomNav if missing (static pages don't have it)
    if (!bottomNav) {
        bottomNav = document.createElement('div');
        bottomNav.id = 'bottomNav';
        bottomNav.className = 'bottom-nav';
        document.body.appendChild(bottomNav);
    }
    bottomNav.setAttribute('role', 'navigation');
    bottomNav.setAttribute('data-i18n-aria-label', 'nav.bottom_navigation');

    const key = NAV_MAP[location.pathname.replace(/\/+$/, '')] || '';

    const cacheKey = (userRole || '') + ':' + key;
    const existingNav = aside.querySelector('nav');
    if (existingNav && existingNav.children.length > 0 && renderLayout._last === cacheKey) {
        highlightNav();
        return;
    }

    // The authoritative role can change the admin-only navigation entry.
    renderLayout._last = cacheKey;
    const useAccount = key === 'settings' && location.pathname === '/static/manage-settings';

    function idFor(k) { return k === 'settings' ? 'account' : k; }

    /* All nav-item SVGs (inline, one per entry) */
    const HOME_SVG='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><polyline points="9 22 9 12 15 12 15 22"/></svg>';
    const FILE_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5L14.5 2z"/><polyline points="14 2 14 8 20 8"/></svg>';
    const LOCK_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>';
    const COURSES_SVG='<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>';
    const USERS_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>';
    const HELP_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/></svg>';
    const DANGER_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" class="danger-icon"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" x2="12" y1="9" y2="13"/><line x1="12" x2="12.01" y1="17" y2="17"/></svg>';
    const LOGOUT_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" x2="9" y1="12" y2="12"/></svg>';
    const GEAR_SVG='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>';

    const navList = [
        { k:'home',      href:'/static/index',               svg:HOME_SVG,      sideLabel:'Home',           botLabel:'Home' },
        { k:'content',   href:'/static/manage-content',      svg:FILE_SVG,      sideLabel:'Content Manager',botLabel:'Content' },
        { k:'courses',   href:'/static/courses',             svg:COURSES_SVG,   sideLabel:'Courses',        botLabel:'Courses' },
        { k:'students',  href:'/static/students',            svg:USERS_SVG,     sideLabel:'Students',       botLabel:'Students' },
        { k:'help',      href:'/static/manage-help#teacher-guide',svg:HELP_SVG,sideLabel:'Teacher Guide', botLabel:'Guide' },
        { k:'settings',  href:'/static/manage-settings',     svg:GEAR_SVG,      sideLabel:'Settings',       botLabel:'Settings' },
    ];
    if (userRole === 'admin') {
        navList.push({ k:'danger',   href:'/static/manage-danger',       svg:DANGER_SVG, sideLabel:'Danger Zone',    botLabel:'Danger' });
    }

    let sbNav = '', btmNav = '';
    for (let i = 0; i < navList.length; i++) {
        const n = navList[i];
        const active = n.k === key;
        const id = idFor(n.k);
        const danger = n.k === 'danger' ? ' danger' : '';
        sbNav += '<a href="' + n.href + '" class="nav-item' + (active ? ' active' : '') + danger + '" id="nav-' + id + '">' + n.svg + '<span data-i18n="sidebar.' + n.k + '">' + n.sideLabel + '</span></a>\n            ';
        btmNav += '<a href="' + n.href + '" class="bottom-nav-item' + (active ? ' active' : '') + danger + '" id="bottom-nav-' + id + '">' + n.svg + '<span data-i18n="sidebar.' + n.k + '">' + n.botLabel + '</span></a>\n        ';
    }

    aside.innerHTML =
        '<a href="/static/index" class="sidebar-brand-horizontal" aria-label="Lumina Hub">' +
            '<img class="logo-light" src="/static/assets/Horizontal Transparent Lightmode Icon.svg" style="width:100%;height:auto;max-height:90px;" alt="">' +
            '<img class="logo-dark" src="/static/assets/Horizontal Transparent Darkmode Icon.svg" style="width:100%;height:auto;max-height:90px;" alt="">' +
        '</a>' +
        '<div id="userInfo" class="sidebar-subtitle" style="margin-top:0.5rem;font-size:0.85rem;color:var(--on-primary);"></div>' +
        '<div class="sidebar-divider"></div>' +
        '<nav>\n            ' + sbNav + '</nav>' +
        '<div class="nav-spacer"></div>' +
        '<a href="/logout" class="nav-logout">' + LOGOUT_SVG + '<span data-i18n="sidebar.logout">Log out</span></a>';

    btmNav += '<a href="/logout" class="bottom-nav-item" id="bottom-nav-logout">' + LOGOUT_SVG + '<span data-i18n="sidebar.logout">Log out</span></a>';
    bottomNav.innerHTML = btmNav;
    // Event delegation: clear sessionStorage on any logout link click.
    if (!renderLayout._logoutListenerInstalled) {
        document.addEventListener('click', function(e) {
            const link = e.target.closest('a[href="/logout"]');
            if (link) sessionStorage.clear();
        });
        renderLayout._logoutListenerInstalled = true;
    }
    updateNavHeight();

    const savedScroll = parseInt(sessionStorage.getItem('bottomNavScroll') || '0', 10);
    setTimeout(function () { bottomNav.scrollLeft = savedScroll; }, 0);
    if (!bottomNav.dataset.scrollTracking) {
        bottomNav.addEventListener('scroll', function () {
            sessionStorage.setItem('bottomNavScroll', String(bottomNav.scrollLeft));
        }, { passive: true });
        bottomNav.dataset.scrollTracking = 'true';
    }
}

/**
 * Sets the --nav-h custom property to the rendered bottom-nav height so main
 * content padding always clears the fixed single-row bottom navigation bar.
 * @returns {void}
 */
function updateNavHeight() {
    const n = document.getElementById('bottomNav');
    if (!n || getComputedStyle(n).display === 'none') return;
    document.documentElement.style.setProperty('--nav-h', Math.ceil(n.getBoundingClientRect().height) + 'px');
}
window.addEventListener('resize', updateNavHeight, { passive: true });

/**
 * Injects global modal HTML (confirm modal, force-reset modal) into document.body.
 * Called once on DOMContentLoaded. Creates the modals if they don't already exist.
 */
function renderModals() {
    if (document.getElementById('globalConfirmModal')) return;

    const confirmModal = document.createElement('div');
    confirmModal.id = 'globalConfirmModal';
    confirmModal.className = 'hidden popup';
    confirmModal.setAttribute('role', 'dialog');
    confirmModal.setAttribute('aria-modal', 'true');
    confirmModal.setAttribute('aria-labelledby', 'confirmModalTitle');
    confirmModal.style.cssText = 'position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(15,23,42,0.65); backdrop-filter: blur(4px); display: flex; align-items: center; justify-content: center; z-index: 30000; transition: all 0.3s ease;';
    confirmModal.innerHTML =
        '<div style="background: var(--surface); color: var(--on-surface); border-radius: var(--radius); padding: 2.25rem; max-width: 440px; width: 90%; max-height: 90vh; overflow-y: auto; box-shadow: var(--card-shadow-hover); border: 1px solid var(--outline); text-align: center;">' +
        '<div id="confirmModalIcon" style="margin: 0 auto 1.25rem; text-align: center;"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="var(--danger)" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" x2="12" y1="9" y2="13"/><line x1="12" x2="12.01" y1="17" y2="17"/></svg></div>' +
        '<h3 id="confirmModalTitle" style="font-size: 1.25rem; font-weight: 800; color: var(--on-surface); margin-top: 0; margin-bottom: 0.5rem;">Confirm Action</h3>' +
        '<p id="confirmModalText" style="color: var(--on-surface); opacity: 0.7; font-size: 0.875rem; line-height: 1.5; margin-bottom: 1.75rem;">Are you sure you want to proceed?</p>' +
        '<div style="display: flex; gap: 0.75rem; justify-content: flex-end; border-top: 1px solid var(--outline); padding-top: 1.25rem;">' +
        '<button id="confirmSecondaryBtn" class="btn" style="display:none; background: var(--teal); color: #fff; padding: 0.625rem 1.25rem;"></button>' +
        '<button id="confirmCancelBtn" class="btn btn-outline" data-i18n="settings.confirm.cancel_btn" style="border-color: var(--outline); color: var(--on-surface); background: transparent; padding: 0.625rem 1.25rem;">Cancel</button>' +
        '<button id="confirmConfirmBtn" class="btn" data-i18n="settings.confirm.ok_btn" style="background: var(--danger); color: #fff; padding: 0.625rem 1.25rem;">Confirm</button></div></div>';

    const resetModal = document.createElement('div');
    resetModal.id = 'forceResetModal';
    resetModal.className = 'hidden popup';
    resetModal.setAttribute('role', 'dialog');
    resetModal.setAttribute('aria-modal', 'true');
    resetModal.setAttribute('aria-labelledby', 'forceResetModalTitle');
    resetModal.style.cssText = 'position: fixed; top: 0; left: 0; right: 0; bottom: 0; background: rgba(15,23,42,0.8); backdrop-filter: blur(6px); display: flex; align-items: center; justify-content: center; z-index: 20000;';
    resetModal.innerHTML =
        '<div style="background: var(--surface); color: var(--on-surface); border-radius: var(--radius); padding: 2.5rem; max-width: 440px; width: 90%; max-height: 90vh; overflow-y: auto; box-shadow: var(--card-shadow-hover); border: 1px solid var(--outline); text-align: center;">' +
        '<div style="margin: 0 auto 1.5rem; text-align: center;"><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="var(--warning)" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="18" height="11" x="3" y="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg></div>' +
        '<h3 id="forceResetModalTitle" data-i18n="settings.modal.reset_title" style="font-size: 1.35rem; font-weight: 800; color: var(--on-surface); margin-top: 0; margin-bottom: 0.5rem;">Password Reset Required</h3>' +
        '<p data-i18n="settings.modal.reset_body" style="color: var(--on-surface); opacity: 0.7; font-size: 0.875rem; line-height: 1.5; margin-bottom: 1.5rem;">An administrator has forced a password reset on your account. You must change your password before you can proceed.</p>' +
        '<div id="forceResetNotif" style="display: none; padding: 0.75rem 1rem; margin-bottom: 1rem; border-radius: 6px; font-weight: 700; font-size: 0.85rem; text-align: center;"></div>' +
        '<div class="form-group" style="text-align: left; margin-bottom: 1rem;">' +
        '<label for="forceNewPwd" data-i18n="settings.modal.new_password_label" style="display: block; font-size: 0.75rem; font-weight: 700; color: var(--on-surface); opacity: 0.7; margin-bottom: 0.375rem;">New Password</label>' +
        '<div class="password-container"><input type="password" id="forceNewPwd" data-i18n-placeholder="settings.modal.new_password_placeholder" placeholder="Enter new password" style="width: 100%; padding: 0.65rem; padding-right: 2.5rem; border: 1px solid var(--outline); border-radius: 6px; background: var(--surface); color: var(--on-surface);">' +
        '<button type="button" class="pwd-toggle" data-target="forceNewPwd"><svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg></button></div>' +
        '<div data-i18n="settings.modal.password_hint" style="font-size:0.75rem;color:var(--text-muted);margin-top:0.375rem;">Must be 8+ chars, with uppercase, lowercase & a digit.</div></div>' +
        '<div class="form-group" style="text-align: left; margin-bottom: 1.5rem;">' +
        '<label for="forceConfirmPwd" data-i18n="settings.modal.confirm_password_label" style="display: block; font-size: 0.75rem; font-weight: 700; color: var(--on-surface); opacity: 0.7; margin-bottom: 0.375rem;">Confirm New Password</label>' +
        '<div class="password-container"><input type="password" id="forceConfirmPwd" data-i18n-placeholder="settings.modal.confirm_password_placeholder" placeholder="Confirm new password" style="width: 100%; padding: 0.65rem; padding-right: 2.5rem; border: 1px solid var(--outline); border-radius: 6px; background: var(--surface); color: var(--on-surface);">' +
        '<button type="button" class="pwd-toggle" data-target="forceConfirmPwd"><svg xmlns="http://www.w3.org/2000/svg" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg></button></div></div>' +
        '<button id="btn-submitForcePasswordReset" class="btn btn-primary" data-i18n="settings.modal.update_btn" style="width: 100%; padding: 0.75rem; font-size: 0.875rem;">Update and Continue</button></div>';

    document.body.appendChild(confirmModal);
    document.body.appendChild(resetModal);

    // Single wiring point for the force-reset modal (was duplicated on every page)
    document.getElementById('btn-submitForcePasswordReset')?.addEventListener('click', submitForcePasswordReset);

    // Delegated eye-toggle for password fields
    document.addEventListener('click', function(e) {
        const btn = e.target.closest('.pwd-toggle');
        if (!btn) return;
        const inp = document.getElementById(btn.dataset.target);
        if (!inp) return;
        const svg = btn.querySelector('svg');
        const eyeOpen = '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>';
        const eyeOff = '<path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19m-6.72-1.07a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/>';
        if (inp.type === 'password') {
            inp.type = 'text';
            svg.innerHTML = eyeOff;
        } else {
            inp.type = 'password';
            svg.innerHTML = eyeOpen;
        }
    });

    document.addEventListener('languageChanged', function() {
        const titleEl = document.getElementById('confirmModalTitle');
        const textEl = document.getElementById('confirmModalText');
        const cancelBtn = document.getElementById('confirmCancelBtn');
        const confirmBtn = document.getElementById('confirmConfirmBtn');
        if (cancelBtn) cancelBtn.textContent = __('settings.confirm.cancel_btn');
        if (confirmBtn) confirmBtn.textContent = __('settings.confirm.ok_btn');
        const resetTitle = document.getElementById('forceResetModalTitle');
        const resetBtn = document.getElementById('btn-submitForcePasswordReset');
        if (resetTitle) resetTitle.textContent = __('settings.modal.reset_title');
        if (resetBtn) resetBtn.textContent = __('settings.modal.update_btn');
    });
}

/**
 * Auto-detects the current page from location.pathname and highlights the correct
 * sidebar nav item and bottom-nav item. Runs once on DOMContentLoaded.
 * Path-to-key mapping lives in NAV_MAP (see highlightNav).
 */
function initNav() {
    if (document.getElementById('welcome-content')) return;
    renderLayout();
    highlightNav();
}



/* ── Document Navigation ───────────────────────────────────────────────────── */
// Registry lives on window so pages' inline scripts (which run during parse,
// before this deferred file) can register their init functions on direct load.
const _pageInitRegistry = window._pageInitRegistry = window._pageInitRegistry || {};

/**
 * Compatibility hook for page scripts from the former SPA implementation.
 * Full document navigation tears down the page and its listeners naturally.
 * @param {Function} fn - Cleanup function accepted for compatibility.
 * @returns {void}
 */
window.registerPageCleanup = function(fn) { void fn; };

/**
 * Runs the current page's registered init function from _pageInitRegistry.
 * @returns {void}
 */
function initCurrentPage() {
    const path = location.pathname.replace(/\/+$/, '');
    const key = PAGE_INIT_MAP[path];
    if (!key) return;
    if (!_pageInitRegistry[key]) {
        console.error('No page init registered for "' + key + '" (' + path + '). Page will not initialize.');
        return;
    }
    _pageInitRegistry[key]();
}

/**
 * Navigate to a page as a normal document request. Page-local scripts declare
 * top-level state, so keeping them in one document would redeclare bindings
 * when revisiting a route. Full navigation also leaves URL/history ownership
 * with the browser, including query strings and back/forward traversal.
 * @param {string} url - Document path to open (e.g. '/static/courses').
 * @returns {void}
 */
function navigateTo(url) {
    window.location.assign(url);
}

/**
 * Observes page-local `.modal-overlay.popup` dialogs for `.hidden` class changes
 * and automatically wires focus trapping and Escape-to-close.
 * @returns {void}
 */
function initModalFocusTraps() {
    if (typeof MutationObserver === 'undefined') return;
    const observer = new MutationObserver(function(mutations) {
        for (let i = 0; i < mutations.length; i++) {
            const modal = mutations[i].target;
            if (!modal || !modal.classList) continue;
            if (modal.id === 'globalConfirmModal' || modal.id === 'forceResetModal') continue;
            const isHidden = modal.classList.contains('hidden');
            if (!isHidden && !modal._focusTrap) {
                const closeFn = function() {
                    const closeBtn = modal.querySelector('.modal-close, [id^="btn-close"], [id$="CancelBtn"]')
                        || modal.querySelector('[id^="btn-cancel"], [class*="btn-close"]');
                    if (closeBtn) closeBtn.click();
                    else modal.classList.add('hidden');
                };
                modal._focusTrap = createFocusTrap(modal, document.activeElement, closeFn);
                modal._focusTrap.activate();
            } else if (isHidden && modal._focusTrap) {
                const trap = modal._focusTrap;
                modal._focusTrap = null;
                trap.deactivate();
            }
        }
    });
    document.querySelectorAll('.modal-overlay.popup').forEach(function(modal) {
        if (modal.id === 'globalConfirmModal' || modal.id === 'forceResetModal') return;
        observer.observe(modal, { attributes: true, attributeFilter: ['class'] });
    });
}

document.addEventListener('DOMContentLoaded', function() {
    try {
        initNav();
        renderModals();
        initModalFocusTraps();
        if (!document.getElementById('welcomeLangBtn') && !document.querySelector('.lang-nav-wrap')) {
            initLangPicker();
        }
    } catch(e) {
        console.error('DOMContentLoaded init error:', e);
    }

    loadTranslations(currentLang).then(function() {
        applyLanguage();
        if (document.getElementById('app-content')) {
            loadWhoAmI();
        }
        initCurrentPage();
        document.documentElement.setAttribute('data-page-ready', '');
    }).catch(function(e) {
        console.error('DOMContentLoaded loadTranslations error:', e);
        applyLanguage();
        if (document.getElementById('app-content')) {
            loadWhoAmI();
        }
        initCurrentPage();
        document.documentElement.setAttribute('data-page-ready', '');
    });
});

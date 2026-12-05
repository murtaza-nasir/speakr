// The Jobs tab of the admin page (templates/admin.html).
//
// The server filters, counts, orders and pages the jobs (GET /admin/jobs,
// src/services/admin_jobs.py); this module only asks for a page, shows it and
// sends the actions (src/services/job_actions.py). The pure helpers at the top
// carry the rules of the page (labels, durations, the filters in the address,
// when to refresh) and are tested in jobs.test.js; useAdminJobs binds them to
// the page with the Vue functions the page passes in.

import { isActiveJobState, isEndedJobState } from '../utils/recording-status.js';
import { showToast } from '../utils/toast.js';

// The states the tab shows (admin_jobs.STATES) and the status filter.
export const STATES = Object.freeze(['running', 'canceling', 'waiting', 'retrying', 'failed', 'completed']);
export const STATUS_FILTERS = Object.freeze(['running', 'waiting', 'retrying', 'failed', 'completed']);
export const QUEUES = Object.freeze(['transcription', 'summary', 'index', 'convert']);
export const SINCE_CHOICES = Object.freeze(['1h', '24h', 'all']);
export const PER_PAGE_CHOICES = Object.freeze([25, 50, 100]);
export const DEFAULT_PER_PAGE = 25;
export const BULK_LIMIT = 100;
export const REFRESH_MS = 5000;
export const MAX_REFRESH_MS = 60000;
export const HASH_PREFIX = '#jobs';
const PER_PAGE_KEY = 'speakr.adminJobs.perPage';
const AUTO_REFRESH_KEY = 'speakr.adminJobs.autoRefresh';

/** A text with a count: the key for one, the key + "Plural" for any other number (as i18n.tc). */
export const tc = (t, key, count, params = {}) => t(count === 1 ? key : `${key}Plural`, { ...params, count });

export const emptyFilters = () => ({ status: '', queue: '', job_type: '', user_id: '', user: '', q: '', since: 'all' });

// ---- labels -------------------------------------------------------------------

export const stateKey = (state) => `adminJobs.states.${STATES.includes(state) ? state : 'waiting'}`;
export const jobTypeKey = (type) => `adminJobs.types.${type}`;
export const queueKey = (queue) => `adminJobs.queues.${queue}`;
export const queueStateKey = (state) => `adminJobs.queueStates.${state}`;
export const stageKey = (stage) => `adminJobs.stages.${stage}`;

const STATE_TONES = {
    running: 'processing', canceling: 'warn', waiting: 'pending',
    retrying: 'info', failed: 'danger', completed: 'success',
};
const STATE_ICONS = {
    running: 'fa-circle-notch', canceling: 'fa-ban', waiting: 'fa-hourglass-half',
    retrying: 'fa-redo', failed: 'fa-exclamation-circle', completed: 'fa-check',
};
const QUEUE_TONES = { idle: 'pending', working: 'processing', backlog: 'warn', stalled: 'danger' };
const QUEUE_ICONS = { transcription: 'fa-microphone-lines', summary: 'fa-file-lines', index: 'fa-magnifying-glass', convert: 'fa-wave-square' };

/** The classes of the status pill of a job. */
export const stateClass = (state) => `pill-status pill-status--${STATE_TONES[state] || 'pending'} jobs-state jobs-state--${state}`;
export const stateIcon = (state) => STATE_ICONS[state] || 'fa-circle';
export const queueStateClass = (state) => `pill-status pill-status--${QUEUE_TONES[state] || 'pending'}`;
export const queueIcon = (queue) => QUEUE_ICONS[queue] || 'fa-layer-group';

// ---- times ---------------------------------------------------------------------

/** A duration as "< 1 s", "45 s", "12 min", "1 h 5 min" or "2 d 3 h". */
export const formatDuration = (seconds, t) => {
    const s = Math.max(Math.round(Number(seconds) || 0), 0);
    if (s < 1) return t('adminJobs.duration.underSecond');
    if (s < 60) return t('adminJobs.duration.seconds', { count: s });
    const minutes = Math.floor(s / 60);
    if (minutes < 60) return t('adminJobs.duration.minutes', { count: minutes });
    const hours = Math.floor(minutes / 60);
    if (hours < 48) {
        const rest = minutes % 60;
        return rest ? t('adminJobs.duration.hoursMinutes', { h: hours, m: rest }) : t('adminJobs.duration.hours', { count: hours });
    }
    const days = Math.floor(hours / 24);
    const restHours = hours % 24;
    return restHours ? t('adminJobs.duration.daysHours', { d: days, h: restHours }) : t('adminJobs.duration.days', { count: days });
};

/** Milliseconds of an ISO instant from the server (with or without Z). */
export const instantMs = (iso) => {
    if (!iso) return NaN;
    const text = String(iso);
    return Date.parse(/[zZ]|[+-]\d\d:?\d\d$/.test(text) ? text : `${text}Z`);
};

/** Whole seconds from now until an instant; 0 when it has passed. */
export const secondsUntil = (iso, nowMs) => {
    const at = instantMs(iso);
    return Number.isFinite(at) ? Math.max(Math.ceil((at - nowMs) / 1000), 0) : null;
};

/** Seconds that have passed since a moment the page took (ms), for "Updated 3 s ago". */
export const secondsSince = (thenMs, nowMs) => (thenMs ? Math.max(Math.floor((nowMs - thenMs) / 1000), 0) : null);

/**
 * The seconds a job's time column shows, counted on from the answer of the
 * server so that a running job's time moves between refreshes:
 * running: since it started; waiting: since it was queued; ended: its total.
 */
export const timeSeconds = (job, elapsedSeconds = 0) => {
    const extra = Math.max(Number(elapsedSeconds) || 0, 0);
    if (job.state === 'running' || job.state === 'canceling') return (job.run_seconds || 0) + extra;
    if (job.state === 'waiting' || job.state === 'retrying') return (job.age_seconds || 0) + extra;
    return job.total_seconds != null ? job.total_seconds : job.run_seconds;
};

/** A running job past its stuck threshold, counted on like timeSeconds. */
export const isStuck = (job, elapsedSeconds = 0) => (job.state === 'running' || job.state === 'canceling')
    && timeSeconds(job, elapsedSeconds) > (job.stuck_after_seconds || Infinity);

// ---- the progress column ----------------------------------------------------------

/**
 * What the progress column says: { text, percent } (percent null when no
 * number is known).
 * running: the stage ("Transcribing"), with the service detail and the bar;
 * waiting: "#3 in queue · waiting 4 min"; retrying: "Attempt 2, next in 40 s";
 * canceling: "Canceling"; ended: ''.
 */
export const progressInfo = (job, t, nowMs, elapsedSeconds = 0) => {
    if (job.state === 'running') {
        const stage = job.stage ? t(stageKey(job.stage)) : t('adminJobs.states.running');
        let detail = job.stage_detail ? t(`adminJobs.stageDetails.${job.stage_detail}`) : '';
        // A detail that only repeats the stage ("Transcribing · transcribing") is left out.
        if (detail.toLowerCase() === stage.toLowerCase()) detail = '';
        let percent = null;
        let parts = '';
        if (job.progress && job.progress.fraction != null) percent = Math.round(job.progress.fraction * 100);
        else if (job.progress && job.progress.total) {
            percent = Math.round((job.progress.done / job.progress.total) * 100);
            parts = t('adminJobs.partsOf', { done: job.progress.done, total: job.progress.total });
        }
        return { text: [stage, detail, parts].filter(Boolean).join(' · '), percent };
    }
    if (job.state === 'canceling') return { text: t('adminJobs.canceling'), percent: null };
    if (job.state === 'retrying') {
        const wait = secondsUntil(job.next_attempt_at, nowMs);
        const attempt = attemptOf(job);
        return {
            text: wait ? t('adminJobs.nextAttemptIn', { attempt, time: formatDuration(wait, t) })
                : t('adminJobs.nextAttemptDue', { attempt }),
            percent: null,
        };
    }
    if (job.state === 'waiting') {
        const waited = formatDuration(timeSeconds(job, elapsedSeconds), t);
        return {
            text: job.position ? t('adminJobs.inQueue', { position: job.position, time: waited })
                : t('adminJobs.waitingFor', { time: waited }),
            percent: null,
        };
    }
    return { text: '', percent: null };
};

/** The attempt a job is on, or ended with: one count for the row, the drawer
 * and the timeline (admin_jobs.serialize). `attempts` is the number that failed. */
export const attemptOf = (job) => (job.attempt != null ? job.attempt
    : job.state === 'failed' ? Math.max(job.attempts || 0, 1) : (job.attempts || 0) + 1);

/** The attempts line of the drawer. */
export const retryPolicy = (job, t) => {
    const attempt = attemptOf(job);
    if (job.state === 'failed') {
        if (job.error_kind !== 'temporary') return t('adminJobs.drawer.policyPermanent');
        return tc(t, 'adminJobs.drawer.policyTemporary', attempt, { retries: attempt - 1 });
    }
    return attempt > 1 ? t('adminJobs.drawer.attemptsSoFar', { attempt, max: job.max_attempts }) : '';
};

/** The first line of an error, for the table. */
export const firstLine = (text) => String(text || '').split(/\r?\n/)[0];

// ---- the overview -----------------------------------------------------------------

/** The worker slots of a queue card: one entry per worker, busy or free,
 * and one per running job past the number of workers. */
export const workerSlots = (card) => {
    const workers = Math.max(Number(card.workers) || 0, 0);
    const running = Math.max(Number(card.running) || 0, 0);
    return Array.from({ length: Math.max(workers, running) }, (_, i) => (i < running ? 'busy' : 'free'));
};

/** The tab label's marks: the failures of the last 24 hours and a stalled queue. */
export const tabMarks = (overview) => ({
    failed: overview && overview.totals ? overview.totals.failed_24h || 0 : 0,
    stalled: !!(overview && overview.stalled),
});

// ---- the filters in the address ------------------------------------------------------

/** The filters, page and page size as the hash of the address: "#jobs?status=failed&page=2". */
export const buildHash = (filters, page = 1) => {
    const params = new URLSearchParams();
    for (const name of ['status', 'queue', 'job_type', 'user_id', 'user', 'q']) {
        const value = filters[name];
        if (value !== '' && value != null) params.set(name, String(value));
    }
    if (filters.since && filters.since !== 'all') params.set('since', filters.since);
    if (page > 1) params.set('page', String(page));
    const query = params.toString();
    return query ? `${HASH_PREFIX}?${query}` : HASH_PREFIX;
};

/** { filters, page } from a hash, or null when it is not the Jobs tab's. Unknown values are dropped. */
export const parseHash = (hash) => {
    const text = String(hash || '');
    if (text !== HASH_PREFIX && !text.startsWith(`${HASH_PREFIX}?`)) return null;
    const params = new URLSearchParams(text.slice(HASH_PREFIX.length + 1));
    const filters = emptyFilters();
    const status = params.get('status');
    if (STATUS_FILTERS.includes(status)) filters.status = status;
    const queue = params.get('queue');
    if (QUEUES.includes(queue)) filters.queue = queue;
    const jobType = params.get('job_type');
    if (jobType && /^[a-z_]{1,40}$/.test(jobType)) filters.job_type = jobType;
    const userId = params.get('user_id');
    if (userId && /^\d{1,10}$/.test(userId)) {
        filters.user_id = userId;
        filters.user = (params.get('user') || '').slice(0, 80);
    }
    filters.q = (params.get('q') || '').slice(0, 40);
    const since = params.get('since');
    if (SINCE_CHOICES.includes(since)) filters.since = since;
    const page = Number.parseInt(params.get('page') || '1', 10);
    return { filters, page: Number.isFinite(page) && page > 0 ? page : 1 };
};

/** Whether any filter narrows the list. */
export const filtersActive = (filters) => !!(filters.status || filters.queue || filters.job_type
    || filters.user_id || (filters.q || '').trim() || (filters.since && filters.since !== 'all'));

/** The number of filters other than the status chips (the phone's Filters button). */
export const sheetFilterCount = (filters) => ['queue', 'job_type', 'user_id'].filter((name) => filters[name]).length
    + ((filters.q || '').trim() ? 1 : 0) + (filters.since && filters.since !== 'all' ? 1 : 0);

/** The query string of GET /admin/jobs. */
export const listParams = (filters, page, perPage) => {
    const params = new URLSearchParams();
    for (const name of ['status', 'queue', 'job_type', 'user_id']) {
        if (filters[name]) params.set(name, String(filters[name]));
    }
    if ((filters.q || '').trim()) params.set('q', filters.q.trim());
    if (filters.since && filters.since !== 'all') params.set('since', filters.since);
    params.set('page', String(page || 1));
    params.set('per_page', String(perPage || DEFAULT_PER_PAGE));
    return params;
};

/** The filters of a clear or a retry of the selection (POST /admin/jobs/clear). */
export const clearFilters = (filters) => {
    const out = {};
    for (const name of ['queue', 'job_type', 'user_id']) if (filters[name]) out[name] = filters[name];
    if ((filters.q || '').trim()) out.q = filters.q.trim();
    if (filters.since && filters.since !== 'all') out.since = filters.since;
    return out;
};

/** The search box takes "#123" or "job 123" (a job), "rec 456" (a recording) or a number (either). */
export const searchKind = (text) => {
    const value = String(text || '').trim().toLowerCase();
    if (!value) return 'none';
    if (/^#\s*\d+$/.test(value) || /^(?:job|j)\s*#?\s*\d+$/.test(value)) return 'job';
    if (/^(?:recording|rec|r)\s*#?\s*\d+$/.test(value)) return 'recording';
    if (/^\d+$/.test(value)) return 'any';
    return 'invalid';
};

/** A page size the page offers. */
export const perPageOf = (value) => (PER_PAGE_CHOICES.includes(Number(value)) ? Number(value) : DEFAULT_PER_PAGE);

// ---- refresh -------------------------------------------------------------------

/** Whether the timer may read the list now. */
export const shouldRefresh = ({ enabled, active, visible, dialogOpen, busy }) => !!(enabled && active && visible && !dialogOpen && !busy);

/** The wait before the next read: 5 s, doubled after each failed read, at most a minute. */
export const refreshDelay = (failures) => Math.min(REFRESH_MS * 2 ** Math.max(Number(failures) || 0, 0), MAX_REFRESH_MS);

// ---- actions --------------------------------------------------------------------

export const ROW_ACTIONS = Object.freeze(['retry', 'retry_now', 'cancel', 'delete']);
// The actions that ask first.
export const CONFIRMED = Object.freeze(['cancel', 'delete']);

/** The jobs of a selection the action applies to (by the actions the server allows each). */
export const eligible = (jobs, action) => jobs.filter((job) => job.actions && job.actions[action]);

/** The toast after a bulk action or a retry of the failures: "Retried 5. Skipped 2: <reason>." */
export const bulkMessage = (action, result, t) => {
    const done = (result.done || []).length;
    const skipped = result.skipped || [];
    const parts = [t(`adminJobs.bulk.done.${action}`, { count: done })];
    if (skipped.length) {
        const reasons = [...new Set(skipped.map((entry) => entry.error).filter(Boolean))].join('; ');
        parts.push(reasons ? t('adminJobs.bulk.skippedWhy', { count: skipped.length, reasons })
            : t('adminJobs.bulk.skipped', { count: skipped.length }));
    }
    return parts.join(' ');
};

/** The confirmation of an action on one or more jobs, for window.confirmDialog. */
export const confirmation = (action, jobs, t) => {
    const count = jobs.length;
    if (action === 'cancel') {
        const running = jobs.filter((job) => job.state === 'running').length;
        return {
            title: tc(t, 'adminJobs.confirm.cancelTitle', count),
            message: tc(t, running ? 'adminJobs.confirm.cancelRunning' : 'adminJobs.confirm.cancelWaiting', count),
            confirmLabel: t('adminJobs.actions.cancel'),
            cancelLabel: t('adminJobs.confirm.keep'),
            danger: true,
        };
    }
    const uploads = jobs.filter((job) => job.state === 'failed' && job.is_new_upload).length;
    return {
        title: tc(t, 'adminJobs.confirm.deleteTitle', count),
        message: tc(t, 'adminJobs.confirm.deleteMessage', count),
        // One job: "This job is ..."; several: "{{count}} of these jobs are ...".
        warning: !uploads ? '' : count === 1 ? t('adminJobs.confirm.deleteUploads', { count: 1 })
            : t('adminJobs.confirm.deleteUploadsPlural', { count: uploads }),
        confirmLabel: t('adminJobs.actions.delete'),
        danger: true,
    };
};

/** The order of focus for the arrow keys in the list. */
export const nextIndex = (index, key, length) => {
    if (!length) return -1;
    if (key === 'ArrowDown') return Math.min(index + 1, length - 1);
    if (key === 'ArrowUp') return Math.max(index - 1, 0);
    if (key === 'Home') return 0;
    if (key === 'End') return length - 1;
    return index;
};

export { isActiveJobState, isEndedJobState };

// ---- the tab ---------------------------------------------------------------------

const storage = {
    get(key) { try { return window.localStorage.getItem(key); } catch (e) { return null; } },
    set(key, value) { try { window.localStorage.setItem(key, value); } catch (e) { /* private mode */ } },
};

const csrfHeaders = () => {
    const token = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers['X-CSRFToken'] = token;
    return headers;
};

const errorText = async (response, t) => {
    try {
        const body = await response.json();
        if (body && body.error) return body.error;
    } catch (e) { /* not JSON */ }
    return t('adminJobs.actionFailed');
};

/**
 * The state and handlers of the tab. deps: { ref, computed, watch, nextTick,
 * t, activeTab, enabled (false for a group administrator), formatDate,
 * formatNumber, openUser(username) }. Every name it returns starts with
 * "jobs" so that it sits beside the other tabs in the page's setup().
 */
export function useAdminJobs(deps) {
    const { ref, computed, watch, nextTick, t, activeTab } = deps;
    const enabled = deps.enabled !== false;
    const formatDate = deps.formatDate || ((iso) => iso || '');
    const formatNumber = deps.formatNumber || ((n) => String(n));

    const jobsList = ref([]);
    const jobsCounts = ref({ all: 0, running: 0, waiting: 0, retrying: 0, failed: 0, completed: 0, temporary_failed: 0 });
    const jobsPagination = ref({ page: 1, per_page: DEFAULT_PER_PAGE, total: 0, pages: 1, has_prev: false, has_next: false });
    const jobsFilters = ref(emptyFilters());
    const jobsPage = ref(1);
    const jobsPerPage = ref(perPageOf(storage.get(PER_PAGE_KEY)));
    const jobsOverview = ref(null);
    const jobsLoading = ref(false);
    const jobsLoaded = ref(false);
    const jobsRefreshError = ref(false);
    const jobsUpdatedAt = ref(0);
    const jobsNow = ref(Date.now());
    const jobsAutoRefresh = ref(storage.get(AUTO_REFRESH_KEY) !== 'false');
    const jobsSelected = ref([]);
    const jobsDrawer = ref(null);
    const jobsDrawerLoading = ref(false);
    const jobsDrawerError = ref(false);
    const jobsSheetOpen = ref(false);
    const jobsBusy = ref({});
    const jobsMenuFor = ref(null);
    const jobsUserSuggestions = ref([]);
    const jobsUserInput = ref('');
    const jobsSearchInput = ref('');
    const jobsIsPhone = ref(false);
    const jobsAnnouncement = ref('');

    let failures = 0;
    let request = 0;
    let timer = null;
    let dialogs = 0;
    let drawerReturn = null;
    let searchTimer = null;
    let userTimer = null;
    let applyingHash = false;
    let readAt = Date.now();

    const visible = () => typeof document === 'undefined' || document.visibilityState !== 'hidden';
    const isActive = () => enabled && activeTab.value === 'jobs';

    // ---- reading ------------------------------------------------------------

    const loadOverview = async () => {
        if (!enabled) return;
        try {
            const response = await fetch('/admin/jobs/overview');
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            jobsOverview.value = await response.json();
        } catch (error) {
            console.error('Error loading the job overview:', error);
            throw error;
        }
    };

    const loadJobs = async ({ quiet = false } = {}) => {
        if (!enabled) return;
        const mine = ++request;
        if (!quiet) jobsLoading.value = true;
        try {
            const params = listParams(jobsFilters.value, jobsPage.value, jobsPerPage.value);
            const [response] = await Promise.all([fetch('/admin/jobs?' + params.toString()), loadOverview()]);
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (mine !== request) return;
            jobsList.value = data.jobs || [];
            jobsCounts.value = data.counts || jobsCounts.value;
            jobsPagination.value = data.pagination || jobsPagination.value;
            if (jobsPagination.value.page && jobsPagination.value.page !== jobsPage.value) {
                jobsPage.value = jobsPagination.value.page;
            }
            // The selection keeps the jobs still on the page.
            const ids = new Set(jobsList.value.map((job) => job.id));
            jobsSelected.value = jobsSelected.value.filter((id) => ids.has(id));
            jobsRefreshError.value = false;
            jobsLoaded.value = true;
            jobsUpdatedAt.value = Date.now();
            readAt = Date.now();
            failures = 0;
            if (jobsDrawer.value && !jobsDrawerLoading.value) refreshDrawer();
        } catch (error) {
            if (mine !== request) return;
            console.error('Error loading the jobs:', error);
            failures += 1;
            // The last answer stays on the page.
            jobsRefreshError.value = true;
        } finally {
            if (mine === request) jobsLoading.value = false;
        }
    };

    // ---- the timer --------------------------------------------------------------

    const schedule = () => {
        if (timer) clearTimeout(timer);
        timer = null;
        if (!isActive()) return;
        timer = setTimeout(async () => {
            timer = null;
            if (shouldRefresh({ enabled: jobsAutoRefresh.value, active: isActive(), visible: visible(),
                dialogOpen: dialogs > 0 || jobsSheetOpen.value, busy: jobsLoading.value })) {
                await loadJobs({ quiet: true });
            }
            schedule();
        }, refreshDelay(failures));
    };

    let ticker = null;
    const startTicker = () => {
        if (ticker || typeof setInterval !== 'function') return;
        ticker = setInterval(() => { jobsNow.value = Date.now(); }, 1000);
    };
    const stopTicker = () => { if (ticker) clearInterval(ticker); ticker = null; };

    const jobsRefresh = async () => {
        await loadJobs();
        schedule();
    };

    const elapsed = () => Math.max((jobsNow.value - readAt) / 1000, 0);

    // ---- the address ------------------------------------------------------------

    const writeHash = () => {
        if (!isActive() || applyingHash || typeof history === 'undefined') return;
        const hash = buildHash(jobsFilters.value, jobsPage.value);
        if (location.hash !== hash) history.replaceState(null, '', location.pathname + location.search + hash);
    };

    const readHash = () => {
        const parsed = parseHash(typeof location === 'undefined' ? '' : location.hash);
        if (!parsed) return false;
        applyingHash = true;
        jobsFilters.value = parsed.filters;
        jobsPage.value = parsed.page;
        jobsUserInput.value = parsed.filters.user || (parsed.filters.user_id ? `#${parsed.filters.user_id}` : '');
        jobsSearchInput.value = parsed.filters.q;
        applyingHash = false;
        return true;
    };

    // ---- the filters -----------------------------------------------------------------

    const setFilters = (changes) => {
        jobsFilters.value = { ...jobsFilters.value, ...changes };
        jobsPage.value = 1;
        jobsSelected.value = [];
    };

    const jobsSetStatus = (status) => setFilters({ status: jobsFilters.value.status === status ? '' : status });
    const jobsSetQueue = (queue) => setFilters({ queue, job_type: '' });
    const jobsSetJobType = (jobType) => setFilters({ job_type: jobType });
    const jobsSetSince = (since) => setFilters({ since: SINCE_CHOICES.includes(since) ? since : 'all' });
    const jobsFilterQueueCard = (queue) => setFilters({ queue: jobsFilters.value.queue === queue ? '' : queue, job_type: '' });
    const jobsFilterQueueFailures = (queue) => setFilters({ queue, job_type: '', status: 'failed', since: '24h' });
    const jobsSetUser = (user) => {
        jobsUserInput.value = user ? user.username : '';
        jobsUserSuggestions.value = [];
        setFilters({ user_id: user ? String(user.id) : '', user: user ? user.username : '' });
    };
    const jobsFilterByOwner = (job) => jobsSetUser({ id: job.user_id, username: job.username });
    const jobsClearFilters = () => {
        jobsUserInput.value = '';
        jobsSearchInput.value = '';
        jobsFilters.value = emptyFilters();
        jobsPage.value = 1;
        jobsSelected.value = [];
    };
    const jobsShowFailures = () => {
        jobsClearFilters();
        jobsFilters.value = { ...emptyFilters(), status: 'failed' };
        activeTab.value = 'jobs';
    };
    const jobsShowStatus = (status) => {
        jobsClearFilters();
        jobsFilters.value = { ...emptyFilters(), status };
        activeTab.value = 'jobs';
    };

    const jobsSearchKind = computed(() => searchKind(jobsSearchInput.value));
    const jobsOnSearchInput = () => {
        if (searchTimer) clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            const kind = searchKind(jobsSearchInput.value);
            if (kind === 'invalid') return;
            if ((jobsFilters.value.q || '') !== jobsSearchInput.value.trim()) setFilters({ q: jobsSearchInput.value.trim() });
        }, 350);
    };

    // The user filter: suggestions from the user list, by part of the name.
    const jobsOnUserInput = () => {
        if (userTimer) clearTimeout(userTimer);
        const text = jobsUserInput.value.trim();
        if (!text) {
            jobsUserSuggestions.value = [];
            if (jobsFilters.value.user_id) setFilters({ user_id: '', user: '' });
            return;
        }
        userTimer = setTimeout(async () => {
            try {
                const params = new URLSearchParams({ search: text, per_page: '8', page: '1' });
                const response = await fetch('/admin/users?' + params.toString());
                if (!response.ok) return;
                const data = await response.json();
                if (jobsUserInput.value.trim() !== text) return;
                jobsUserSuggestions.value = (data.users || []).map((user) => ({ id: user.id, username: user.username }));
                const exact = jobsUserSuggestions.value.find((user) => user.username.toLowerCase() === text.toLowerCase());
                if (exact && String(exact.id) !== String(jobsFilters.value.user_id)) jobsSetUser(exact);
            } catch (error) {
                console.error('Error searching users:', error);
            }
        }, 250);
    };
    const jobsUserKeydown = (event) => {
        if (event.key === 'Enter' && jobsUserSuggestions.value.length) {
            event.preventDefault();
            jobsSetUser(jobsUserSuggestions.value[0]);
        } else if (event.key === 'Escape') {
            jobsUserSuggestions.value = [];
        }
    };

    const jobsHasFilters = computed(() => filtersActive(jobsFilters.value));
    const jobsSheetCount = computed(() => sheetFilterCount(jobsFilters.value));
    const jobsTypeOptions = computed(() => {
        const cards = (jobsOverview.value && jobsOverview.value.queues) || [];
        const queues = jobsFilters.value.queue ? cards.filter((card) => card.name === jobsFilters.value.queue) : cards;
        return queues.flatMap((card) => (card.job_types || []).map((type) => ({ value: type, queue: card.name })));
    });
    const jobsChips = computed(() => [
        { value: '', key: 'adminJobs.filters.all', count: jobsCounts.value.all },
        ...STATUS_FILTERS.map((status) => ({ value: status, key: stateKey(status), count: jobsCounts.value[status] || 0 })),
    ]);

    // ---- the page and its size ------------------------------------------------------------

    const jobsGoPage = (page) => {
        const pages = jobsPagination.value.pages || 1;
        const target = Math.min(Math.max(page, 1), pages);
        if (target === jobsPage.value) return;
        jobsPage.value = target;
        jobsSelected.value = [];
    };
    const jobsSetPerPage = (value) => {
        jobsPerPage.value = perPageOf(value);
        storage.set(PER_PAGE_KEY, String(jobsPerPage.value));
        jobsPage.value = 1;
    };
    const jobsToggleAuto = () => {
        jobsAutoRefresh.value = !jobsAutoRefresh.value;
        storage.set(AUTO_REFRESH_KEY, String(jobsAutoRefresh.value));
        schedule();
    };
    const jobsUpdatedLabel = computed(() => {
        const seconds = secondsSince(jobsUpdatedAt.value, jobsNow.value);
        if (seconds == null) return '';
        return seconds < 2 ? t('adminJobs.updatedNow') : t('adminJobs.updatedAgo', { time: formatDuration(seconds, t) });
    });

    // ---- selection ------------------------------------------------------------------

    const jobsIsSelected = (job) => jobsSelected.value.includes(job.id);
    const jobsToggleSelect = (job) => {
        jobsSelected.value = jobsIsSelected(job) ? jobsSelected.value.filter((id) => id !== job.id)
            : [...jobsSelected.value, job.id];
    };
    const jobsAllSelected = computed(() => jobsList.value.length > 0 && jobsList.value.every((job) => jobsSelected.value.includes(job.id)));
    const jobsSomeSelected = computed(() => jobsSelected.value.length > 0 && !jobsAllSelected.value);
    const jobsToggleAll = () => {
        jobsSelected.value = jobsAllSelected.value ? [] : jobsList.value.map((job) => job.id);
    };
    const jobsClearSelection = () => { jobsSelected.value = []; };
    const selectedJobs = computed(() => jobsList.value.filter((job) => jobsSelected.value.includes(job.id)));
    const jobsBulkCounts = computed(() => Object.fromEntries(ROW_ACTIONS.map((action) => [action, eligible(selectedJobs.value, action).length])));

    // ---- actions -----------------------------------------------------------------------

    const ask = async (options) => {
        dialogs += 1;
        try {
            return await window.confirmDialog(options);
        } finally {
            dialogs -= 1;
        }
    };

    const ROUTES = {
        retry: (id) => ['POST', `/admin/jobs/${id}/retry`],
        retry_now: (id) => ['POST', `/admin/jobs/${id}/retry-now`],
        cancel: (id) => ['POST', `/admin/jobs/${id}/cancel`],
        delete: (id) => ['DELETE', `/admin/jobs/${id}`],
    };

    const replaceRow = (id, row) => {
        const index = jobsList.value.findIndex((job) => job.id === id);
        if (index < 0) return;
        const next = jobsList.value.slice();
        if (row) next.splice(index, 1, row);
        else next.splice(index, 1);
        jobsList.value = next;
    };

    const jobsAct = async (job, action) => {
        jobsMenuFor.value = null;
        if (!job || !job.actions || !job.actions[action] || jobsBusy.value[job.id]) return;
        if (CONFIRMED.includes(action) && !(await ask(confirmation(action, [job], t)))) return;
        jobsBusy.value = { ...jobsBusy.value, [job.id]: action };
        try {
            const [method, url] = ROUTES[action](job.id);
            const response = await fetch(url, { method, headers: csrfHeaders(), body: method === 'POST' ? '{}' : undefined });
            if (!response.ok) {
                showToast(await errorText(response, t), 'fa-exclamation-circle', 5000, 'error');
                await loadJobs({ quiet: true });
                return;
            }
            const data = await response.json();
            replaceRow(job.id, data.job || null);
            if (jobsDrawer.value && jobsDrawer.value.id === job.id) {
                if (data.job) refreshDrawer();
                else jobsCloseDrawer();
            }
            showToast(data.message || t('adminJobs.done'), 'fa-check-circle', 3000, 'success');
            jobsAnnouncement.value = data.message || '';
            loadJobs({ quiet: true });
        } catch (error) {
            console.error('Job action failed:', error);
            showToast(t('adminJobs.actionFailed'), 'fa-exclamation-circle', 5000, 'error');
        } finally {
            const next = { ...jobsBusy.value };
            delete next[job.id];
            jobsBusy.value = next;
        }
    };

    const postJson = async (url, body) => {
        const response = await fetch(url, { method: 'POST', headers: csrfHeaders(), body: JSON.stringify(body) });
        if (!response.ok) throw new Error(await errorText(response, t));
        return response.json();
    };

    const jobsBulk = async (action) => {
        const targets = eligible(selectedJobs.value, action);
        if (!targets.length) return;
        if (CONFIRMED.includes(action) && !(await ask(confirmation(action, targets, t)))) return;
        jobsBusy.value = { ...jobsBusy.value, bulk: action };
        try {
            const result = await postJson('/admin/jobs/bulk', { action, ids: targets.map((job) => job.id).slice(0, BULK_LIMIT) });
            const skippedCount = (result.skipped || []).length;
            showToast(bulkMessage(action, result, t), skippedCount ? 'fa-exclamation-triangle' : 'fa-check-circle',
                skippedCount ? 8000 : 3000, skippedCount ? 'warning' : 'success');
            jobsSelected.value = [];
        } catch (error) {
            showToast(error.message || t('adminJobs.actionFailed'), 'fa-exclamation-circle', 5000, 'error');
        } finally {
            const next = { ...jobsBusy.value };
            delete next.bulk;
            jobsBusy.value = next;
            await loadJobs({ quiet: true });
        }
    };

    // Clear completed, clear failed, retry the temporary failures: all the
    // jobs of the filtered list, not only the page.
    const jobsClear = async (kind) => {
        const counts = jobsCounts.value;
        const count = kind === 'retry_temporary' ? counts.temporary_failed : counts[kind];
        if (!count) return;
        const filtered = jobsHasFilters.value && Object.keys(clearFilters(jobsFilters.value)).length > 0;
        const confirmed = await ask({
            title: t(`adminJobs.clear.${kind}Title`),
            message: t(filtered ? `adminJobs.clear.${kind}Filtered` : `adminJobs.clear.${kind}All`, { count }),
            confirmLabel: t(`adminJobs.clear.${kind}Confirm`, { count }),
            danger: kind !== 'retry_temporary',
        });
        if (!confirmed) return;
        jobsBusy.value = { ...jobsBusy.value, clear: kind };
        try {
            const body = kind === 'retry_temporary'
                ? { status: 'failed', action: 'retry', temporary_only: true, filters: clearFilters(jobsFilters.value) }
                : { status: kind, filters: clearFilters(jobsFilters.value) };
            const result = await postJson('/admin/jobs/clear', body);
            if (kind === 'retry_temporary') {
                const skippedCount = (result.skipped || []).length;
                showToast(bulkMessage('retry', result, t), skippedCount ? 'fa-exclamation-triangle' : 'fa-check-circle',
                    skippedCount ? 8000 : 3000, skippedCount ? 'warning' : 'success');
            } else {
                showToast(t('adminJobs.clear.cleared', { count: result.count || 0 }), 'fa-check-circle', 3000, 'success');
            }
            jobsSelected.value = [];
        } catch (error) {
            showToast(error.message || t('adminJobs.actionFailed'), 'fa-exclamation-circle', 5000, 'error');
        } finally {
            const next = { ...jobsBusy.value };
            delete next.clear;
            jobsBusy.value = next;
            await loadJobs({ quiet: true });
        }
    };

    // A clear or retry acts on the filtered list, under any status chip but
    // another one: Clear completed is not offered while Failed is chosen.
    const jobsOffersCompleted = computed(() => !!jobsCounts.value.completed
        && (!jobsFilters.value.status || jobsFilters.value.status === 'completed'));
    const jobsOffersFailed = computed(() => !!jobsCounts.value.failed
        && (!jobsFilters.value.status || jobsFilters.value.status === 'failed'));
    const jobsOffersRetryTemporary = computed(() => !!jobsCounts.value.temporary_failed && jobsOffersFailed.value);
    const jobsClearCompleted = () => jobsClear('completed');
    const jobsClearFailed = () => jobsClear('failed');
    const jobsRetryTemporary = () => jobsClear('retry_temporary');
    const jobsShowRunning = () => jobsShowStatus('running');
    const jobsShowWaiting = () => jobsShowStatus('waiting');

    const jobsCopy = async (text, label) => {
        try {
            await navigator.clipboard.writeText(String(text));
            showToast(t('adminJobs.copied', { what: label }), 'fa-check-circle', 2000, 'success');
        } catch (error) {
            showToast(t('adminJobs.copyFailed'), 'fa-exclamation-circle', 4000, 'error');
        }
        jobsMenuFor.value = null;
    };

    const jobsToggleMenu = (job) => { jobsMenuFor.value = jobsMenuFor.value === job.id ? null : job.id; };
    const jobsOpenOwner = (job) => {
        jobsCloseDrawer();
        if (deps.openUser) deps.openUser(job.username);
    };

    // ---- the drawer ------------------------------------------------------------------

    async function refreshDrawer() {
        const id = jobsDrawer.value && jobsDrawer.value.id;
        if (!id) return;
        try {
            const response = await fetch(`/admin/jobs/${id}`);
            if (response.status === 404) {
                jobsDrawer.value = { ...jobsDrawer.value, gone: true, actions: {} };
                return;
            }
            if (!response.ok) throw new Error(`HTTP ${response.status}`);
            const data = await response.json();
            if (jobsDrawer.value && jobsDrawer.value.id === id) jobsDrawer.value = data.job;
            jobsDrawerError.value = false;
        } catch (error) {
            console.error('Error loading the job:', error);
            jobsDrawerError.value = true;
        }
    }

    const jobsOpenJob = async (job, event) => {
        if (event && event.target && event.target.closest && event.target.closest('button, a, input, label, select')) return;
        drawerReturn = (event && event.currentTarget) || (typeof document !== 'undefined' ? document.activeElement : null);
        jobsMenuFor.value = null;
        jobsDrawer.value = { ...job };
        jobsDrawerLoading.value = true;
        jobsDrawerError.value = false;
        try {
            await refreshDrawer();
        } finally {
            jobsDrawerLoading.value = false;
        }
        if (nextTick) {
            await nextTick();
            const close = document.querySelector('[data-jobs-drawer] [data-jobs-drawer-close]');
            if (close) close.focus();
        }
    };

    const jobsOpenOther = (other) => jobsOpenJob({ id: other.id, job_type: other.job_type, state: other.state, actions: {} });

    function jobsCloseDrawer() {
        if (!jobsDrawer.value) return;
        jobsDrawer.value = null;
        const back = drawerReturn;
        drawerReturn = null;
        if (back && typeof back.focus === 'function' && document.contains(back)) {
            try { back.focus({ preventScroll: true }); } catch (e) { /* gone */ }
        }
    }

    // ---- the keyboard -----------------------------------------------------------------

    const jobsRowKeydown = (event, job, index) => {
        if (event.target !== event.currentTarget) return;
        if (event.key === 'Enter') {
            event.preventDefault();
            jobsOpenJob(job, event);
        } else if (event.key === ' ') {
            event.preventDefault();
            jobsToggleSelect(job);
        } else if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
            event.preventDefault();
            const rows = event.currentTarget.parentElement.querySelectorAll('[data-jobs-row]');
            const target = rows[nextIndex(index, event.key, rows.length)];
            if (target) target.focus();
        }
    };

    const onKeydown = (event) => {
        if (!isActive() || event.key !== 'Escape' || dialogs > 0) return;
        if (jobsMenuFor.value != null) { jobsMenuFor.value = null; return; }
        if (jobsSheetOpen.value) { jobsSheetOpen.value = false; return; }
        if (jobsDrawer.value) { event.preventDefault(); jobsCloseDrawer(); }
    };

    const onClick = (event) => {
        if (jobsMenuFor.value == null) return;
        if (!event.target.closest || !event.target.closest('[data-jobs-menu]')) jobsMenuFor.value = null;
    };

    // ---- display helpers for the template ------------------------------------------------

    const jobsElapsed = () => elapsed();
    const jobsProgress = (job) => progressInfo(job, t, jobsNow.value, elapsed());
    const jobsTime = (job) => {
        const seconds = timeSeconds(job, elapsed());
        return seconds == null ? '' : formatDuration(seconds, t);
    };
    const jobsTimeTitle = (job) => {
        if (job.state === 'running' || job.state === 'canceling') return t('adminJobs.time.running');
        if (job.state === 'waiting' || job.state === 'retrying') return t('adminJobs.time.waiting');
        return t('adminJobs.time.total');
    };
    const jobsIsStuck = (job) => isStuck(job, elapsed());
    const jobsStuckAfter = (job) => formatDuration(job.stuck_after_seconds || 0, t);
    const jobsStateLabel = (job) => t(stateKey(job.state));
    const jobsStateClass = (job) => stateClass(job.state) + (job.state === 'running' && isStuck(job, elapsed()) ? ' jobs-state--stuck' : '');
    const jobsStateIcon = (job) => stateIcon(job.state);
    const jobsTypeLabel = (type) => t(jobTypeKey(type));
    const jobsQueueLabel = (queue) => t(queueKey(queue));
    const jobsQueueIcon = (queue) => queueIcon(queue);
    const jobsQueueStateClass = (card) => queueStateClass(card.state);
    const jobsQueueStateLabel = (card) => t(queueStateKey(card.state));
    const jobsSlots = (card) => workerSlots(card);
    const jobsOldest = (card) => (card.oldest_waiting_seconds != null
        ? t('adminJobs.overview.oldest', { time: formatDuration(card.oldest_waiting_seconds + elapsed(), t) }) : '');
    const jobsErrorKind = (job) => (job.error_kind ? t(`adminJobs.errorKinds.${job.error_kind}`) : '');
    const jobsFirstLine = (job) => firstLine(job.error);
    const jobsDate = (iso) => (iso ? formatDate(iso) : '');
    const jobsNumber = (n) => formatNumber(n || 0);
    const jobsRetryPolicy = (job) => retryPolicy(job, t);
    const jobsTimelineLabel = (step) => {
        if (step.event === 'attempts_failed') return t('adminJobs.timeline.attemptsFailed', { count: step.count });
        if (step.event === 'started' || step.event === 'next_attempt') return t(`adminJobs.timeline.${step.event}`, { attempt: step.attempt });
        return t(`adminJobs.timeline.${step.event}`);
    };
    const jobsTabMarks = computed(() => tabMarks(jobsOverview.value));
    const jobsTabFailedLabel = computed(() => tc(t, 'adminJobs.tabFailed', jobsTabMarks.value.failed));
    const jobsTotals = computed(() => (jobsOverview.value && jobsOverview.value.totals) || { running: 0, waiting: 0, failed_24h: 0, completed_24h: 0 });
    const jobsEmptyText = computed(() => (jobsHasFilters.value ? t('adminJobs.empty.filtered') : t('adminJobs.empty.none')));
    const jobsRange = computed(() => {
        const p = jobsPagination.value;
        if (!p.total) return '';
        const first = (p.page - 1) * p.per_page + 1;
        return t('adminJobs.range', { first: formatNumber(first), last: formatNumber(Math.min(p.page * p.per_page, p.total)), total: formatNumber(p.total) });
    });

    // ---- wiring -----------------------------------------------------------------------

    if (enabled) {
        watch(jobsFilters, () => {
            writeHash();
            if (isActive()) jobsRefresh();
        }, { deep: true });
        watch(jobsPage, () => {
            writeHash();
            if (isActive()) jobsRefresh();
        });
        watch(jobsPerPage, () => { if (isActive()) jobsRefresh(); });
        watch(activeTab, (tab, before) => {
            if (tab === 'jobs') {
                writeHash();
                startTicker();
                jobsRefresh();
            } else {
                if (before === 'jobs' && typeof location !== 'undefined' && location.hash.startsWith(HASH_PREFIX)) {
                    history.replaceState(null, '', location.pathname + location.search);
                }
                jobsCloseDrawer();
                stopTicker();
                schedule();
            }
        });
        if (typeof document !== 'undefined') {
            document.addEventListener('keydown', onKeydown);
            document.addEventListener('click', onClick, true);
            document.addEventListener('visibilitychange', () => {
                if (visible() && isActive()) jobsRefresh();
            });
            const media = typeof window.matchMedia === 'function' ? window.matchMedia('(max-width: 639px)') : null;
            if (media) {
                jobsIsPhone.value = media.matches;
                const update = () => { jobsIsPhone.value = media.matches; };
                if (media.addEventListener) media.addEventListener('change', update);
            }
            window.addEventListener('hashchange', () => {
                if (readHash()) activeTab.value = 'jobs';
            });
        }
        // An address with #jobs opens the tab with its filters.
        if (readHash()) {
            activeTab.value = 'jobs';
        } else {
            // The tab label's marks are read once for the page.
            loadOverview().catch(() => {});
        }
    }

    return {
        jobsList, jobsCounts, jobsPagination, jobsFilters, jobsPage, jobsPerPage, jobsOverview, jobsLoading,
        jobsLoaded, jobsRefreshError, jobsAutoRefresh, jobsSelected, jobsDrawer, jobsDrawerLoading, jobsDrawerError,
        jobsSheetOpen, jobsBusy, jobsMenuFor, jobsUserSuggestions, jobsUserInput, jobsSearchInput, jobsIsPhone,
        jobsAnnouncement, jobsNow, jobsPerPageChoices: PER_PAGE_CHOICES, jobsSinceChoices: SINCE_CHOICES,
        jobsQueueNames: QUEUES,
        jobsRefresh, jobsSetStatus, jobsSetQueue, jobsFilterQueueCard, jobsFilterQueueFailures, jobsSetUser,
        jobsFilterByOwner, jobsClearFilters, jobsShowFailures, jobsShowStatus, jobsSearchKind, jobsOnSearchInput,
        jobsOnUserInput, jobsUserKeydown, jobsHasFilters, jobsSheetCount, jobsTypeOptions, jobsChips, jobsGoPage,
        jobsSetPerPage, jobsToggleAuto, jobsUpdatedLabel, jobsIsSelected, jobsToggleSelect, jobsAllSelected,
        jobsSomeSelected, jobsToggleAll, jobsClearSelection, jobsBulkCounts, jobsAct, jobsBulk, jobsClear, jobsCopy,
        jobsToggleMenu, jobsOpenOwner, jobsOpenJob, jobsOpenOther, jobsCloseDrawer, jobsRowKeydown, jobsElapsed,
        jobsProgress, jobsTime, jobsTimeTitle, jobsIsStuck, jobsStateLabel, jobsStateClass, jobsStateIcon,
        jobsTypeLabel, jobsQueueLabel, jobsQueueIcon, jobsQueueStateClass, jobsQueueStateLabel, jobsSlots,
        jobsOldest, jobsErrorKind, jobsFirstLine, jobsDate, jobsNumber, jobsRetryPolicy, jobsTimelineLabel,
        jobsTabMarks, jobsTabFailedLabel, jobsTotals, jobsEmptyText, jobsRange, jobsClearCompleted, jobsClearFailed,
        jobsRetryTemporary, jobsOffersCompleted, jobsOffersFailed, jobsOffersRetryTemporary, jobsShowRunning, jobsShowWaiting, jobsSetJobType, jobsSetSince, jobsStuckAfter,
    };
}

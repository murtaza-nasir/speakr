// The filters of the recording list: which are set, and how many. The
// sidebars of every theme and the phone list show this count and a clear
// button; each asks composables/list-filters.js, which reads these helpers.

import { isValidDateInput } from './date-filter.js';

// Every list filter but the search field, in the order the panels show them.
export const LIST_FILTERS = Object.freeze([
    'tags', 'speakers', 'date', 'text', 'starred', 'inbox',
    'audioRemoved', 'needsTranscription', 'needsSummary', 'needsSpeakers',
]);

// The filters of the filter panel that every layout has. Workspace puts the
// tags in its navigation rail and the text query, star and inbox elsewhere;
// the phone's filter sheet adds the tags (PHONE_SHEET_FILTERS).
export const PANEL_FILTERS = Object.freeze(['speakers', 'date', 'audioRemoved', 'needsTranscription', 'needsSummary', 'needsSpeakers']);
export const PHONE_SHEET_FILTERS = Object.freeze(['tags', ...PANEL_FILTERS]);

/**
 * The list filters that narrow the list, as names of LIST_FILTERS. A typed
 * date that is not a valid day is not sent to the server (#631), so it does
 * not count.
 */
export function setListFilters({ tags = [], speakers = [], datePreset = '', dateRange = {}, textQuery = '',
    starred = false, inbox = false, audioRemoved = false, needsTranscription = false, needsSummary = false,
    needsSpeakers = false } = {}) {
    const range = dateRange || {};
    const set = {
        tags: tags.length > 0,
        speakers: speakers.length > 0,
        date: !!datePreset || isValidDateInput(range.start) || isValidDateInput(range.end),
        text: !!textQuery,
        starred: !!starred,
        inbox: !!inbox,
        audioRemoved: !!audioRemoved,
        needsTranscription: !!needsTranscription,
        needsSummary: !!needsSummary,
        needsSpeakers: !!needsSpeakers,
    };
    return LIST_FILTERS.filter((name) => set[name]);
}

/** How many of `names` are among the set filters. */
export const countFilters = (set, names = LIST_FILTERS) => names.filter((name) => set.includes(name)).length;

/**
 * Whether there is anything for "Clear all filters" to clear: the search, a
 * set filter, or a typed date, valid or not (an invalid date stays in its
 * field until it is cleared).
 */
export function listFiltersActive({ search = '', dateRange = {}, ...filters } = {}) {
    const range = dateRange || {};
    return !!search || !!range.start || !!range.end || setListFilters({ dateRange: range, ...filters }).length > 0;
}

// A filter list longer than this gets a search field.
export const FILTER_SEARCH_MIN = 5;
export const needsFilterSearch = (items) => Array.isArray(items) && items.length > FILTER_SEARCH_MIN;

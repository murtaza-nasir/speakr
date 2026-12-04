/**
 * The state of the recording list's filters for the templates
 * (utils/list-filters.js): whether any is set, the counts the filter buttons
 * show, and when a filter list gets its search field.
 */

import {
    countFilters, listFiltersActive as anyListFilter, needsFilterSearch, PANEL_FILTERS, PHONE_SHEET_FILTERS,
    setListFilters,
} from '../utils/list-filters.js';

const { computed } = Vue;

export function useListFilters({
    searchQuery, filterTags, filterSpeakers, filterDatePreset, filterDateRange, filterTextQuery,
    filterStarred, filterInbox, filterAudioRemoved, filterNeedsTranscription, filterNeedsSummary,
    filterNeedsSpeakers, availableTags, availableSpeakers,
}) {
    const filters = () => ({
        tags: filterTags.value || [],
        speakers: filterSpeakers.value || [],
        datePreset: filterDatePreset.value,
        dateRange: filterDateRange.value,
        textQuery: filterTextQuery.value,
        starred: filterStarred.value,
        inbox: filterInbox.value,
        audioRemoved: filterAudioRemoved.value,
        needsTranscription: filterNeedsTranscription.value,
        needsSummary: filterNeedsSummary.value,
        needsSpeakers: filterNeedsSpeakers.value,
    });
    const setFilters = computed(() => setListFilters(filters()));

    return {
        // "Clear all filters" has something to clear.
        listFiltersActive: computed(() => anyListFilter({ search: searchQuery.value, ...filters() })),
        // Every set filter but the search: the "Active filters (n)" label.
        listFilterCount: computed(() => countFilters(setFilters.value)),
        // The set filters of the filter panel: the badge of Workspace's filter button.
        filterPanelCount: computed(() => countFilters(setFilters.value, PANEL_FILTERS)),
        // The set filters of the phone's filter sheet: the badge of its button.
        phoneFilterCount: computed(() => countFilters(setFilters.value, PHONE_SHEET_FILTERS)),
        showsTagFilterSearch: computed(() => needsFilterSearch(availableTags.value)),
        showsSpeakerFilterSearch: computed(() => needsFilterSearch(availableSpeakers.value)),
    };
}

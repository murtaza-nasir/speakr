/**
 * Recording management composable
 * Handles loading, selecting, filtering, and managing recordings
 */

import * as IncognitoStorage from '../db/incognito-storage.js';
import { matchTagsByLabelName } from '../utils/label-links.js';
import { confirmDialog } from '../utils/dialogs.js';
import { realSpeakers } from '../utils/speaker-labels.js';
import { isValidDateInput } from '../utils/date-filter.js';
import { isInProgressStatus } from '../utils/recording-status.js';
import { fullDetailUrl, metadataDetailUrl } from '../utils/transcript-loader.js';

// Guarded: the module can run before i18n.js has loaded.
const t = (key, params) => (window.i18n ? window.i18n.t(key, params) : key);

export function useRecordings(state, utils, reprocessComposable) {
    const {
        recordings, selectedRecording, isLoadingRecordings, isLoadingMore,
        currentPage, perPage, totalRecordings, totalPages, hasNextPage, hasPrevPage,
        showSharedWithMe, filterAudioRemoved, showArchivedRecordings, searchQuery, searchDebounceTimer,
        filterTags, filterSpeakers, filterDatePreset, filterDateRange, filterTextQuery,
        filterStarred, filterInbox, filterNeedsTranscription, filterNeedsSummary, filterNeedsSpeakers,
        filterFolder, includeChildFolders, sortBy,
        availableTags, availableSpeakers, availableFolders, selectedTagIds, uploadLanguage, uploadMinSpeakers, uploadMaxSpeakers, uploadHotwords, uploadInitialPrompt,
        useAsrEndpoint, connectorSupportsDiarization, globalError, uploadQueue, isProcessingActive, currentView, showUploadModal, uploadDeepLinkPending, labelDeepLinkPending,
        isMobileScreen, isSidebarCollapsed, isRecording, audioBlobURL, windowWidth,
        speakerColorMap,
        // Incognito mode
        incognitoRecording,
        recordingDetailError
    } = state;

    const { setGlobalError, showToast } = utils;

    // Load recordings from API
    // Low-level, state-free fetch of one page from the paginated recordings
    // endpoint. Reused by the sidebar list (loadRecordings) and by the merge
    // picker's server-side search so neither downloads the whole list. Only
    // non-empty params are sent. Returns { recordings, pagination }.
    //
    // Both fetches below revalidate with the ETag the server sent. The cache
    // keeps the response text, never an object the app can reach: every 200
    // and every 304 parses a new object. The app changes what it is handed
    // (an upload is put at the top of the list, a title or the notes are
    // edited in place), and none of that may come back on the next 304.
    // cache: 'no-store' keeps the answers out of the browser's HTTP cache;
    // the If-None-Match header is this code's own, so the 304 arrives here.
    const MAX_PAGE_ETAGS = 50;
    const MAX_DETAIL_ETAGS = 20;
    // The details hold whole transcripts: their texts together stay under
    // this many characters, and a longer one is not kept at all.
    const MAX_DETAIL_CHARS = 8 * 1024 * 1024;
    const rememberEtag = (map, key, entry, limit, maxChars = Infinity) => {
        map.delete(key);
        if (!entry || entry.text.length > maxChars) return;
        map.set(key, entry);
        const chars = () => {
            let total = 0;
            for (const kept of map.values()) total += kept.text.length;
            return total;
        };
        while (map.size > limit || chars() > maxChars) map.delete(map.keys().next().value);
    };
    // Returns { response, data }. data is a new object on a 304 and on a 200
    // with an ETag; otherwise it is null and the caller reads the response.
    const fetchRevalidated = async (url, map, key, limit, maxChars) => {
        const cached = map.get(key);
        const options = { cache: 'no-store' };
        if (cached) options.headers = { 'If-None-Match': cached.etag };
        const response = await fetch(url, options);
        if (response.status === 304 && cached) {
            rememberEtag(map, key, cached, limit, maxChars);
            return { response, data: JSON.parse(cached.text) };
        }
        const etag = response.ok ? response.headers?.get?.('ETag') : null;
        if (!etag || typeof response.text !== 'function') {
            rememberEtag(map, key, null, limit);
            return { response, data: null };
        }
        const text = await response.text();
        const data = JSON.parse(text);
        rememberEtag(map, key, { etag, text }, limit, maxChars);
        return { response, data };
    };
    const pageEtags = new Map();
    const fetchRecordingsPage = async (params = {}) => {
        const qs = new URLSearchParams();
        Object.entries(params).forEach(([k, v]) => {
            if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
        });
        // Date searches ("date:today", date_from/date_to) use this browser's
        // calendar days (#412).
        try {
            const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
            if (zone) qs.set('tz', zone);
        } catch (e) { /* the account timezone applies */ }
        const url = `/api/recordings?${qs.toString()}`;
        const { response, data: revalidated } = await fetchRevalidated(url, pageEtags, url, MAX_PAGE_ETAGS);
        if (revalidated) return revalidated;
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || t('errors.loadRecordingsFailed'));
        return data;
    };

    // Detail of one recording, revalidated with its weak ETag. The metadata
    // answer (?include=metadata) and the full answer are different URLs and
    // keep separate cache entries. A 304 reuses the last body instead of
    // downloading it again.
    const detailEtags = new Map();
    const fetchDetailUrl = async (url) => {
        const { response, data } = await fetchRevalidated(
            url, detailEtags, url, MAX_DETAIL_ETAGS, MAX_DETAIL_CHARS);
        if (data) return data;
        if (!response.ok) return null;
        return await response.json();
    };
    const fetchRecordingMetadata = (id) => fetchDetailUrl(metadataDetailUrl(id));
    const fetchRecordingDetail = (id) => fetchDetailUrl(fullDetailUrl(id));

    const loadRecordings = async (page = 1, append = false, searchQueryParam = '') => {
        globalError.value = null;
        if (!append) {
            isLoadingRecordings.value = true;
        } else {
            isLoadingMore.value = true;
        }

        try {
            const data = await fetchRecordingsPage({
                page,
                per_page: perPage.value,
                q: searchQueryParam.trim(),
                sort_by: sortBy.value || '',
                archived: showArchivedRecordings.value ? 'true' : '',
                audio_removed: filterAudioRemoved.value ? 'true' : '',
                shared: showSharedWithMe.value ? 'true' : '',
                starred: filterStarred.value ? 'true' : '',
                inbox: filterInbox.value ? 'true' : '',
                needs_transcription: filterNeedsTranscription.value ? 'true' : '',
                needs_summary: filterNeedsSummary.value ? 'true' : '',
                needs_speakers: filterNeedsSpeakers.value ? 'true' : '',
                folder: (filterFolder && filterFolder.value) ? filterFolder.value : '',
                include_children: (includeChildFolders && includeChildFolders.value
                    && filterFolder && filterFolder.value && filterFolder.value !== 'none') ? 'true' : '',
            });

            const recordingsList = data.recordings;
            const pagination = data.pagination;

            if (!Array.isArray(recordingsList)) {
                console.error('Unexpected response format:', data);
                throw new Error(t('errors.responseNotJson'));
            }

            if (pagination) {
                currentPage.value = pagination.page;
                totalRecordings.value = pagination.total;
                totalPages.value = pagination.total_pages;
                hasNextPage.value = pagination.has_next;
                hasPrevPage.value = pagination.has_prev;
            } else {
                currentPage.value = 1;
                totalRecordings.value = recordingsList.length;
                totalPages.value = 1;
                hasNextPage.value = false;
                hasPrevPage.value = false;
            }

            if (append) {
                recordings.value = [...recordings.value, ...recordingsList];
            } else {
                recordings.value = recordingsList;
                // Arriving via /label/<name> means the user asked for the
                // list of that label, not for a recording. Auto-selecting the
                // last viewed one here would open the detail view and rewrite
                // the address bar to /recordings/<id>, losing the label link.
                // Consume the one-shot flag so later loads behave normally.
                if (labelDeepLinkPending && labelDeepLinkPending.value) {
                    labelDeepLinkPending.value = false;
                } else {
                    const lastRecordingId = localStorage.getItem('lastSelectedRecordingId');
                    // On a phone the list is a screen of its own: a search or a
                    // filter there loads the list again, and selecting the open
                    // recording once more would close the list under the reader.
                    const openOnPhone = windowWidth && windowWidth.value < 768
                        && selectedRecording.value && selectedRecording.value.id == lastRecordingId;
                    if (lastRecordingId && recordingsList.length > 0 && !openOnPhone) {
                        const recordingToSelect = recordingsList.find(r => r.id == lastRecordingId);
                        if (recordingToSelect) {
                            selectRecording(recordingToSelect);
                        }
                    }
                }
            }

            // NOTE: Removed auto-queueing of incomplete recordings.
            // Backend processing recordings are now shown via backendProcessingRecordings
            // computed property, which filters recordings by status (PENDING, PROCESSING, etc.)
            // The job queue system (ProcessingJob) handles background processing.

        } catch (error) {
            console.error('Load Recordings Error:', error);
            setGlobalError(t('errors.loadRecordingsFailedDetail', { error: error.message }));
            if (!append) {
                recordings.value = [];
            }
        } finally {
            isLoadingRecordings.value = false;
            isLoadingMore.value = false;
        }
        fillShortList();
    };

    const loadMoreRecordings = async () => {
        if (!hasNextPage.value || isLoadingMore.value) return;
        await loadRecordings(currentPage.value + 1, true, searchQuery.value);
    };

    // The next page is requested when the list is scrolled near its end. When
    // a page of rows does not fill the list (compact rows, a tall window),
    // there is nothing to scroll, so the next page is requested here instead.
    // A hidden list (clientHeight 0, e.g. the phone detail view) is skipped.
    const fillShortList = () => {
        if (!hasNextPage.value || typeof document === 'undefined' || typeof requestAnimationFrame === 'undefined') return;
        requestAnimationFrame(() => {
            const list = document.querySelector('.sidebar-list');
            if (!list || list.clientHeight === 0) return;
            if (list.scrollHeight - list.clientHeight < 100) loadMoreRecordings();
        });
    };

    const performSearch = async (query = '') => {
        currentPage.value = 1;
        await loadRecordings(1, false, query);
    };

    const debouncedSearch = (query) => {
        if (searchDebounceTimer.value) {
            clearTimeout(searchDebounceTimer.value);
        }
        searchDebounceTimer.value = setTimeout(() => {
            performSearch(query);
        }, 300);
    };

    const loadTags = async () => {
        try {
            const response = await fetch('/api/tags');
            if (response.ok) {
                availableTags.value = await response.json();
            } else {
                availableTags.value = [];
            }
        } catch (error) {
            console.warn('Error loading tags:', error);
            availableTags.value = [];
        }
    };

    const loadFolders = async () => {
        try {
            const response = await fetch('/api/folders');
            if (response.ok) {
                // Children right after their parent, with depth for indenting (#585).
                const folders = await response.json();
                availableFolders.value = window.SpeakrFolderTree
                    ? window.SpeakrFolderTree.orderTree(folders) : folders;
            } else {
                availableFolders.value = [];
            }
        } catch (error) {
            console.warn('Error loading folders:', error);
            availableFolders.value = [];
        }
    };

    const loadSpeakers = async () => {
        try {
            const response = await fetch('/speakers');
            if (response.ok) {
                // The Speakers filter lists people: never a diarization label.
                availableSpeakers.value = realSpeakers(await response.json());
            } else {
                availableSpeakers.value = [];
            }
        } catch (error) {
            console.warn('Error loading speakers:', error);
            availableSpeakers.value = [];
        }
    };

    let selectionCount = 0;
    // `hydrated`: the caller has just fetched the full record from
    // /api/recordings/<id>, so it is used as is and not fetched again (#724).
    const selectRecording = async (recording, { hydrated = false } = {}) => {
        if (hasUnsavedRecording()) {
            if (!(await confirmDialog({ message: t('confirms.discardUnsavedRecording'), confirmLabel: t('common.discard'), danger: true }))) {
                return;
            }
            // User chose to leave → actually discard the unsaved/recovered
            // recording so the guard doesn't keep firing on every subsequent
            // navigation (clears the blob, aborts any server session, clears
            // IndexedDB).
            if (utils.discardActiveRecording) {
                try { await utils.discardActiveRecording(); } catch (_) { /* non-fatal */ }
            }
        }

        // Check if switching away from incognito recording to a regular recording
        if (incognitoRecording && incognitoRecording.value &&
            selectedRecording.value?.id === 'incognito' &&
            recording?.id !== 'incognito') {
            if (!(await confirmDialog({ message: t('incognito.switchDiscardConfirm'), confirmLabel: t('common.discard'), danger: true }))) {
                return;
            }
            // Clear incognito recording immediately - this is the "incognito" promise
            IncognitoStorage.clearIncognitoRecording();
            incognitoRecording.value = null;
        }

        // Reset modal audio state when switching recordings
        if (utils.resetModalAudioState) {
            utils.resetModalAudioState();
        }

        // Clear speaker color map when switching recordings - new colors will be assigned on first render
        if (speakerColorMap) {
            speakerColorMap.value = {};
        }

        // Tell the hydration safety-net watcher that this path already fetches
        // the detail below, so it doesn't also fetch (avoids a double
        // request on every normal selection). Set BEFORE the assignment so the
        // watcher, which fires on the next tick, sees the flag.
        if (recording && recording.id && utils) utils._hydratingSelectedRecording = true;
        selectedRecording.value = recording;
        // A later selection may finish loading first (a long recording
        // followed by a short one): only the latest selection may put its
        // detail in view.
        const selection = ++selectionCount;
        if (recordingDetailError) recordingDetailError.value = null;

        if (recording && recording.id) {
            localStorage.setItem('lastSelectedRecordingId', recording.id);

            try {
                let detail = null;
                if (hydrated) {
                    detail = recording;
                } else {
                    detail = await fetchRecordingMetadata(recording.id);
                }
                if (detail) {
                    if (selection !== selectionCount) return;
                    if (recordingDetailError) recordingDetailError.value = null;
                    const current = selectedRecording.value;
                    const alreadyFull = current && current.id === recording.id && 'transcription' in current;
                    // A full record that arrived while metadata was in flight
                    // (or a full list row) is never replaced by metadata.
                    if (!alreadyFull) selectedRecording.value = detail;

                    const index = recordings.value.findIndex(r => r.id === recording.id);
                    if (index !== -1) {
                        const row = recordings.value[index];
                        if (!('transcription' in row)) {
                            recordings.value[index] = detail;
                        } else if (alreadyFull) {
                            recordings.value[index] = current;
                        }
                    }

                    // Auto-start polling while work on the recording runs or waits
                    if (isInProgressStatus(detail.status)) {
                        console.log(`[AUTO-POLL] Recording ${detail.id} is in ${detail.status} state, starting auto-polling`);
                        if (reprocessComposable && reprocessComposable.startReprocessingPoll) {
                            reprocessComposable.startReprocessingPoll(detail.id);
                        } else {
                            console.warn('[AUTO-POLL] reprocessComposable.startReprocessingPoll not available');
                        }
                    }
                } else if (selection === selectionCount && recordingDetailError) {
                    recordingDetailError.value = t('errors.loadRecordingsFailed');
                }
            } catch (error) {
                console.error('Error loading recording detail:', error);
                if (selection === selectionCount && recordingDetailError) {
                    recordingDetailError.value = (error && error.message) || t('errors.loadRecordingsFailed');
                }
            } finally {
                if (utils && selection === selectionCount) utils._hydratingSelectedRecording = false;
            }
        }
        if (selection !== selectionCount) return;

        if (isMobileScreen.value) {
            isSidebarCollapsed.value = true;
        }

        currentView.value = 'detail';
        // If the upload modal happened to be open, dismiss it so the
        // user's click on a recording resolves to the detail view
        // without a competing overlay. EXCEPTION: when arriving via the
        // ?upload=1 deep-link, the last recording is auto-selected behind
        // the upload modal on mount — this first selectRecording must NOT
        // close it. Consume the one-shot flag so subsequent selections
        // behave normally.
        if (uploadDeepLinkPending && uploadDeepLinkPending.value) {
            uploadDeepLinkPending.value = false;
        } else {
            showUploadModal.value = false;
        }

        if (isRecording.value) {
            // Don't interrupt recording
        }
        if (audioBlobURL.value) {
            // Don't discard recorded audio
        }
    };

    // Select a recording by ID, used by the /recordings/<id> deep link (#301).
    // Resolves from the loaded list when possible, otherwise fetches it so the
    // target works even when it isn't on the current page or is a shared one.
    // Returns true if the recording was found and selected.
    const selectRecordingById = async (id) => {
        if (id == null) return false;
        const existing = recordings.value.find(r => String(r.id) === String(id));
        if (existing) {
            await selectRecording(existing);
            return true;
        }
        try {
            const detail = await fetchRecordingMetadata(id);
            if (detail) {
                await selectRecording(detail, { hydrated: true });
                return true;
            }
        } catch (_) { /* unknown / inaccessible id — stay on the list */ }
        return false;
    };

    // Fetch the whole record (transcript included) of the open recording.
    // The transcript UI and every action that needs the whole transcript
    // (edit, find, print, speakers, translation, copy, export, chat) await
    // this; a full or incognito recording returns at once. Concurrent callers
    // share one request and a late answer never replaces another selection.
    const fullRequests = new Map();
    const ensureFullTranscript = async () => {
        const rec = selectedRecording.value;
        if (!rec || rec.id === undefined || rec.id === null) return rec || null;
        if (rec.id === 'incognito' || 'transcription' in rec) return rec;
        const id = rec.id;
        if (fullRequests.has(id)) return fullRequests.get(id);
        const request = (async () => {
            try {
                const full = await fetchRecordingDetail(id);
                if (!full) return null;
                const current = selectedRecording.value;
                if (!current || current.id !== id) return null;
                if ('transcription' in current) return current;
                selectedRecording.value = full;
                const index = recordings.value.findIndex(r => r.id === id);
                if (index !== -1) recordings.value[index] = full;
                return full;
            } catch (error) {
                console.error('Error loading full recording:', error);
                return null;
            } finally {
                fullRequests.delete(id);
            }
        })();
        fullRequests.set(id, request);
        return request;
    };

    const hasUnsavedRecording = () => {
        return isRecording.value || audioBlobURL.value;
    };

    const toggleInbox = async (recording) => {
        if (!recording || !recording.id) return;

        try {
            const response = await fetch(`/recording/${recording.id}/toggle_inbox`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });

            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.updateInboxStatusFailed'));

            // Update the recording in the UI
            recording.is_inbox = data.is_inbox;

            // Update in the recordings list
            const index = recordings.value.findIndex(r => r.id === recording.id);
            if (index !== -1) {
                recordings.value[index].is_inbox = data.is_inbox;
            }

            showToast(t(data.is_inbox ? 'messages.recordingMovedToInbox' : 'messages.recordingMarkedAsRead'));
        } catch (error) {
            console.error('Toggle Inbox Error:', error);
            setGlobalError(t('errors.updateInboxStatusFailedDetail', { error: error.message }));
        }
    };

    const toggleHighlight = async (recording) => {
        if (!recording || !recording.id) return;

        try {
            const response = await fetch(`/recording/${recording.id}/toggle_highlight`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });

            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.updateHighlightStatusFailed'));

            // Update the recording in the UI
            recording.is_highlighted = data.is_highlighted;

            // Update in the recordings list
            const index = recordings.value.findIndex(r => r.id === recording.id);
            if (index !== -1) {
                recordings.value[index].is_highlighted = data.is_highlighted;
            }

            showToast(t(data.is_highlighted ? 'messages.recordingHighlighted' : 'messages.recordingUnhighlighted'));
        } catch (error) {
            console.error('Toggle Highlight Error:', error);
            setGlobalError(t('errors.updateHighlightStatusFailedDetail', { error: error.message }));
        }
    };

    // Archive (#394): personal, like inbox and star. An archived recording
    // leaves the main list (search still finds it), and an unarchived one
    // leaves the archive view; the open recording stays open either way.
    const toggleArchive = async (recording) => {
        if (!recording || !recording.id) return;
        const t = (key) => (window.i18n ? window.i18n.t(key) : key);
        try {
            const response = await fetch(`/recording/${recording.id}/toggle_archive`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.archiveStatusFailed'));

            recording.is_archived = data.is_archived;
            if (selectedRecording.value && selectedRecording.value.id === recording.id) {
                selectedRecording.value.is_archived = data.is_archived;
            }
            const leavesView = !searchQuery.value && (data.is_archived !== showArchivedRecordings.value);
            const index = recordings.value.findIndex(r => r.id === recording.id);
            if (index !== -1) {
                if (leavesView) {
                    recordings.value.splice(index, 1);
                    totalRecordings.value = Math.max(0, (totalRecordings.value || 1) - 1);
                } else {
                    recordings.value[index].is_archived = data.is_archived;
                }
            }
            showToast(t(data.is_archived ? 'archive.archivedToast' : 'archive.unarchivedToast'), 'fa-box-archive');
        } catch (error) {
            console.error('Toggle Archive Error:', error);
            setGlobalError(error.message);
        }
    };

    const filterByTag = (tag) => {
        filterTags.value = [tag.id];
        applyAdvancedFilters();
    };

    // Filter by a label given only its name, used by the /label/<name> deep
    // link. Every accessible tag with that name is included, so the result is
    // their union (see utils/label-links.js on why one name can be several
    // tags). Returns false when the viewer has no such label, so the caller
    // can say so instead of silently showing them everything.
    const filterByLabelName = (name) => {
        const matches = matchTagsByLabelName(name, availableTags.value);
        if (matches.length === 0) return false;
        filterTags.value = matches.map(tag => tag.id);
        applyAdvancedFilters();
        return true;
    };

    const buildSearchQuery = () => {
        let query = [];

        if (filterTextQuery.value.trim()) {
            query.push(filterTextQuery.value.trim());
        }

        if (filterTags.value.length > 0) {
            const tagNames = filterTags.value.map(tagId => {
                const tag = availableTags.value.find(t => t.id === tagId);
                return tag ? `tag:${tag.name.replace(/\s+/g, '_')}` : '';
            }).filter(Boolean);
            query.push(...tagNames);
        }

        if (filterSpeakers.value.length > 0) {
            const speakerNames = filterSpeakers.value.map(name =>
                `speaker:${name.replace(/\s+/g, '_')}`
            );
            query.push(...speakerNames);
        }

        if (filterDatePreset.value) {
            query.push(`date:${filterDatePreset.value}`);
        } else if (filterDateRange.value.start || filterDateRange.value.end) {
            // A date the server would refuse (#631) is not applied; the
            // input shows itself invalid against its min and max.
            if (isValidDateInput(filterDateRange.value.start)) {
                query.push(`date_from:${filterDateRange.value.start}`);
            }
            if (isValidDateInput(filterDateRange.value.end)) {
                query.push(`date_to:${filterDateRange.value.end}`);
            }
        }

        return query.join(' ');
    };

    const applyAdvancedFilters = () => {
        searchQuery.value = buildSearchQuery();
    };

    const clearAllFilters = () => {
        filterTags.value = [];
        filterSpeakers.value = [];
        filterDateRange.value = { start: '', end: '' };
        filterDatePreset.value = '';
        filterTextQuery.value = '';
        filterStarred.value = false;
        filterInbox.value = false;
        filterAudioRemoved.value = false;
        filterNeedsTranscription.value = false;
        filterNeedsSummary.value = false;
        filterNeedsSpeakers.value = false;
        // Note: filterFolder is NOT cleared here - it's a navigation element, not a filter
        searchQuery.value = '';
    };

    const clearTagFilter = () => {
        searchQuery.value = '';
        clearAllFilters();
    };

    const pollInboxRecordings = async () => {
        try {
            const response = await fetch('/api/recordings/inbox-count');
            if (response.ok) {
                const data = await response.json();
                // Update inbox count in UI if needed
            }
        } catch (error) {
            // Silent fail for polling
        }
    };

    return {
        fetchRecordingsPage,
        fetchRecordingMetadata,
        fetchRecordingDetail,
        ensureFullTranscript,
        loadRecordings,
        loadMoreRecordings,
        performSearch,
        debouncedSearch,
        loadTags,
        loadFolders,
        loadSpeakers,
        selectRecording,
        selectRecordingById,
        hasUnsavedRecording,
        toggleInbox,
        toggleHighlight,
        toggleArchive,
        filterByTag,
        filterByLabelName,
        buildSearchQuery,
        applyAdvancedFilters,
        clearAllFilters,
        clearTagFilter,
        pollInboxRecordings
    };
}

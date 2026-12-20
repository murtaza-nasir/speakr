/**
 * Bulk Operations Composable
 * Handles bulk API operations for multiple recordings
 */

const { ref, computed, watch } = Vue;

export function useBulkOperations({
    selectedRecordingIds,
    selectedRecordings,
    recordings,
    selectedRecording,
    bulkActionInProgress,
    availableTags,
    availableFolders,
    showToast,
    setGlobalError,
    exitSelectionMode,
    startReprocessingPoll,
    t,
    finalizeRecordingMerge,
    fetchRecordingsPage,
    searchQuery,
    showArchivedRecordings,
    onRecordingsDeleted,
    canDeleteRecordings
}) {
    const _t = (k, fallback) => (typeof t === 'function' ? t(k) : (fallback || k));
    // Modal state
    const showBulkDeleteModal = ref(false);
    const showBulkTagModal = ref(false);
    const showBulkReprocessModal = ref(false);
    const showBulkFolderModal = ref(false);
    const showBulkMergeModal = ref(false);
    const bulkTagAction = ref('add'); // 'add' or 'remove'
    const bulkTagSelectedId = ref('');
    const bulkReprocessType = ref('summary'); // 'transcription' or 'summary'

    // Merge state
    const mergeOrderedList = ref([]);   // ordered array of recording objects
    const mergeTitle = ref('');
    // What happens to the sources after a merge: 'keep', 'remove_audio' (keep
    // them without their audio, which frees the space, #413) or 'delete'.
    const mergeOriginals = ref('keep');
    // Deleting the originals or removing their audio is a deletion: the server
    // refuses both to a user who may not delete recordings (403), so only
    // 'keep' is offered then.
    const mayDeleteOriginals = () => !canDeleteRecordings || canDeleteRecordings.value !== false;
    const mergeOriginalsOptions = computed(() => (mayDeleteOriginals() ? ['keep', 'remove_audio', 'delete'] : ['keep']));
    // A merge that deletes the originals moves their files to the merged
    // recording (docs/user-guide/transcripts.md, "Removing files"); the dialog
    // says so before the merge is confirmed, when an original has a file.
    // List dicts have `attachment_count`; an opened recording has the list
    // itself, which also counts a file added since the list was loaded. The
    // recorded clip is new and has no files.
    const _entryFileCount = (r) => {
        if (!r || r.__self__) return 0;
        if (Array.isArray(r.attachments)) return r.attachments.length;
        return Number(r.attachment_count) || 0;
    };
    const mergeMovesFiles = computed(() => mergeOriginals.value === 'delete'
        && mergeOrderedList.value.some(r => _entryFileCount(r) > 0));
    // Set when the server refused to keep a second copy for the storage quota.
    const mergeStorageNotice = ref('');
    const mergeInProgress = ref(false);
    // 'bulk' = merge existing recordings (POST /api/recordings/merge).
    // 'recording' = merge a just-recorded clip into existing ones; the list
    // holds a virtual { __self__: true } entry for the not-yet-uploaded clip and
    // confirm finalizes the recording session with the merge intent instead.
    const mergeMode = ref('bulk');
    // Which source's notes to keep on the merged recording. Notes cannot be
    // concatenated, so only one source's are kept. Value is a recording id,
    // '__self__' (the recorded clip), or null (keep no notes).
    const mergeNotesSourceId = ref(null);
    // Sources in the merge that actually have notes — drives the selector.
    // List dicts carry a cheap `has_notes` flag; detail dicts and the recorded
    // clip carry full `notes` text. Accept either.
    const _entryHasNotes = (r) => !!(r && (r.has_notes || (r.notes && String(r.notes).trim())));
    const mergeNotesCandidates = computed(() => mergeOrderedList.value.filter(_entryHasNotes));
    // Keep the notes selection valid as the list changes: default to the first
    // source with notes; respect an explicit "keep none" ('none'); and if the
    // chosen source leaves the list, fall back to the first remaining one.
    watch(mergeNotesCandidates, (cands) => {
        const ids = cands.map(r => r.id);
        if (mergeNotesSourceId.value === 'none') return;      // explicit opt-out
        if (mergeNotesSourceId.value === null || !ids.includes(mergeNotesSourceId.value)) {
            mergeNotesSourceId.value = ids.length ? ids[0] : null;
        }
    }, { deep: false });
    // In-modal "add recording" picker (lets the user append existing recordings
    // to the merge from within the modal — used by the normal merge and by the
    // merge-from-recording flow that seeds the modal with a just-recorded clip).
    const mergeAddPickerOpen = ref(false);
    const mergeAddSearch = ref('');
    // Server-side candidate search so the picker never downloads the whole list.
    // Mirrors the sidebar's paginated /api/recordings search, filtered to
    // mergeable (COMPLETED) recordings via the status param.
    const mergePickerResults = ref([]);
    const mergePickerLoading = ref(false);
    const mergePickerPage = ref(1);
    const mergePickerHasMore = ref(false);
    const MERGE_PICKER_PER_PAGE = 20;

    const loadMergeCandidates = async ({ append = false } = {}) => {
        if (typeof fetchRecordingsPage !== 'function') return;
        const page = append ? mergePickerPage.value + 1 : 1;
        mergePickerLoading.value = true;
        try {
            const data = await fetchRecordingsPage({
                page,
                per_page: MERGE_PICKER_PER_PAGE,
                q: mergeAddSearch.value.trim(),
                status: 'COMPLETED',
                // Deliberately ignores the sidebar's archived/starred/inbox/
                // folder filters — the picker searches all completed recordings.
            });
            const list = Array.isArray(data.recordings) ? data.recordings : [];
            mergePickerResults.value = append ? [...mergePickerResults.value, ...list] : list;
            mergePickerPage.value = data.pagination ? data.pagination.page : page;
            mergePickerHasMore.value = data.pagination ? !!data.pagination.has_next : false;
        } catch (e) {
            console.error('Merge candidate search failed:', e);
            if (!append) mergePickerResults.value = [];
            mergePickerHasMore.value = false;
        } finally {
            mergePickerLoading.value = false;
        }
    };

    const loadMoreMergeCandidates = async () => {
        if (mergePickerHasMore.value && !mergePickerLoading.value) {
            await loadMergeCandidates({ append: true });
        }
    };

    // Candidates = server results minus what's already in the merge list and
    // anything without settled audio.
    const mergeCandidates = computed(() => {
        const inList = new Set(mergeOrderedList.value.map(r => r.id));
        return mergePickerResults.value.filter(r =>
            !inList.has(r.id) && r.audio_ready !== false
        );
    });

    // Debounced re-search when the query changes (only while the picker is open).
    let _mergeSearchTimer = null;
    watch(mergeAddSearch, () => {
        if (!mergeAddPickerOpen.value) return;
        clearTimeout(_mergeSearchTimer);
        _mergeSearchTimer = setTimeout(() => loadMergeCandidates({ append: false }), 250);
    });

    // Load the first page whenever the picker opens.
    watch(mergeAddPickerOpen, (open) => {
        if (open) loadMergeCandidates({ append: false });
    });

    // Get CSRF token
    const getCsrfToken = () => {
        return document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
    };

    // Helper to get selected IDs as array
    const getSelectedIds = () => {
        return Array.from(selectedRecordingIds.value);
    };

    // =========================================
    // Bulk Delete
    // =========================================

    const openBulkDeleteModal = () => {
        showBulkDeleteModal.value = true;
    };

    const closeBulkDeleteModal = () => {
        showBulkDeleteModal.value = false;
    };

    const executeBulkDelete = async () => {
        const ids = getSelectedIds();
        if (ids.length === 0) return;

        bulkActionInProgress.value = true;
        closeBulkDeleteModal();

        try {
            const response = await fetch('/api/recordings/bulk', {
                method: 'DELETE',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({ recording_ids: ids })
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || t('errors.deleteRecordingsFailed'));
            }

            // Remove deleted recordings from local state
            const deletedIds = new Set(data.deleted_ids || ids);
            recordings.value = recordings.value.filter(r => !deletedIds.has(r.id));
            // Their Ambrose threads go with them.
            if (onRecordingsDeleted) onRecordingsDeleted([...deletedIds]);

            // Clear selected recording if it was deleted
            if (selectedRecording.value && deletedIds.has(selectedRecording.value.id)) {
                selectedRecording.value = null;
            }

            // Remove deleted IDs from selection
            deletedIds.forEach(id => selectedRecordingIds.value.delete(id));

            const count = deletedIds.size;
            showToast(t(count === 1 ? 'messages.recordingsDeleted' : 'messages.recordingsDeletedPlural', { count }), 'fa-trash', 3000, 'success');
        } catch (error) {
            console.error('Bulk delete error:', error);
            setGlobalError(t('errors.deleteRecordingsFailedDetail', { error: error.message }));
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    // =========================================
    // Bulk Tag Operations
    // =========================================

    const openBulkTagModal = (action = 'add') => {
        bulkTagAction.value = action;
        bulkTagSelectedId.value = '';
        showBulkTagModal.value = true;
    };

    const closeBulkTagModal = () => {
        showBulkTagModal.value = false;
        bulkTagSelectedId.value = '';
    };

    const executeBulkTag = async () => {
        const ids = getSelectedIds();
        const tagId = bulkTagSelectedId.value;
        const action = bulkTagAction.value;

        // Validate before making API call
        if (ids.length === 0) {
            console.warn('No recordings selected for bulk tag operation');
            return;
        }
        if (!tagId && tagId !== 0) {
            console.warn('No tag selected for bulk tag operation');
            return;
        }

        bulkActionInProgress.value = true;
        closeBulkTagModal();

        try {
            const response = await fetch('/api/recordings/bulk-tags', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({
                    recording_ids: ids,
                    tag_id: parseInt(tagId),
                    action: action
                })
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || (action === 'add' ? t('errors.addTagFailed') : t('errors.removeTagFailed')));
            }

            // Update local state
            const tag = availableTags.value.find(t => t.id == tagId);
            if (tag) {
                const affectedIds = new Set(data.affected_ids || ids);
                recordings.value.forEach(recording => {
                    if (affectedIds.has(recording.id)) {
                        if (!recording.tags) recording.tags = [];

                        if (action === 'add') {
                            // Add tag if not already present
                            if (!recording.tags.find(t => t.id === tag.id)) {
                                recording.tags.push(tag);
                            }
                        } else {
                            // Remove tag
                            recording.tags = recording.tags.filter(t => t.id !== tag.id);
                        }
                    }
                });

                // Update selected recording if affected
                if (selectedRecording.value && affectedIds.has(selectedRecording.value.id)) {
                    if (!selectedRecording.value.tags) selectedRecording.value.tags = [];

                    if (action === 'add') {
                        if (!selectedRecording.value.tags.find(t => t.id === tag.id)) {
                            selectedRecording.value.tags.push(tag);
                        }
                    } else {
                        selectedRecording.value.tags = selectedRecording.value.tags.filter(t => t.id !== tag.id);
                    }
                }
            }

            // The server names in skipped each recording it left out (gone,
            // not visible, or not one the user may change this tag on)
            const skipped = Array.isArray(data.skipped) ? data.skipped : [];
            const count = Array.isArray(data.affected_ids) ? data.affected_ids.length : ids.length - skipped.length;
            const tagToastKey = action === 'add' ? 'messages.tagAddedToRecordings' : 'messages.tagRemovedFromRecordings';
            if (count > 0) {
                showToast(t(count === 1 ? tagToastKey : `${tagToastKey}Plural`, { count }), 'fa-tags', 3000, 'success');
            }
            if (skipped.length > 0) {
                const n = skipped.length;
                showToast(t(n === 1 ? 'messages.recordingsSkippedInTagUpdate' : 'messages.recordingsSkippedInTagUpdatePlural', { count: n }), 'fa-exclamation-triangle', 5000, 'warning');
            }
        } catch (error) {
            console.error('Bulk tag error:', error);
            setGlobalError(action === 'add' ? t('errors.addTagFailedDetail', { error: error.message }) : t('errors.removeTagFailedDetail', { error: error.message }));
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    // =========================================
    // Bulk Reprocess
    // =========================================

    const openBulkReprocessModal = () => {
        bulkReprocessType.value = 'summary';
        showBulkReprocessModal.value = true;
    };

    const closeBulkReprocessModal = () => {
        showBulkReprocessModal.value = false;
    };

    const executeBulkReprocess = async () => {
        const ids = getSelectedIds();
        if (ids.length === 0) return;

        bulkActionInProgress.value = true;
        closeBulkReprocessModal();

        try {
            const response = await fetch('/api/recordings/bulk-reprocess', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({
                    recording_ids: ids,
                    type: bulkReprocessType.value
                })
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || t('errors.queueReprocessingFailed'));
            }

            // The server skips a recording it refuses (processing, view only,
            // nothing to reprocess) and names it in skipped: only the others are queued.
            const skipped = Array.isArray(data.skipped) ? data.skipped : [];
            const skippedIds = new Set(skipped.map(s => s.id));
            const queuedIds = new Set(data.queued_ids || ids.filter(id => !skippedIds.has(id)));
            const newStatus = bulkReprocessType.value === 'transcription' ? 'PROCESSING' : 'SUMMARIZING';

            recordings.value.forEach(recording => {
                if (queuedIds.has(recording.id)) {
                    recording.status = newStatus;
                    // Start polling for each
                    if (startReprocessingPoll) {
                        startReprocessingPoll(recording.id);
                    }
                }
            });

            if (selectedRecording.value && queuedIds.has(selectedRecording.value.id)) {
                selectedRecording.value.status = newStatus;
            }

            const count = queuedIds.size;
            const baseKey = bulkReprocessType.value === 'summary'
                ? 'bulkReprocessModal.queuedSummaryToast'
                : 'bulkReprocessModal.queuedTranscriptionToast';
            const toastKey = count === 1 ? baseKey : `${baseKey}Plural`;
            if (count > 0) showToast(t(toastKey, { count }), 'fa-sync-alt', 3000, 'success');
            if (skipped.length > 0) {
                const n = skipped.length;
                showToast(t(n === 1 ? 'messages.recordingsSkippedInReprocess' : 'messages.recordingsSkippedInReprocessPlural', { count: n }), 'fa-exclamation-triangle', 5000, 'warning');
            }
        } catch (error) {
            console.error('Bulk reprocess error:', error);
            setGlobalError(t('errors.queueReprocessingFailedDetail', { error: error.message }));
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    // =========================================
    // Merge Recordings (issue #323)
    // =========================================

    const openBulkMergeModal = () => {
        // Seed the ordered list from the current selection. Order matters for a
        // merge, so present the selection as an explicit, reorderable list.
        mergeMode.value = 'bulk';
        mergeOrderedList.value = selectedRecordings.value.slice();
        mergeTitle.value = '';
        mergeOriginals.value = 'keep';
        mergeStorageNotice.value = '';
        mergeNotesSourceId.value = null;
        mergeAddPickerOpen.value = false;
        mergeAddSearch.value = '';
        showBulkMergeModal.value = true;
    };

    // Open the merge modal for a just-recorded clip that has NOT been uploaded
    // yet. The list starts with a virtual placeholder for the clip; the user
    // adds existing recordings to merge it into. Defaults to replacing the
    // sources (the chosen behavior for this flow). ``clipNotes`` carries the
    // notes typed in the recording view so the clip can be a notes source.
    const openMergeForRecording = ({ clipNotes = '' } = {}) => {
        mergeMode.value = 'recording';
        mergeOrderedList.value = [{
            id: '__self__', __self__: true,
            title: _t('mergeRecordings.thisRecording', 'This recording'),
            notes: clipNotes || '',
        }];
        mergeTitle.value = '';
        mergeOriginals.value = mayDeleteOriginals() ? 'delete' : 'keep';
        mergeStorageNotice.value = '';
        mergeNotesSourceId.value = null;
        mergeAddPickerOpen.value = false;
        mergeAddSearch.value = '';
        showBulkMergeModal.value = true;
    };

    const closeBulkMergeModal = () => {
        showBulkMergeModal.value = false;
        mergeAddPickerOpen.value = false;
        mergeAddSearch.value = '';
    };

    // Open the merge modal seeded with a specific set of recordings and options.
    // Used by the "merge this recording with an existing one" flow (upload view)
    // — it seeds the just-recorded clip and defaults to replacing the sources.
    const openMergeWith = (seedRecordings, { deleteOriginals = false, title = '' } = {}) => {
        mergeMode.value = 'bulk';
        mergeOrderedList.value = (seedRecordings || []).slice();
        mergeTitle.value = title || '';
        mergeOriginals.value = deleteOriginals && mayDeleteOriginals() ? 'delete' : 'keep';
        mergeStorageNotice.value = '';
        mergeNotesSourceId.value = null;
        mergeAddPickerOpen.value = false;
        mergeAddSearch.value = '';
        showBulkMergeModal.value = true;
    };

    const addMergeCandidate = (recording) => {
        if (!recording) return;
        if (mergeOrderedList.value.some(r => r.id === recording.id)) return;
        const list = mergeOrderedList.value.slice();
        // In recording mode the just-recorded clip is a CONTINUATION of the
        // existing recording(s) — the common case is an interrupted recording
        // restarted — so newly added existing recordings go BEFORE the clip and
        // the clip stays at the end by default (still reorderable). In bulk mode
        // there is no clip; just append.
        const selfIdx = list.findIndex(r => r.__self__);
        if (mergeMode.value === 'recording' && selfIdx !== -1) {
            list.splice(selfIdx, 0, recording);
        } else {
            list.push(recording);
        }
        mergeOrderedList.value = list;
        mergeAddSearch.value = '';
        mergeAddPickerOpen.value = false;
    };

    const removeMergeItem = (index) => {
        // The virtual clip entry is the anchor of a recording-mode merge and
        // cannot be removed.
        if (mergeOrderedList.value[index] && mergeOrderedList.value[index].__self__) return;
        const next = mergeOrderedList.value.slice();
        next.splice(index, 1);
        mergeOrderedList.value = next;
    };

    const moveMergeItem = (index, direction) => {
        const list = mergeOrderedList.value;
        const target = index + direction;
        if (target < 0 || target >= list.length) return;
        const next = list.slice();
        [next[index], next[target]] = [next[target], next[index]];
        mergeOrderedList.value = next;
    };

    const executeBulkMerge = async () => {
        if (mergeOrderedList.value.length < 2) return;

        // Recording mode: hand off to the recorder, which finalizes the session
        // carrying the ordered merge intent (with '__self__' marking the clip).
        // The server routes the stitched clip straight into the merge — no
        // standalone transcription of the clip.
        if (mergeMode.value === 'recording') {
            const orderedSpec = mergeOrderedList.value.map(r => (r.__self__ ? '__self__' : r.id));
            const hasExisting = orderedSpec.some(x => x !== '__self__');
            if (!hasExisting || typeof finalizeRecordingMerge !== 'function') return;
            const title = mergeTitle.value.trim() || undefined;
            const deleteOriginals = mergeOriginals.value === 'delete';
            const removeOriginalAudio = mergeOriginals.value === 'remove_audio';
            // notes source: 'none' -> keep none (null); else the id or '__self__'.
            const notesSource = mergeNotesSourceId.value === 'none' ? null : mergeNotesSourceId.value;
            closeBulkMergeModal();
            try {
                await finalizeRecordingMerge(orderedSpec, { deleteOriginals, removeOriginalAudio, title, notesSource });
            } catch (error) {
                console.error('Recording merge finalize error:', error);
                setGlobalError(t('errors.startMergeFailedDetail', { error: error.message }));
            }
            return;
        }

        const orderedIds = mergeOrderedList.value.map(r => r.id);
        if (orderedIds.length < 2) return;

        mergeInProgress.value = true;
        bulkActionInProgress.value = true;

        try {
            const response = await fetch('/api/recordings/merge', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({
                    recording_ids: orderedIds,
                    title: mergeTitle.value.trim() || undefined,
                    delete_originals: mergeOriginals.value === 'delete',
                    remove_original_audio: mergeOriginals.value === 'remove_audio',
                    // 'none' -> keep no notes (null); otherwise the chosen source id.
                    notes_source_id: mergeNotesSourceId.value === 'none' ? null : mergeNotesSourceId.value
                })
            });

            const data = await response.json();

            // Not enough room to keep a second copy (#413): keep the dialog
            // open, explain, and preselect keeping the originals without audio.
            // A merge that deletes the originals or removes their audio can be
            // refused too (the merged audio can be larger than what is freed);
            // that answer has no merge_options and is shown as an error.
            if (response.status === 507 && data.code === 'storage_quota_exceeded' && Array.isArray(data.merge_options)) {
                mergeStorageNotice.value = _t('mergeRecordings.storageNotice', 'There is not enough storage to keep the originals with their audio. Keep them without their audio, or delete them.');
                mergeOriginals.value = 'remove_audio';
                return;
            }

            if (!response.ok) {
                throw new Error(data.error || t('errors.mergeRecordingsFailed'));
            }

            // Show the merged recording immediately (in PROCESSING) for instant
            // feedback. Everything after this — advancing it to COMPLETED and
            // removing the deleted source recordings once the concat finishes —
            // is handled by the single merge-aware reconcile in watch(allJobs),
            // the same path the merge-from-recording flow relies on. This keeps
            // one source of truth for "a merge landed" instead of duplicating the
            // add/remove logic here.
            if (data.recording) {
                recordings.value.unshift(data.recording);
            }

            closeBulkMergeModal();
            if (exitSelectionMode) exitSelectionMode();

            const count = orderedIds.length;
            showToast(t('mergeRecordings.mergingToast', { count }), 'fa-object-group', 4000, 'success');
        } catch (error) {
            console.error('Merge error:', error);
            setGlobalError(t('errors.mergeRecordingsFailedDetail', { error: error.message }));
        } finally {
            mergeInProgress.value = false;
            bulkActionInProgress.value = false;
        }
    };

    // =========================================
    // Bulk Toggle (Inbox/Highlight)
    // =========================================

    const bulkToggleInbox = async (value = null) => {
        const ids = getSelectedIds();
        if (ids.length === 0) return;

        // If no value specified, toggle based on majority
        if (value === null) {
            const inboxCount = selectedRecordings.value.filter(r => r.is_inbox).length;
            value = inboxCount < ids.length / 2;
        }

        bulkActionInProgress.value = true;

        try {
            const response = await fetch('/api/recordings/bulk-toggle', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({
                    recording_ids: ids,
                    field: 'inbox',
                    value: value
                })
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || t('errors.updateInboxStatusFailed'));
            }

            // Update local state
            const affectedIds = new Set(data.affected_ids || ids);
            recordings.value.forEach(recording => {
                if (affectedIds.has(recording.id)) {
                    recording.is_inbox = value;
                }
            });

            if (selectedRecording.value && affectedIds.has(selectedRecording.value.id)) {
                selectedRecording.value.is_inbox = value;
            }

            const count = affectedIds.size;
            const inboxToastKey = value ? 'messages.recordingsAddedToInbox' : 'messages.recordingsRemovedFromInbox';
            showToast(t(count === 1 ? inboxToastKey : `${inboxToastKey}Plural`, { count }), 'fa-inbox', 3000, 'success');
        } catch (error) {
            console.error('Bulk toggle inbox error:', error);
            setGlobalError(t('errors.updateInboxStatusFailedDetail', { error: error.message }));
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    // Archive for many recordings at once (#394). Archiving a majority
    // unarchived selection archives it; otherwise it unarchives.
    const bulkToggleArchive = async (value = null) => {
        const ids = getSelectedIds();
        if (ids.length === 0) return;
        const tc = (key, n, params) => (window.i18n ? window.i18n.tc(key, n, params) : key);
        if (value === null) {
            const archivedCount = selectedRecordings.value.filter(r => r.is_archived).length;
            value = archivedCount < ids.length / 2;
        }
        bulkActionInProgress.value = true;
        try {
            const response = await fetch('/api/recordings/bulk-toggle', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': getCsrfToken() },
                body: JSON.stringify({ recording_ids: ids, field: 'archive', value })
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.archiveStatusFailed'));
            const affected = new Set(data.affected_ids || ids);
            // They leave the current view unless a search is showing both.
            if (!searchQuery.value && value !== showArchivedRecordings.value) {
                recordings.value = recordings.value.filter(r => !affected.has(r.id));
            } else {
                recordings.value.forEach(r => { if (affected.has(r.id)) r.is_archived = value; });
            }
            if (selectedRecording.value && affected.has(selectedRecording.value.id)) {
                selectedRecording.value.is_archived = value;
            }
            showToast(tc(value ? 'archive.bulkArchived' : 'archive.bulkUnarchived', affected.size, { count: affected.size }), 'fa-box-archive', 3000, 'success');
        } catch (error) {
            console.error('Bulk archive error:', error);
            setGlobalError(error.message);
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    const bulkToggleHighlight = async (value = null) => {
        const ids = getSelectedIds();
        if (ids.length === 0) return;

        // If no value specified, toggle based on majority
        if (value === null) {
            const highlightCount = selectedRecordings.value.filter(r => r.is_highlighted).length;
            value = highlightCount < ids.length / 2;
        }

        bulkActionInProgress.value = true;

        try {
            const response = await fetch('/api/recordings/bulk-toggle', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({
                    recording_ids: ids,
                    field: 'highlight',
                    value: value
                })
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || t('errors.updateHighlightStatusFailed'));
            }

            // Update local state
            const affectedIds = new Set(data.affected_ids || ids);
            recordings.value.forEach(recording => {
                if (affectedIds.has(recording.id)) {
                    recording.is_highlighted = value;
                }
            });

            if (selectedRecording.value && affectedIds.has(selectedRecording.value.id)) {
                selectedRecording.value.is_highlighted = value;
            }

            const count = affectedIds.size;
            const starToastKey = value ? 'messages.recordingsHighlighted' : 'messages.recordingsUnhighlighted';
            showToast(t(count === 1 ? starToastKey : `${starToastKey}Plural`, { count }), 'fa-star', 3000, 'success');
        } catch (error) {
            console.error('Bulk toggle highlight error:', error);
            setGlobalError(t('errors.updateHighlightStatusFailedDetail', { error: error.message }));
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    // =========================================
    // Bulk Folder Assignment
    // =========================================

    const bulkAssignFolder = async (folderId) => {
        const ids = getSelectedIds();
        if (ids.length === 0) return;

        bulkActionInProgress.value = true;
        showBulkFolderModal.value = false;

        try {
            const response = await fetch('/api/recordings/bulk/folder', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': getCsrfToken()
                },
                body: JSON.stringify({
                    recording_ids: ids,
                    folder_id: folderId
                })
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || t('errors.updateFoldersFailed'));
            }

            // The server skips a recording that is gone or that the user can
            // only view, and names it in skipped: only the others moved.
            const skipped = Array.isArray(data.skipped) ? data.skipped : [];
            const skippedIds = new Set(skipped.map(s => s.id));
            const movedIds = ids.filter(id => !skippedIds.has(id));

            // Update local state
            const folder = folderId ? availableFolders.value.find(f => f.id === folderId) : null;
            recordings.value.forEach(recording => {
                if (movedIds.includes(recording.id)) {
                    recording.folder_id = folderId;
                    recording.folder = folder;
                }
            });

            // Update selected recording if affected
            if (selectedRecording.value && movedIds.includes(selectedRecording.value.id)) {
                selectedRecording.value.folder_id = folderId;
                selectedRecording.value.folder = folder;
            }

            // Update folder recording counts
            if (availableFolders.value) {
                availableFolders.value.forEach(f => {
                    const count = recordings.value.filter(r => r.folder_id === f.id).length;
                    f.recording_count = count;
                });
            }

            const count = data.updated_count ?? movedIds.length;
            if (count > 0 && folderId) {
                showToast(t(count === 1 ? 'messages.recordingsMovedToFolder' : 'messages.recordingsMovedToFolderPlural', { count, name: folder?.name || t('form.folder') }), 'fa-folder', 3000, 'success');
            } else if (count > 0) {
                showToast(t(count === 1 ? 'messages.recordingsRemovedFromFolder' : 'messages.recordingsRemovedFromFolderPlural', { count }), 'fa-folder-minus', 3000, 'success');
            }
            if (skipped.length > 0) {
                const n = skipped.length;
                showToast(t(n === 1 ? 'messages.recordingsSkippedInFolderMove' : 'messages.recordingsSkippedInFolderMovePlural', { count: n }), 'fa-exclamation-triangle', 5000, 'warning');
            }
        } catch (error) {
            console.error('Bulk folder assignment error:', error);
            setGlobalError(t('errors.updateFoldersFailedDetail', { error: error.message }));
        } finally {
            bulkActionInProgress.value = false;
        }
    };

    return {
        // Modal state
        showBulkDeleteModal,
        showBulkTagModal,
        showBulkReprocessModal,
        showBulkFolderModal,
        showBulkMergeModal,
        bulkTagAction,
        bulkTagSelectedId,
        bulkReprocessType,
        mergeOrderedList,
        mergeTitle,
        mergeOriginals,
        mergeOriginalsOptions,
        mergeMovesFiles,
        mergeStorageNotice,
        mergeInProgress,
        mergeAddPickerOpen,
        mergeAddSearch,
        mergeCandidates,
        mergePickerLoading,
        mergePickerHasMore,
        loadMoreMergeCandidates,
        mergeMode,
        mergeNotesSourceId,
        mergeNotesCandidates,

        // Bulk Delete
        openBulkDeleteModal,
        closeBulkDeleteModal,
        executeBulkDelete,

        // Bulk Tag
        openBulkTagModal,
        closeBulkTagModal,
        executeBulkTag,

        // Bulk Reprocess
        openBulkReprocessModal,
        closeBulkReprocessModal,
        executeBulkReprocess,

        // Merge
        openBulkMergeModal,
        openMergeForRecording,
        closeBulkMergeModal,
        openMergeWith,
        addMergeCandidate,
        removeMergeItem,
        moveMergeItem,
        executeBulkMerge,

        // Bulk Toggle
        bulkToggleInbox,
        bulkToggleHighlight,
        bulkToggleArchive,

        // Bulk Folder
        bulkAssignFolder
    };
}

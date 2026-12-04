/**
 * Folders Management Composable
 * Handles folder operations for recordings
 */

import { folderMarkColor } from '../utils/colors.js';

const { computed, ref } = Vue;

// Guarded: the module can run before i18n.js has loaded.
const t = (key, params) => (window.i18n ? window.i18n.t(key, params) : key);

export function useFolders({
    recordings,
    availableFolders,
    filterFolder,
    foldersEnabled = { value: false },
    selectedRecording,
    showToast,
    setGlobalError
}) {
    // Computed / Helpers
    const getRecordingFolder = (recording) => {
        if (!recording || !recording.folder_id) return null;
        // Try to get from recording.folder first, then lookup
        if (recording.folder) return recording.folder;
        return availableFolders.value?.find(f => f.id === recording.folder_id) || null;
    };

    const getFolderById = (folderId) => {
        if (!folderId || !availableFolders.value) return null;
        // Use == for loose equality to handle string/number type mismatch (e.g., from localStorage)
        return availableFolders.value.find(f => f.id == folderId) || null;
    };

    const getFolderColor = (folderId) => {
        const folder = getFolderById(folderId);
        return folder?.color || '#10B981';
    };

    // The folder colour for a dot, icon or name drawn on the page: a white
    // folder stays visible on a light page, a black one on a dark page.
    const getFolderMarkColor = (folderId) => folderMarkColor(getFolderColor(folderId));

    const getFolderName = (folderId) => {
        const folder = getFolderById(folderId);
        return folder?.name || t('form.folder');
    };

    // Full path ("Projects / Alpha / 2026") for <option> text, so a closed
    // select still shows where a subfolder sits (#585).
    const folderOptionLabel = (folder) => (window.SpeakrFolderTree
        ? window.SpeakrFolderTree.pathLabel(folder) : (folder?.name || ''));

    // Left indent for a subfolder in a list; none at the top level, so a
    // list without subfolders keeps its exact layout. Put it on the row's
    // leading icon or dot, not on the row: a full-width row with a margin
    // overflows, which pushes its count or check mark out of line.
    const folderIndentStyle = (folder) => (folder?.depth ? { marginLeft: (folder.depth * 16) + 'px' } : null);

    // The "Include subfolders" option only shows when the folder filter is
    // on a folder that has subfolders.
    const selectedFolderHasChildren = computed(() => {
        const id = filterFolder?.value;
        if (!id || id === 'none' || !window.SpeakrFolderTree) return false;
        return window.SpeakrFolderTree.hasChildren(availableFolders.value, Number(id));
    });

    // The folder filter of the list: folders are on and the user has one.
    const showsFolderFilter = computed(() => !!foldersEnabled.value && (availableFolders.value || []).length > 0);

    // The "Include subfolders" option of the folder filter.
    const canIncludeSubfolders = computed(() => !!foldersEnabled.value && selectedFolderHasChildren.value);

    const getAvailableFoldersForRecording = () => {
        if (!availableFolders.value) return [];
        return availableFolders.value;
    };

    // Methods
    const assignFolderToRecording = async (recordingId, folderId) => {
        try {
            const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');

            const response = await fetch(`/api/recordings/${recordingId}/folder`, {
                method: 'PUT',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken
                },
                body: JSON.stringify({ folder_id: folderId || null })
            });

            if (!response.ok) {
                const errorData = await response.json();
                throw new Error(errorData.error || t('errors.updateFolderFailed'));
            }

            const updatedRecording = await response.json();

            // Update local recording data
            const recordingInList = recordings.value.find(r => r.id === recordingId);
            if (recordingInList) {
                recordingInList.folder_id = updatedRecording.folder_id;
                recordingInList.folder = updatedRecording.folder;
            }

            // Update selectedRecording if it matches
            if (selectedRecording.value && selectedRecording.value.id === recordingId) {
                selectedRecording.value.folder_id = updatedRecording.folder_id;
                selectedRecording.value.folder = updatedRecording.folder;
            }

            // Update folder recording counts
            if (availableFolders.value) {
                availableFolders.value.forEach(f => {
                    const count = recordings.value.filter(r => r.folder_id === f.id).length;
                    f.recording_count = count;
                });
            }

            if (folderId) {
                const folder = availableFolders.value?.find(f => f.id === folderId);
                showToast(t('messages.movedToFolder', { name: folder?.name || t('sharing.unknown') }), 'fa-folder', 2000, 'success');
            } else {
                showToast(t('messages.removedFromFolder'), 'fa-folder-minus', 2000, 'success');
            }

            return updatedRecording;

        } catch (error) {
            console.error('Error updating folder:', error);
            setGlobalError(t('errors.updateFolderFailedDetail', { error: error.message }));
            return null;
        }
    };

    const removeRecordingFromFolder = async (recordingId) => {
        return assignFolderToRecording(recordingId, null);
    };

    return {
        // Methods
        getRecordingFolder,
        getFolderById,
        getFolderColor,
        getFolderMarkColor,
        folderMarkColor,
        getFolderName,
        getAvailableFoldersForRecording,
        folderOptionLabel,
        folderIndentStyle,
        selectedFolderHasChildren,
        showsFolderFilter,
        canIncludeSubfolders,
        assignFolderToRecording,
        removeRecordingFromFolder
    };
}

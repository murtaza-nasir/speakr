/**
 * Recording options composable
 *
 * The tags and folders that can be used on the open recording. The owner can
 * use every tag and folder in the lists. On a recording shared with the
 * user, GET /api/recordings/<id>/options answers for it: the rules are the
 * server's, and this module holds no copy of them.
 */

const { computed, ref, watch } = Vue;

export function useRecordingOptions({ selectedRecording, availableFolders }) {
    // null: every option (own recording, or no answer); undefined: not answered yet
    const options = ref(null);
    let request = 0;

    const load = async (recording) => {
        const current = ++request;
        if (!recording || !recording.id || !recording.is_shared) {
            options.value = null;
            return;
        }
        if (options.value?.id !== recording.id) options.value = undefined;
        let answer = null;
        try {
            const response = await fetch(`/api/recordings/${recording.id}/options`);
            if (response.ok) answer = { ...(await response.json()), id: recording.id };
        } catch (error) {
            console.warn('Error loading the options of the recording:', error);
        }
        // An answer that a later request has overtaken is dropped
        if (current === request) options.value = answer;
    };

    // Again after a change of its tags or folder, which can change the rest
    watch(() => {
        const recording = selectedRecording.value;
        return recording ? [recording.id, recording.is_shared, recording.folder_id,
            (recording.tags || []).map(tag => tag.id).sort().join()].join('|') : '';
    }, () => load(selectedRecording.value), { immediate: true });

    const allows = (field, id) => options.value === null || !!options.value?.[field]?.includes(id);
    const canApplyTag = (tag) => allows('tag_ids', tag.id);
    const canRemoveTag = (tag) => allows('removable_tag_ids', tag.id);
    const canLeaveFolder = computed(() => options.value === null || !!options.value?.no_folder);
    const foldersForRecording = computed(() => (availableFolders.value || []).filter(
        folder => folder.id == selectedRecording.value?.folder_id || allows('folder_ids', folder.id)));

    // Whether the folder menu has anything to choose
    const canChangeFolder = computed(() => options.value === null || !!options.value?.folder_ids?.length
        || (canLeaveFolder.value && !!selectedRecording.value?.folder_id));

    return { canApplyTag, canRemoveTag, canLeaveFolder, canChangeFolder, foldersForRecording };
}

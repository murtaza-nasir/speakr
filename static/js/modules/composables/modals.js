/**
 * Modal management composable
 * Handles opening, closing, and saving modal dialogs
 */

import { isVideoRecording } from '../utils/recording-rules.js';

// Guarded: the module can run before i18n.js has loaded.
const t = (key, params) => (window.i18n ? window.i18n.t(key, params) : key);

export function useModals(state, utils) {
    const {
        showDeleteModal,
        showReprocessModal, showResetModal, showShareModal,
        showSharesListModal, showTextEditorModal, showAsrEditorModal,
        showAddSpeakerModal, showEditTextModal,
        showShareDeleteModal, showUnifiedShareModal, showColorSchemeModal,
        showSystemAudioHelpModal, recordingToDelete, recordingToReset,
        selectedRecording, recordings, currentView, totalRecordings, toasts, uploadQueue, allJobs,
        // DateTime picker state
        showDateTimePicker, pickerMonth, pickerYear, pickerHour, pickerMinute,
        pickerAmPm, pickerSelectedDate, dateTimePickerTarget, dateTimePickerCallback
    } = state;

    const { showToast, setGlobalError } = utils;
    const { computed } = Vue;

    // =========================================
    // Delete Recording Modal
    // =========================================

    const confirmDelete = (recording) => {
        recordingToDelete.value = recording;
        showDeleteModal.value = true;
    };

    const cancelDelete = () => {
        showDeleteModal.value = false;
        recordingToDelete.value = null;
    };

    const deleteRecording = async () => {
        if (!recordingToDelete.value) return;
        const deletedId = recordingToDelete.value.id;
        try {
            const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const response = await fetch(`/recording/${deletedId}`, {
                method: 'DELETE',
                headers: { 'X-CSRFToken': csrfToken }
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.deleteRecordingFailed'));

            // Capture the deleted recording's index BEFORE removing it,
            // so when the deleted one was the selectedRecording we can
            // pick a sensible neighbour to land on (the next sibling
            // visually, or the previous one if we deleted the last
            // entry) instead of dropping the user into an empty
            // surface.
            const wasSelected = selectedRecording.value?.id === deletedId;
            const deletedIndex = recordings.value.findIndex(r => r.id === deletedId);

            // Remove from recordings list
            recordings.value = recordings.value.filter(r => r.id !== deletedId);
            // Its Ambrose thread goes with it.
            if (utils.onRecordingsDeleted) utils.onRecordingsDeleted([deletedId]);
            totalRecordings.value--;

            // Remove from upload queue if present (frontend tracking)
            if (uploadQueue?.value) {
                uploadQueue.value = uploadQueue.value.filter(item => item.recordingId !== deletedId);
            }

            // Remove from backend job queue if present (backend processing tracking)
            // This is critical - without this, deleted recordings remain in processing queue
            if (allJobs?.value) {
                allJobs.value = allJobs.value.filter(job => job.recording_id !== deletedId);
            }

            // Re-select a neighbour when the deleted recording was the
            // selected one. If anything remains: pick the recording at
            // the same index (next sibling) or the new last one if we
            // were at the end. Falls back to clearing selection only
            // when the list is now empty.
            if (wasSelected) {
                const remaining = recordings.value;
                if (remaining.length > 0) {
                    const nextIndex = Math.min(deletedIndex, remaining.length - 1);
                    // Navigate through selectRecording so the neighbour's FULL
                    // detail (transcription/summary) is fetched. Assigning the
                    // light list object directly left the detail pane showing
                    // "No transcription available" until the row was clicked again.
                    if (utils.selectRecording) {
                        utils.selectRecording(remaining[nextIndex]);
                    } else {
                        selectedRecording.value = remaining[nextIndex];
                        currentView.value = 'detail';
                    }
                } else {
                    selectedRecording.value = null;
                    currentView.value = null;
                }
            }

            showToast(t('messages.recordingDeleted'), 'fa-trash');
            showDeleteModal.value = false;
            recordingToDelete.value = null;
        } catch (error) {
            setGlobalError(t('errors.deleteRecordingFailedDetail', { error: error.message }));
        }
    };

    // Delete audio, keep transcript. Same right as deleting the recording;
    // the recording stays in every list and shows as "Audio removed".
    const showDeleteAudioModal = Vue.ref(false);
    const recordingToDeleteAudio = Vue.ref(null);
    const isDeletingAudio = Vue.ref(false);

    const confirmDeleteAudio = (recording) => {
        recordingToDeleteAudio.value = recording;
        showDeleteAudioModal.value = true;
    };

    const cancelDeleteAudio = () => {
        showDeleteAudioModal.value = false;
        recordingToDeleteAudio.value = null;
    };

    const deleteRecordingAudio = async () => {
        const recording = recordingToDeleteAudio.value;
        if (!recording) return;
        const t = (key) => (window.i18n ? window.i18n.t(key) : key);
        isDeletingAudio.value = true;
        try {
            const response = await fetch(`/recording/${recording.id}/delete_audio`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' }
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.removeAudioFailed'));

            const removedAt = data.recording && data.recording.audio_deleted_at;
            recording.audio_deleted_at = removedAt;
            const index = recordings.value.findIndex(r => r.id === recording.id);
            if (index !== -1) recordings.value[index].audio_deleted_at = removedAt;
            if (selectedRecording.value && selectedRecording.value.id === recording.id) {
                selectedRecording.value.audio_deleted_at = removedAt;
            }
            showToast(t(isVideoRecording(recording) ? 'deleteAudio.doneVideo' : 'deleteAudio.done'), 'fa-volume-xmark');
            cancelDeleteAudio();
        } catch (error) {
            setGlobalError(error.message);
        } finally {
            isDeletingAudio.value = false;
        }
    };
    // =========================================
    // Reset Modal
    // =========================================

    const openResetModal = (recording) => {
        recordingToReset.value = recording;
        showResetModal.value = true;
    };

    const cancelReset = () => {
        showResetModal.value = false;
        recordingToReset.value = null;
    };

    const resetRecording = async () => {
        if (!recordingToReset.value) return;
        try {
            const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const response = await fetch(`/recording/${recordingToReset.value.id}/reset_status`, {
                method: 'POST',
                headers: { 'X-CSRFToken': csrfToken }
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.resetRecordingFailed'));

            const clearTranscriptState = (recording) => {
                if (!recording) return;
                recording.status = 'PENDING';
                if ('transcription' in recording) {
                    recording.transcription = '';
                    if ('transcription_translation' in recording) recording.transcription_translation = '';
                } else {
                    // Metadata records carry flags, not the text: keep them
                    // metadata and mark the transcript as gone.
                    recording.has_transcription = false;
                    recording.has_transcription_translation = false;
                    recording.has_translation = false;
                }
                if ('summary' in recording) recording.summary = '';
            };

            // Update recording status
            const index = recordings.value.findIndex(r => r.id === recordingToReset.value.id);
            if (index !== -1) clearTranscriptState(recordings.value[index]);

            if (selectedRecording.value?.id === recordingToReset.value.id) {
                clearTranscriptState(selectedRecording.value);
            }

            showToast(t('messages.recordingResetForReprocessing'), 'fa-redo');
            showResetModal.value = false;
            recordingToReset.value = null;
        } catch (error) {
            setGlobalError(t('errors.resetRecordingFailedDetail', { error: error.message }));
        }
    };

    // =========================================
    // System Audio Help Modal
    // =========================================

    const openSystemAudioHelpModal = () => {
        showSystemAudioHelpModal.value = true;
    };

    const closeSystemAudioHelpModal = () => {
        showSystemAudioHelpModal.value = false;
    };

    // =========================================
    // Toast Management
    // =========================================

    const dismissToast = (id) => {
        toasts.value = toasts.value.filter(t => t.id !== id);
    };

    // =========================================
    // DateTime Picker
    // =========================================

    // Month and weekday names follow the interface language. Reading
    // showDateTimePicker recomputes them each time the picker opens, by which
    // time i18n.js has loaded.
    const pickerLocale = () => window.i18n?.getIntlLocale?.();
    const monthNames = computed(() => {
        void showDateTimePicker.value;
        const fmt = new Intl.DateTimeFormat(pickerLocale(), { month: 'long' });
        return Array.from({ length: 12 }, (_, m) => fmt.format(new Date(2000, m, 1)));
    });
    const dayNames = computed(() => {
        void showDateTimePicker.value;
        const fmt = new Intl.DateTimeFormat(pickerLocale(), { weekday: 'short' });
        // 2 January 2000 was a Sunday; the grid starts on Sunday.
        return Array.from({ length: 7 }, (_, d) => fmt.format(new Date(2000, 0, 2 + d)));
    });

    // Generate available years (10 years before and after current year)
    const availableYears = computed(() => {
        const currentYear = new Date().getFullYear();
        const years = [];
        for (let y = currentYear - 10; y <= currentYear + 10; y++) {
            years.push(y);
        }
        return years;
    });

    // Generate hours for 12-hour format
    const hours12 = computed(() => {
        const hours = [];
        for (let h = 1; h <= 12; h++) {
            hours.push({ value: h, label: h.toString() });
        }
        return hours;
    });

    // Generate minutes
    const minutes = computed(() => {
        const mins = [];
        for (let m = 0; m < 60; m++) {
            mins.push(m);
        }
        return mins;
    });

    // Generate calendar days for current month view
    const calendarDays = computed(() => {
        const days = [];
        const year = pickerYear.value;
        const month = pickerMonth.value;

        // First day of the month
        const firstDay = new Date(year, month, 1);
        const startingDay = firstDay.getDay();

        // Last day of the month
        const lastDay = new Date(year, month + 1, 0);
        const totalDays = lastDay.getDate();

        // Previous month days to fill the grid
        const prevMonthLastDay = new Date(year, month, 0).getDate();
        for (let i = startingDay - 1; i >= 0; i--) {
            days.push({
                day: prevMonthLastDay - i,
                date: new Date(year, month - 1, prevMonthLastDay - i),
                inMonth: false,
                isToday: false,
                isSelected: false
            });
        }

        // Current month days
        const today = new Date();
        for (let d = 1; d <= totalDays; d++) {
            const date = new Date(year, month, d);
            const isToday = date.toDateString() === today.toDateString();
            const isSelected = pickerSelectedDate.value &&
                              date.toDateString() === pickerSelectedDate.value.toDateString();
            days.push({
                day: d,
                date: date,
                inMonth: true,
                isToday: isToday,
                isSelected: isSelected
            });
        }

        // Next month days to fill the grid (6 rows * 7 days = 42 total)
        const remainingDays = 42 - days.length;
        for (let d = 1; d <= remainingDays; d++) {
            days.push({
                day: d,
                date: new Date(year, month + 1, d),
                inMonth: false,
                isToday: false,
                isSelected: false
            });
        }

        return days;
    });

    const openDateTimePicker = (target, currentValue, callback) => {
        dateTimePickerTarget.value = target;
        dateTimePickerCallback.value = callback;

        // Parse current value if exists. meeting_date is stored as naive UTC
        // (same convention as created_at), so append 'Z' to naive datetime
        // strings so the picker opens showing the viewer's LOCAL time — the
        // same value the date chip displays (#320). Date-only values are
        // parsed as local noon so the calendar date never shifts.
        if (currentValue) {
            let date;
            if (typeof currentValue === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(currentValue)) {
                const [y, m, d] = currentValue.split('-').map(Number);
                date = new Date(y, m - 1, d, 12, 0, 0);
            } else if (typeof currentValue === 'string'
                       && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(currentValue)
                       && !/(?:Z|[+-]\d{2}:?\d{2})$/.test(currentValue)) {
                date = new Date(currentValue.replace(' ', 'T') + 'Z');
            } else {
                date = new Date(currentValue);
            }
            if (!isNaN(date.getTime())) {
                pickerSelectedDate.value = date;
                pickerMonth.value = date.getMonth();
                pickerYear.value = date.getFullYear();

                let hours = date.getHours();
                const ampm = hours >= 12 ? 'PM' : 'AM';
                hours = hours % 12;
                hours = hours === 0 ? 12 : hours;

                pickerHour.value = hours;
                pickerMinute.value = date.getMinutes();
                pickerAmPm.value = ampm;
            } else {
                setPickerToNow();
            }
        } else {
            setPickerToNow();
        }

        showDateTimePicker.value = true;
    };

    const setPickerToNow = () => {
        const now = new Date();
        pickerSelectedDate.value = now;
        pickerMonth.value = now.getMonth();
        pickerYear.value = now.getFullYear();

        let hours = now.getHours();
        const ampm = hours >= 12 ? 'PM' : 'AM';
        hours = hours % 12;
        hours = hours === 0 ? 12 : hours;

        pickerHour.value = hours;
        pickerMinute.value = now.getMinutes();
        pickerAmPm.value = ampm;
    };

    const closeDateTimePicker = () => {
        showDateTimePicker.value = false;
        dateTimePickerTarget.value = null;
        dateTimePickerCallback.value = null;
    };

    const prevMonth = () => {
        if (pickerMonth.value === 0) {
            pickerMonth.value = 11;
            pickerYear.value--;
        } else {
            pickerMonth.value--;
        }
    };

    const nextMonth = () => {
        if (pickerMonth.value === 11) {
            pickerMonth.value = 0;
            pickerYear.value++;
        } else {
            pickerMonth.value++;
        }
    };

    const updatePickerView = () => {
        // Called when month/year dropdowns change
        // The computed calendarDays will automatically update
    };

    const selectDate = (date) => {
        pickerSelectedDate.value = date;
    };

    const setToNow = () => {
        setPickerToNow();
    };

    const setToToday = () => {
        const today = new Date();
        pickerSelectedDate.value = today;
        pickerMonth.value = today.getMonth();
        pickerYear.value = today.getFullYear();
        // Keep the current time
    };

    const clearDateTime = () => {
        pickerSelectedDate.value = null;
        const now = new Date();
        pickerMonth.value = now.getMonth();
        pickerYear.value = now.getFullYear();
        pickerHour.value = 12;
        pickerMinute.value = 0;
        pickerAmPm.value = 'PM';
    };

    const formatPickerPreview = () => {
        if (!pickerSelectedDate.value) return '';

        const date = new Date(pickerSelectedDate.value);
        let hours = pickerHour.value;
        if (pickerAmPm.value === 'AM') {
            hours = hours === 12 ? 0 : hours;
        } else {
            hours = hours === 12 ? 12 : hours + 12;
        }
        date.setHours(hours, pickerMinute.value, 0, 0);

        return new Intl.DateTimeFormat(pickerLocale(), { dateStyle: 'long', timeStyle: 'short' }).format(date);
    };

    const applyDateTime = () => {
        if (!pickerSelectedDate.value) {
            // If no date selected, just close
            closeDateTimePicker();
            return;
        }

        // Build the full datetime
        const date = new Date(pickerSelectedDate.value);
        let hours = pickerHour.value;

        // Convert 12-hour to 24-hour
        if (pickerAmPm.value === 'AM') {
            hours = hours === 12 ? 0 : hours;
        } else {
            hours = hours === 12 ? 12 : hours + 12;
        }

        date.setHours(hours);
        date.setMinutes(pickerMinute.value);
        date.setSeconds(0);
        date.setMilliseconds(0);

        // Convert the picked LOCAL time to a naive UTC ISO string
        // (YYYY-MM-DDTHH:mm:ss) — the backend storage convention shared with
        // created_at. The display side (parseServerInstant) converts it back
        // to the viewer's timezone, so what the user picked is what they see,
        // and repeated edits don't drift (#320).
        const isoString = date.toISOString().slice(0, 19);

        // Call the callback with the result
        if (dateTimePickerCallback.value) {
            dateTimePickerCallback.value(isoString, date);
        }

        closeDateTimePicker();
    };

    // Helper to open datetime picker for meeting date
    const openMeetingDatePicker = () => {
        if (!selectedRecording.value) return;

        openDateTimePicker(
            'meeting_date',
            selectedRecording.value.meeting_date,
            (isoString) => {
                selectedRecording.value.meeting_date = isoString;
                // Auto-save the change
                saveInlineMeetingDate();
            }
        );
    };

    // Save meeting date inline (similar to other inline edits)
    const saveInlineMeetingDate = async () => {
        if (!selectedRecording.value) return;

        const fullPayload = {
            id: selectedRecording.value.id,
            title: selectedRecording.value.title,
            participants: selectedRecording.value.participants,
            notes: selectedRecording.value.notes,
            summary: selectedRecording.value.summary,
            meeting_date: selectedRecording.value.meeting_date
        };

        try {
            const csrfTokenValue = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const response = await fetch('/save', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfTokenValue
                },
                body: JSON.stringify(fullPayload)
            });

            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.saveMeetingDateFailed'));

            showToast(t('messages.meetingDateUpdated'), 'fa-calendar-check');
        } catch (error) {
            showToast(t('messages.failedToSave', { error: error.message }), 'fa-exclamation-circle', 3000, 'error');
        }
    };

    return {
        // Delete modal
        confirmDelete,
        cancelDelete,
        deleteRecording,

        // Delete audio
        showDeleteAudioModal, recordingToDeleteAudio, isDeletingAudio,
        confirmDeleteAudio, cancelDeleteAudio, deleteRecordingAudio,

        // Reset modal
        openResetModal,
        cancelReset,
        resetRecording,

        // System audio help
        openSystemAudioHelpModal,
        closeSystemAudioHelpModal,

        // Toast
        dismissToast,

        // DateTime picker
        monthNames,
        dayNames,
        availableYears,
        hours12,
        minutes,
        calendarDays,
        openDateTimePicker,
        closeDateTimePicker,
        prevMonth,
        nextMonth,
        updatePickerView,
        selectDate,
        setToNow,
        setToToday,
        clearDateTime,
        formatPickerPreview,
        applyDateTime,
        openMeetingDatePicker
    };
}

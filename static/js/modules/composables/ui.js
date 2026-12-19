/**
 * UI management composable
 * Handles dark mode, color schemes, sidebar, and other UI state
 */

import { savedColorScheme } from '../utils/theme-defaults.js';
import { canEditRecording } from '../utils/recording-rules.js';
import { filenameFromContentDisposition } from '../utils/content-disposition.js';
import { confirmDialog } from '../utils/dialogs.js';
import { realSpeakers } from '../utils/speaker-labels.js';
import { audioAddress, holdPlayback, isAddressOf, replacedRevision, resumePlayback, revisionAfter } from '../utils/reload-players.js';
import { loadEasyMDE } from '../utils/easymde-loader.js';

/**
 * Decide whether the sidebar should start collapsed.
 *
 * Under Tailwind's `lg` breakpoint the sidebar stops being a column and becomes
 * an overlay with a half-opaque backdrop across the whole app
 * (templates/components/sidebar.html renders that backdrop whenever the sidebar
 * is expanded and the screen is narrow). So on a narrow screen an expanded
 * sidebar does not just take up room, it greys out everything behind it.
 *
 * The stored `sidebarCollapsed` value is a preference someone set at a desktop
 * width, and restoring it on a narrow screen is what puts a first-time visitor
 * behind that grey. Narrow screens therefore always start collapsed, and the
 * stored preference is left alone so it still applies when the window is wide
 * again.
 *
 * @param {string|null} saved  raw localStorage value ('true' / 'false' / null)
 * @param {boolean} isMobileScreen  true below the lg breakpoint
 * @returns {boolean} whether the sidebar should start collapsed
 */
export function resolveSidebarCollapsed(saved, isMobileScreen) {
    if (isMobileScreen) return true;
    if (saved === null || saved === undefined) return false;
    return saved === 'true';
}

// Whether a markdown editor is in fullscreen, as a class on <body> for the
// stylesheet (styles.css hides the speaker legend under it). Called when an
// editor enters or leaves fullscreen and after one is removed.
const syncEditorFullscreen = () => {
    document.body.classList.toggle('md-editor-fullscreen', !!document.querySelector('.editor-fullscreen, .CodeMirror-fullscreen'));
};

// The title field is rendered twice, in the desktop header and in the phone
// bar, and only one of them is on screen. Vue does not render `ref`, so the
// fields are found by their data-title-input attribute (#686).
export function visibleTitleInput(root) {
    const fields = Array.from((root || document).querySelectorAll('input[data-title-input]'));
    return fields.find(field => field.getClientRects().length > 0) || null;
}

export function useUI(state, utils, processedTranscription) {
    const {
        isDarkMode, currentColorScheme, colorSchemes, isSidebarCollapsed,
        showColorSchemeModal, isUserMenuOpen, showHeaderFolderMenu, showHeaderReprocessMenu, showHeaderMoreMenu, currentView, showUploadModal, selectedRecording,
        windowWidth, isMobileScreen, showAdvancedFilters, showSortOptions,
        searchTipsExpanded, isMetadataExpanded, editingParticipants, editingMeetingDate,
        editingSummary, tempSummaryContent, summaryMarkdownEditorInstance,
        leftColumnWidth, rightColumnWidth, isResizing, playerVolume,
        audioIsPlaying, audioCurrentTime, audioDuration, audioIsMuted, audioIsLoading,
        editingNotes, tempNotesContent, transcriptionViewMode,
        viewingTranslation,
        notesMarkdownEditor, markdownEditorInstance, autoSaveTimer, csrfToken,
        summaryMarkdownEditor, recordingNotesEditor, recordingMarkdownEditorInstance,
        recordingNotes, showDownloadMenu, showSummaryDownloadMenu, transcriptDownloadFormat, currentPlayingSegmentIndex, followPlayerMode,
        playbackRate, showSpeedMenu, playbackSpeeds, modalPlaybackRate, speedMenuPosition,
        videoFullscreen, fullscreenControlsVisible, fullscreenControlsTimer, videoCollapsed,
        regeneratingTitle,
        // Sidebar folder filter and upload-form folder selection — used by
        // switchToUploadView to seed the new-recording dialog from the
        // currently-selected sidebar folder.
        filterFolder, selectedFolderId,
    } = state;

    const autoSaveDelay = 2000; // 2 seconds

    // The editors now wait for the EasyMDE bundle before they mount, so two
    // callers arriving while it loads must not both construct one editor on
    // the same textarea.
    let loadingSummaryEditor = false;
    let loadingNotesEditor = false;
    let loadingRecordingNotesEditor = false;

    const { showToast, nextTick, t } = utils;
    const { ref, computed, watch } = Vue;

    // isMobile computed
    const isMobile = computed(() => windowWidth.value < 768);

    // The address of the open recording's audio in its players (#707):
    // /audio/<id>?v=<audio_revision>. The revision is the one the players
    // were loaded with; a refreshed copy of the recording that reports
    // another one loads the new file (the watcher in initializeUI).
    const playerAudio = ref({ id: null, revision: null });
    const playerRevision = (recording) => {
        if (!recording) return null;
        const held = playerAudio.value;
        return held.id === recording.id ? held.revision : (recording.audio_revision ?? null);
    };
    const selectedAudioSrc = computed(() => {
        const recording = selectedRecording.value;
        if (!recording || recording.id == null) return '';
        return audioAddress(`/audio/${recording.id}`, playerRevision(recording));
    });

    // A player of the open recording reported an error. When the stored file
    // was replaced meanwhile (the server refuses a range of the old one with
    // a 410), the players load the current file at the same position.
    const handlePlayerError = async (event) => {
        const media = event.target;
        const recording = selectedRecording.value;
        if (!media || !['AUDIO', 'VIDEO'].includes(media.tagName) || !recording || recording.id == null) return;
        const route = `/audio/${recording.id}`;
        if (!isAddressOf(media.getAttribute('src'), route)) return;
        const latest = await replacedRevision(route, playerRevision(recording), async () => {
            const response = await fetch(`/recording/${recording.id}/status`);
            if (!response.ok) return undefined;
            return (await response.json()).audio_revision;
        });
        if (latest !== undefined && selectedRecording.value && selectedRecording.value.id === recording.id) {
            selectedRecording.value = { ...selectedRecording.value, audio_revision: latest };
        }
    };

    // Toggle dark mode
    const toggleDarkMode = () => {
        isDarkMode.value = !isDarkMode.value;
        localStorage.setItem('darkMode', isDarkMode.value);

        if (isDarkMode.value) {
            document.documentElement.classList.add('dark');
        } else {
            document.documentElement.classList.remove('dark');
        }

        // Re-apply current color scheme for new mode
        applyColorScheme(currentColorScheme.value);
        if (window.speakrSaveTheme) window.speakrSaveTheme('darkMode');
    };

    // Initialize dark mode from storage
    const initializeDarkMode = () => {
        const savedMode = localStorage.getItem('darkMode');
        if (savedMode !== null) {
            isDarkMode.value = savedMode === 'true';
        } else {
            // Check system preference
            isDarkMode.value = window.matchMedia('(prefers-color-scheme: dark)').matches;
        }

        if (isDarkMode.value) {
            document.documentElement.classList.add('dark');
        } else {
            document.documentElement.classList.remove('dark');
        }
    };

    // Apply a color scheme
    const applyColorScheme = (schemeId, mode = null) => {
        const targetMode = mode || (isDarkMode.value ? 'dark' : 'light');
        const scheme = colorSchemes[targetMode].find(s => s.id === schemeId);

        if (!scheme) {
            console.warn(`Color scheme '${schemeId}' not found for mode '${targetMode}'`);
            return;
        }

        // Remove all theme classes
        const allThemeClasses = [
            ...colorSchemes.light.map(s => s.class),
            ...colorSchemes.dark.map(s => s.class)
        ].filter(c => c !== '');

        document.documentElement.classList.remove(...allThemeClasses);

        // Add new theme class if not default
        if (scheme.class) {
            document.documentElement.classList.add(scheme.class);
        }

        currentColorScheme.value = schemeId;
    };

    // A scheme the user picks is stored in this browser (and saved with the
    // account). Applying the stored or default scheme stores nothing, so a
    // value in localStorage is always a choice someone made
    // (templates/includes/theme_account.html).
    const storeColorScheme = (schemeId) => {
        try { localStorage.setItem('colorScheme', schemeId); } catch (e) { /* storage blocked */ }
        if (window.speakrSaveTheme) window.speakrSaveTheme('colorScheme');
    };

    // Initialize color scheme from storage, else the page default
    const initializeColorScheme = () => {
        applyColorScheme(savedColorScheme());
    };

    // Open color scheme modal
    const openColorSchemeModal = () => {
        showColorSchemeModal.value = true;
        isUserMenuOpen.value = false;
    };

    // Close color scheme modal
    const closeColorSchemeModal = () => {
        showColorSchemeModal.value = false;
    };

    // Select a color scheme
    const selectColorScheme = (schemeId) => {
        applyColorScheme(schemeId);
        storeColorScheme(schemeId);
        showToast(t('messages.colorSchemeApplied'), 'fa-palette');
    };

    // Reset to default color scheme
    const resetColorScheme = () => {
        applyColorScheme('blue');
        storeColorScheme('blue');
        showToast(t('messages.colorSchemeReset'), 'fa-undo');
    };

    // Toggle sidebar
    const toggleSidebar = () => {
        isSidebarCollapsed.value = !isSidebarCollapsed.value;
        localStorage.setItem('sidebarCollapsed', isSidebarCollapsed.value);
    };

    // Initialize sidebar state
    const initializeSidebar = () => {
        isSidebarCollapsed.value = resolveSidebarCollapsed(
            localStorage.getItem('sidebarCollapsed'),
            isMobileScreen.value
        );
    };

    // Switch to upload view. Guarded against silently abandoning an unsaved
    // in-app recording (issue #287(a)): if a recording is in progress or
    // stopped-but-not-yet-uploaded, confirm before leaving the recording view.
    const switchToUploadView = async () => {
        const isRecording = state.isRecording;
        const audioBlobURL = state.audioBlobURL;
        const hasUnsaved = currentView.value === 'recording'
            && ((isRecording && isRecording.value === true)
                || (audioBlobURL && audioBlobURL.value));
        if (hasUnsaved) {
            const tFn = utils.t || ((key) => key);
            const message = tFn('confirms.discardUnsavedRecording')
                || 'Leave and discard the unsaved recording?';
            if (!(await confirmDialog({ message, confirmLabel: tFn('common.discard'), danger: true }))) {
                return;
            }
        }
        // Mirror the sidebar's folder context into the upload-form folder
        // picker so opening the new-recording dialog always reflects where
        // the user thinks they are:
        //   - sidebar set to a real folder -> form pre-fills to it
        //   - sidebar set to All Recordings or Unfiled -> form clears,
        //     so a stale selection from a previous visit doesn't carry
        //     over and a new recording added now will end up unfiled
        //     unless the user explicitly picks something.
        if (filterFolder && selectedFolderId) {
            const fid = filterFolder.value;
            if (fid !== '' && fid !== 'none' && fid != null) {
                const numeric = typeof fid === 'number' ? fid : parseInt(fid, 10);
                if (Number.isFinite(numeric) && numeric > 0) {
                    selectedFolderId.value = numeric;
                }
            } else {
                selectedFolderId.value = null;
            }
        }
        // Upload is now a modal flag, not a currentView value, so the
        // underlying detail / list stays mounted behind the overlay.
        showUploadModal.value = true;
        if (isMobileScreen.value) {
            isSidebarCollapsed.value = true;
        }
    };

    // Switch to detail view
    const switchToDetailView = () => {
        currentView.value = 'detail';
        // Closing implies dismissing the upload modal too in case it
        // was open while the user navigated into a recording.
        showUploadModal.value = false;
    };

    // Dismiss the upload modal. The underlying view (list or detail)
    // is unchanged — the modal was overlay-only.
    const closeUploadView = () => {
        showUploadModal.value = false;
    };

    // Drag-to-dismiss for the .modal-panel--bottom-sheet variant on
    // mobile. Attached to the modal-header area only so dragging
    // inside the scrollable modal-body doesn't fight the gesture.
    // Pulling the sheet down past the threshold (120 px or 25 % of
    // viewport, whichever is smaller) closes the modal; releasing
    // before the threshold snaps back via the CSS transition. The
    // offset is exposed as bottomSheetDragStyle which the template
    // binds to the modal-panel's :style.
    const bottomSheetDragOffset = ref(0);
    const bottomSheetDragStartY = ref(null);
    const bottomSheetDragStyle = computed(() => {
        if (bottomSheetDragOffset.value <= 0) {
            return { transition: 'transform 200ms cubic-bezier(0.16, 1, 0.3, 1)' };
        }
        // No transition while the finger is actively dragging so it
        // tracks 1:1; transition is restored on release.
        return {
            transform: `translateY(${bottomSheetDragOffset.value}px)`,
            transition: 'none'
        };
    });

    const onSheetDragStart = (e) => {
        // Only engage on mobile (the bottom-sheet variant is
        // viewport-gated to ≤ 640 px in primitives.css; mirroring
        // the gate here avoids touch handler overhead on desktop).
        if (window.innerWidth > 640) return;
        const t = e.touches && e.touches[0];
        if (!t) return;
        bottomSheetDragStartY.value = t.clientY;
        bottomSheetDragOffset.value = 0;
    };

    const onSheetDragMove = (e) => {
        if (bottomSheetDragStartY.value == null) return;
        const t = e.touches && e.touches[0];
        if (!t) return;
        const delta = t.clientY - bottomSheetDragStartY.value;
        // Only follow downward drags; upward gestures fall through
        // so the user can scroll content in the body normally if
        // they drift onto the header by accident.
        if (delta > 0) {
            bottomSheetDragOffset.value = delta;
        } else {
            bottomSheetDragOffset.value = 0;
        }
    };

    const onSheetDragEnd = () => {
        if (bottomSheetDragStartY.value == null) return;
        const threshold = Math.min(120, window.innerHeight * 0.25);
        if (bottomSheetDragOffset.value > threshold) {
            // Snap fully off-screen before dismissing so the close
            // reads as the natural continuation of the gesture
            // rather than a hard jump.
            bottomSheetDragOffset.value = window.innerHeight;
            setTimeout(() => {
                closeUploadView();
                bottomSheetDragOffset.value = 0;
                bottomSheetDragStartY.value = null;
            }, 180);
            return;
        }
        bottomSheetDragOffset.value = 0;
        bottomSheetDragStartY.value = null;
    };

    // Switch to recording view
    const switchToRecordingView = () => {
        currentView.value = 'recording';
        if (isMobileScreen.value) {
            isSidebarCollapsed.value = true;
        }
    };

    // Set global error
    const setGlobalError = (message, duration = 7000) => {
        if (state.globalError) {
            state.globalError.value = message;
            if (duration > 0) {
                setTimeout(() => {
                    if (state.globalError.value === message) {
                        state.globalError.value = null;
                    }
                }, duration);
            }
        }
    };

    // Format file size: localized number and units (#481)
    // Without i18n.js (not loaded yet) the page still shows a size.
    const formatFileSize = (bytes) => (window.i18n?.formatFileSize ? window.i18n.formatFileSize(bytes) : `${Number(bytes) || 0} bytes`);

    // Format status
    const formatStatus = (status) => {
        if (!status || status === 'COMPLETED') return '';
        const statusMap = {
            'PENDING': t('status.queued'),
            'QUEUED': t('status.queued'),
            'PROCESSING': t('status.processing'),
            'TRANSCRIBING': t('status.transcribing'),
            'SUMMARIZING': t('status.summarizing'),
            'FAILED': t('status.failed'),
            'UPLOADING': t('status.uploading')
        };
        return statusMap[status] || status.charAt(0).toUpperCase() + status.slice(1).toLowerCase();
    };

    // Get status class
    const getStatusClass = (status) => {
        switch(status) {
            case 'PENDING': return 'status-pending';
            case 'QUEUED': return 'status-pending';
            case 'PROCESSING': return 'status-processing';
            case 'SUMMARIZING': return 'status-summarizing';
            case 'COMPLETED': return '';
            case 'FAILED': return 'status-failed';
            default: return 'status-pending';
        }
    };

    // Format time (seconds to HH:MM:SS)
    const formatTime = (seconds) => {
        if (!seconds && seconds !== 0) return '00:00';
        const h = Math.floor(seconds / 3600);
        const m = Math.floor((seconds % 3600) / 60);
        const s = Math.floor(seconds % 60);

        if (h > 0) {
            return `${h}:${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
        }
        return `${m}:${s.toString().padStart(2, '0')}`;
    };

    // Format duration in seconds to human readable
    const formatDuration = (seconds) => {
        if (!seconds && seconds !== 0) return '';

        const h = Math.floor(seconds / 3600);
        const m = Math.floor((seconds % 3600) / 60);
        const s = Math.floor(seconds % 60);

        const parts = [];
        if (h > 0) parts.push(`${h}h`);
        if (m > 0) parts.push(`${m}m`);
        if (s > 0 || parts.length === 0) parts.push(`${s}s`);

        return parts.join(' ');
    };

    // Format processing duration
    const formatProcessingDuration = (seconds) => {
        if (!seconds) return '';
        if (seconds < 60) {
            return `${Math.round(seconds)}s`;
        } else if (seconds < 3600) {
            const m = Math.floor(seconds / 60);
            const s = Math.round(seconds % 60);
            return `${m}m ${s}s`;
        } else {
            const h = Math.floor(seconds / 3600);
            const m = Math.round((seconds % 3600) / 60);
            return `${h}h ${m}m`;
        }
    };

    // --- Inline Editing ---
    const saveInlineEdit = async (field) => {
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
            if (!response.ok) throw new Error(data.error || t('messages.saveMetadataFailed'));

            // Update the recording with returned HTML
            if (data.recording) {
                if (field === 'notes' && data.recording.notes_html) {
                    selectedRecording.value.notes_html = data.recording.notes_html;
                } else if (field === 'summary' && data.recording.summary_html) {
                    selectedRecording.value.summary_html = data.recording.summary_html;
                }
            }
        } catch (error) {
            showToast(t('messages.failedToSave', { error: error.message }), 'fa-exclamation-circle', 3000, 'error');
        }
    };

    const toggleEditParticipants = () => {
        editingParticipants.value = !editingParticipants.value;
        if (!editingParticipants.value) {
            saveInlineEdit('participants');
        }
    };

    const toggleEditMeetingDate = () => {
        editingMeetingDate.value = !editingMeetingDate.value;
        if (!editingMeetingDate.value) {
            saveInlineEdit('meeting_date');
        }
    };

    const toggleEditTitle = () => {
        if (!selectedRecording.value) return;

        // Check if user has permission to edit
        if (!canEditRecording(selectedRecording.value)) {
            showToast(t('messages.noPermissionToEdit'), 'fa-exclamation-circle', 3000, 'error');
            return;
        }

        if (!state.editingTitle.value) {
            // Start editing
            state.originalTitle.value = selectedRecording.value.title || '';
            state.editingTitle.value = true;
            nextTick(() => {
                // Focus the field that is on screen
                const titleInput = visibleTitleInput(document);
                if (titleInput) {
                    titleInput.focus();
                    titleInput.select();
                }
            });
        }
    };

    const saveTitle = async () => {
        if (!selectedRecording.value) return;

        state.editingTitle.value = false;

        // Only save if title changed
        if (selectedRecording.value.title !== state.originalTitle.value) {
            await saveInlineEdit('title');
        }
    };

    const cancelEditTitle = () => {
        if (!selectedRecording.value) return;

        // Restore original title
        selectedRecording.value.title = state.originalTitle.value;
        state.editingTitle.value = false;
    };

    const regenerateTitle = async () => {
        if (!selectedRecording.value || regeneratingTitle.value) return;

        regeneratingTitle.value = true;
        try {
            const csrfTokenValue = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const response = await fetch(`/recording/${selectedRecording.value.id}/regenerate_title`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfTokenValue
                }
            });

            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('messages.regenerateTitleFailed'));

            selectedRecording.value.title = data.title;
            showToast(t('messages.titleRegenerated'), 'fa-check-circle', 3000, 'success');
        } catch (error) {
            showToast(error.message, 'fa-exclamation-circle', 3000, 'error');
        } finally {
            regeneratingTitle.value = false;
        }
    };

    const toggleEditSummary = () => {
        editingSummary.value = !editingSummary.value;
        if (editingSummary.value) {
            tempSummaryContent.value = selectedRecording.value?.summary || '';
            nextTick(() => {
                initializeSummaryMarkdownEditor().catch((error) => {
                    console.error('Failed to initialize summary markdown editor:', error);
                });
            });
        }
    };

    const cancelEditSummary = () => {
        if (summaryMarkdownEditorInstance.value) {
            summaryMarkdownEditorInstance.value.toTextArea();
            syncEditorFullscreen();
            summaryMarkdownEditorInstance.value = null;
        }
        editingSummary.value = false;
        // Restore original content
        if (selectedRecording.value) {
            selectedRecording.value.summary = tempSummaryContent.value;
        }
    };

    const saveEditSummary = async () => {
        if (summaryMarkdownEditorInstance.value) {
            selectedRecording.value.summary = summaryMarkdownEditorInstance.value.value();
            summaryMarkdownEditorInstance.value.toTextArea();
            syncEditorFullscreen();
            summaryMarkdownEditorInstance.value = null;
        }
        editingSummary.value = false;
        await saveInlineEdit('summary');
    };

    const initializeSummaryMarkdownEditor = async () => {
        if (!summaryMarkdownEditor.value) return;
        if (loadingSummaryEditor) return;

        loadingSummaryEditor = true;
        try {
            await loadEasyMDE();
            // The edit session can end or the tab can switch while the bundle
            // loads; only mount onto the textarea that is still there.
            if (!summaryMarkdownEditor.value) return;

            summaryMarkdownEditorInstance.value = new EasyMDE({
                onToggleFullScreen: syncEditorFullscreen,
                element: summaryMarkdownEditor.value,
                spellChecker: false,
                // The vendored bundle otherwise injects a Font Awesome stylesheet
                // from an external CDN, which the app's CSP blocks (console error
                // on every editor mount). Icons come from the locally served FA.
                autoDownloadFontAwesome: false,
                autofocus: true,
                placeholder: t('form.enterSummaryMarkdown'),
                initialValue: selectedRecording.value?.summary || '',
                status: false,
                toolbar: [
                    "bold", "italic", "heading", "|",
                    "quote", "unordered-list", "ordered-list", "|",
                    "link", "image", "|",
                    "preview", "side-by-side", "fullscreen"
                ],
                previewClass: ["editor-preview", "notes-preview"],
                theme: isDarkMode.value ? "dark" : "light"
            });

            // CodeMirror's hidden input is the editor's only text field: name it
            summaryMarkdownEditorInstance.value.codemirror.getInputField().setAttribute('aria-label', t('summary.editSummary'));

            // Add auto-save functionality
            summaryMarkdownEditorInstance.value.codemirror.on('change', () => {
                if (autoSaveTimer.value) {
                    clearTimeout(autoSaveTimer.value);
                }
                autoSaveTimer.value = setTimeout(() => {
                    autoSaveSummary();
                }, autoSaveDelay);
            });
        } catch (error) {
            console.error('Failed to initialize summary markdown editor:', error);
            editingSummary.value = true;
        } finally {
            loadingSummaryEditor = false;
        }
    };

    const autoSaveSummary = async () => {
        if (summaryMarkdownEditorInstance.value && editingSummary.value) {
            // Just save the content to the model, don't exit edit mode
            selectedRecording.value.summary = summaryMarkdownEditorInstance.value.value();
            // Silently save to backend without changing UI state
            try {
                const payload = {
                    id: selectedRecording.value.id,
                    title: selectedRecording.value.title,
                    participants: selectedRecording.value.participants,
                    notes: selectedRecording.value.notes,
                    summary: selectedRecording.value.summary,
                    meeting_date: selectedRecording.value.meeting_date
                };
                const response = await fetch('/save', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken.value
                    },
                    body: JSON.stringify(payload)
                });
                const data = await response.json();
                if (response.ok && data.recording) {
                    // Update the HTML rendered versions if they exist
                    if (data.recording.summary_html) {
                        selectedRecording.value.summary_html = data.recording.summary_html;
                    }
                } else {
                    console.error('Failed to auto-save summary');
                }
            } catch (error) {
                console.error('Error auto-saving summary:', error);
            }
        }
    };

    const toggleTranscriptionViewMode = () => {
        transcriptionViewMode.value = transcriptionViewMode.value === 'simple' ? 'bubble' : 'simple';
        localStorage.setItem('transcriptionViewMode', transcriptionViewMode.value);
    };

    const toggleEditNotes = () => {
        editingNotes.value = !editingNotes.value;
        if (editingNotes.value) {
            tempNotesContent.value = selectedRecording.value?.notes || '';
            // Initialize markdown editor when entering edit mode
            nextTick(() => {
                initializeMarkdownEditor().catch((error) => {
                    console.error('Failed to initialize markdown editor:', error);
                });
            });
        }
    };

    const cancelEditNotes = () => {
        if (markdownEditorInstance.value) {
            markdownEditorInstance.value.toTextArea();
            syncEditorFullscreen();
            markdownEditorInstance.value = null;
        }
        editingNotes.value = false;
        // Restore original content
        if (selectedRecording.value) {
            selectedRecording.value.notes = tempNotesContent.value;
        }
    };

    const saveEditNotes = async () => {
        if (markdownEditorInstance.value) {
            // Get the markdown content from the editor
            selectedRecording.value.notes = markdownEditorInstance.value.value();
            markdownEditorInstance.value.toTextArea();
            syncEditorFullscreen();
            markdownEditorInstance.value = null;
        }
        editingNotes.value = false;
        await saveInlineEdit('notes');
    };

    const initializeMarkdownEditor = async () => {
        if (!notesMarkdownEditor.value) return;
        if (loadingNotesEditor) return;

        loadingNotesEditor = true;
        try {
            await loadEasyMDE();
            // The edit session can end or the tab can switch while the bundle
            // loads; only mount onto the textarea that is still there.
            if (!notesMarkdownEditor.value) return;

            markdownEditorInstance.value = new EasyMDE({
                onToggleFullScreen: syncEditorFullscreen,
                element: notesMarkdownEditor.value,
                spellChecker: false,
                // The vendored bundle otherwise injects a Font Awesome stylesheet
                // from an external CDN, which the app's CSP blocks (console error
                // on every editor mount). Icons come from the locally served FA.
                autoDownloadFontAwesome: false,
                autofocus: true,
                placeholder: t('form.enterNotesMarkdown'),
                initialValue: selectedRecording.value?.notes || '',
                status: false,
                toolbar: [
                    "bold", "italic", "heading", "|",
                    "quote", "unordered-list", "ordered-list", "|",
                    "link", "image", "|",
                    "preview", "side-by-side", "fullscreen"
                ],
                previewClass: ["editor-preview", "notes-preview"],
                theme: isDarkMode.value ? "dark" : "light"
            });

            // CodeMirror's hidden input is the editor's only text field: name it
            markdownEditorInstance.value.codemirror.getInputField().setAttribute('aria-label', t('notes.editNotes'));

            // Add auto-save functionality
            markdownEditorInstance.value.codemirror.on('change', () => {
                if (autoSaveTimer.value) {
                    clearTimeout(autoSaveTimer.value);
                }
                autoSaveTimer.value = setTimeout(() => {
                    autoSaveNotes();
                }, autoSaveDelay);
            });
        } catch (error) {
            console.error('Failed to initialize markdown editor:', error);
            // Fallback to regular textarea editing
            editingNotes.value = true;
        } finally {
            loadingNotesEditor = false;
        }
    };

    const autoSaveNotes = async () => {
        if (markdownEditorInstance.value && editingNotes.value) {
            // Just save the content to the model, don't exit edit mode
            selectedRecording.value.notes = markdownEditorInstance.value.value();
            // Silently save to backend without changing UI state
            try {
                const payload = {
                    id: selectedRecording.value.id,
                    title: selectedRecording.value.title,
                    participants: selectedRecording.value.participants,
                    notes: selectedRecording.value.notes,
                    summary: selectedRecording.value.summary,
                    meeting_date: selectedRecording.value.meeting_date
                };
                const response = await fetch('/save', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken.value
                    },
                    body: JSON.stringify(payload)
                });
                const data = await response.json();
                if (response.ok && data.recording) {
                    // Update the HTML rendered versions if they exist
                    if (data.recording.notes_html) {
                        selectedRecording.value.notes_html = data.recording.notes_html;
                    }
                } else {
                    console.error('Failed to auto-save notes');
                }
            } catch (error) {
                console.error('Error auto-saving notes:', error);
            }
        }
    };

    const clickToEditNotes = () => {
        // Allow clicking on empty notes area to start editing
        if (!editingNotes.value && (!selectedRecording.value?.notes || selectedRecording.value.notes.trim() === '')) {
            toggleEditNotes();
        }
    };

    const clickToEditSummary = () => {
        // Allow clicking on empty summary area to start editing
        if (!editingSummary.value && (!selectedRecording.value?.summary || selectedRecording.value.summary.trim() === '')) {
            toggleEditSummary();
        }
    };

    const downloadNotes = async () => {
        if (!selectedRecording.value || !selectedRecording.value.notes) {
            showToast(t('messages.noNotesAvailableDownload'), 'fa-exclamation-circle');
            return;
        }

        try {
            const response = await fetch(`/recording/${selectedRecording.value.id}/download/notes`);
            if (!response.ok) {
                const error = await response.json();
                showToast(error.error || t('messages.notesDownloadFailed'), 'fa-exclamation-circle');
                return;
            }

            // Create blob and download
            const blob = await response.blob();
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            // The server sends a Word document; the name used to end in .md.
            a.download = filenameFromContentDisposition(response.headers.get('Content-Disposition'), 'notes.docx');
            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(url);
            document.body.removeChild(a);

            showToast(t('messages.notesDownloadSuccess'));
        } catch (error) {
            showToast(t('messages.notesDownloadFailed'), 'fa-exclamation-circle');
        }
    };

    const downloadEventICS = async (event) => {
        if (!event || !event.id) {
            showToast(t('messages.invalidEventData'), 'fa-exclamation-circle');
            return;
        }

        try {
            const response = await fetch(`/api/event/${event.id}/ics`);
            if (!response.ok) {
                const error = await response.json();
                showToast(error.error || t('messages.eventDownloadFailed'), 'fa-exclamation-circle');
                return;
            }

            // Create blob and download
            const blob = await response.blob();
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.style.display = 'none';
            a.href = url;
            a.download = `${event.title || 'event'}.ics`;
            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(url);
            document.body.removeChild(a);

            showToast(t('messages.eventDownloadSuccess', { title: event.title }), 'fa-calendar-check', 3000);
        } catch (error) {
            console.error('Download failed:', error);
            showToast(t('messages.eventDownloadFailed'), 'fa-exclamation-circle');
        }
    };

    const downloadICS = async () => {
        if (!selectedRecording.value || !selectedRecording.value.events || selectedRecording.value.events.length === 0) {
            showToast(t('messages.noEventsToExport'), 'fa-exclamation-circle');
            return;
        }

        try {
            const response = await fetch(`/api/recording/${selectedRecording.value.id}/events/ics`);
            if (!response.ok) {
                const error = await response.json();
                showToast(error.error || t('messages.eventsExportFailed'), 'fa-exclamation-circle');
                return;
            }

            // Create blob and download
            const blob = await response.blob();
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.style.display = 'none';
            a.href = url;
            a.download = `events-${selectedRecording.value.title || selectedRecording.value.id}.ics`;
            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(url);
            document.body.removeChild(a);

            showToast(t('messages.eventsExportSuccess', { count: selectedRecording.value.events.length }), 'fa-calendar-check');
        } catch (error) {
            console.error('Download all events ICS error:', error);
            showToast(t('messages.eventsExportFailed'), 'fa-exclamation-circle');
        }
    };

    const deleteEvent = async (event) => {
        if (!event || !event.id) {
            showToast(t('messages.invalidEventData'), 'fa-exclamation-circle');
            return;
        }

        // Confirm deletion
        if (!(await confirmDialog({
            message: t('events.confirmDelete', { title: event.title }) || `Delete event "${event.title}"?`,
            confirmLabel: t('common.delete'),
            danger: true,
        }))) {
            return;
        }

        try {
            const response = await fetch(`/api/event/${event.id}`, {
                method: 'DELETE',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': document.querySelector('meta[name="csrf-token"]')?.content || ''
                }
            });

            if (!response.ok) {
                const error = await response.json();
                showToast(error.error || t('events.deleteFailed') || 'Couldn\'t delete event', 'fa-exclamation-circle');
                return;
            }

            // Remove event from local state
            if (selectedRecording.value && selectedRecording.value.events) {
                selectedRecording.value.events = selectedRecording.value.events.filter(e => e.id !== event.id);
            }

            showToast(t('events.deleted') || 'Event deleted', 'fa-check-circle');
        } catch (error) {
            console.error('Delete event failed:', error);
            showToast(t('events.deleteFailed') || 'Couldn\'t delete event', 'fa-exclamation-circle');
        }
    };

    const formatEventDateTime = (dateTimeStr) => {
        if (!dateTimeStr) return '';
        try {
            const date = new Date(dateTimeStr);
            const options = {
                weekday: 'short',
                year: 'numeric',
                month: 'short',
                day: 'numeric',
                hour: '2-digit',
                minute: '2-digit'
            };
            return date.toLocaleString(window.i18n?.getIntlLocale?.(), options);
        } catch (e) {
            return dateTimeStr;
        }
    };

    // --- Column Resizing ---
    const startColumnResize = (event) => {
        isResizing.value = true;
        const startX = event.clientX;
        const startLeftWidth = leftColumnWidth.value;

        const handleMouseMove = (e) => {
            if (!isResizing.value) return;

            const container = document.getElementById('mainContentColumns');
            if (!container) return;

            const containerRect = container.getBoundingClientRect();
            const deltaX = e.clientX - startX;
            const containerWidth = containerRect.width;
            const deltaPercent = (deltaX / containerWidth) * 100;

            let newLeftWidth = startLeftWidth + deltaPercent;
            newLeftWidth = Math.max(20, Math.min(80, newLeftWidth));

            leftColumnWidth.value = newLeftWidth;
            rightColumnWidth.value = 100 - newLeftWidth;
        };

        const handleMouseUp = () => {
            isResizing.value = false;
            document.removeEventListener('mousemove', handleMouseMove);
            document.removeEventListener('mouseup', handleMouseUp);

            localStorage.setItem('transcriptColumnWidth', leftColumnWidth.value);
            localStorage.setItem('summaryColumnWidth', rightColumnWidth.value);
        };

        document.addEventListener('mousemove', handleMouseMove);
        document.addEventListener('mouseup', handleMouseUp);
        event.preventDefault();
    };

    // --- Audio Player ---
    const seekAudio = (time, context = 'main') => {
        let audioPlayer = null;
        if (context === 'modal') {
            audioPlayer = document.querySelector('audio.speaker-modal-transcript') || document.querySelector('video.speaker-modal-transcript');
        } else {
            // Prefer the main player by id so we never seek the muted dock follower.
            audioPlayer = document.getElementById('mainPlayerMedia')
                || document.querySelector('.main-content-area audio')
                || document.querySelector('.main-content-area video');
        }

        if (!audioPlayer) {
            audioPlayer = document.querySelector('audio') || document.querySelector('video:not(#dockVideoElement)');
        }

        if (audioPlayer && isFinite(time)) {
            const wasPlaying = !audioPlayer.paused;
            try {
                audioPlayer.currentTime = time;
                if (wasPlaying) {
                    audioPlayer.play().catch(e => console.warn('Play after seek failed:', e));
                }
            } catch (e) {
                console.warn('Seek failed:', e);
            }
        }
    };

    const seekAudioFromEvent = (event) => {
        const segmentElement = event.target.closest('[data-start-time]');
        if (!segmentElement) return;

        const time = parseFloat(segmentElement.dataset.startTime);
        if (isNaN(time)) return;

        const isInSpeakerModal = event.target.closest('.speaker-modal-transcript') !== null;
        const context = isInSpeakerModal ? 'modal' : 'main';

        seekAudio(time, context);
    };

    const onPlayerVolumeChange = (event) => {
        const newVolume = event.target.volume;
        playerVolume.value = newVolume;
        localStorage.setItem('playerVolume', newVolume);
    };

    // --- Custom Audio Player Controls ---
    const getAudioElement = () => {
        // First check fullscreen overlay (teleported to body)
        const fullscreenMedia = document.querySelector('.video-fullscreen-overlay video');
        if (fullscreenMedia) return fullscreenMedia;
        // Then check for audio/video in visible modals (z-50 class) - these take priority
        const modalMedia = document.querySelector('.fixed.z-50 audio') || document.querySelector('.fixed.z-50 video');
        if (modalMedia) {
            return modalMedia;
        }
        // The main player element, addressed by id so it is never confused
        // with the muted docked-video follower (#dockVideoElement), which
        // must NOT be driven by the playback controls.
        const mainMedia = document.getElementById('mainPlayerMedia');
        if (mainMedia) return mainMedia;
        // Fall back to main player in right column (desktop) or detail view
        // (mobile). All generic matches exclude the dock follower.
        return document.querySelector('#rightMainColumn audio') ||
               document.querySelector('#rightMainColumn video') ||
               document.querySelector('.detail-view audio:not(#dockVideoElement)') ||
               document.querySelector('.detail-view video:not(#dockVideoElement)') ||
               document.querySelector('audio') ||
               document.querySelector('video:not(#dockVideoElement)');
    };

    // Keep the muted docked-video follower (#dockVideoElement, rendered in
    // the transcript column when the user enables it) in step with the main
    // player. It carries no audio — the main element is the single audio
    // source — and just mirrors time / rate / play-state, correcting drift
    // past a small threshold. No-op when the dock isn't mounted.
    const syncDockVideo = () => {
        const dock = document.getElementById('dockVideoElement');
        if (!dock) return;
        const main = getAudioElement();
        if (!main || main === dock) return;
        try {
            if (!dock.muted) dock.muted = true;
            if (Math.abs((dock.currentTime || 0) - (main.currentTime || 0)) > 0.3) {
                dock.currentTime = main.currentTime;
            }
            if (dock.playbackRate !== main.playbackRate) dock.playbackRate = main.playbackRate;
            if (main.paused) {
                if (!dock.paused) dock.pause();
            } else if (dock.paused) {
                dock.play().catch(() => {});
            }
        } catch (e) { /* ignore transient media state errors */ }
    };

    const toggleAudioPlayback = () => {
        // A merged recording exists before its audio is stitched; playing it
        // then throws a media error. Block until the file is ready (#323).
        if (selectedRecording.value && selectedRecording.value.audio_ready === false) {
            showToast(t('mergeRecordings.audioPreparing'), 'fa-hourglass-half');
            return;
        }

        const audio = getAudioElement();
        if (!audio) return;

        if (audio.paused) {
            // Swallow the play() rejection so a transient/unsupported media
            // state does not surface as an uncaught DOMException in the console.
            const p = audio.play();
            if (p && typeof p.catch === 'function') p.catch(() => {});
        } else {
            audio.pause();
        }
    };

    const toggleAudioMute = () => {
        const audio = getAudioElement();
        if (!audio) return;

        audio.muted = !audio.muted;
        audioIsMuted.value = audio.muted;
    };

    const setAudioVolume = (volume) => {
        const audio = getAudioElement();
        if (!audio) return;

        audio.volume = Math.max(0, Math.min(1, volume));
        playerVolume.value = audio.volume;
        localStorage.setItem('playerVolume', audio.volume);

        if (audio.volume === 0) {
            audio.muted = true;
            audioIsMuted.value = true;
        } else if (audio.muted) {
            audio.muted = false;
            audioIsMuted.value = false;
        }
    };

    const seekAudioTo = (time) => {
        const audio = getAudioElement();
        if (!audio || !isFinite(time)) return;

        // Use our tracked duration (server-side) as fallback if browser duration is broken
        const maxTime = audioDuration.value || (isFinite(audio.duration) ? audio.duration : time);
        const target = Math.max(0, Math.min(time, maxTime));
        try {
            audio.currentTime = target;
        } catch (e) {
            console.warn('Seek failed:', e);
            return;
        }
        if (typeof utils.ensureTranscriptTime === 'function') return syncTranscriptAtTime(target);
    };

    const seekAudioByPercent = (percent) => {
        const audio = getAudioElement();
        // Use our tracked duration (server-side) which works for WebM files without duration metadata
        const dur = audioDuration.value || audio?.duration;
        if (!audio || !dur || !isFinite(dur)) return;

        const time = (percent / 100) * dur;
        try {
            audio.currentTime = time;
        } catch (e) {
            console.warn('Seek by percent failed:', e);
            return;
        }
        if (typeof utils.ensureTranscriptTime === 'function') return syncTranscriptAtTime(time);
    };

    // Progress bar drag state
    const isDraggingProgress = ref(false);
    const dragPreviewPercent = ref(0);

    // Handle progress bar drag - supports both mouse and touch, only seeks on release
    const startProgressDrag = (event) => {
        const bar = event.currentTarget.querySelector('.progress-track') || event.currentTarget.querySelector('.h-2') || event.currentTarget;
        const rect = bar.getBoundingClientRect();
        const isTouch = event.type === 'touchstart';

        const getPercent = (evt) => {
            const clientX = isTouch ? evt.touches[0].clientX : evt.clientX;
            return Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100));
        };

        const getPercentFromEnd = (evt) => {
            const clientX = isTouch ? evt.changedTouches[0].clientX : evt.clientX;
            return Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100));
        };

        // Start dragging - show preview
        isDraggingProgress.value = true;
        dragPreviewPercent.value = getPercent(event);

        const onMove = (evt) => {
            evt.preventDefault();
            const clientX = isTouch ? evt.touches[0].clientX : evt.clientX;
            dragPreviewPercent.value = Math.max(0, Math.min(100, ((clientX - rect.left) / rect.width) * 100));
        };

        const onUp = (evt) => {
            document.removeEventListener(isTouch ? 'touchmove' : 'mousemove', onMove);
            document.removeEventListener(isTouch ? 'touchend' : 'mouseup', onUp);
            // Seek to final position on release
            seekAudioByPercent(dragPreviewPercent.value);
            isDraggingProgress.value = false;
        };

        document.addEventListener(isTouch ? 'touchmove' : 'mousemove', onMove, { passive: false });
        document.addEventListener(isTouch ? 'touchend' : 'mouseup', onUp);
    };

    const handleAudioPlayPause = (event) => {
        audioIsPlaying.value = !event.target.paused;
        syncDockVideo();
    };

    const handleAudioLoadedMetadata = (event) => {
        const duration = event.target.duration;
        // Only set browser duration if we don't already have a server-side duration
        // Server-side duration (from ffprobe) is more reliable for formats like WebM
        if (!audioDuration.value || audioDuration.value === 0) {
            if (duration && isFinite(duration) && duration > 0) {
                audioDuration.value = duration;
            }
        }
        audioIsLoading.value = false;

        // Apply saved playback rate when audio loads
        if (playbackRate.value !== 1) {
            event.target.playbackRate = playbackRate.value;
        }
    };

    const handleAudioEnded = () => {
        audioIsPlaying.value = false;
        audioCurrentTime.value = 0;
    };

    const handleCustomAudioTimeUpdate = (event) => {
        audioCurrentTime.value = event.target.currentTime;
        // Keep the docked-video follower in step (drift-corrected; no-op when off).
        syncDockVideo();

        // Fallback: if duration wasn't set yet, try to get it now
        if (!audioDuration.value || audioDuration.value === 0) {
            const duration = event.target.duration;
            if (duration && isFinite(duration) && duration > 0) {
                audioDuration.value = duration;
            }
        }

        // Also call the existing handler for segment tracking
        handleAudioTimeUpdate(event);
    };

    const handleAudioWaiting = () => {
        audioIsLoading.value = true;
    };

    const handleAudioCanPlay = (event) => {
        audioIsLoading.value = false;

        // Fallback: try to get duration if not set yet
        if (!audioDuration.value || audioDuration.value === 0) {
            const duration = event.target.duration;
            if (duration && isFinite(duration) && duration > 0) {
                audioDuration.value = duration;
            }
        }
    };

    const handleAudioDurationChange = (event) => {
        // WebM and some other formats may initially report Infinity duration
        // This handler catches when the actual duration becomes available
        // Only set if we don't already have a server-side duration
        if (!audioDuration.value || audioDuration.value === 0) {
            const duration = event.target.duration;
            if (duration && isFinite(duration) && duration > 0) {
                audioDuration.value = duration;
            }
        }
    };

    const formatAudioTime = (seconds) => {
        if (!seconds || isNaN(seconds)) return '0:00';
        const mins = Math.floor(seconds / 60);
        const secs = Math.floor(seconds % 60);
        return `${mins}:${secs.toString().padStart(2, '0')}`;
    };

    // --- Playback Speed Control ---
    const formatPlaybackRate = (rate) => {
        if (rate === 1) return '1x';
        if (rate === Math.floor(rate)) return `${rate}x`;
        return `${rate}x`;
    };

    const setPlaybackRate = (rate) => {
        playbackRate.value = rate;
        localStorage.setItem('playbackRate', rate);

        // Apply to all audio and video elements
        document.querySelectorAll('audio, video').forEach(el => {
            el.playbackRate = rate;
        });
    };

    const cyclePlaybackRate = () => {
        const currentIndex = playbackSpeeds.indexOf(playbackRate.value);
        const nextIndex = (currentIndex + 1) % playbackSpeeds.length;
        setPlaybackRate(playbackSpeeds[nextIndex]);
    };

    const cycleModalPlaybackRate = () => {
        const currentIndex = playbackSpeeds.indexOf(modalPlaybackRate.value);
        const nextIndex = (currentIndex + 1) % playbackSpeeds.length;
        modalPlaybackRate.value = playbackSpeeds[nextIndex];

        // Apply to modal audio elements
        const modalAudio = document.querySelector('.speaker-modal-transcript')?.closest('.fixed')?.querySelector('audio') ||
                          document.querySelector('.speaker-modal-transcript')?.closest('.fixed')?.querySelector('video') ||
                          document.querySelector('[ref="speakerModalAudioRef"]') ||
                          document.querySelector('[ref="asrEditorAudioRef"]');
        if (modalAudio) {
            modalAudio.playbackRate = modalPlaybackRate.value;
        }
    };

    const initializePlaybackRate = () => {
        const savedRate = localStorage.getItem('playbackRate');
        if (savedRate) {
            const rate = parseFloat(savedRate);
            if (playbackSpeeds.includes(rate)) {
                playbackRate.value = rate;
            }
        }
    };

    const updateSpeedMenuPosition = (buttonEl) => {
        if (!buttonEl) return;
        const rect = buttonEl.getBoundingClientRect();
        const menuWidth = 52;
        const menuMaxHeight = 160;
        const gap = 4;
        const safeZone = 60; // Account for header/navbar

        // Check available space above and below
        const spaceAbove = rect.top - safeZone;
        const spaceBelow = window.innerHeight - rect.bottom - 8;

        // Decide direction: prefer above, but use below if not enough space
        const showBelow = spaceAbove < menuMaxHeight && spaceBelow > spaceAbove;

        const right = window.innerWidth - rect.right;

        if (showBelow) {
            // Position below the button
            speedMenuPosition.value = {
                right: `${Math.max(8, right)}px`,
                top: `${rect.bottom + gap}px`,
                bottom: 'auto',
                maxHeight: `${Math.min(menuMaxHeight, spaceBelow)}px`
            };
        } else {
            // Position above the button
            speedMenuPosition.value = {
                right: `${Math.max(8, right)}px`,
                bottom: `${window.innerHeight - rect.top + gap}px`,
                top: 'auto',
                maxHeight: `${Math.min(menuMaxHeight, spaceAbove)}px`
            };
        }
    };

    const audioProgressPercent = computed(() => {
        // Use preview position while dragging for smooth UI
        if (isDraggingProgress.value) {
            return dragPreviewPercent.value;
        }
        if (!audioDuration.value) return 0;
        return (audioCurrentTime.value / audioDuration.value) * 100;
    });

    // Preview time display while dragging
    const displayCurrentTime = computed(() => {
        if (isDraggingProgress.value && audioDuration.value) {
            return (dragPreviewPercent.value / 100) * audioDuration.value;
        }
        return audioCurrentTime.value;
    });

    // Reset audio player state (called when recording changes)
    const resetAudioPlayerState = () => {
        audioIsPlaying.value = false;
        audioCurrentTime.value = 0;
        audioDuration.value = 0;
        audioIsMuted.value = false;
        audioIsLoading.value = false;
    };

    // --- Active Segment Tracking ---

    // Binary search to find the segment containing the current time
    // Returns the index of the last segment where startTime <= currentTime
    // O(log n) instead of O(n) - critical for long transcriptions (4500+ segments)
    const binarySearchSegment = (segments, currentTime) => {
        if (segments.length === 0) return null;

        let low = 0;
        let high = segments.length - 1;
        let result = null;

        while (low <= high) {
            const mid = Math.floor((low + high) / 2);
            // Nullish coalescing (??) so a real 0 (the first segment's
            // startTime) is preserved rather than falling through.
            const startTime = segments[mid].startTime ?? segments[mid].start_time;

            if (startTime === undefined || startTime === null) {
                // Skip segments without timing info
                high = mid - 1;
                continue;
            }

            if (startTime <= currentTime) {
                result = mid;  // This segment is a candidate
                low = mid + 1;  // Look for later segments that might also match
            } else {
                high = mid - 1;  // Current time is before this segment
            }
        }

        return result;
    };

    const isPartialTranscript = (transcription) => !!transcription
        && (transcription.partial === true || transcription.complete === false);

    const canLoadTranscriptTime = (transcription) =>
        isPartialTranscript(transcription) && typeof utils.ensureTranscriptTime === 'function';

    // How far the loaded part of a lazy transcript reaches. Its segments are
    // a prefix of the whole transcript, so the last loaded end time is the
    // coverage edge.
    const loadedTranscriptEdge = (segments) => {
        let last = null;
        for (const segment of segments || []) {
            if (!segment) continue;
            const edge = segment.endTime ?? segment.startTime;
            if (typeof edge !== 'number' || !Number.isFinite(edge)) continue;
            if (last === null || edge > last) last = edge;
        }
        return last;
    };

    const loadedCoversTime = (segments, time) => {
        if (!Number.isFinite(time)) return false;
        const edge = loadedTranscriptEdge(segments);
        return edge !== null && time <= edge;
    };

    const applyActiveSegment = (activeIndex, { forceScroll = false } = {}) => {
        const changed = activeIndex !== currentPlayingSegmentIndex.value;
        if (changed) currentPlayingSegmentIndex.value = activeIndex;
        if (activeIndex !== null && (forceScroll || (changed && followPlayerMode.value))) {
            scrollToActiveSegment(activeIndex);
        }
    };

    // One loop of lazy window loads for playback per open recording and
    // language: while it runs, later times replace the pending one so the
    // last requested place wins. Another selection starts its own loop so a
    // slow answer of the previous recording cannot hold it back.
    let activeTimeRun = null;

    const queueTranscriptTime = (time, { forceScroll = false } = {}) => {
        if (!Number.isFinite(time) || typeof utils.ensureTranscriptTime !== 'function') return null;
        const rec = selectedRecording.value;
        if (!rec) return null;
        const id = rec.id;
        const translation = !!viewingTranslation.value;
        const key = `${id}:${translation ? 1 : 0}`;
        if (activeTimeRun && activeTimeRun.key === key) {
            const pending = activeTimeRun.pending;
            if (pending) {
                pending.time = time;
                pending.forceScroll = pending.forceScroll || forceScroll;
            } else {
                activeTimeRun.pending = { time, forceScroll };
            }
            return activeTimeRun.promise;
        }
        const run = { key, pending: { time, forceScroll }, promise: null };
        run.promise = (async () => {
            await Promise.resolve();
            try {
                while (run.pending) {
                    const wanted = run.pending;
                    run.pending = null;
                    try {
                        await utils.ensureTranscriptTime(wanted.time);
                    } catch (_) {
                        break;
                    }
                    const current = selectedRecording.value;
                    if (!current || current.id !== id || !!viewingTranslation.value !== translation) break;
                    // A newer target arrived while this window loaded: go on
                    // to it instead of scrolling to this stale one first.
                    if (run.pending) continue;
                    const transcription = processedTranscription.value;
                    if (!transcription || !transcription.isJson) continue;
                    const segments = transcription.simpleSegments || [];
                    if (isPartialTranscript(transcription) && !loadedCoversTime(segments, wanted.time)) continue;
                    applyActiveSegment(segments.length ? binarySearchSegment(segments, wanted.time) : null, {
                        forceScroll: wanted.forceScroll && followPlayerMode.value,
                    });
                }
            } finally {
                if (activeTimeRun === run) activeTimeRun = null;
            }
        })();
        activeTimeRun = run;
        return run.promise;
    };

    const syncTranscriptAtTime = (time, { forceScroll = false } = {}) => {
        if (!Number.isFinite(time)) return null;
        const transcription = processedTranscription.value;
        if (!transcription || !transcription.isJson) return null;
        const segments = transcription.simpleSegments || [];
        if (canLoadTranscriptTime(transcription) && !loadedCoversTime(segments, time)) {
            return queueTranscriptTime(time, { forceScroll });
        }
        applyActiveSegment(segments.length ? binarySearchSegment(segments, time) : null, { forceScroll });
        return null;
    };

    const handleAudioTimeUpdate = (event) => {
        const transcription = processedTranscription.value;

        if (!transcription || !transcription.isJson) {
            return;
        }

        const audioElement = event.target;
        const currentTime = audioElement.currentTime;
        const segments = transcription.simpleSegments || [];

        if (canLoadTranscriptTime(transcription) && !loadedCoversTime(segments, currentTime)) {
            return queueTranscriptTime(currentTime);
        }

        if (segments.length === 0) {
            return;
        }

        // Find the active segment index using binary search - O(log n)
        const activeIndex = binarySearchSegment(segments, currentTime);
        applyActiveSegment(activeIndex);
    };

    const scrollToActiveSegment = (segmentIndex) => {
        if (segmentIndex === null || segmentIndex === undefined) return;

        // The transcript renders only the units near the viewport
        // (composables/transcript-view.js): a segment outside that window
        // has no element until it is revealed.
        if (utils.revealTranscriptSegment) {
            utils.revealTranscriptSegment(segmentIndex);
            return;
        }

        // Select the element BY its data-segment-index (not by NodeList
        // position). Positional indexing breaks in bubble view, where
        // consecutive same-speaker segments are merged into fewer elements, so
        // element[i] is not segment i. The active highlight is keyed off the
        // same data-segment-index, so this always targets the highlighted row.
        const sel = `.transcript-segment[data-segment-index="${segmentIndex}"], .speaker-segment[data-segment-index="${segmentIndex}"], .speaker-bubble[data-segment-index="${segmentIndex}"]`;
        const el = document.querySelector(sel);
        if (!el) return;

        // Use the shared content-visibility-aware scroll: it converges on the
        // real measured position for far jumps (seeks) so it doesn't overshoot,
        // and uses a single smooth scroll for near targets (normal playback).
        if (utils.scrollSegmentIntoView) {
            utils.scrollSegmentIntoView(el);
        } else {
            el.scrollIntoView({ behavior: 'smooth', block: 'center' });
        }
    };

    const toggleFollowPlayerMode = () => {
        followPlayerMode.value = !followPlayerMode.value;
        localStorage.setItem('followPlayerMode', followPlayerMode.value);

        if (followPlayerMode.value) {
            showToast(t('messages.followPlayerEnabled'), 'fa-link');
            const transcription = processedTranscription.value;
            // A lazy transcript may not hold the segment at the current
            // position yet: load that window before scrolling to it.
            if (transcription && transcription.isJson && canLoadTranscriptTime(transcription)) {
                return syncTranscriptAtTime(audioCurrentTime.value, { forceScroll: true });
            }
            // Scroll to current position if we have an active segment
            if (currentPlayingSegmentIndex.value !== null) {
                scrollToActiveSegment(currentPlayingSegmentIndex.value);
            }
        } else {
            showToast(t('messages.followPlayerDisabled'), 'fa-unlink');
        }
    };

    // --- Video Fullscreen ---
    const handleFullscreenKeydown = (e) => {
        if (e.key === 'Escape' || e.key === 'f') {
            exitVideoFullscreen();
        } else if (e.key === ' ' || e.key === 'k') {
            e.preventDefault();
            toggleAudioPlayback();
        } else if (e.key === 'ArrowLeft') {
            e.preventDefault();
            seekAudioTo(audioCurrentTime.value - 10);
        } else if (e.key === 'ArrowRight') {
            e.preventDefault();
            seekAudioTo(audioCurrentTime.value + 10);
        } else if (e.key === 'ArrowUp') {
            e.preventDefault();
            const audio = getAudioElement();
            if (audio) setAudioVolume(Math.min(1, audio.volume + 0.1));
        } else if (e.key === 'ArrowDown') {
            e.preventDefault();
            const audio = getAudioElement();
            if (audio) setAudioVolume(Math.max(0, audio.volume - 0.1));
        }
    };

    const resetFullscreenControlsTimer = () => {
        fullscreenControlsVisible.value = true;
        if (fullscreenControlsTimer.value) {
            clearTimeout(fullscreenControlsTimer.value);
        }
        fullscreenControlsTimer.value = setTimeout(() => {
            if (audioIsPlaying.value) {
                fullscreenControlsVisible.value = false;
            }
        }, 3000);
    };

    const handleFullscreenMouseMove = () => {
        resetFullscreenControlsTimer();
    };

    const enterVideoFullscreen = () => {
        videoFullscreen.value = true;
        videoCollapsed.value = false;
        fullscreenControlsVisible.value = true;
        resetFullscreenControlsTimer();
        document.addEventListener('keydown', handleFullscreenKeydown);
        document.body.style.overflow = 'hidden';
    };

    const exitVideoFullscreen = () => {
        videoFullscreen.value = false;
        fullscreenControlsVisible.value = true;
        if (fullscreenControlsTimer.value) {
            clearTimeout(fullscreenControlsTimer.value);
            fullscreenControlsTimer.value = null;
        }
        document.removeEventListener('keydown', handleFullscreenKeydown);
        document.body.style.overflow = '';
    };

    // --- Copy Functions ---
    const animateCopyButton = (button) => {
        if (!button) return;
        const icon = button.querySelector('i');
        if (icon) {
            const originalClass = icon.className;
            icon.className = 'fas fa-check';
            setTimeout(() => {
                icon.className = originalClass;
            }, 2000);
        }
    };

    const fallbackCopyTextToClipboard = (text) => {
        const textArea = document.createElement('textarea');
        textArea.value = text;
        textArea.style.position = 'fixed';
        textArea.style.left = '-999999px';
        document.body.appendChild(textArea);
        textArea.select();
        try {
            document.execCommand('copy');
            showToast(t('messages.copiedSuccessfully'));
        } catch (err) {
            showToast(t('messages.copyFailed'), 'fa-exclamation-circle');
        }
        document.body.removeChild(textArea);
    };

    const getDisplayedTranscription = async () => {
        const rec = selectedRecording.value;
        if (!rec) return { stale: false, text: '' };
        const id = rec.id;
        const translation = !!viewingTranslation.value;
        // A metadata record carries no text: load the full record first.
        if (!('transcription' in rec) && id !== 'incognito' && !rec.incognito
            && typeof utils.ensureFullTranscript === 'function') {
            try {
                await utils.ensureFullTranscript();
            } catch (_) { /* the current record still has no text */ }
        }
        const current = selectedRecording.value;
        if (!current || current.id !== id || !!viewingTranslation.value !== translation) {
            return { stale: true, text: '' };
        }
        return {
            stale: false,
            text: (translation ? current.transcription_translation : current.transcription) || '',
        };
    };

    const copyTranscription = async (event) => {
        const button = event?.currentTarget;
        const { stale, text: displayed } = await getDisplayedTranscription();
        if (stale) return;
        if (!selectedRecording.value || !displayed) {
            showToast(t(viewingTranslation.value ? 'messages.noTranslationToCopy' : 'messages.noTranscriptionToCopy'), 'fa-exclamation-circle');
            return;
        }

        let textToCopy = '';

        try {
            const transcriptionData = JSON.parse(displayed);
            if (Array.isArray(transcriptionData)) {
                const wasDiarized = transcriptionData.some(segment => segment.speaker);
                if (wasDiarized) {
                    textToCopy = transcriptionData.map(segment => {
                        return `[${segment.speaker}]: ${segment.text || segment.sentence}`;
                    }).join('\n');
                } else {
                    textToCopy = transcriptionData.map(segment => segment.text || segment.sentence).join('\n');
                }
            } else {
                textToCopy = displayed;
            }
        } catch (e) {
            textToCopy = displayed;
        }

        animateCopyButton(button);

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(textToCopy)
                .then(() => showToast(t('messages.transcriptionCopied')))
                .catch(() => fallbackCopyTextToClipboard(textToCopy));
        } else {
            fallbackCopyTextToClipboard(textToCopy);
        }
    };

    const copySummary = (event) => {
        if (!selectedRecording.value || !selectedRecording.value.summary) {
            showToast(t('messages.noSummaryToCopy'), 'fa-exclamation-circle');
            return;
        }
        const button = event?.currentTarget;
        animateCopyButton(button);

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(selectedRecording.value.summary)
                .then(() => showToast(t('messages.summaryCopied')))
                .catch(() => fallbackCopyTextToClipboard(selectedRecording.value.summary));
        } else {
            fallbackCopyTextToClipboard(selectedRecording.value.summary);
        }
    };

    const copyNotes = (event) => {
        if (!selectedRecording.value || !selectedRecording.value.notes) {
            showToast(t('messages.noNotesToCopy'), 'fa-exclamation-circle');
            return;
        }
        const button = event?.currentTarget;
        animateCopyButton(button);

        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(selectedRecording.value.notes)
                .then(() => showToast(t('messages.notesCopied')))
                .catch(() => fallbackCopyTextToClipboard(selectedRecording.value.notes));
        } else {
            fallbackCopyTextToClipboard(selectedRecording.value.notes);
        }
    };

    // --- Download Functions ---
    // format: 'docx' (Word, the default) or 'md' (Markdown, #584).
    const downloadSummary = async (format = 'docx') => {
        if (showSummaryDownloadMenu) showSummaryDownloadMenu.value = false;
        if (!selectedRecording.value || !selectedRecording.value.summary) {
            showToast(t('messages.noSummaryToDownload'), 'fa-exclamation-circle');
            return;
        }
        const ext = format === 'md' ? 'md' : 'docx';

        try {
            const query = ext === 'md' ? '?format=md' : '';
            const response = await fetch(`/recording/${selectedRecording.value.id}/download/summary${query}`);
            if (!response.ok) {
                const error = await response.json();
                showToast(error.error || t('messages.summaryDownloadFailed'), 'fa-exclamation-circle');
                return;
            }

            const blob = await response.blob();
            const url = window.URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.style.display = 'none';
            a.href = url;

            const contentDisposition = response.headers.get('Content-Disposition');
            a.download = filenameFromContentDisposition(contentDisposition, `summary.${ext}`);

            document.body.appendChild(a);
            a.click();
            window.URL.revokeObjectURL(url);
            document.body.removeChild(a);

            showToast(t('messages.summaryDownloadSuccess'));
        } catch (error) {
            showToast(t('messages.summaryDownloadFailed'), 'fa-exclamation-circle');
        }
    };

    const downloadTranscript = async () => {
        const capture = selectedRecording.value ? {
            id: selectedRecording.value.id,
            translation: !!viewingTranslation.value,
        } : null;
        const { stale, text: displayed } = await getDisplayedTranscription();
        if (stale) return;
        if (!capture || !displayed) {
            showToast(t(capture && capture.translation ? 'messages.noTranslationToDownload' : 'messages.noTranscriptionToDownload'), 'fa-exclamation-circle');
            return;
        }
        const stillCurrent = () => !!selectedRecording.value
            && selectedRecording.value.id === capture.id
            && !!viewingTranslation.value === capture.translation;
        if (!stillCurrent()) return;

        try {
            // First, fetch available templates
            const templatesResponse = await fetch('/api/transcript-templates');
            let templates = [];
            if (templatesResponse.ok) {
                templates = await templatesResponse.json();
            }
            if (!stillCurrent()) return;

            // If there are templates, show a selection dialog (built as
            // a programmatic modal — uses the same modal-overlay /
            // modal-panel / modal-header / modal-body / modal-footer
            // primitives as Vue-rendered modals so the chrome matches).
            let templateId = null;
            if (templates.length > 0) {
                // safeHtml escapes every value, the user's template names
                // and descriptions included (#692).
                const safeHtml = window.safeHtml;
                const modal = document.createElement('div');
                modal.className = 'modal-overlay';
                modal.innerHTML = safeHtml`
                    <div class="modal-panel modal-panel--sm">
                        <div class="modal-header">
                            <h3 class="modal-title">${t('transcriptTemplates.selectTemplate')}</h3>
                            <button class="modal-close cancel-btn" title="${t('common.close')}"><i class="fas fa-times"></i></button>
                        </div>
                        <div class="modal-body" style="padding: var(--sp-2);">
                            <div class="space-y-1 max-h-60 overflow-y-auto">
                                ${templates.map(tmpl => safeHtml`
                                    <button class="template-option w-full text-left p-3 rounded-md border border-[var(--border-primary)] hover:bg-[var(--bg-tertiary)] transition-colors ${tmpl.is_default ? 'ring-1 ring-[var(--text-accent)]' : ''}" data-template-id="${tmpl.id}">
                                        <div class="t-body-strong">${tmpl.name}</div>
                                        ${tmpl.description ? safeHtml`<div class="t-meta">${tmpl.description}</div>` : ''}
                                        ${tmpl.is_default ? safeHtml`<div class="t-meta mt-1" style="color: var(--text-accent);"><i class="fas fa-star mr-1"></i>${t('transcriptTemplates.default')}</div>` : ''}
                                    </button>
                                `)}
                            </div>
                        </div>
                        <div class="modal-footer">
                            <button class="cancel-btn btn btn--ghost">${t('transcriptTemplates.cancel')}</button>
                            <button class="download-without-template-btn btn btn--primary">${t('transcriptTemplates.downloadWithoutTemplate')}</button>
                        </div>
                    </div>
                `;
                document.body.appendChild(modal);

                // Wait for user selection
                await new Promise((resolve) => {
                    modal.querySelectorAll('.template-option').forEach(btn => {
                        btn.addEventListener('click', () => {
                            templateId = btn.dataset.templateId;
                            modal.remove();
                            resolve();
                        });
                    });

                    modal.querySelector('.cancel-btn').addEventListener('click', () => {
                        templateId = 'cancelled';
                        modal.remove();
                        resolve();
                    });

                    modal.querySelector('.download-without-template-btn').addEventListener('click', () => {
                        templateId = 'none';
                        modal.remove();
                        resolve();
                    });

                    modal.addEventListener('click', (e) => {
                        if (e.target === modal) {
                            templateId = 'cancelled';
                            modal.remove();
                            resolve();
                        }
                    });
                });

                if (templateId === null || templateId === undefined || templateId === 'cancelled') {
                    return;
                }
                if (!stillCurrent()) return;
            }

            const fmt = transcriptDownloadFormat.value === 'md' ? 'md' : 'txt';

            // If templateId is 'none', download raw transcript without any template
            if (templateId === 'none') {
                let rawText = '';
                try {
                    const transcriptionData = JSON.parse(displayed);
                    if (Array.isArray(transcriptionData)) {
                        rawText = transcriptionData.map(segment => {
                            const speaker = segment.speaker || t('sharing.unknown');
                            const text = segment.sentence || '';
                            return `${speaker}: ${text}`;
                        }).join('\n');
                    } else {
                        rawText = displayed;
                    }
                } catch (e) {
                    rawText = displayed;
                }

                const title = selectedRecording.value.title || 'transcript';
                const content = fmt === 'md' ? `# ${title}\n\n${rawText}\n` : rawText;
                const mime = fmt === 'md' ? 'text/markdown;charset=utf-8' : 'text/plain;charset=utf-8';
                const blob = new Blob([content], { type: mime });
                const downloadUrl = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = downloadUrl;
                a.download = `${title}_raw.${fmt}`;
                document.body.appendChild(a);
                a.click();
                document.body.removeChild(a);
                URL.revokeObjectURL(downloadUrl);

                showToast(t('messages.transcriptDownloadSuccess'));
                return;
            }

            // Download the transcript with the selected template
            const translationParam = capture.translation ? '&translation=1' : '';
            const url = templateId
                ? `/recording/${capture.id}/download/transcript?template_id=${templateId}&format=${fmt}${translationParam}`
                : `/recording/${capture.id}/download/transcript?format=${fmt}${translationParam}`;

            const response = await fetch(url);
            if (!response.ok) {
                throw new Error(t('messages.transcriptDownloadFailed'));
            }

            const blob = await response.blob();
            if (!stillCurrent()) return;
            const contentDisposition = response.headers.get('content-disposition');
            const filename = filenameFromContentDisposition(contentDisposition, `transcript.${fmt}`);

            const downloadUrl = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = downloadUrl;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(downloadUrl);

            showToast(t('messages.transcriptDownloadSuccess'));
        } catch (error) {
            console.error('Error downloading transcript:', error);
            showToast(t('messages.transcriptDownloadFailed'), 'fa-exclamation-circle');
        }
    };

    // Download with default template (no modal)
    const downloadWithDefaultTemplate = async () => {
        const capture = selectedRecording.value ? {
            id: selectedRecording.value.id,
            translation: !!viewingTranslation.value,
        } : null;
        const { stale, text: displayed } = await getDisplayedTranscription();
        if (stale) return;
        if (!capture || !displayed) {
            showToast(t(capture && capture.translation ? 'messages.noTranslationToDownload' : 'messages.noTranscriptionToDownload'), 'fa-exclamation-circle');
            return;
        }
        const stillCurrent = () => !!selectedRecording.value
            && selectedRecording.value.id === capture.id
            && !!viewingTranslation.value === capture.translation;
        if (!stillCurrent()) return;

        try {
            const fmt = transcriptDownloadFormat.value === 'md' ? 'md' : 'txt';
            // The server applies the same default template and formatting to a
            // translation as it does to the transcription; the translation is
            // a JSON segment list too, so formatting it in the browser would
            // write raw JSON to the downloaded file.
            const response = await fetch(`/recording/${capture.id}/download/transcript?format=${fmt}${capture.translation ? '&translation=1' : ''}`);
            if (!response.ok) {
                throw new Error(t('messages.transcriptDownloadFailed'));
            }

            const blob = await response.blob();
            if (!stillCurrent()) return;
            const contentDisposition = response.headers.get('content-disposition');
            const filename = filenameFromContentDisposition(contentDisposition, `transcript.${fmt}`);

            const downloadUrl = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = downloadUrl;
            a.download = filename;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);
            URL.revokeObjectURL(downloadUrl);

            showToast(t('messages.transcriptDownloadSuccess'));
        } catch (error) {
            console.error('Error downloading transcript:', error);
            showToast(t('messages.transcriptDownloadFailed'), 'fa-exclamation-circle');
        }
    };

    // Show template selector modal (reuses the modal from downloadTranscript)
    const showTemplateSelector = async () => {
        // This calls the full downloadTranscript which shows the modal
        await downloadTranscript();
    };

    // The view settings saved in localStorage. Read before the app is
    // shown, so a recording opened during startup has its saved column
    // widths and transcript view from the first paint; initializeUI reads
    // them again (the reads are idempotent).
    const restoreSavedView = () => {
        // Load saved column widths
        const savedLeftWidth = localStorage.getItem('transcriptColumnWidth');
        const savedRightWidth = localStorage.getItem('summaryColumnWidth');
        if (savedLeftWidth && savedRightWidth) {
            leftColumnWidth.value = parseFloat(savedLeftWidth);
            rightColumnWidth.value = parseFloat(savedRightWidth);
        }

        // Load saved transcription view mode
        const savedViewMode = localStorage.getItem('transcriptionViewMode');
        if (savedViewMode) {
            transcriptionViewMode.value = savedViewMode;
        }

        // Load saved player volume
        const savedVolume = localStorage.getItem('playerVolume');
        if (savedVolume) {
            playerVolume.value = parseFloat(savedVolume);
        }

        // Load saved follow player mode
        const savedFollowMode = localStorage.getItem('followPlayerMode');
        if (savedFollowMode !== null) {
            followPlayerMode.value = savedFollowMode === 'true';
        }

        // Load saved playback rate
        initializePlaybackRate();
    };

    // Initialize UI settings from localStorage
    const initializeUI = () => {
        restoreSavedView();

        // Watch for recording changes to reset active segment and audio player state.
        // IMPORTANT: only reset when the recording IDENTITY changes (different id).
        // selectedRecording gets reassigned to a fresh object with the SAME id by
        // background refreshes — list polling, the processing queue completing,
        // autosave responses, etc. Those reassignments keep the same /audio/<id>
        // src so the <audio> element keeps playing, but a blanket reset here would
        // set audioIsPlaying = false mid-playback, making the play button revert to
        // "play" while audio is still playing. Guard on id so player state survives
        // same-recording refreshes.
        watch(selectedRecording, (newRecording, oldRecording) => {
            if (newRecording && oldRecording && newRecording.id === oldRecording.id) {
                // Same recording, just a refreshed object — keep player state.
                // Pick up a server-side duration if it only just became available.
                if (newRecording.audio_duration && !audioDuration.value) {
                    audioDuration.value = newRecording.audio_duration;
                }
                // The stored file was replaced (#707): by the convert job of an
                // upload, a trim or a reprocess. The players get the address of
                // the new file and keep their position; the bar takes the
                // length of the new file.
                const before = playerRevision(oldRecording);
                const after = revisionAfter(before, newRecording);
                if (after !== before) {
                    const held = holdPlayback(`/audio/${newRecording.id}`);
                    playerAudio.value = { id: newRecording.id, revision: after };
                    if (newRecording.audio_duration) audioDuration.value = newRecording.audio_duration;
                    nextTick(() => resumePlayback(held));
                }
                return;
            }
            playerAudio.value = { id: newRecording ? newRecording.id : null,
                                  revision: newRecording ? (newRecording.audio_revision ?? null) : null };
            if (videoFullscreen.value) exitVideoFullscreen();
            currentPlayingSegmentIndex.value = null;
            resetAudioPlayerState();
            // Use server-side duration if available (more reliable than browser metadata)
            if (newRecording && newRecording.audio_duration) {
                audioDuration.value = newRecording.audio_duration;
            }
        });

        // Media errors do not bubble: listened to on the way down
        document.addEventListener('error', handlePlayerError, true);

        // Set up global click handler to close dropdowns when clicking outside
        setupGlobalClickHandler();
    };

    /**
     * Set up a global click handler to close all dropdowns when clicking outside
     * This provides elegant UX by closing menus when users click elsewhere
     */
    const setupGlobalClickHandler = () => {
        document.addEventListener('click', (event) => {
            const target = event.target;

            // Close user menu if clicking outside of it
            if (isUserMenuOpen.value) {
                const userMenuButton = target.closest('[data-user-menu-toggle]');
                const userMenuDropdown = target.closest('[data-user-menu-dropdown]');

                if (!userMenuButton && !userMenuDropdown) {
                    isUserMenuOpen.value = false;
                }
            }

            // Close the detail-header folder menu if clicking outside
            if (showHeaderFolderMenu.value) {
                const folderToggle = target.closest('[data-header-folder-toggle]');
                const folderDropdown = target.closest('[data-header-folder-dropdown]');
                if (!folderToggle && !folderDropdown) {
                    showHeaderFolderMenu.value = false;
                }
            }

            // Close the detail-header Reprocess and More menus if clicking outside
            if (showHeaderReprocessMenu.value && !target.closest('[data-header-reprocess-menu]')) {
                showHeaderReprocessMenu.value = false;
            }
            if (showHeaderMoreMenu.value && !target.closest('[data-header-more-menu]')) {
                showHeaderMoreMenu.value = false;
            }

            // Close sort options if clicking outside
            if (showSortOptions.value) {
                const sortButton = target.closest('[data-sort-toggle]');
                const sortDropdown = target.closest('[data-sort-dropdown]');

                if (!sortButton && !sortDropdown) {
                    showSortOptions.value = false;
                }
            }

            // Close download menu if clicking outside
            if (showDownloadMenu.value) {
                const downloadButton = target.closest('[data-download-toggle]');
                const downloadDropdown = target.closest('[data-download-dropdown]');

                if (!downloadButton && !downloadDropdown) {
                    showDownloadMenu.value = false;
                }
            }

            // Close the summary download menu if clicking outside
            if (showSummaryDownloadMenu && showSummaryDownloadMenu.value) {
                if (!target.closest('[data-summary-download-toggle]') && !target.closest('[data-summary-download-dropdown]')) {
                    showSummaryDownloadMenu.value = false;
                }
            }

            // Close language menu if clicking outside
            if (state.showLanguageMenu && state.showLanguageMenu.value) {
                const languageButton = target.closest('[data-language-toggle]');
                const languageDropdown = target.closest('[data-language-dropdown]');

                if (!languageButton && !languageDropdown) {
                    state.showLanguageMenu.value = false;
                }
            }

            // Close speed menu if clicking outside
            if (showSpeedMenu.value) {
                const speedButton = target.closest('[data-speed-toggle]');
                const speedDropdown = target.closest('[data-speed-dropdown]');

                if (!speedButton && !speedDropdown) {
                    showSpeedMenu.value = false;
                }
            }
        });
    };

    // Initialize recording notes markdown editor
    const initializeRecordingNotesEditor = async () => {
        if (!recordingNotesEditor.value) return;
        if (loadingRecordingNotesEditor) return;

        loadingRecordingNotesEditor = true;

        try {
            // Destroy existing instance if any
            if (recordingMarkdownEditorInstance.value) {
                recordingMarkdownEditorInstance.value.toTextArea();
                syncEditorFullscreen();
                recordingMarkdownEditorInstance.value = null;
            }

            await loadEasyMDE();
            // The view or the accordion section can change while the bundle
            // loads; only mount onto the textarea that is still there.
            if (!recordingNotesEditor.value) return;

            recordingMarkdownEditorInstance.value = new EasyMDE({
                onToggleFullScreen: syncEditorFullscreen,
                element: recordingNotesEditor.value,
                spellChecker: false,
                // The vendored bundle otherwise injects a Font Awesome stylesheet
                // from an external CDN, which the app's CSP blocks (console error
                // on every editor mount). Icons come from the locally served FA.
                autoDownloadFontAwesome: false,
                autofocus: false,
                // Use the same placeholder key as the plain textarea so the
                // wording is consistent ("Type your notes in Markdown format…").
                placeholder: t('form.notesPlaceholder'),
                initialValue: recordingNotes.value || '',
                status: false,
                toolbar: [
                    "bold", "italic", "heading", "|",
                    "quote", "unordered-list", "ordered-list", "|",
                    "link", "|",
                    "preview", "side-by-side", "fullscreen"
                ],
                previewClass: ["editor-preview", "notes-preview"],
                theme: isDarkMode.value ? "dark" : "light"
            });

            // CodeMirror's hidden input is the editor's only text field: name it
            recordingMarkdownEditorInstance.value.codemirror.getInputField().setAttribute('aria-label', t('notes.editNotes'));

            // Sync changes back to recordingNotes
            recordingMarkdownEditorInstance.value.codemirror.on('change', () => {
                recordingNotes.value = recordingMarkdownEditorInstance.value.value();
            });
        } catch (error) {
            console.error('Failed to initialize recording notes markdown editor:', error);
        } finally {
            loadingRecordingNotesEditor = false;
        }
    };

    // Destroy recording notes markdown editor
    const destroyRecordingNotesEditor = () => {
        if (recordingMarkdownEditorInstance.value) {
            // Save current value before destroying
            recordingNotes.value = recordingMarkdownEditorInstance.value.value();
            recordingMarkdownEditorInstance.value.toTextArea();
            syncEditorFullscreen();
            recordingMarkdownEditorInstance.value = null;
        }
    };

    // =========================================
    // Participants Modal
    // =========================================

    const openParticipantsModal = async () => {
        if (!selectedRecording.value) return;

        // Parse current participants into array
        const participants = selectedRecording.value.participants
            ? selectedRecording.value.participants.split(',').map(p => p.trim()).filter(Boolean)
            : [];

        state.editingParticipantsList.value = participants.map(name => ({ name }));

        // Fetch speakers from database for autocomplete
        try {
            const response = await fetch('/speakers');
            if (response.ok) {
                const speakers = await response.json();
                state.allParticipants.value = realSpeakers(speakers).map(s => s.name).sort();
            }
        } catch (e) {
            console.error('Failed to fetch speakers:', e);
            state.allParticipants.value = [];
        }

        state.editingParticipantSuggestions.value = {};
        state.showEditParticipantsModal.value = true;
    };

    const closeEditParticipantsModal = () => {
        state.showEditParticipantsModal.value = false;
        state.editingParticipantsList.value = [];
    };

    const addParticipant = () => {
        state.editingParticipantsList.value.push({ name: '' });
    };

    const removeParticipant = (index) => {
        state.editingParticipantsList.value.splice(index, 1);
        delete state.editingParticipantSuggestions.value[index];
    };

    const filterParticipantSuggestions = (index) => {
        // Close all other dropdowns first
        closeAllParticipantSuggestions();

        const query = state.editingParticipantsList.value[index]?.name?.toLowerCase().trim() || '';
        if (query === '') {
            // Show all participants when field is empty/focused
            state.editingParticipantSuggestions.value[index] = [...state.allParticipants.value];
        } else {
            state.editingParticipantSuggestions.value[index] = state.allParticipants.value.filter(
                p => p.toLowerCase().includes(query)
            );
        }
    };

    const selectParticipantSuggestion = (index, name) => {
        state.editingParticipantsList.value[index].name = name;
        state.editingParticipantSuggestions.value[index] = [];
    };

    const closeParticipantSuggestions = (index) => {
        state.editingParticipantSuggestions.value[index] = [];
    };

    const closeParticipantSuggestionsDelayed = (index) => {
        setTimeout(() => closeParticipantSuggestions(index), 200);
    };

    const closeAllParticipantSuggestions = () => {
        state.editingParticipantSuggestions.value = {};
    };

    const getParticipantDropdownPosition = (index) => {
        // Look up the input by its data attribute (set in the modal
        // template) rather than a fragile class+placeholder selector.
        // The old selector targeted .max-w-md input[placeholder="…"]
        // but the new design-system modal uses .field on the input and
        // a literal English placeholder; the lookup matched no
        // element and the fallback below dropped the dropdown into
        // the top-left corner of the viewport.
        const input = document.querySelector(`input[data-participant-index="${index}"]`);
        if (input) {
            const rect = input.getBoundingClientRect();
            return {
                top: rect.bottom + 2 + 'px',
                left: rect.left + 'px',
                width: rect.width + 'px'
            };
        }
        return { top: '0px', left: '0px', width: '200px' };
    };

    const saveParticipants = async () => {
        if (!selectedRecording.value) return;

        // Join participant names with comma
        const participantsString = state.editingParticipantsList.value
            .map(p => p.name.trim())
            .filter(Boolean)
            .join(', ');

        // Update the recording
        selectedRecording.value.participants = participantsString;

        // Use the same save endpoint as inline editing
        const fullPayload = {
            id: selectedRecording.value.id,
            title: selectedRecording.value.title,
            participants: selectedRecording.value.participants,
            notes: selectedRecording.value.notes,
            summary: selectedRecording.value.summary,
            meeting_date: selectedRecording.value.meeting_date
        };

        try {
            const response = await fetch('/save', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken.value
                },
                body: JSON.stringify(fullPayload)
            });

            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('messages.failedToSaveParticipants'));

            showToast(t('common.changesSaved'), 'fa-check-circle');
            closeEditParticipantsModal();
        } catch (error) {
            console.error('Save error:', error);
            utils.setGlobalError(t('messages.saveParticipantsFailed', { error: error.message }));
        }
    };

    return {
        // Initialization
        initializeUI,
        restoreSavedView,
        toggleDarkMode,
        initializeDarkMode,
        applyColorScheme,
        initializeColorScheme,
        openColorSchemeModal,
        closeColorSchemeModal,
        selectColorScheme,
        resetColorScheme,
        toggleSidebar,
        initializeSidebar,
        switchToUploadView,
        switchToDetailView,
        closeUploadView,
        bottomSheetDragStyle,
        onSheetDragStart,
        onSheetDragMove,
        onSheetDragEnd,
        switchToRecordingView,
        setGlobalError,
        formatFileSize,
        // formatDisplayDate / formatShortDate intentionally NOT exported: this
        // composable is spread into the app scope AFTER app.modular.js's own
        // versions, so exporting them here shadowed the calendar-aware
        // implementations and made meeting_date render as a UTC instant (#320).
        formatStatus,
        getStatusClass,
        formatTime,
        formatDuration,
        formatProcessingDuration,
        // Inline editing
        toggleEditTitle,
        saveTitle,
        cancelEditTitle,
        regenerateTitle,
        toggleEditParticipants,
        toggleEditMeetingDate,
        toggleEditSummary,
        cancelEditSummary,
        saveEditSummary,
        initializeSummaryMarkdownEditor,
        autoSaveSummary,
        toggleEditNotes,
        cancelEditNotes,
        saveEditNotes,
        initializeMarkdownEditor,
        autoSaveNotes,
        clickToEditNotes,
        clickToEditSummary,
        // Recording notes editor
        initializeRecordingNotesEditor,
        destroyRecordingNotesEditor,
        downloadNotes,
        downloadEventICS,
        downloadICS,
        deleteEvent,
        formatEventDateTime,
        // View mode
        toggleTranscriptionViewMode,
        // Column resizing
        startColumnResize,
        // Audio player
        seekAudio,
        seekAudioFromEvent,
        syncDockVideo,
        onPlayerVolumeChange,
        handleAudioTimeUpdate,
        toggleFollowPlayerMode,
        scrollToActiveSegment,
        // Custom audio player
        toggleAudioPlayback,
        toggleAudioMute,
        setAudioVolume,
        seekAudioTo,
        seekAudioByPercent,
        startProgressDrag,
        handleAudioPlayPause,
        handleAudioLoadedMetadata,
        handleAudioEnded,
        handleCustomAudioTimeUpdate,
        handleAudioWaiting,
        handleAudioCanPlay,
        handleAudioDurationChange,
        formatAudioTime,
        audioProgressPercent,
        displayCurrentTime,
        isDraggingProgress,
        audioIsPlaying,
        audioCurrentTime,
        audioDuration,
        audioIsMuted,
        audioIsLoading,
        resetAudioPlayerState,
        selectedAudioSrc,
        // Playback speed
        formatPlaybackRate,
        setPlaybackRate,
        cyclePlaybackRate,
        cycleModalPlaybackRate,
        updateSpeedMenuPosition,
        // Video fullscreen
        enterVideoFullscreen,
        exitVideoFullscreen,
        handleFullscreenMouseMove,
        resetFullscreenControlsTimer,
        // Copy functions
        copyTranscription,
        copySummary,
        copyNotes,
        // Download functions
        downloadSummary,
        downloadTranscript,
        downloadWithDefaultTemplate,
        showTemplateSelector,
        // Participants modal
        openParticipantsModal,
        closeEditParticipantsModal,
        addParticipant,
        removeParticipant,
        filterParticipantSuggestions,
        selectParticipantSuggestion,
        closeParticipantSuggestions,
        closeParticipantSuggestionsDelayed,
        closeAllParticipantSuggestions,
        getParticipantDropdownPosition,
        saveParticipants,
        // Computed
        isMobile
    };
}

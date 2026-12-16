/**
 * Sharing composable
 * Handles public and internal sharing of recordings
 */

import {
    MAX_SHARE_SELECTION,
    availableSearchResults,
    canGrantPermission,
    changedPermissions,
    fetchPublicSharing,
    isSearchableQuery,
    needsFullIdentifierHint,
    searchesWhileTyping,
    shareRecipients,
    summarizeBatchResults,
    toggleSelection,
} from '../utils/share-picker.js';

const { ref } = Vue;

export function useSharing(state, utils) {
    const {
        showShareModal, showSharesListModal, showShareDeleteModal,
        showUnifiedShareModal, recordingToShare, shareOptions,
        generatedShareLink, existingShareDetected, recordingPublicShares, isLoadingPublicShares,
        userShares, isLoadingShares, copiedShareId, shareToDelete, selectedRecording, recordings,
        internalShareUserSearch, internalShareSearchResults,
        internalShareRecording, internalSharePermissions, internalShareMaxPermissions,
        recordingInternalShares, isLoadingInternalShares,
        isSearchingUsers,
        enableInternalSharing, showUsernamesInUI, userSearchScope
    } = state;

    const { showToast, setGlobalError } = utils;
    const t = (key, params = {}) => (utils.t ? utils.t(key, params) : key);

    let userSearchTimeout = null;
    // Each search gets a number, so a slow older response cannot replace a newer one
    let userSearchSeq = 0;

    // People picked in the share modal, shared with together on Add (D#519)
    const selectedShareUsers = ref([]);
    const isSharingSelected = ref(false);
    const shareSelectionLimited = ref(false);
    const maxShareSelection = MAX_SHARE_SELECTION;

    // Shared Transcripts list (#416): what the user shared (public links,
    // people and groups) and what others shared with them.
    const sharesTab = ref('by_me');
    const sharesByMe = ref([]);
    const sharesWithMe = ref([]);
    // Off until the server says otherwise (#685)
    const sharesPublicEnabled = ref(false);
    // Whether the share dialog offers public links: read when it opens (#685)
    const canSharePublicly = ref(false);
    const canShareAttachments = ref(false);
    const isLoadingPublicCapability = ref(false);
    const sharesInternalEnabled = ref(false);

    // Helper function to format share dates
    const formatShareDate = (dateString) => {
        if (!dateString) return t('sharing.unknownDate');

        try {
            // Backend sends naive UTC (isoformat with no zone). new Date() parses
            // a zoneless datetime as LOCAL, which shows the raw UTC clock value
            // instead of converting it. Append 'Z' when there's no zone so it's
            // parsed as UTC; the toLocale* calls below then render it in the
            // viewer's own timezone.
            let normalized = dateString;
            if (typeof normalized === 'string' && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(normalized) && !/(?:Z|[+-]\d{2}:?\d{2})$/.test(normalized)) {
                normalized = normalized.replace(' ', 'T') + 'Z';
            }
            const date = new Date(normalized);
            const now = new Date();
            const diffMs = now - date;
            const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));

            // The interface locale picks the words and the 12/24-hour clock (#480).
            const locale = window.i18n?.getIntlLocale?.();
            const time = () => date.toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });

            // If today
            if (diffDays === 0) {
                return t('sidebar.today') + ', ' + time();
            }
            // If yesterday
            else if (diffDays === 1) {
                return t('sidebar.yesterday') + ', ' + time();
            }
            // If within last week
            else if (diffDays < 7) {
                return date.toLocaleDateString(locale, { weekday: 'long', hour: 'numeric', minute: '2-digit' });
            }
            // Otherwise show full date
            else {
                return date.toLocaleDateString(locale, { month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit' });
            }
        } catch (e) {
            console.error('Error formatting date:', e);
            return dateString;
        }
    };

    // Helper function to get color class for username (like speaker colors)
    const getUserColorClass = (username) => {
        if (!username) return 'speaker-color-1';

        // Simple hash function to generate consistent color from username
        let hash = 0;
        for (let i = 0; i < username.length; i++) {
            hash = ((hash << 5) - hash) + username.charCodeAt(i);
            hash = hash & hash; // Convert to 32bit integer
        }

        // Map to color classes 1-16
        const colorNum = (Math.abs(hash) % 16) + 1;
        return `speaker-color-${colorNum}`;
    };

    // =========================================
    // Public Sharing
    // =========================================

    const openShareModal = async (recording) => {
        recordingToShare.value = recording;
        shareOptions.share_summary = true;
        shareOptions.share_notes = true;
        shareOptions.share_attachments = false;
        generatedShareLink.value = '';
        existingShareDetected.value = false;
        recordingPublicShares.value = [];
        showShareModal.value = true;

        // Load all public shares for this recording
        isLoadingPublicShares.value = true;
        try {
            const response = await fetch(`/api/shares`);
            if (response.ok) {
                const allShares = await response.json();
                // Filter to only shares for this recording and add share_url
                recordingPublicShares.value = allShares
                    .filter(share => share.recording_id === recording.id)
                    .map(share => ({
                        ...share,
                        share_url: `${window.location.origin}/share/${share.public_id}`
                    }));
            }
        } catch (error) {
            console.error('Error loading public shares:', error);
            recordingPublicShares.value = [];
        } finally {
            isLoadingPublicShares.value = false;
        }
    };

    const closeShareModal = () => {
        showShareModal.value = false;
        recordingToShare.value = null;
        existingShareDetected.value = false;
        recordingPublicShares.value = [];
    };

    const createShare = async (forceNew = false) => {
        const recording = recordingToShare.value || internalShareRecording.value;
        if (!recording) return;

        try {
            const response = await fetch(`/api/recording/${recording.id}/share`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    ...shareOptions,
                    force_new: forceNew
                })
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('sharing.createLinkFailed'));

            generatedShareLink.value = data.share_url;
            existingShareDetected.value = data.existing && !forceNew;

            // Add to the shares list (works for both share modal and unified modal)
            if (!data.existing) {
                recordingPublicShares.value.push({
                    ...data.share,
                    share_url: `${window.location.origin}/share/${data.share.public_id}`
                });
                // Update the recording's share count in the UI
                await refreshRecordingShareCounts();
            } else if (data.existing && !recordingPublicShares.value.find(s => s.id === data.share.id)) {
                // If existing but not in list, add it
                recordingPublicShares.value.push({
                    ...data.share,
                    share_url: `${window.location.origin}/share/${data.share.public_id}`
                });
            }

            if (data.existing && !forceNew) {
                showToast(t('sharing.usingExistingLink'), 'fa-link');
            } else {
                showToast(t('sharing.linkCreated'), 'fa-check-circle');
            }
        } catch (error) {
            setGlobalError(t('sharing.createLinkFailedWithError', { error: error.message }));
        }
    };

    const confirmDeletePublicShare = (share) => {
        shareToDelete.value = share;
        showShareDeleteModal.value = true;
    };

    const deletePublicShare = async () => {
        if (!shareToDelete.value) return;
        const shareId = shareToDelete.value.id;

        try {
            const response = await fetch(`/api/share/${shareId}`, { method: 'DELETE' });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('sharing.deleteLinkFailed'));

            // Remove from the shares list (both modals use different arrays)
            recordingPublicShares.value = recordingPublicShares.value.filter(s => s.id !== shareId);
            userShares.value = userShares.value.filter(s => s.id !== shareId);

            // Update the recording's share count in the UI
            await refreshRecordingShareCounts();

            showToast(t('sharing.linkDeleted'), 'fa-check-circle');
            showShareDeleteModal.value = false;
            shareToDelete.value = null;
        } catch (error) {
            setGlobalError(t('sharing.deleteLinkFailedWithError', { error: error.message }));
        }
    };

    const copyPublicShareLink = (shareUrl) => {
        navigator.clipboard.writeText(shareUrl).then(() => {
            showToast(t('sharing.linkCopied'), 'fa-check-circle');
        }).catch(() => {
            setGlobalError(t('sharing.copyLinkFailed'));
        });
    };

    const copyPublicShareLinkWithFeedback = (shareUrl, shareId) => {
        navigator.clipboard.writeText(shareUrl).then(() => {
            copiedShareId.value = shareId;
            showToast(t('sharing.linkCopied'), 'fa-check-circle');

            // Reset after delay
            setTimeout(() => {
                copiedShareId.value = null;
            }, 1500);
        }).catch(() => {
            setGlobalError(t('sharing.copyLinkFailed'));
        });
    };

    const refreshRecordingShareCounts = async () => {
        // Refresh the current recording if one is selected
        const recording = recordingToShare.value || internalShareRecording.value || selectedRecording.value;
        if (!recording) return;

        try {
            const response = await fetch(`/api/recordings/${recording.id}`);
            if (response.ok) {
                const updatedRecording = await response.json();

                // Update in recordings list
                const index = recordings.value.findIndex(r => r.id === recording.id);
                if (index !== -1) {
                    // Preserve reactivity by updating specific fields
                    recordings.value[index].public_share_count = updatedRecording.public_share_count || 0;
                    recordings.value[index].shared_with_count = updatedRecording.shared_with_count || 0;
                }

                // Update selected recording if it's the same one
                if (selectedRecording.value && selectedRecording.value.id === recording.id) {
                    selectedRecording.value.public_share_count = updatedRecording.public_share_count || 0;
                    selectedRecording.value.shared_with_count = updatedRecording.shared_with_count || 0;
                }

                // Update internal share recording if it's the same one
                if (internalShareRecording.value && internalShareRecording.value.id === recording.id) {
                    internalShareRecording.value.public_share_count = updatedRecording.public_share_count || 0;
                    internalShareRecording.value.shared_with_count = updatedRecording.shared_with_count || 0;
                }

                // Update recording to share if it's the same one
                if (recordingToShare.value && recordingToShare.value.id === recording.id) {
                    recordingToShare.value.public_share_count = updatedRecording.public_share_count || 0;
                    recordingToShare.value.shared_with_count = updatedRecording.shared_with_count || 0;
                }
            }
        } catch (error) {
            console.error('Failed to refresh recording share counts:', error);
        }
    };

    const copyShareLink = () => {
        if (!generatedShareLink.value) return;
        navigator.clipboard.writeText(generatedShareLink.value).then(() => {
            showToast(t('sharing.linkCopied'));
        });
    };

    const copyIndividualShareLink = (shareId) => {
        const input = document.getElementById(`share-link-${shareId}`);
        if (!input) return;

        const button = input.nextElementSibling;
        if (!button) return;

        navigator.clipboard.writeText(input.value).then(() => {
            copiedShareId.value = shareId;
            showToast(t('sharing.linkCopied'), 'fa-check');

            // Apply success state
            button.style.transition = 'background-color 0.2s ease';
            button.style.backgroundColor = 'var(--bg-success, #10b981)';

            // Revert after delay
            setTimeout(() => {
                button.style.backgroundColor = '';
                copiedShareId.value = null;
                setTimeout(() => {
                    button.style.transition = '';
                }, 200);
            }, 1500);
        }).catch(err => {
            console.error('Failed to copy share link:', err);
        });
    };

    // =========================================
    // Shares List
    // =========================================

    const openSharesList = async () => {
        isLoadingShares.value = true;
        showSharesListModal.value = true;
        try {
            const response = await fetch('/api/shares/overview');
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('sharing.loadSharedItemsFailed'));
            userShares.value = data.public_links || [];
            sharesByMe.value = (data.shared_by_me || []).map(r => ({
                ...r, recipients: r.recipients.map(p => ({ ...p, confirming: false })),
            }));
            sharesWithMe.value = data.shared_with_me || [];
            sharesPublicEnabled.value = data.can_share_publicly === true;
            canShareAttachments.value = data.can_share_attachments === true;
            sharesInternalEnabled.value = !!data.internal_sharing_enabled;
        } catch (error) {
            setGlobalError(t('sharing.loadSharedItemsFailedWithError', { error: error.message }));
        } finally {
            isLoadingShares.value = false;
        }
    };

    const closeSharesList = () => {
        showSharesListModal.value = false;
        userShares.value = [];
        sharesByMe.value = [];
        sharesWithMe.value = [];
    };

    // Revoke one person's access from the list. The first click asks, the
    // second revokes; a group share follows its tag or folder and has no
    // button here.
    const revokeShareFromList = async (entry, recipient) => {
        if (!recipient.confirming) {
            recipient.confirming = true;
            return;
        }
        try {
            const response = await fetch(`/api/internal-shares/${recipient.share_id}`, { method: 'DELETE' });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(data.error || t('sharing.revokeFailed'));
            entry.recipients = entry.recipients.filter(p => p.share_id !== recipient.share_id);
            if (!entry.recipients.length) {
                sharesByMe.value = sharesByMe.value.filter(r => r !== entry);
            }
            showToast(t('sharedTranscripts.accessRevoked'), 'fa-user-times');
            await refreshRecordingShareCounts();
        } catch (error) {
            recipient.confirming = false;
            setGlobalError(t('sharing.revokeFailedWithError', { error: error.message }));
        }
    };

    // Send only the changed permission. Toggling notes must never re-enable
    // file access from a stale copy of the link.
    const updateShare = async (share, key, input) => {
        const checked = input.checked;
        input.disabled = true;
        try {
            const response = await fetch(`/api/share/${share.id}`, {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ [key]: checked })
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('sharing.updateFailed'));
            share[key] = checked;
            showToast(t('sharing.permissionsUpdated'), 'fa-check-circle');
        } catch (error) {
            input.checked = share[key];
            setGlobalError(t('sharing.updateFailedWithError', { error: error.message }));
        } finally {
            input.disabled = false;
        }
    };

    const confirmDeleteShare = (share) => {
        shareToDelete.value = share;
        showShareDeleteModal.value = true;
    };

    const cancelDeleteShare = () => {
        shareToDelete.value = null;
        showShareDeleteModal.value = false;
    };

    // =========================================
    // Internal Sharing
    // =========================================

    // The share modal searches the server once at least two characters are
    // typed and never loads every account (D#519). Who is found follows the
    // user_search_scope setting. At the exact level, the field for the full
    // username or email uses shareWithUsername instead.
    const shareSearchesWhileTyping = () => searchesWhileTyping(userSearchScope ? userSearchScope.value : 'exact');
    const shareNeedsFullIdentifierHint = () => needsFullIdentifierHint(userSearchScope ? userSearchScope.value : 'exact');

    const searchInternalShareUsers = () => {
        const query = internalShareUserSearch.value.trim();
        clearTimeout(userSearchTimeout);
        const seq = ++userSearchSeq;

        if (!isSearchableQuery(query)) {
            internalShareSearchResults.value = [];
            isSearchingUsers.value = false;
            return;
        }

        userSearchTimeout = setTimeout(async () => {
            isSearchingUsers.value = true;
            try {
                const response = await fetch(`/api/users/search?q=${encodeURIComponent(query)}`);
                if (response.status === 429) {
                    // The per-person search limit; the answer has no JSON body.
                    if (seq !== userSearchSeq) return;
                    setGlobalError(t('sharing.searchRateLimited'));
                    internalShareSearchResults.value = [];
                    return;
                }
                if (!response.ok) {
                    if (response.status === 403) {
                        throw new Error(t('sharing.internalSharingDisabled'));
                    }
                    throw new Error(t('sharing.searchUsersFailed'));
                }
                const data = await response.json();
                if (seq !== userSearchSeq) return;
                internalShareSearchResults.value = availableSearchResults(
                    data, recordingInternalShares.value, selectedShareUsers.value
                );
            } catch (error) {
                if (seq !== userSearchSeq) return;
                setGlobalError(t('sharing.searchUsersFailedWithError', { error: error.message }));
                internalShareSearchResults.value = [];
            } finally {
                if (seq === userSearchSeq) isSearchingUsers.value = false;
            }
        }, 300);
    };

    const isShareSelected = (user) => selectedShareUsers.value.some(item => item.id === user.id);

    // A click on a search result selects or deselects that person. Nothing is
    // shared until Add.
    const toggleShareSelection = (user) => {
        const result = toggleSelection(selectedShareUsers.value, user);
        selectedShareUsers.value = result.selected;
        shareSelectionLimited.value = result.limited;
    };

    const removeShareSelection = (user) => {
        selectedShareUsers.value = selectedShareUsers.value.filter(item => item.id !== user.id);
        shareSelectionLimited.value = false;
    };

    // Share with everyone selected, with the permission checkboxes as they are.
    // The checkboxes keep their state for the next Add.
    const shareWithSelected = async () => {
        if (!internalShareRecording.value || !selectedShareUsers.value.length || isSharingSelected.value) return;

        isSharingSelected.value = true;
        try {
            const response = await fetch(`/api/recordings/${internalShareRecording.value.id}/share-internal`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    ...shareRecipients(selectedShareUsers.value),
                    can_edit: Boolean(internalSharePermissions.value.can_edit),
                    can_reshare: Boolean(internalSharePermissions.value.can_reshare)
                })
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                throw new Error(data.error || t('sharing.shareRecordingFailed'));
            }

            const summary = summarizeBatchResults(data.results);
            const keep = new Set(summary.keepIds);
            selectedShareUsers.value = selectedShareUsers.value.filter(user => keep.has(user.id));
            shareSelectionLimited.value = false;
            if (!selectedShareUsers.value.length) {
                internalShareUserSearch.value = '';
                internalShareSearchResults.value = [];
            }

            const parts = [];
            if (summary.shared) parts.push(t('sharing.sharedWithCount', { count: summary.shared }));
            if (summary.alreadyShared) parts.push(t('sharing.alreadySharedCount', { count: summary.alreadyShared }));
            if (summary.shared || summary.alreadyShared) {
                showToast(parts.join(' '), 'fa-share-alt');
            }
            if (summary.failed) {
                setGlobalError(t('sharing.notSharedCount', { count: summary.failed }));
            }

            if (summary.shared) {
                await reloadInternalShares();
                await refreshRecordingShareCounts();
            }
            searchInternalShareUsers();
        } catch (error) {
            setGlobalError(t('sharing.shareRecordingFailedWithError', { error: error.message }));
        } finally {
            isSharingSelected.value = false;
        }
    };

    // Changing the permissions of an existing manual share (D#517). The edited
    // copy lives on the row until it is saved or cancelled.
    const startPermissionEdit = (item) => {
        item.permissionDraft = { can_edit: Boolean(item.can_edit), can_reshare: Boolean(item.can_reshare) };
        item.savingPermissions = false;
    };

    const cancelPermissionEdit = (item) => {
        item.permissionDraft = null;
        item.savingPermissions = false;
    };

    const savePermissionEdit = async (item, shareId) => {
        if (!item.permissionDraft || item.savingPermissions) return;
        const changes = changedPermissions(item, item.permissionDraft);
        if (!changes) {
            cancelPermissionEdit(item);
            return;
        }

        item.savingPermissions = true;
        try {
            const response = await fetch(`/api/internal-shares/${shareId}`, {
                method: 'PATCH',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(changes)
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) {
                throw new Error(data.error || t('sharing.updateFailed'));
            }
            item.can_edit = Boolean(data.share.can_edit);
            item.can_reshare = Boolean(data.share.can_reshare);
            cancelPermissionEdit(item);
            showToast(t('sharing.permissionsChanged'), 'fa-check-circle');
        } catch (error) {
            item.savingPermissions = false;
            setGlobalError(t('sharing.changePermissionsFailedWithError', { error: error.message }));
        }
    };

    const openUnifiedShareModal = async (recording) => {
        internalShareRecording.value = recording;
        internalShareUserSearch.value = '';
        internalShareSearchResults.value = [];
        selectedShareUsers.value = [];
        shareSelectionLimited.value = false;
        internalSharePermissions.value = { can_edit: false, can_reshare: false };
        recordingPublicShares.value = [];
        shareOptions.share_summary = true;
        shareOptions.share_notes = true;
        shareOptions.share_attachments = false;

        // PERMISSION CEILING: Calculate maximum permissions current user can grant
        // If viewing a shared recording (not owner), constrain to their permissions
        if (recording.is_shared && recording.share_info) {
            internalShareMaxPermissions.value = {
                can_edit: recording.share_info.can_edit || false,
                can_reshare: recording.share_info.can_reshare || false
            };
        } else {
            // Owner has unlimited permissions
            internalShareMaxPermissions.value = {
                can_edit: true,
                can_reshare: true
            };
        }

        canSharePublicly.value = false;
        canShareAttachments.value = false;
        isLoadingPublicCapability.value = true;
        showUnifiedShareModal.value = true;
        fetchPublicSharing(fetch).then((allowed) => {
            if (internalShareRecording.value !== recording) return;
            canSharePublicly.value = allowed.links;
            canShareAttachments.value = allowed.attachments;
        }).finally(() => {
            if (internalShareRecording.value === recording) isLoadingPublicCapability.value = false;
        });

        // Load all public shares for this recording
        isLoadingPublicShares.value = true;
        try {
            const response = await fetch(`/api/shares`);
            if (response.ok) {
                const allShares = await response.json();
                // Filter to only shares for this recording and add share_url
                recordingPublicShares.value = allShares
                    .filter(share => share.recording_id === recording.id)
                    .map(share => ({
                        ...share,
                        share_url: `${window.location.origin}/share/${share.public_id}`
                    }));
            }
        } catch (error) {
            console.error('Error loading public shares:', error);
            recordingPublicShares.value = [];
        } finally {
            isLoadingPublicShares.value = false;
        }

        // Load existing internal shares. With internal sharing off the
        // dialog has no section for them, and the route answers 403.
        recordingInternalShares.value = [];
        if (!enableInternalSharing.value) return;
        isLoadingInternalShares.value = true;
        try {
            const response = await fetch(`/api/recordings/${recording.id}/shares-internal`);
            if (!response.ok) {
                if (response.status === 403) {
                    throw new Error(t('sharing.internalSharingDisabled'));
                }
                throw new Error(t('sharing.loadSharesFailed'));
            }
            const data = await response.json();
            recordingInternalShares.value = data.shares || [];
        } catch (error) {
            setGlobalError(t('sharing.loadSharesFailedWithError', { error: error.message }));
            recordingInternalShares.value = [];
        } finally {
            isLoadingInternalShares.value = false;
        }
    };

    const closeUnifiedShareModal = () => {
        showUnifiedShareModal.value = false;
        internalShareRecording.value = null;
        internalShareUserSearch.value = '';
        internalShareSearchResults.value = [];
        recordingInternalShares.value = [];
        recordingPublicShares.value = [];
        selectedShareUsers.value = [];
        shareSelectionLimited.value = false;
        clearTimeout(userSearchTimeout);
        userSearchSeq += 1;
    };

    // Legacy function names for backward compatibility
    const openInternalShareModal = openUnifiedShareModal;
    const openManageInternalSharesModal = openUnifiedShareModal;
    const closeInternalShareModal = closeUnifiedShareModal;
    const closeManageInternalSharesModal = closeUnifiedShareModal;

    const reloadInternalShares = async () => {
        if (!internalShareRecording.value) return;

        isLoadingInternalShares.value = true;
        try {
            const response = await fetch(`/api/recordings/${internalShareRecording.value.id}/shares-internal`);
            if (!response.ok) {
                throw new Error(t('sharing.loadSharesFailed'));
            }
            const data = await response.json();
            recordingInternalShares.value = data.shares || [];
        } catch (error) {
            setGlobalError(t('sharing.reloadSharesFailedWithError', { error: error.message }));
        } finally {
            isLoadingInternalShares.value = false;
        }
    };

    const shareWithUsername = async () => {
        if (!internalShareRecording.value) return;

        const username = internalShareUserSearch.value.trim();
        if (!username) {
            setGlobalError(t('sharing.enterUsername'));
            return;
        }

        isSearchingUsers.value = true;
        try {
            // The full username or the full email address
            const searchResponse = await fetch(`/api/users/search?q=${encodeURIComponent(username)}`);
            if (!searchResponse.ok) {
                if (searchResponse.status === 403) {
                    throw new Error(t('sharing.internalSharingDisabled'));
                }
                if (searchResponse.status === 429) {
                    throw new Error(t('sharing.searchRateLimited'));
                }
                throw new Error(t('sharing.findUserFailed'));
            }

            const users = await searchResponse.json();

            if (users.length === 0) {
                setGlobalError(t('sharing.userNotFound', { username }));
                return;
            }

            // Use the first matching user (should be exact match from backend)
            const user = users[0];
            await createInternalShare(user.id, user.username);

            // Clear input on success
            internalShareUserSearch.value = '';
        } catch (error) {
            setGlobalError(error.message || t('sharing.shareWithUserFailed'));
        } finally {
            isSearchingUsers.value = false;
        }
    };

    const createInternalShare = async (userId, username) => {
        if (!internalShareRecording.value) return;

        try {
            const response = await fetch(`/api/recordings/${internalShareRecording.value.id}/share-internal`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                // The id with the username the search returned for it
                // (see shareRecipients in utils/share-picker.js).
                body: JSON.stringify({
                    user_id: userId,
                    identifier: username,
                    can_edit: internalSharePermissions.value.can_edit,
                    can_reshare: internalSharePermissions.value.can_reshare
                })
            });

            const data = await response.json();
            if (!response.ok) {
                throw new Error(data.error || t('sharing.shareRecordingFailed'));
            }

            const displayName = showUsernamesInUI.value ? username : t('sharing.userNumber', { id: userId });
            showToast(t('sharing.sharedWithUser', { name: displayName }), 'fa-share-alt');

            // Reload shares to show the new share in the list
            await reloadInternalShares();

            // Update the recording's share count in the UI
            await refreshRecordingShareCounts();
        } catch (error) {
            setGlobalError(t('sharing.shareRecordingFailedWithError', { error: error.message }));
        }
    };

    const revokeInternalShare = async (shareId, username) => {
        if (!internalShareRecording.value) return;

        try {
            const response = await fetch(`/api/internal-shares/${shareId}`, {
                method: 'DELETE'
            });

            if (!response.ok) {
                const data = await response.json();
                throw new Error(data.error || t('sharing.revokeFailed'));
            }

            recordingInternalShares.value = recordingInternalShares.value.filter(s => s.id !== shareId);
            const displayName = showUsernamesInUI.value ? username : t('sharing.userGeneric');
            showToast(t('sharing.accessRevokedFor', { name: displayName }), 'fa-user-times');

            // Update the recording's share count in the UI
            await refreshRecordingShareCounts();
        } catch (error) {
            setGlobalError(t('sharing.revokeFailedWithError', { error: error.message }));
        }
    };

    return {
        // Utilities
        formatShareDate,
        getUserColorClass,
        shareSearchesWhileTyping,
        shareNeedsFullIdentifierHint,

        // Public sharing
        openShareModal,
        closeShareModal,
        createShare,
        copyShareLink,
        copyPublicShareLink,
        copyPublicShareLinkWithFeedback,
        copyIndividualShareLink,
        confirmDeletePublicShare,
        deletePublicShare,
        refreshRecordingShareCounts,

        // Shares list
        openSharesList,
        closeSharesList,
        sharesTab,
        sharesByMe,
        sharesWithMe,
        sharesPublicEnabled,
        sharesInternalEnabled,
        canSharePublicly,
        isLoadingPublicCapability,
        canShareAttachments,
        revokeShareFromList,
        updateShare,
        confirmDeleteShare,
        cancelDeleteShare,
        deleteShare: deletePublicShare, // Alias for template compatibility
        copiedShareId,

        // Internal sharing
        searchInternalShareUsers,
        selectedShareUsers,
        isSharingSelected,
        shareSelectionLimited,
        maxShareSelection,
        isShareSelected,
        toggleShareSelection,
        removeShareSelection,
        shareWithSelected,
        canGrantPermission,
        startPermissionEdit,
        cancelPermissionEdit,
        savePermissionEdit,
        openUnifiedShareModal,
        closeUnifiedShareModal,
        openInternalShareModal,
        closeInternalShareModal,
        openManageInternalSharesModal,
        closeManageInternalSharesModal,
        reloadInternalShares,
        shareWithUsername,
        createInternalShare,
        revokeInternalShare
    };
}

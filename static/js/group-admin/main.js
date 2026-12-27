// The Groups (group management) page app. Moved from
// templates/group-admin.html, which carries only its bootstrap JSON and
// this module's script tag. The i18n initialization it calls stays in the
// template's head script.

const { createApp, ref, computed, onMounted, watch } = Vue

const groupAdminBootstrap = JSON.parse(document.getElementById('group-admin-bootstrap').textContent);

// Initialize i18n before Vue app creation
initializeI18n().then(() => {
    // Get the i18n instance to properly bind the t function
    const i18nInstance = window.i18n;

    createApp({
    setup() {
        // Backend INSTANT timestamps are naive UTC (see server-instant.js).
        const parseInstant = (s) => window.SpeakrInstant.parseServerInstant(s);
        // State - groups only
        const isTeamAdminOnly = ref(true); // This page is only for group admins
        const activeTab = ref('groups'); // Single tab page
        const groups = ref([]);
        const globalRetentionDays = ref(groupAdminBootstrap.globalRetentionDays);
        const isDarkMode = ref(document.documentElement.classList.contains('dark'));
        const isUserMenuOpen = ref(false);

        // Group modals state
        const showTeamModal = ref(false);
        const showManageTeamModal = ref(false);
        const showDeleteTeamModal = ref(false);
        const showSyncSharesModal = ref(false);
        const showSyncResultsModal = ref(false);
        const showManageTeamTagsModal = ref(false);
        const editingTeam = ref(null);
        const teamToDelete = ref(null);
        const currentTeam = ref(null);
        const teamForm = ref({ name: '', description: '' });
        const teamError = ref('');
        const teamMembers = ref([]);
        const teamMemberError = ref('');
        const newMemberIdentifier = ref('');
        const newMemberRole = ref('member');
        // Set from GET /api/admin/groups (#576)
        const canCreateGroups = ref(false);
        const teamTags = ref([]);
        const editingTeamTagId = ref(null);
        const newTeamTag = ref({
            name: '',
            color: '#3B82F6',
            custom_prompt: '',
            title_prompt: '',
            default_language: '',
            default_min_speakers: null,
            default_max_speakers: null,
            retention_days: null,
            protect_from_deletion: false,
            auto_share_on_apply: true,
            share_with_group_lead: true
        });
        const teamTagError = ref('');

        // Folders state
        const foldersEnabled = ref(false);
        const showManageTeamFoldersModal = ref(false);
        const teamFolders = ref([]);
        const editingTeamFolderId = ref(null);
        const newTeamFolder = ref({
            name: '',
            color: '#10B981',
            custom_prompt: '',
            title_prompt: '',
            default_language: '',
            default_min_speakers: null,
            default_max_speakers: null,
            retention_days: null,
            protect_from_deletion: false,
            auto_share_on_apply: true,
            share_with_group_lead: true
        });
        const teamFolderError = ref('');
        const syncResults = ref({ shares_created: 0, recordings_processed: 0 });
        const users = ref([]);

        const loadGroups = async () => {
            try {
                const response = await fetch('/api/admin/groups');
                if (!response.ok) throw new Error('Failed to load groups');
                const data = await response.json();
                groups.value = data.groups || [];
                canCreateGroups.value = !!data.can_create_groups;
            } catch (error) {
                console.error('Error loading teams:', error);
            }
        };

        const openCreateTeamModal = () => {
            editingTeam.value = null;
            teamForm.value = { name: '', description: '' };
            teamError.value = '';
            showTeamModal.value = true;
        };

        const openEditTeamModal = (group) => {
            editingTeam.value = group;
            teamForm.value = { name: group.name, description: group.description || '' };
            teamError.value = '';
            showTeamModal.value = true;
        };

        const closeTeamModal = () => {
            showTeamModal.value = false;
            editingTeam.value = null;
            teamForm.value = { name: '', description: '' };
            teamError.value = '';
        };

        const saveTeam = async () => {
            teamError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const url = editingTeam.value
                    ? `/api/admin/groups/${editingTeam.value.id}`
                    : '/api/admin/groups';
                const method = editingTeam.value ? 'PUT' : 'POST';

                const response = await fetch(url, {
                    method,
                    headers,
                    body: JSON.stringify(teamForm.value)
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.saveFailed'));
                }

                closeTeamModal();
                await loadGroups();
            } catch (error) {
                teamError.value = error.message;
            }
        };

        const confirmDeleteTeam = (group) => {
            teamToDelete.value = group;
            showDeleteTeamModal.value = true;
        };

        const deleteTeam = async () => {
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = {};
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/admin/groups/${teamToDelete.value.id}`, {
                    method: 'DELETE',
                    headers
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.deleteFailed'));
                }

                showDeleteTeamModal.value = false;
                teamToDelete.value = null;
                await loadGroups();
            } catch (error) {
                alertDialog(error.message);
            }
        };

        const openManageTeamModal = async (group) => {
            currentTeam.value = group;
            newMemberIdentifier.value = '';
            newMemberRole.value = 'member';
            teamMemberError.value = '';
            showManageTeamModal.value = true;
            await loadTeamMembers(group.id);
        };

        const closeManageTeamModal = () => {
            showManageTeamModal.value = false;
            currentTeam.value = null;
            teamMembers.value = [];
            newMemberIdentifier.value = '';
            newMemberRole.value = 'member';
            teamMemberError.value = '';
        };

        const loadTeamMembers = async (groupId) => {
            try {
                const response = await fetch(`/api/admin/groups/${groupId}`);
                if (!response.ok) throw new Error(t('groups.loadMembersFailed'));
                const data = await response.json();
                teamMembers.value = data.members || [];
            } catch (error) {
                console.error('Error loading group members:', error);
                teamMemberError.value = error.message;
            }
        };

        const addTeamMember = async () => {
            const identifier = newMemberIdentifier.value.trim();
            if (!identifier) return;

            teamMemberError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/admin/groups/${currentTeam.value.id}/members`, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({
                        identifier,
                        role: newMemberRole.value
                    })
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.addMemberFailed'));
                }

                newMemberIdentifier.value = '';
                newMemberRole.value = 'member';
                await loadTeamMembers(currentTeam.value.id);
                await loadGroups(); // Refresh to update member count
            } catch (error) {
                teamMemberError.value = error.message;
            }
        };

        const updateMemberRole = async (member) => {
            teamMemberError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/admin/groups/${currentTeam.value.id}/members/${member.user_id}`, {
                    method: 'PUT',
                    headers,
                    body: JSON.stringify({ role: member.role })
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.updateRoleFailed'));
                }
            } catch (error) {
                teamMemberError.value = error.message;
                await loadTeamMembers(currentTeam.value.id); // Reload to revert on error
            }
        };

        const removeTeamMember = async (member) => {
            if (!(await confirmDialog({ message: t('groups.removeMemberConfirm', { username: member.username }), confirmLabel: t('common.remove'), danger: true }))) return;

            teamMemberError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = {};
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/admin/groups/${currentTeam.value.id}/members/${member.user_id}`, {
                    method: 'DELETE',
                    headers
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.removeMemberFailed'));
                }

                await loadTeamMembers(currentTeam.value.id);
                await loadGroups(); // Refresh to update member count
            } catch (error) {
                teamMemberError.value = error.message;
            }
        };

        const syncTeamShares = () => {
            if (!currentTeam.value) return;
            showSyncSharesModal.value = true;
        };

        const confirmSyncShares = async () => {
            showSyncSharesModal.value = false;
            teamMemberError.value = '';

            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/groups/${currentTeam.value.id}/sync-shares`, {
                    method: 'POST',
                    headers
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.syncSharesFailed'));
                }

                const result = await response.json();
                syncResults.value = {
                    shares_created: result.shares_created,
                    recordings_processed: result.recordings_processed
                };
                showSyncResultsModal.value = true;
            } catch (error) {
                teamMemberError.value = error.message;
            }
        };

        // Group Tags Management
        const openManageTeamTagsModal = async (group) => {
            currentTeam.value = group;
            teamTagError.value = '';
            await loadTeamTags(group.id);
            showManageTeamTagsModal.value = true;
        };

        const closeManageTeamTagsModal = () => {
            showManageTeamTagsModal.value = false;
            currentTeam.value = null;
            teamTags.value = [];
            editingTeamTagId.value = null;
            newTeamTag.value = {
                name: '',
                color: '#3B82F6',
                custom_prompt: '',
                title_prompt: '',
                default_language: '',
                default_min_speakers: null,
                default_max_speakers: null,
                retention_days: null,
                protect_from_deletion: false,
                auto_share_on_apply: true,
                share_with_group_lead: true
            };
            teamTagError.value = '';
        };

        const loadTeamTags = async (groupId) => {
            try {
                const response = await fetch(`/api/groups/${groupId}/tags`);
                if (!response.ok) throw new Error(t('groups.loadTagsFailed'));
                const data = await response.json();
                teamTags.value = data.tags || [];
            } catch (error) {
                teamTagError.value = error.message;
            }
        };

        const editTeamTag = (tag) => {
            editingTeamTagId.value = tag.id;
            newTeamTag.value = {
                name: tag.name,
                color: tag.color,
                custom_prompt: tag.custom_prompt || '',
                title_prompt: tag.title_prompt || '',
                default_language: tag.default_language || '',
                default_min_speakers: tag.default_min_speakers,
                default_max_speakers: tag.default_max_speakers,
                retention_days: tag.retention_days,
                protect_from_deletion: tag.protect_from_deletion || false,
                auto_share_on_apply: tag.auto_share_on_apply !== undefined ? tag.auto_share_on_apply : true,
                share_with_group_lead: tag.share_with_group_lead !== undefined ? tag.share_with_group_lead : true
            };
            // Scroll to top of modal
            document.querySelector('.max-h-\\[90vh\\]')?.scrollTo({ top: 0, behavior: 'smooth' });
        };

        const cancelEditTeamTag = () => {
            editingTeamTagId.value = null;
            newTeamTag.value = {
                name: '',
                color: '#3B82F6',
                custom_prompt: '',
                title_prompt: '',
                default_language: '',
                default_min_speakers: null,
                default_max_speakers: null,
                retention_days: null,
                protect_from_deletion: false,
                auto_share_on_apply: true,
                share_with_group_lead: true
            };
            teamTagError.value = '';
        };

        const saveTeamTag = async () => {
            teamTagError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const payload = {
                    name: newTeamTag.value.name,
                    color: newTeamTag.value.color,
                    protect_from_deletion: newTeamTag.value.protect_from_deletion,
                    auto_share_on_apply: newTeamTag.value.auto_share_on_apply,
                    share_with_group_lead: newTeamTag.value.share_with_group_lead
                };

                // Add custom prompt if provided
                if (newTeamTag.value.custom_prompt && newTeamTag.value.custom_prompt.trim()) {
                    payload.custom_prompt = newTeamTag.value.custom_prompt.trim();
                }
                // Title instructions are always sent so clearing the field clears them (#400)
                payload.title_prompt = (newTeamTag.value.title_prompt || '').trim() || null;

                // Add language if selected
                if (newTeamTag.value.default_language) {
                    payload.default_language = newTeamTag.value.default_language;
                }

                // Add speaker settings if provided
                if (newTeamTag.value.default_min_speakers) {
                    payload.default_min_speakers = newTeamTag.value.default_min_speakers;
                }
                if (newTeamTag.value.default_max_speakers) {
                    payload.default_max_speakers = newTeamTag.value.default_max_speakers;
                }

                // Only include retention_days if it's set and > 0
                if (newTeamTag.value.retention_days && newTeamTag.value.retention_days > 0) {
                    payload.retention_days = newTeamTag.value.retention_days;
                }

                let response;
                if (editingTeamTagId.value) {
                    // Update existing tag
                    response = await fetch(`/api/tags/${editingTeamTagId.value}`, {
                        method: 'PUT',
                        headers,
                        body: JSON.stringify(payload)
                    });
                } else {
                    // Create new tag
                    response = await fetch(`/api/groups/${currentTeam.value.id}/tags`, {
                        method: 'POST',
                        headers,
                        body: JSON.stringify(payload)
                    });
                }

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || (editingTeamTagId.value ? t('groups.updateTagFailed') : t('groups.createTagFailed')));
                }

                // Reset form and reload
                editingTeamTagId.value = null;
                newTeamTag.value = {
                    name: '',
                    color: '#3B82F6',
                    custom_prompt: '',
                    title_prompt: '',
                    default_language: '',
                    default_min_speakers: null,
                    default_max_speakers: null,
                    retention_days: null,
                    protect_from_deletion: false,
                    auto_share_on_apply: true,
                    share_with_group_lead: true
                };
                await loadTeamTags(currentTeam.value.id);
            } catch (error) {
                teamTagError.value = error.message;
            }
        };

        const deleteTeamTag = async (tag) => {
            if (!(await confirmDialog({ message: t('groups.deleteTagConfirm', { name: tag.name }), confirmLabel: t('common.delete'), danger: true }))) return;

            teamTagError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = {};
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/tags/${tag.id}`, {
                    method: 'DELETE',
                    headers
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.deleteTagFailed'));
                }

                await loadTeamTags(currentTeam.value.id);
            } catch (error) {
                teamTagError.value = error.message;
            }
        };

        // Group Folders Management
        const openManageTeamFoldersModal = async (group) => {
            currentTeam.value = group;
            teamFolderError.value = '';
            await loadTeamFolders(group.id);
            showManageTeamFoldersModal.value = true;
        };

        const closeManageTeamFoldersModal = () => {
            showManageTeamFoldersModal.value = false;
            currentTeam.value = null;
            teamFolders.value = [];
            editingTeamFolderId.value = null;
            newTeamFolder.value = {
                name: '',
                color: '#10B981',
                custom_prompt: '',
                title_prompt: '',
                default_language: '',
                default_min_speakers: null,
                default_max_speakers: null,
                retention_days: null,
                protect_from_deletion: false,
                auto_share_on_apply: true,
                share_with_group_lead: true
            };
            teamFolderError.value = '';
        };

        const loadTeamFolders = async (groupId) => {
            try {
                const response = await fetch(`/api/groups/${groupId}/folders`);
                if (!response.ok) throw new Error(t('groups.loadFoldersFailed'));
                const data = await response.json();
                teamFolders.value = data.folders || [];
            } catch (error) {
                teamFolderError.value = error.message;
            }
        };

        const editTeamFolder = (folder) => {
            editingTeamFolderId.value = folder.id;
            newTeamFolder.value = {
                name: folder.name,
                color: folder.color || '#10B981',
                custom_prompt: folder.custom_prompt || '',
                title_prompt: folder.title_prompt || '',
                default_language: folder.default_language || '',
                default_min_speakers: folder.default_min_speakers,
                default_max_speakers: folder.default_max_speakers,
                protect_from_deletion: !!folder.protect_from_deletion || folder.retention_days === -1,
                auto_share_on_apply: folder.auto_share_on_apply !== undefined ? folder.auto_share_on_apply : true,
                share_with_group_lead: folder.share_with_group_lead !== undefined ? folder.share_with_group_lead : true
            };
            document.querySelector('.max-h-\\[90vh\\]')?.scrollTo({ top: 0, behavior: 'smooth' });
        };

        const cancelEditTeamFolder = () => {
            editingTeamFolderId.value = null;
            newTeamFolder.value = {
                name: '',
                color: '#10B981',
                custom_prompt: '',
                title_prompt: '',
                default_language: '',
                default_min_speakers: null,
                default_max_speakers: null,
                retention_days: null,
                protect_from_deletion: false,
                auto_share_on_apply: true,
                share_with_group_lead: true
            };
            teamFolderError.value = '';
        };

        const saveTeamFolder = async () => {
            teamFolderError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const payload = {
                    name: newTeamFolder.value.name,
                    color: newTeamFolder.value.color,
                    protect_from_deletion: newTeamFolder.value.protect_from_deletion,
                    auto_share_on_apply: newTeamFolder.value.auto_share_on_apply,
                    share_with_group_lead: newTeamFolder.value.share_with_group_lead
                };

                if (newTeamFolder.value.custom_prompt && newTeamFolder.value.custom_prompt.trim()) {
                    payload.custom_prompt = newTeamFolder.value.custom_prompt.trim();
                }

                // Title instructions are always sent so clearing the field clears them (#400)

                payload.title_prompt = (newTeamFolder.value.title_prompt || '').trim() || null;
                if (newTeamFolder.value.default_language) {
                    payload.default_language = newTeamFolder.value.default_language;
                }
                if (newTeamFolder.value.default_min_speakers) {
                    payload.default_min_speakers = newTeamFolder.value.default_min_speakers;
                }
                if (newTeamFolder.value.default_max_speakers) {
                    payload.default_max_speakers = newTeamFolder.value.default_max_speakers;
                }
                // A folder's retention period is stored but not applied
                // yet: the form sends protection only, so a stored
                // period stays as it is

                let response;
                if (editingTeamFolderId.value) {
                    response = await fetch(`/api/folders/${editingTeamFolderId.value}`, {
                        method: 'PUT',
                        headers,
                        body: JSON.stringify(payload)
                    });
                } else {
                    response = await fetch(`/api/groups/${currentTeam.value.id}/folders`, {
                        method: 'POST',
                        headers,
                        body: JSON.stringify(payload)
                    });
                }

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || (editingTeamFolderId.value ? t('groups.updateFolderFailed') : t('groups.createFolderFailed')));
                }

                editingTeamFolderId.value = null;
                newTeamFolder.value = {
                    name: '',
                    color: '#10B981',
                    custom_prompt: '',
                    title_prompt: '',
                    default_language: '',
                    default_min_speakers: null,
                    default_max_speakers: null,
                    retention_days: null,
                    protect_from_deletion: false,
                    auto_share_on_apply: true,
                    share_with_group_lead: true
                };
                await loadTeamFolders(currentTeam.value.id);
            } catch (error) {
                teamFolderError.value = error.message;
            }
        };

        const deleteTeamFolder = async (folder) => {
            if (!(await confirmDialog({ message: t('groups.deleteFolderConfirm', { name: folder.name }), confirmLabel: t('common.delete'), danger: true }))) return;

            teamFolderError.value = '';
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                const headers = {};
                if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                const response = await fetch(`/api/folders/${folder.id}`, {
                    method: 'DELETE',
                    headers
                });

                if (!response.ok) {
                    const error = await response.json();
                    throw new Error(error.error || t('groups.deleteFolderFailed'));
                }

                await loadTeamFolders(currentTeam.value.id);
            } catch (error) {
                teamFolderError.value = error.message;
            }
        };

        const loadFoldersEnabled = async () => {
            try {
                const response = await fetch('/api/config');
                if (response.ok) {
                    const config = await response.json();
                    foldersEnabled.value = config.enable_folders === true;
                }
            } catch (error) {
                console.warn('Error loading config:', error);
            }
        };

        // Localized number and units (#481)
        // Without i18n.js (not loaded yet) the page still shows a size.
        const formatFileSize = (bytes) => (window.i18n?.formatFileSize ? window.i18n.formatFileSize(bytes) : `${Number(bytes) || 0} bytes`);

        const toggleDarkMode = () => {
            isDarkMode.value = !isDarkMode.value;
            if (isDarkMode.value) {
                document.documentElement.classList.add('dark');
                localStorage.setItem('darkMode', 'true');
            } else {
                document.documentElement.classList.remove('dark');
                localStorage.setItem('darkMode', 'false');
            }
            if (window.speakrSaveTheme) window.speakrSaveTheme('darkMode');
        };

        const initializeDarkMode = () => {
            const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
            const savedMode = localStorage.getItem('darkMode');
            if (savedMode === 'true' || (savedMode === null && prefersDark)) {
                isDarkMode.value = true;
                document.documentElement.classList.add('dark');
            }
        };

        /**
         * Set up global click handler to close dropdowns when clicking outside
         * Provides elegant UX by closing menus when users click elsewhere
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
            });
        };

        onMounted(async () => {
            loadGroups();
            loadFoldersEnabled();
            initializeDarkMode();
            setupGlobalClickHandler();
        });

        return {
            // i18n - bind to i18n instance to maintain context
            t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
            // The interface locale for toLocale*String calls in the template (#480)
            uiLocale: () => window.i18n?.getIntlLocale?.(),

            // State
            isTeamAdminOnly,
            activeTab,
            parseInstant,
            groups,
            globalRetentionDays,
            isDarkMode,
            isUserMenuOpen,
            toggleDarkMode,
            showTeamModal,
            showManageTeamModal,
            showDeleteTeamModal,
            showSyncSharesModal,
            showSyncResultsModal,
            showManageTeamTagsModal,
            editingTeam,
            teamToDelete,
            currentTeam,
            teamForm,
            teamError,
            teamMembers,
            teamMemberError,
            newMemberIdentifier,
            newMemberRole,
            canCreateGroups,
            teamTags,
            editingTeamTagId,
            newTeamTag,
            teamTagError,
            syncResults,
            users,
            loadGroups,
            openCreateTeamModal,
            openEditTeamModal,
            closeTeamModal,
            saveTeam,
            confirmDeleteTeam,
            deleteTeam,
            openManageTeamModal,
            closeManageTeamModal,
            loadTeamMembers,
            addTeamMember,
            updateMemberRole,
            removeTeamMember,
            syncTeamShares,
            confirmSyncShares,
            openManageTeamTagsModal,
            closeManageTeamTagsModal,
            loadTeamTags,
            editTeamTag,
            cancelEditTeamTag,
            saveTeamTag,
            deleteTeamTag,

            // Folders
            foldersEnabled,
            showManageTeamFoldersModal,
            teamFolders,
            editingTeamFolderId,
            newTeamFolder,
            teamFolderError,
            openManageTeamFoldersModal,
            closeManageTeamFoldersModal,
            loadTeamFolders,
            editTeamFolder,
            cancelEditTeamFolder,
            saveTeamFolder,
            deleteTeamFolder
        }
    },
    delimiters: ['${', '}'] // Use different delimiters to avoid conflict with Flask's Jinja2
    }).mount('#app');

    // Hide loading overlay after Vue app is mounted
    if (window.AppLoader) {
        window.AppLoader.hide();
    }
}); // End of initializeI18n().then()

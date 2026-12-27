// The audit log tab of the admin page (templates/admin.html).
//
// The server filters and pages the events (GET /admin/audit-log); this
// module only asks for a page, shows it and exports it. The pure helpers
// at the top carry the rules of the tab (the filters as query parameters,
// the outcome classes) and are tested in audit-log.test.js;
// useAdminAuditLog binds them to the page with the Vue functions the page
// passes in, as useAdminJobs does for the Jobs tab. Every name it returns
// starts with "audit" so that it sits beside the other tabs in the
// page's setup().

export const emptyAuditFilters = () => ({ from: '', to: '', user: '', group: '', recording_id: '', outcome: '', actor_kind: '' });

export function buildAuditFilterParams(f) {
    const params = new URLSearchParams();
    const day = (value, add) => {
        const parts = String(value).split('-').map(Number);
        if (parts.length !== 3 || parts.some(isNaN)) return null;
        return new Date(parts[0], parts[1] - 1, parts[2] + add).toISOString();
    };
    const from = f.from ? day(f.from, 0) : null;
    const to = f.to ? day(f.to, 1) : null;
    if (from) params.set('from', from);
    if (to) params.set('to', to);
    if (f.user) params.set('user', f.user);
    if (f.group) params.set('group', f.group);
    if (f.recording_id !== '' && f.recording_id != null) params.set('recording_id', f.recording_id);
    if (f.outcome) params.set('outcome', f.outcome);
    if (f.actor_kind) params.set('actor_kind', f.actor_kind);
    return params;
}

export const auditOutcomeClass = (outcome) => ({
    success: 'bg-[var(--bg-success-light)] text-[var(--text-success-strong)]',
    denied: 'bg-[var(--bg-danger-light)] text-[var(--text-danger-strong)]',
    failed: 'bg-[var(--bg-warn-light)] text-[var(--text-warn-strong)]',
}[outcome] || 'bg-[var(--bg-pending-light)] text-[var(--text-pending-strong)]');

export function useAdminAuditLog(deps) {
    const { ref, computed, watch, t, activeTab } = deps;

    // --- Audit log tab -------------------------------------------------
    // One page of /admin/audit-log at a time, newest first. The
    // filters are applied on the server; "Older" and "Newer" page by
    // the id of the last and the first row shown.
    const auditGroups = ['auth', 'access', 'change', 'share', 'admin', 'incognito', 'audit'];
    const auditOutcomes = ['success', 'denied', 'failed'];
    const auditActorKinds = ['session', 'api_token', 'sso_token', 'public_link', 'system', 'anonymous'];
    const auditFilters = ref(emptyAuditFilters());
    const auditEvents = ref([]);
    const auditUsers = ref({});
    const auditHasOlder = ref(false);
    const auditHasNewer = ref(false);
    const auditOpenRow = ref(null);
    const auditNotice = ref(false);
    const auditEnabled = ref(true);
    const auditLoaded = ref(false);
    const auditError = ref(false);
    const auditRetentionDays = ref(365);
    const auditStoreIp = ref('full');
    const isLoadingAudit = ref(false);
    let auditFilterTimer = null;
    const clearPendingAuditLoad = () => { if (auditFilterTimer) clearTimeout(auditFilterTimer); };
    let auditRequest = 0;

    const auditHasFilters = computed(() => Object.values(auditFilters.value).some(v => v !== '' && v != null));

    // The filters as query parameters. A date is a day in the
    // browser's time zone, sent as its start and end in UTC.
    const auditFilterParams = () => buildAuditFilterParams(auditFilters.value);

    const auditExportUrl = (format) => {
        const params = auditFilterParams();
        params.set('format', format);
        return '/admin/audit-log/export?' + params.toString();
    };

    const loadAuditLog = async (direction) => {
        const params = auditFilterParams();
        const rows = auditEvents.value;
        if (direction === 'older' && rows.length) params.set('before_id', rows[rows.length - 1].id);
        if (direction === 'newer' && rows.length) params.set('after_id', rows[0].id);
        // "Refresh" reads the page on screen again: the newest page
        // as it is now, an older page from its first row downward.
        const anchored = direction === 'refresh' && rows.length > 0 && auditHasNewer.value;
        if (anchored) params.set('before_id', Number(rows[0].id) + 1);
        const request = ++auditRequest;
        isLoadingAudit.value = true;
        try {
            const response = await fetch('/admin/audit-log?' + params.toString());
            if (!response.ok) throw new Error('Failed to load the audit log');
            const data = await response.json();
            if (request !== auditRequest) return;
            // "Newer" from the newest page answers with no rows: keep the page.
            if (direction === 'newer' && (!data.events || !data.events.length)) {
                auditHasNewer.value = false;
                return;
            }
            // The rows of the page are gone (retention): the newest page.
            if (anchored && (!data.events || !data.events.length)) return loadAuditLog();
            const openRow = auditOpenRow.value;
            auditEvents.value = data.events || [];
            auditUsers.value = data.users || {};
            auditHasOlder.value = !!data.has_older;
            auditHasNewer.value = !!data.has_newer;
            auditNotice.value = !!data.notice;
            auditEnabled.value = data.enabled !== false;
            auditRetentionDays.value = data.retention_days;
            auditStoreIp.value = data.store_ip;
            // A refresh keeps the open row when it is still on the page.
            auditOpenRow.value = direction === 'refresh' && auditEvents.value.some(row => row.id === openRow) ? openRow : null;
            auditError.value = false;
            auditLoaded.value = true;
        } catch (error) {
            console.error('Error loading the audit log:', error);
            if (request === auditRequest) {
                auditEvents.value = [];
                auditError.value = true;
            }
        } finally {
            if (request === auditRequest) isLoadingAudit.value = false;
        }
    };

    watch(auditFilters, () => {
        if (activeTab.value !== 'audit') return;
        if (auditFilterTimer) clearTimeout(auditFilterTimer);
        auditFilterTimer = setTimeout(() => { loadAuditLog(); }, 300);
    }, { deep: true });

    const clearAuditFilters = () => { auditFilters.value = emptyAuditFilters(); };
    const toggleAuditRow = (id) => { auditOpenRow.value = auditOpenRow.value === id ? null : id; };
    const auditUserName = (id) => auditUsers.value[String(id)] || t('auditLog.deletedUser', { id });
    const auditActor = (row) => {
        if (row.actor_user_id != null) return auditUserName(row.actor_user_id);
        return t('auditLog.actors.' + row.actor_kind);
    };
    // An event in words, where there is a text for it (auditLog.names)
    const auditEventText = (row) => {
        const key = 'auditLog.names.' + row.event.replace(/\./g, '_');
        const reason = row.details && row.details.reason;
        const text = t(key, { reason: reason ? t('auditLog.reasons.' + reason) : '' });
        return text === key ? '' : text;
    };
    const auditDetailValue = (value) => {
        if (value === true) return t('common.yes');
        if (value === false) return t('common.no');
        return Array.isArray(value) ? value.join(', ') : String(value);
    };
    const auditNoticeText = computed(() => {
        const days = auditRetentionDays.value;
        const kept = days > 0 ? t('auditLog.noticeDays', { days }) : t('auditLog.noticeNoLimit');
        const address = auditStoreIp.value === 'off' ? t('auditLog.noticeNoAddress') : t('auditLog.noticeAddress');
        return [t('auditLog.notice'), address, kept, t('auditLog.noticeSettings')].join(' ');
    });

    // The notice is shown once per installation: dismissing it saves a setting.
    const dismissAuditNotice = async () => {
        auditNotice.value = false;
        try {
            const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
            const headers = { 'Content-Type': 'application/json' };
            if (csrfToken) headers['X-CSRFToken'] = csrfToken;
            await fetch('/admin/settings', {
                method: 'POST',
                headers,
                body: JSON.stringify({ key: 'audit_log_notice_dismissed', value: 'true', setting_type: 'boolean' })
            });
        } catch (error) {
            console.error('Error dismissing the audit log notice:', error);
        }
    };

    return {
        auditGroups, auditOutcomes, auditActorKinds, auditFilters, auditEvents,
        auditHasOlder, auditHasNewer, auditOpenRow, auditNotice, auditNoticeText,
        auditEnabled, auditLoaded, auditError, isLoadingAudit, auditHasFilters,
        auditExportUrl, loadAuditLog, clearAuditFilters, toggleAuditRow, auditUserName,
        auditActor, auditEventText, auditOutcomeClass, auditDetailValue, dismissAuditNotice,
        clearPendingAuditLoad,
    };
}

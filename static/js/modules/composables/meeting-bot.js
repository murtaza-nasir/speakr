/**
 * The meeting bot on the main page (#796):
 * the "Record a meeting" tab of the New recording dialog and the meeting
 * cards of the queue panel.
 *
 *   GET  /api/meeting-bots/config   once at start; the tab and the cards
 *                                   exist only when `enabled` is true
 *   POST /api/meeting-bots/detect   the platform of the typed link, after a
 *                                   pause in typing
 *   POST /api/meeting-bots          start a bot
 *   GET  /api/meeting-bots          once at start, then every 5 s while a
 *                                   bot is active and the tab is in front
 *   POST /api/meeting-bots/<id>/leave
 *
 * The rules (names, states, polling, which cards show) are in
 * utils/meeting-bot.js.
 */

import {
    DETECT_DELAY_MS, NAME_MAX_LENGTH, POLL_MS, canLeave, cardsToShow, errorKey, failureKey, isActive,
    nameProblem, nameProblemKey, newlyEnded, noticeSupported, platformIcon, platformKey, platformLabel,
    platformList, recordingSince, shouldPoll, stateKey, stateTone,
} from '../utils/meeting-bot.js';

const DISMISSED_KEY = 'speakr.meetingBotDismissed';

export function useMeetingBot({
    t, tc, showToast, csrfToken, currentUserName, selectedTagIds, selectedFolderId, uploadDialogTab,
    closeUploadView, parseServerInstant, openRecording = async () => {}, onRecordingCreated = () => {},
    revealQueue = () => {},
}) {
    const { ref, reactive, computed, watch } = Vue;

    const config = ref(null);
    const enabled = computed(() => !!(config.value && config.value.enabled));
    const bots = ref([]);
    const leavingIds = ref(new Set());
    // Bots seen active in this page stay on the panel after they end, until removed.
    const seen = new Set();
    const readDismissed = () => {
        try {
            const list = JSON.parse(sessionStorage.getItem(DISMISSED_KEY) || '[]');
            return new Set(Array.isArray(list) ? list : []);
        } catch (_) { return new Set(); }
    };
    const dismissed = ref(readDismissed());
    const now = ref(Date.now());

    const headers = () => ({ 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken.value });
    const readJson = async (response) => {
        try { return await response.json(); } catch (_) { return {}; }
    };
    const refusal = (data) => {
        const key = errorKey(data && data.code);
        return key ? t(key) : ((data && data.error) || t('meetingBot.errors.generic'));
    };

    // ---- the form ----------------------------------------------------------

    const form = reactive({
        url: '',
        platform: null,
        detecting: false,
        detectError: '',
        botName: '',
        notice: true,
        title: '',
        submitting: false,
        attempted: false,
        nameEdited: false,
        error: '',
    });

    const resetName = () => {
        if (!form.nameEdited) form.botName = (config.value && config.value.default_name) || '';
    };
    const resetNotice = () => {
        const fallback = config.value && typeof config.value.notice_default === 'boolean'
            ? config.value.notice_default : true;
        form.notice = fallback;
    };

    let detectTimer = null;
    let detectSeq = 0;
    const detectPlatform = async () => {
        const url = form.url.trim();
        const seq = ++detectSeq;
        if (!url) {
            form.platform = null;
            form.detectError = '';
            form.detecting = false;
            return;
        }
        form.detecting = true;
        try {
            const response = await fetch('/api/meeting-bots/detect', {
                method: 'POST', headers: headers(), body: JSON.stringify({ url }),
            });
            const data = await readJson(response);
            if (seq !== detectSeq) return;
            if (response.ok && data.platform) {
                form.platform = data.platform;
                form.detectError = '';
            } else {
                form.platform = null;
                form.detectError = refusal(data);
            }
        } catch (_) {
            if (seq !== detectSeq) return;
            form.platform = null;
            form.detectError = t('meetingBot.errors.network');
        } finally {
            if (seq === detectSeq) form.detecting = false;
        }
    };
    const onUrlInput = () => {
        form.error = '';
        form.platform = null;
        form.detectError = '';
        clearTimeout(detectTimer);
        if (!form.url.trim()) {
            detectSeq++;
            form.detecting = false;
            return;
        }
        form.detecting = true;
        detectTimer = setTimeout(detectPlatform, DETECT_DELAY_MS);
    };
    // A pasted link is looked up at once
    const onUrlPaste = () => {
        clearTimeout(detectTimer);
        detectTimer = setTimeout(detectPlatform, 0);
    };
    const onNameInput = () => {
        form.nameEdited = true;
        form.error = '';
    };

    const nameProblemCode = computed(() => nameProblem(form.botName, form.platform));
    const nameMessage = computed(() => {
        const key = nameProblemKey(nameProblemCode.value);
        if (!key) return '';
        // An empty name is said at once; the other rules once the name was edited or sent
        if (!(form.nameEdited || form.attempted) && nameProblemCode.value !== 'empty') return '';
        return t(key, { max: NAME_MAX_LENGTH });
    });
    const noticeShown = computed(() => noticeSupported(config.value, form.platform));
    const platformName = computed(() => platformLabel(form.platform));
    const platformClass = computed(() => platformIcon(form.platform));
    const supportedPlatforms = computed(() => platformList(config.value && config.value.platforms).join(', '));
    const noticePreview = computed(() => t('meetingBot.noticePreview', { name: currentUserName.value || '' }));
    const canStart = computed(() => enabled.value && !!form.platform && !form.detecting && !form.submitting
        && !nameProblemCode.value);

    const start = async () => {
        form.attempted = true;
        form.error = '';
        if (form.detecting || !form.platform) {
            if (!form.url.trim()) form.detectError = t('meetingBot.urlRequired');
            return;
        }
        if (nameProblemCode.value) return;
        form.submitting = true;
        try {
            const body = {
                url: form.url.trim(),
                bot_name: form.botName.trim(),
                notice: noticeShown.value ? !!form.notice : false,
                title: form.title.trim(),
                tag_ids: Array.isArray(selectedTagIds.value) ? [...selectedTagIds.value] : [],
                folder_id: selectedFolderId.value == null || selectedFolderId.value === '' ? null : selectedFolderId.value,
            };
            const response = await fetch('/api/meeting-bots', {
                method: 'POST', headers: headers(), body: JSON.stringify(body),
            });
            const data = await readJson(response);
            if (!response.ok || !data.bot) {
                form.error = refusal(data);
                return;
            }
            seen.add(data.bot.id);
            bots.value = [data.bot, ...bots.value.filter(b => b.id !== data.bot.id)];
            form.url = '';
            form.platform = null;
            form.title = '';
            form.attempted = false;
            closeUploadView();
            showToast(t('meetingBot.started'), 'fa-robot', undefined, 'success');
            revealQueue();
            schedulePoll();
        } catch (_) {
            form.error = t('meetingBot.errors.network');
        } finally {
            form.submitting = false;
        }
    };

    // ---- the list and the cards ------------------------------------------

    let pollTimer = null;
    let loading = false;

    const applyList = (list) => {
        const previous = bots.value;
        for (const b of list) if (isActive(b)) seen.add(b.id);
        bots.value = list;
        const ended = newlyEnded(previous, list);
        if (ended.some(b => b.recording_id)) onRecordingCreated();
        for (const b of ended) {
            if (b.state === 'done' && b.recording_id) {
                showToast(t('meetingBot.doneToast', { title: b.title || platformLabel(b.platform) }), 'fa-check-circle', undefined, 'success');
            } else if (b.state === 'failed') {
                showToast(t('meetingBot.failedToast', { title: b.title || platformLabel(b.platform) }), 'fa-exclamation-circle', undefined, 'error');
            }
        }
    };

    const loadBots = async () => {
        if (!enabled.value || loading) return;
        loading = true;
        try {
            const response = await fetch('/api/meeting-bots', { headers: { Accept: 'application/json' } });
            if (!response.ok) return;
            const data = await readJson(response);
            if (Array.isArray(data.bots)) applyList(data.bots);
        } catch (_) {
            /* the next poll tries again */
        } finally {
            loading = false;
            now.value = Date.now();
            schedulePoll();
        }
    };

    function schedulePoll() {
        clearTimeout(pollTimer);
        pollTimer = null;
        const visible = typeof document === 'undefined' || document.visibilityState !== 'hidden';
        if (!shouldPoll({ enabled: enabled.value, visible, bots: bots.value })) return;
        pollTimer = setTimeout(loadBots, POLL_MS);
    }

    // Paused while the tab is hidden; a tab back in front asks at once.
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            clearTimeout(pollTimer);
            pollTimer = null;
        } else if (enabled.value && bots.value.some(isActive)) {
            loadBots();
        }
    });

    const cards = computed(() => cardsToShow(bots.value, {
        nowMs: now.value, seen, dismissed: dismissed.value, parseInstant: parseServerInstant,
    }).map((b) => {
        const ended = !isActive(b);
        const platform = platformLabel(b.platform);
        return {
            ...b,
            view: {
                title: b.title || t('meetingBot.untitled', { platform }),
                platform,
                icon: platformIcon(b.platform),
                tone: stateTone(b.state),
                stateLabel: t(stateKey(b.state)),
                since: recordingSince(b, parseServerInstant),
                reason: b.state === 'failed' ? t(failureKey(b.failure_reason)) : '',
                canLeave: canLeave(b),
                leaving: leavingIds.value.has(b.id),
                canOpen: b.state === 'done' && !!b.recording_id,
                ended,
            },
        };
    }));
    // A bot in a meeting has its card in the group "Meetings"; an ended bot is
    // a row of the queue (Recently finished or Failed, app.modular.js).
    const liveCards = computed(() => cards.value.filter(card => !card.view.ended));
    const endedCards = computed(() => cards.value.filter(card => card.view.ended));
    const activeCount = computed(() => bots.value.filter(isActive).length);
    const queuePart = computed(() => (activeCount.value
        ? { key: 'meetings', count: activeCount.value, tone: 'plain',
            text: tc('meetingBot.queueCount', activeCount.value, { count: activeCount.value }) }
        : null));

    const leave = async (card) => {
        if (!card || !canLeave(card) || leavingIds.value.has(card.id)) return;
        const agreed = await window.confirmDialog({
            title: t('meetingBot.leaveConfirm.title'),
            message: t('meetingBot.leaveConfirm.message', { title: card.view ? card.view.title : card.title }),
            confirmLabel: t('meetingBot.leave'),
            cancelLabel: t('meetingBot.leaveConfirm.stay'),
            danger: true,
        });
        if (!agreed) return;
        leavingIds.value = new Set([...leavingIds.value, card.id]);
        try {
            const response = await fetch(`/api/meeting-bots/${card.id}/leave`, { method: 'POST', headers: headers() });
            const data = await readJson(response);
            if (!response.ok || !data.bot) {
                showToast(refusal(data), 'fa-exclamation-circle', undefined, 'error');
                return;
            }
            bots.value = bots.value.map(b => (b.id === data.bot.id ? data.bot : b));
            schedulePoll();
        } catch (_) {
            showToast(t('meetingBot.errors.network'), 'fa-exclamation-circle', undefined, 'error');
        } finally {
            const next = new Set(leavingIds.value);
            next.delete(card.id);
            leavingIds.value = next;
        }
    };

    const dismissIds = (ids) => {
        const next = new Set(dismissed.value);
        for (const id of ids) next.add(id);
        if (next.size === dismissed.value.size) return;
        dismissed.value = next;
        try { sessionStorage.setItem(DISMISSED_KEY, JSON.stringify([...next])); } catch (_) { /* no storage */ }
    };

    const dismiss = (card) => {
        if (!card || isActive(card)) return;
        dismissIds([card.id]);
    };

    // The ended bots that match, as Clear finished and Clear failed remove them
    const dismissWhere = (match) => {
        dismissIds(bots.value.filter(bot => !isActive(bot) && match(bot)).map(bot => bot.id));
    };

    const open = async (card) => {
        if (!card || !card.recording_id) return;
        await openRecording(card.recording_id);
    };

    // ---- start -------------------------------------------------------------

    const loadConfig = async () => {
        try {
            const response = await fetch('/api/meeting-bots/config', { headers: { Accept: 'application/json' } });
            config.value = response.ok ? await readJson(response) : { enabled: false };
        } catch (_) {
            config.value = { enabled: false };
        }
        resetName();
        resetNotice();
        if (enabled.value) await loadBots();
        else if (uploadDialogTab.value === 'meeting') uploadDialogTab.value = 'upload';
    };

    // The platform decides whether the notice is offered; another platform starts from the default.
    let lastPlatform = null;
    watch(() => platformKey(form.platform), (key) => {
        if (key && key !== lastPlatform) resetNotice();
        if (key) lastPlatform = key;
    });

    return {
        meetingBotConfig: config,
        meetingBotEnabled: enabled,
        meetingForm: form,
        meetingNameMessage: nameMessage,
        meetingNoticeShown: noticeShown,
        meetingNoticePreview: noticePreview,
        meetingPlatformName: platformName,
        meetingPlatformIcon: platformClass,
        meetingSupportedPlatforms: supportedPlatforms,
        meetingNameMaxLength: NAME_MAX_LENGTH,
        canStartMeeting: canStart,
        meetingCards: cards,
        liveMeetingCards: liveCards,
        endedMeetingCards: endedCards,
        activeMeetingCount: activeCount,
        meetingQueuePart: queuePart,
        loadMeetingBotConfig: loadConfig,
        loadMeetingBots: loadBots,
        onMeetingUrlInput: onUrlInput,
        onMeetingUrlPaste: onUrlPaste,
        onMeetingNameInput: onNameInput,
        startMeetingBot: start,
        leaveMeetingBot: leave,
        dismissMeetingCard: dismiss,
        dismissMeetingCardsWhere: dismissWhere,
        openMeetingRecording: open,
    };
}

/**
 * The meeting bot on the main page (#796):
 * the "Record a meeting" tab of the New recording dialog and the meeting
 * cards of the queue panel.
 *
 *   GET  /api/meeting-bots/config   once at start; the tab and the cards
 *                                   exist only when `enabled` is true
 *   POST /api/meeting-bots/detect   the platform of the typed link, after a
 *                                   pause in typing
 *   POST /api/meeting-bots          start a bot; when one is in the meeting
 *                                   already, the form offers to join the
 *                                   request (409 bot_in_meeting) or to ask for
 *                                   the recording (409 bot_ask_first), both
 *                                   with join: true; a user who waits or was
 *                                   not accepted is offered a separate bot
 *                                   (separate: true)
 *   GET  /api/meeting-bots          once at start, then every 5 s while a
 *                                   bot is active and the tab is in front,
 *                                   and every minute while a request may come
 *                                   or be answered
 *   POST /api/meeting-bots/<id>/leave   for this user; the bot stays while
 *                                   others who asked for it need it; a user
 *                                   who asked for the recording withdraws
 *   POST /api/meeting-bots/<id>/answer  the answer to a user who asked
 *   PUT  /api/meeting-bots/<id>/notes   the notes of the meeting view, saved
 *                                   after a pause in typing; they become
 *                                   the notes of the recording
 *
 * The meeting view (templates/components/meeting-view.html) shows one bot:
 * its state, the time since the recording started, a notes field and Leave
 * meeting. It opens when a bot is started and from a live card of the queue.
 * The audio is captured by the meeting-bot service, so the view has no level
 * meter: a recording bot shows a pulsing dot.
 *
 * The rules (names, states, polling, which cards show) are in
 * utils/meeting-bot.js.
 */

import {
    DETECT_DELAY_MS, NAME_MAX_LENGTH, canLeave, cardsToShow, elapsedSeconds, errorKey, failureKey, formatElapsed, isActive,
    isRequest, nameProblem, nameProblemKey, newlyEnded, noticeSupported, openQuestions, platformIcon, platformKey,
    platformLabel, platformList, pollDelay, recordingSince, offerFor, stateKey, stateTone,
} from '../utils/meeting-bot.js';

const DISMISSED_KEY = 'speakr.meetingBotDismissed';

export function useMeetingBot({
    t, tc, showToast, csrfToken, currentUserName, selectedTagIds, selectedFolderId, uploadDialogTab,
    closeUploadView, openUploadView = async () => {}, parseServerInstant, openRecording = async () => {}, onRecordingCreated = () => {},
    showMeetingView = () => {}, hideMeetingView = () => {},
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
        // A bot is in this meeting already: Start becomes Join the request
        // ('join'), Ask for the recording ('ask') or Send a separate bot
        // ('separate'); offerCode is the refusal that led there
        joinOffered: '',
        offerCode: '',
        // The dialog was opened by Send a separate bot: also for a new link
        separate: false,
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
        form.joinOffered = form.separate ? 'separate' : '';
        form.offerCode = '';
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

    // The links typed in this page, by bot: the server does not give them out
    const links = new Map();
    const resetOffer = () => {
        form.joinOffered = '';
        form.offerCode = '';
        form.separate = false;
    };

    // Open the form for a bot of one's own in a meeting that has a bot already
    const openSeparate = async (card) => {
        if (!card || !card.can_send_separate) return;
        form.url = links.get(card.id) || '';
        form.title = card.title || '';
        form.error = '';
        form.separate = true;
        form.joinOffered = 'separate';
        form.offerCode = '';
        uploadDialogTab.value = 'meeting';
        await openUploadView();
        detectPlatform();
    };

    const start = async () => {
        form.attempted = true;
        form.error = '';
        const separate = form.joinOffered === 'separate';
        const join = !!form.joinOffered && !separate;
        if (form.detecting || !form.platform) {
            if (!form.url.trim()) form.detectError = t('meetingBot.urlRequired');
            return;
        }
        // The name does not matter for a bot that is in the meeting already
        if (nameProblemCode.value && !join) return;
        form.submitting = true;
        try {
            const body = {
                url: form.url.trim(),
                bot_name: form.botName.trim(),
                notice: noticeShown.value ? !!form.notice : false,
                title: form.title.trim(),
                tag_ids: Array.isArray(selectedTagIds.value) ? [...selectedTagIds.value] : [],
                folder_id: selectedFolderId.value == null || selectedFolderId.value === '' ? null : selectedFolderId.value,
                ...(join ? { join: true } : {}),
                ...(separate ? { separate: true } : {}),
            };
            const response = await fetch('/api/meeting-bots', {
                method: 'POST', headers: headers(), body: JSON.stringify(body),
            });
            const data = await readJson(response);
            if (!response.ok || !data.bot) {
                const offered = offerFor(data.code);
                // A refused separate bot can be tried again
                form.joinOffered = offered || (separate ? 'separate' : '');
                form.offerCode = offered ? data.code : '';
                if (!offered) form.error = refusal(data);
                return;
            }
            // For Send a separate bot; the link stays in this page
            links.set(data.bot.id, body.url);
            resetOffer();
            seen.add(data.bot.id);
            bots.value = [data.bot, ...bots.value.filter(b => b.id !== data.bot.id)];
            form.url = '';
            form.platform = null;
            form.title = '';
            form.attempted = false;
            closeUploadView();
            showToast(t(isRequest(data.bot) ? 'meetingBot.asked' : (data.joined ? 'meetingBot.joined' : 'meetingBot.started')), 'fa-robot', undefined, 'success');
            openView(data.bot);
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
    // The questions of the first list are on the panel; a later one is announced
    let knownQuestions = null;

    const announceQuestions = (list) => {
        const questions = openQuestions(list);
        if (knownQuestions) {
            for (const question of questions) {
                if (!knownQuestions.has(question.request_id)) showToast(t('meetingBot.question.text', { name: question.name }), 'fa-user-plus', undefined, 'info');
            }
        }
        knownQuestions = new Set(questions.map(question => question.request_id));
    };

    // The answer to a request of this user, when it came since the last list
    const announceAnswers = (previous, list) => {
        for (const b of list) {
            if (!previous.some(old => old.id === b.id && old.state === 'asked') || b.state === 'asked') continue;
            const platform = platformLabel(b.platform);
            if (b.state === 'declined') showToast(t('notifications.meetingBotDeclined', { platform }), 'fa-circle-xmark', undefined, 'info');
            else if (!isRequest(b)) {
                showToast(t('notifications.meetingBotAccepted', { platform }), 'fa-check-circle', undefined, 'success');
                if (b.recording_id) onRecordingCreated();
            }
        }
    };

    const applyList = (list) => {
        const previous = bots.value;
        for (const b of list) if (isActive(b) || b.state === 'asked') seen.add(b.id);
        bots.value = list;
        announceQuestions(list);
        announceAnswers(previous, list);
        const ended = newlyEnded(previous, list);
        if (ended.some(b => b.recording_id)) onRecordingCreated();
        for (const b of ended) {
            if (b.state === 'done' && b.recording_id) {
                showToast(t(b.shared ? 'meetingBot.sharedToast' : 'meetingBot.doneToast', { title: b.title || platformLabel(b.platform) }), 'fa-check-circle', undefined, 'success');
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
        const delay = pollDelay({ enabled: enabled.value, visible, bots: bots.value });
        if (delay !== null) pollTimer = setTimeout(loadBots, delay);
    }

    // Paused while the tab is hidden; a tab back in front asks at once.
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            clearTimeout(pollTimer);
            pollTimer = null;
        } else if (pollDelay({ enabled: enabled.value, visible: true, bots: bots.value }) !== null) {
            loadBots();
        }
    });

    const toCard = (b) => {
        const ended = !isActive(b) && b.state !== 'asked';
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
                canWithdraw: b.state === 'asked',
                request: isRequest(b),
                leaving: leavingIds.value.has(b.id),
                released: !ended && !!b.released,
                canOpen: b.state === 'done' && !!b.recording_id,
                ended,
            },
        };
    };
    const cards = computed(() => cardsToShow(bots.value, {
        nowMs: now.value, seen, dismissed: dismissed.value, parseInstant: parseServerInstant,
    }).map(toCard));
    // A bot in a meeting has its card in the group "Meetings"; an ended bot is
    // a row of the queue (Recently finished or Failed, app.modular.js). A
    // request of this user stays in the group, also once it was declined.
    const liveCards = computed(() => cards.value.filter(card => !card.view.ended || card.view.request));
    const endedCards = computed(() => cards.value.filter(card => card.view.ended && !card.view.request));
    const questions = computed(() => openQuestions(bots.value).map(question => ({ ...question, card: toCard(question.bot) })));
    const activeCount = computed(() => bots.value.filter(isActive).length);
    const queuePart = computed(() => (activeCount.value
        ? { key: 'meetings', count: activeCount.value, tone: 'plain',
            text: tc('meetingBot.queueCount', activeCount.value, { count: activeCount.value }) }
        : null));

    // The words of the queue button for them: the questions to answer, else
    // the state of a request of this user
    const requestPart = computed(() => {
        const count = questions.value.length;
        if (count) return { key: 'requests', count, tone: 'plain', text: t('meetingBot.question.count', { count }) };
        const own = liveCards.value.find(card => card.view.request);
        return own ? { key: 'requests', count: 1, tone: 'plain', text: own.view.stateLabel } : null;
    });

    const withBusy = async (id, call) => {
        leavingIds.value = new Set([...leavingIds.value, id]);
        try {
            await call();
        } catch (_) {
            showToast(t('meetingBot.errors.network'), 'fa-exclamation-circle', undefined, 'error');
        } finally {
            const next = new Set(leavingIds.value);
            next.delete(id);
            leavingIds.value = next;
        }
    };

    // Take back the request for the recording
    const withdraw = async (card) => {
        if (!card || card.state !== 'asked' || leavingIds.value.has(card.id)) return;
        await withBusy(card.id, async () => {
            const response = await fetch(`/api/meeting-bots/${card.id}/leave`, { method: 'POST', headers: headers() });
            const data = await readJson(response);
            if (!response.ok) {
                showToast(refusal(data), 'fa-exclamation-circle', undefined, 'error');
                return;
            }
            if (data.bot) {
                // Answered meanwhile
                applyList(bots.value.map(b => (b.id === data.bot.id ? data.bot : b)));
            } else {
                if (viewId.value === card.id) closeView();
                bots.value = bots.value.filter(b => b.id !== card.id);
            }
            schedulePoll();
        });
    };

    // The answer to a user who asked for the recording
    const answeringIds = ref(new Set());
    const answer = async (bot, person, accept) => {
        const id = person.request_id;
        if (answeringIds.value.has(id)) return;
        answeringIds.value = new Set([...answeringIds.value, id]);
        try {
            const response = await fetch(`/api/meeting-bots/${bot.id}/answer`, {
                method: 'POST', headers: headers(), body: JSON.stringify({ request_id: id, accept }),
            });
            const data = await readJson(response);
            if (!response.ok || !data.bot) {
                showToast(refusal(data), 'fa-exclamation-circle', undefined, 'error');
                await loadBots();
                return;
            }
            bots.value = bots.value.map(b => (b.id === data.bot.id ? data.bot : b));
            showToast(t(accept ? 'meetingBot.question.accepted' : 'meetingBot.question.declined', { name: person.name }),
                accept ? 'fa-check-circle' : 'fa-circle-info', undefined, accept ? 'success' : 'info');
            schedulePoll();
        } catch (_) {
            showToast(t('meetingBot.errors.network'), 'fa-exclamation-circle', undefined, 'error');
        } finally {
            const next = new Set(answeringIds.value);
            next.delete(id);
            answeringIds.value = next;
        }
    };

    const leave = async (card) => {
        if (!card || !canLeave(card) || leavingIds.value.has(card.id)) return;
        const agreed = await window.confirmDialog({
            title: t('meetingBot.leaveConfirm.title'),
            message: t(card.held_by_others ? 'meetingBot.leaveConfirm.messageShared' : 'meetingBot.leaveConfirm.message', { title: card.view ? card.view.title : card.title }),
            confirmLabel: t('meetingBot.leave'),
            cancelLabel: t('meetingBot.leaveConfirm.stay'),
            danger: true,
        });
        if (!agreed) return;
        await withBusy(card.id, async () => {
            const response = await fetch(`/api/meeting-bots/${card.id}/leave`, { method: 'POST', headers: headers() });
            const data = await readJson(response);
            if (!response.ok || !data.bot) {
                showToast(refusal(data), 'fa-exclamation-circle', undefined, 'error');
                return;
            }
            bots.value = bots.value.map(b => (b.id === data.bot.id ? data.bot : b));
            schedulePoll();
        });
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

    // ---- the meeting view ------------------------------------------------------

    const NOTES_SAVE_DELAY_MS = 1000;
    const viewId = ref(null);
    const notes = ref('');
    // saved, saving, error, or closed (the recording holds the notes)
    const notesState = ref('saved');
    const clock = ref(Date.now());
    let clockTimer = null;
    let notesTimer = null;
    let savedNotes = '';

    const viewCard = computed(() => {
        const bot = viewId.value == null ? null : bots.value.find(b => b.id === viewId.value);
        return bot ? toCard(bot) : null;
    });
    const viewElapsed = computed(() => {
        const card = viewCard.value;
        if (!card || card.state !== 'recording') return '';
        const seconds = elapsedSeconds(card, clock.value, parseServerInstant);
        return seconds === null ? '' : formatElapsed(seconds);
    });
    // The line under the state, in words
    const viewHint = computed(() => {
        const card = viewCard.value;
        if (!card) return '';
        if (card.view.released && card.state !== 'processing') return t('meetingBot.view.releasedHint');
        switch (card.state) {
        case 'asked': return t('meetingBot.view.askedHint');
        case 'declined': return t('meetingBot.view.declinedHint');
        case 'unanswered': return t('meetingBot.view.unansweredHint');
        case 'joining': return t('meetingBot.view.joiningHint');
        case 'waiting_room': return t('meetingBot.view.waitingHint', { name: card.bot_name });
        case 'leaving': return t('meetingBot.view.leavingHint');
        case 'processing': return t('meetingBot.view.processingHint');
        case 'done': return t(card.shared ? 'meetingBot.view.sharedHint' : 'meetingBot.view.doneHint');
        case 'failed': return card.view.reason;
        default: return '';
        }
    });
    // The notes can change until the recording holds them
    const notesClosed = computed(() => notesState.value === 'closed'
        || (!!viewCard.value && viewCard.value.state === 'done'));

    const storeMeetingNotes = async () => {
        clearTimeout(notesTimer);
        notesTimer = null;
        const id = viewId.value;
        const text = notes.value;
        if (id == null || text === savedNotes || notesClosed.value || (viewCard.value && viewCard.value.view.request)) return;
        notesState.value = 'saving';
        try {
            const response = await fetch(`/api/meeting-bots/${id}/notes`, {
                method: 'PUT', headers: headers(), body: JSON.stringify({ notes: text }),
            });
            const data = await readJson(response);
            if (response.ok && data.bot) {
                savedNotes = text;
                bots.value = bots.value.map(b => (b.id === data.bot.id ? data.bot : b));
                if (viewId.value === id) notesState.value = notes.value === text ? 'saved' : 'saving';
            } else if (data && data.code === 'meeting_notes_closed') {
                notesState.value = 'closed';
            } else {
                notesState.value = 'error';
            }
        } catch (_) {
            notesState.value = 'error';
        }
    };

    watch(notes, (text) => {
        if (viewId.value == null || text === savedNotes || notesClosed.value) return;
        notesState.value = 'saving';
        clearTimeout(notesTimer);
        notesTimer = setTimeout(storeMeetingNotes, NOTES_SAVE_DELAY_MS);
    });

    const openView = (bot) => {
        if (!bot) return;
        if (viewId.value != null && viewId.value !== bot.id) storeMeetingNotes();
        const current = bots.value.find(b => b.id === bot.id) || bot;
        viewId.value = bot.id;
        savedNotes = current.notes || '';
        notes.value = savedNotes;
        notesState.value = 'saved';
        clock.value = Date.now();
        clearInterval(clockTimer);
        clockTimer = setInterval(() => { clock.value = Date.now(); }, 1000);
        showMeetingView();
    };

    // Called when the page leaves the view (another view, a recording opened)
    const viewClosed = () => {
        if (viewId.value == null) return;
        storeMeetingNotes();
        clearInterval(clockTimer);
        clockTimer = null;
        viewId.value = null;
    };

    const closeView = () => {
        viewClosed();
        hideMeetingView();
    };

    const openViewRecording = async () => {
        const card = viewCard.value;
        if (!card || !card.recording_id) return;
        viewClosed();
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
        meetingRequestPart: requestPart,
        loadMeetingBotConfig: loadConfig,
        loadMeetingBots: loadBots,
        onMeetingUrlInput: onUrlInput,
        onMeetingUrlPaste: onUrlPaste,
        onMeetingNameInput: onNameInput,
        startMeetingBot: start,
        leaveMeetingBot: leave,
        withdrawMeetingRequest: withdraw,
        openSeparateMeetingBot: openSeparate,
        resetMeetingOffer: resetOffer,
        meetingQuestions: questions,
        answeringMeetingRequests: answeringIds,
        answerMeetingRequest: answer,
        dismissMeetingCard: dismiss,
        meetingViewCard: viewCard,
        meetingViewElapsed: viewElapsed,
        meetingViewHint: viewHint,
        meetingNotes: notes,
        meetingNotesState: notesState,
        meetingNotesClosed: notesClosed,
        openMeetingView: openView,
        closeMeetingView: closeView,
        meetingViewClosed: viewClosed,
        openMeetingViewRecording: openViewRecording,
        dismissMeetingCardsWhere: dismissWhere,
        openMeetingRecording: open,
    };
}

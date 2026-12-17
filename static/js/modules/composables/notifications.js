/**
 * In-app notifications: the badge, the list, and clearing them.
 *
 * Polled rather than pushed. The count endpoint is a single indexed COUNT and
 * the interval is slow, which is the right trade for notices that describe
 * conditions lasting minutes or hours. A socket would cost a connection per
 * open tab to deliver something nobody is waiting on.
 */

import { readJsonResponse } from '../utils/response.js';

// Slow on purpose. These are not chat messages.
const POLL_INTERVAL_MS = 60000;

export function useNotifications(state, utils) {
    const { ref } = Vue;
    const t = (key, params) => (utils && utils.t ? utils.t(key, params) : key);

    const notifications = ref([]);
    const unreadCount = ref(0);
    // The notices the list has; the menu shows its section only when > 0.
    const activeCount = ref(0);
    const isNotificationsOpen = ref(false);
    let pollTimer = null;

    const csrf = () =>
        document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');

    // Every endpoint answers with both counts; this is the one place they
    // are taken over. An empty list closes the section.
    const applyCounts = (data) => {
        unreadCount.value = data.unread_count || 0;
        activeCount.value = data.active_count || 0;
        if (activeCount.value === 0) isNotificationsOpen.value = false;
    };

    // Failures here are silent by design: a notification panel that cannot
    // reach the server should not raise an error banner over whatever the
    // user is actually doing.
    const refreshCount = async () => {
        try {
            const response = await fetch('/api/notifications/count');
            applyCounts(await readJsonResponse(response, t));
        } catch (e) {
            /* leave the last known count in place */
        }
    };

    const loadNotifications = async () => {
        try {
            const response = await fetch('/api/notifications');
            const data = await readJsonResponse(response, t);
            notifications.value = data.notifications || [];
            applyCounts(data);
        } catch (e) {
            notifications.value = [];
        }
    };

    /** Render a stored notice through the normal i18n path. */
    const notificationText = (notification) => {
        if (!notification) return '';
        return t(notification.message_key, notification.params || {});
    };

    const LEVEL_ICONS = {
        error: 'fa-circle-exclamation text-red-500',
        warning: 'fa-triangle-exclamation text-amber-500',
    };
    /** The icon of a notice's level. */
    const notificationIcon = (notification) =>
        LEVEL_ICONS[notification && notification.level] || 'fa-circle-info text-[var(--text-accent)]';

    const toggleNotifications = async () => {
        if (isNotificationsOpen.value) {
            isNotificationsOpen.value = false;
            return;
        }
        // Loaded before the list opens, so it never opens empty.
        await loadNotifications();
        isNotificationsOpen.value = notifications.value.length > 0;
        // Opening the panel is what counts as having seen them.
        if (unreadCount.value > 0) markAllRead();
    };

    const markAllRead = async () => {
        try {
            const response = await fetch('/api/notifications/read', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf() },
                body: JSON.stringify({}),
            });
            applyCounts(await readJsonResponse(response, t));
            notifications.value = notifications.value.map(n => ({ ...n, read: true }));
        } catch (e) {
            /* the badge corrects itself on the next poll */
        }
    };

    const dismissNotification = async (id) => {
        try {
            const response = await fetch(`/api/notifications/${id}`, {
                method: 'DELETE',
                headers: { 'X-CSRFToken': csrf() },
            });
            const data = await readJsonResponse(response, t);
            notifications.value = notifications.value.filter(n => n.id !== id);
            applyCounts(data);
        } catch (e) {
            /* leave it on screen rather than lying about having cleared it */
        }
    };

    let visibilityHandler = null;

    const pollIfVisible = () => {
        if (typeof document !== 'undefined' && document.hidden) return;
        refreshCount();
    };

    const startNotificationPolling = () => {
        if (pollTimer) return;
        refreshCount();
        pollTimer = setInterval(pollIfVisible, POLL_INTERVAL_MS);
        if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
            visibilityHandler = () => {
                if (!document.hidden) refreshCount();
            };
            document.addEventListener('visibilitychange', visibilityHandler);
        }
    };

    const stopNotificationPolling = () => {
        if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
        if (visibilityHandler && typeof document !== 'undefined' && typeof document.removeEventListener === 'function') {
            document.removeEventListener('visibilitychange', visibilityHandler);
            visibilityHandler = null;
        }
    };

    return {
        notifications, unreadCount, activeCount, isNotificationsOpen,
        notificationText, notificationIcon, toggleNotifications, loadNotifications,
        markAllRead, dismissNotification,
        startNotificationPolling, stopNotificationPolling,
    };
}

/**
 * The modules of the Inquire page (templates/inquire.html), one entry of the
 * bundle (scripts/build_js.sh). The page's script imports this file once,
 * from static/dist when the bundle is built, else from static/js.
 */

// Notifications for the shared header's user menu
export { useNotifications } from './modules/composables/notifications.js';
export { showToast } from './modules/utils/toast.js';
export { responseWithQuestion } from './modules/utils/chat-turn.js';
export { folderMarkColor } from './modules/utils/colors.js';
// The shared Ambrose chat and its library filters (Ambrose 2b)
export { useAssistantChat } from './modules/assistant/chat.js';
export { useSearchIn } from './modules/assistant/search-in.js';
// The saved chats and their list
export { useSavedChats } from './modules/composables/saved-chats.js';
export { trapTabKey } from './modules/utils/focus-trap.js';
export { installCloseOutside } from './modules/utils/close-outside.js';
// Keyboard shortcuts: the keys of every page, and / for the question field
export { installPageShortcuts } from './modules/utils/shortcut-help.js';

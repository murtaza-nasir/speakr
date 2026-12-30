// Account page behaviour, extracted from templates/account.html.
// The template carries only the bootstrap JSON below and loads this module.

// A static import: when the file cannot be fetched, this module's script
// element fires "error", which the startup supervisor of
// templates/includes/loading_overlay.html answers with a reload (#712).
import { NAME_MAX_LENGTH, nameProblem, nameProblemKey } from '../modules/utils/meeting-bot.js';
import {
    MAX_CHARACTERS, MAX_RULES, MAX_TERM, canAddRule, countRules, listProblem, parseRules, problemSides,
    rowOfLine, rowProblems, serializeRules,
} from '../modules/utils/correction-rules.js';
import { parseServerInstant } from '../modules/utils/server-instant.js';
import { initMeetingCalendar } from './meeting-calendar.js';
import { canUpload, chosenScopes, fillUploadFields, readUploadFields, uploadLabels } from './token-uploads.js';
import { sortLanguageDropdowns, syncUILanguageDropdownToActiveLocale } from './language-dropdowns.js';
import { fetchSystemInfo, updateFooterVersion } from '../modules/utils/system-info.js';
import { showToast as showAppToast } from '../modules/utils/toast.js';

const pageData = JSON.parse(document.getElementById('account-bootstrap').textContent);

        // Initialize i18n
        let t = (key) => key; // Default fallback

        // Translate with an English fallback for when i18n is not ready
        // or the key is missing. Params fill the locale placeholders.
        function tf(key, fallback, params) {
            if (window.i18n) {
                const value = window.i18n.t(key, params || {});
                if (value && value !== key) return value;
            }
            return fallback;
        }

        // Translate title / aria-label attributes marked with
        // data-i18n-title / data-i18n-aria-label. The English attribute
        // stays when a key is missing.
        function applyI18nAttributes() {
            [['data-i18n-title', 'title'], ['data-i18n-aria-label', 'aria-label']].forEach(([attr, target]) => {
                document.querySelectorAll('[' + attr + ']').forEach(el => {
                    const key = el.getAttribute(attr);
                    const value = t(key);
                    if (value && value !== key) el.setAttribute(target, value);
                });
            });
        }

        async function initializeI18n(language) {
            const userLanguage = language || pageData.userLanguage;

            // Initialize the global i18n instance
            if (window.i18n) {
                await window.i18n.init(userLanguage);

                // Create a shorthand translation function
                t = (key, params) => window.i18n.t(key, params);

                // Update all elements with data-i18n attribute
                document.querySelectorAll('[data-i18n]').forEach(el => {
                    const key = el.getAttribute('data-i18n');
                    const paramsAttr = el.getAttribute('data-i18n-params');
                    const params = paramsAttr ? JSON.parse(paramsAttr) : {};
                    el.textContent = t(key, params) || el.textContent; // empty while English is fetched (i18n.js)
                });

                // Update all elements with data-i18n-placeholder attribute
                document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
                    const key = el.getAttribute('data-i18n-placeholder');
                    el.placeholder = t(key) || el.placeholder;
                });

                applyI18nAttributes();

                // Make sure the Interface Language dropdown reflects the
                // locale that's actually rendering, not just the DB value.
                syncUILanguageDropdownToActiveLocale();

                // After translations apply, sort language dropdowns in the
                // current locale's alphabetical order. Values stay intact so
                // already-saved user preferences continue to resolve.
                sortLanguageDropdowns();

                // Relocalize the tag/folder modals' language dropdowns too
                // (their initial population can predate i18n.init).
                window.SpeakrOrganizer?.populateLanguageSelects?.();
            }
        }

        // Function to update all UI elements after language change
        function updateAllUIElements() {
            // Update all elements with data-i18n attribute
            document.querySelectorAll('[data-i18n]').forEach(el => {
                const key = el.getAttribute('data-i18n');
                const paramsAttr = el.getAttribute('data-i18n-params');
                const params = paramsAttr ? JSON.parse(paramsAttr) : {};
                el.textContent = t(key, params) || el.textContent; // empty while English is fetched (i18n.js)
            });

            // Update all elements with data-i18n-placeholder attribute
            document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
                const key = el.getAttribute('data-i18n-placeholder');
                el.placeholder = t(key) || el.placeholder;
            });

            applyI18nAttributes();

            // Update language options in dropdown to show native names
            const langSelect = document.getElementById('ui_language');
            if (langSelect) {
                const langOptions = {
                    'en': 'English',
                    'es': 'Español (Spanish)',
                    'fr': 'Français (French)',
                    'zh': '中文 (Chinese)',
                    'de': 'Deutsch (German)',
                    'ru': 'Русский (Russian)',
                    'pt-BR': 'Português (Brasil)',
                    'lv': 'Latviešu (Latvian)'
                };

                Array.from(langSelect.options).forEach(option => {
                    if (langOptions[option.value]) {
                        option.textContent = langOptions[option.value];
                    }
                });
            }

            // Re-sort the language dropdowns now that translations + autonyms
            // have been re-applied for the new locale.
            sortLanguageDropdowns();

            // Force update any Vue or dynamic content by dispatching a custom event
            window.dispatchEvent(new CustomEvent('language-changed', { detail: { language: window.i18n.currentLanguage } }));
        }

        // Function to change language immediately
        async function changeLanguageImmediately(newLanguage) {
            try {
                // Show loading indicator
                const uiLanguageSelect = document.getElementById('ui_language');
                uiLanguageSelect.disabled = true;
                
                // Add a loading message
                const originalText = uiLanguageSelect.parentElement.querySelector('p').textContent;
                const loadingMsg = uiLanguageSelect.parentElement.querySelector('p');
                if (loadingMsg) {
                    loadingMsg.textContent = tf('account.applyingLanguageChange', 'Applying language change…');
                }
                
                // Get CSRF token
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                
                // Create form data with just the language change
                const formData = new FormData();
                formData.append('csrf_token', csrfToken);
                formData.append('preferences_form', '1');
                formData.append('ui_language', newLanguage);
                formData.append('transcription_language', document.getElementById('transcription_language').value || '');
                formData.append('output_language', document.getElementById('output_language').value || '');
                
                // Send AJAX request to update language preference
                const response = await fetch(pageData.accountUrl, {
                    method: 'POST',
                    headers: {
                        'X-Requested-With': 'XMLHttpRequest',
                        'X-CSRFToken': csrfToken
                    },
                    body: formData
                });
                
                if (!response.ok) {
                    throw new Error(tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                }
                
                // Store the new language in localStorage for other pages
                localStorage.setItem('preferredLanguage', newLanguage);
                localStorage.setItem('ui_language_changed', 'true');
                
                // Store current tab to restore after reload
                const activeTab = document.querySelector('.tab-link.border-\\[var\\(--border-accent\\)\\]');
                if (activeTab) {
                    const tabName = activeTab.getAttribute('onclick')?.match(/show(\w+)Tab/)?.[1]?.toLowerCase();
                    if (tabName) {
                        localStorage.setItem('activeAccountTab', tabName);
                    }
                }
                
                // Reload the page to apply the new language completely
                // This ensures all server-side rendered content is also updated
                window.location.reload();
                
            } catch (error) {
                console.error('Error updating language:', error);
                alertDialog(tf('account.languageUpdateFailed', 'Couldn\'t update language. Try again.'));
                // Revert the dropdown to previous value if update failed
                document.getElementById('ui_language').value = currentUILanguage;
                document.getElementById('ui_language').disabled = false;
                
                // Restore original text if loading message was shown
                const loadingMsg = document.getElementById('ui_language').parentElement.querySelector('p');
                if (loadingMsg) {
                    loadingMsg.textContent = originalText;
                }
            }
        }

        // Turning the version history off deletes the stored versions on save
        const keepHistory = document.getElementById('prefKeepVersionHistory');
        if (keepHistory && keepHistory.hasAttribute('data-was-on')) {
            keepHistory.addEventListener('change', async () => {
                if (keepHistory.checked) return;
                keepHistory.checked = true;
                keepHistory.checked = !(await confirmDialog({
                    title: tf('preferences.versionHistoryOffTitle', 'Turn off version history?'),
                    message: tf('preferences.versionHistoryOffMessage', 'When you save, all earlier versions of your transcripts, summaries and notes are deleted. The current texts are kept.'),
                    confirmLabel: tf('preferences.versionHistoryOffConfirm', 'Turn off'),
                    danger: true,
                }));
            });
        }

        // Turning the chat history off deletes all saved Ambrose chats on save
        const keepChats = document.getElementById('prefKeepChatHistory');
        if (keepChats && keepChats.hasAttribute('data-was-on')) {
            keepChats.addEventListener('change', async () => {
                if (keepChats.checked) return;
                keepChats.checked = true;
                keepChats.checked = !(await confirmDialog({
                    title: tf('preferences.chatHistoryOffTitle', 'Turn off chat history?'),
                    message: tf('preferences.chatHistoryOffMessage', 'When you save, all saved Ambrose chats of your account are deleted. This cannot be undone.'),
                    confirmLabel: tf('preferences.chatHistoryOffConfirm', 'Turn off'),
                    danger: true,
                }));
            });
        }

        document.querySelectorAll('[data-confirm-sso-unlink]').forEach((button) => {
            button.addEventListener('click', (event) => {
                event.preventDefault();
                const form = button.form;
                confirmDialog({
                    message: tf('account.ssoUnlinkConfirm', 'Unlink your SSO account? After this, you sign in with your password.'),
                    confirmLabel: tf('common.unlink', 'Unlink'),
                    danger: true,
                }).then((ok) => { if (ok && form) form.submit(); });
            });
        });

        document.addEventListener('DOMContentLoaded', async function() {
            try {
                // Initialize i18n
                await initializeI18n();
            } catch (error) {
                console.error('Error initializing i18n:', error);
            }

            // ====================================================
            // Full LLM prompt structure preview
            // ====================================================
            // Pure-JS render (account page is Jinja-only, no Vue). Builds the
            // chip markup as real DOM nodes - never innerHTML - so the chip
            // injection cannot interpret user-supplied text as HTML. The whole
            // function body is inside a Jinja raw block because it contains
            // literal double-brace strings that Jinja would otherwise eat.
            (function setupFullPromptPreview() {
                const toggleBtn = document.getElementById('toggleFullPromptStructure');
                const body = document.getElementById('fullPromptStructureBody');
                const chevron = document.getElementById('fullPromptChevron');
                const sysEl = document.getElementById('previewSystemPrompt');
                const userEl = document.getElementById('previewUserMessage');
                const customDisplay = document.getElementById('currentDefaultPromptDisplay');
                const promptTextarea = document.getElementById('summary_prompt_custom');
                if (!toggleBtn || !body || !sysEl || !userEl) return;

                // Match `{{user_var}}` first (longer pattern) and `{system_var}`
                // second. Combined regex with two capture groups so we can
                // tell which kind matched without a second pass.
                const PLACEHOLDER_RE = /\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}|\{(\s*[A-Za-z_][A-Za-z0-9_]*\s*)\}/g;

                // Build a chip span for a placeholder match. Returns a real
                // DOM element so caller can append directly.
                const makeChip = (kind, name) => {
                    const span = document.createElement('span');
                    if (kind === 'user') {
                        span.className = 'px-1.5 py-0.5 rounded text-[11px] font-semibold bg-amber-500/15 text-amber-300 border border-amber-500/30';
                        span.title = tf('account.promptPreview.userVariable', 'User-supplied variable. Filled at upload or reprocess.');
                        span.textContent = '{{' + name + '}}';
                    } else {
                        span.className = 'px-1.5 py-0.5 rounded text-[11px] font-semibold bg-blue-500/15 text-[var(--text-accent)] border border-blue-500/30';
                        span.title = tf('account.promptPreview.systemPlaceholder', 'Placeholder, filled in before the prompt is sent to the model.');
                        span.textContent = '{' + name + '}';
                    }
                    return span;
                };

                // Append chip-decorated text into the target element. Plain
                // segments go in as text nodes; placeholders go in as chip
                // spans. Caller clears target first if needed.
                const decorateInto = (target, text) => {
                    if (!text) return;
                    let last = 0;
                    for (const match of text.matchAll(PLACEHOLDER_RE)) {
                        if (match.index > last) {
                            target.appendChild(document.createTextNode(text.slice(last, match.index)));
                        }
                        if (match[1] !== undefined) {
                            target.appendChild(makeChip('user', match[1]));
                        } else {
                            target.appendChild(makeChip('system', match[2]));
                        }
                        last = match.index + match[0].length;
                    }
                    if (last < text.length) {
                        target.appendChild(document.createTextNode(text.slice(last)));
                    }
                };

                // Decorate the small "Current Default Prompt" pre below the
                // textarea so the admin default's placeholders show as chips.
                const defaultPromptFallback = customDisplay ? customDisplay.textContent : '';
                if (customDisplay) {
                    customDisplay.textContent = '';
                    decorateInto(customDisplay, defaultPromptFallback);
                }

                const SYSTEM_PROMPT_TEMPLATE =
                    'You are an AI assistant that generates comprehensive summaries for meeting transcripts. Respond only with the summary in Markdown format. Do NOT use markdown code blocks (```markdown). Provide raw markdown content directly.\n\n' +
                    'Context:\n' +
                    '- Current date: {current_date}\n' +
                    '- Recording date: {recording_date}    [if meeting date is set]\n' +
                    '- Recording title: {recording_title}    [if title is set]\n' +
                    '- Folder: {folder_name}    [if recording is in a folder]\n' +
                    '- Tags applied to this transcript by the user: {tag_names}    [if tags exist]\n' +
                    '- Information about the user: Name: {name}, Job title: {job_title}, Company: {company}    [only the fields you have filled in your account]\n\n' +
                    'Language Requirement: You MUST generate the entire summary in {user_output_language}. This is mandatory.    [only added if your output language is set]';

                const userMessageBefore =
                    'Transcription:\n"""\n{transcript_text}\n"""\n\n' +
                    'Summarization Instructions:\n';
                const userMessageAfter =
                    '\n\n{language_directive}    [resolves to: "IMPORTANT: You MUST provide the summary in <your-language>." — only added if language preference is set]';

                const renderPreview = () => {
                    const userPrompt = (promptTextarea && promptTextarea.value.trim())
                        ? promptTextarea.value
                        : defaultPromptFallback;
                    sysEl.textContent = '';
                    decorateInto(sysEl, SYSTEM_PROMPT_TEMPLATE);
                    userEl.textContent = '';
                    decorateInto(userEl, userMessageBefore);
                    decorateInto(userEl, userPrompt);
                    decorateInto(userEl, userMessageAfter);
                };

                renderPreview();

                if (promptTextarea) {
                    promptTextarea.addEventListener('input', renderPreview);
                }

                toggleBtn.addEventListener('click', () => {
                    const isHidden = body.classList.toggle('hidden');
                    chevron.classList.toggle('fa-chevron-down', isHidden);
                    chevron.classList.toggle('fa-chevron-up', !isHidden);
                });
            })();

            // Setup auto speaker labelling toggle and dropdown
            const autoLabelToggle = document.getElementById('autoSpeakerLabellingToggle');
            const autoLabelThreshold = document.getElementById('autoSpeakerLabellingThreshold');

            async function updateAutoSpeakerLabelling() {
                const enabled = autoLabelToggle ? autoLabelToggle.checked : false;
                const threshold = autoLabelThreshold ? autoLabelThreshold.value : 'medium';

                // Enable/disable dropdown based on toggle
                if (autoLabelThreshold) {
                    autoLabelThreshold.disabled = !enabled;
                }

                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                try {
                    const response = await fetch('/api/user/auto-speaker-labelling', {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': csrfToken
                        },
                        body: JSON.stringify({
                            enabled: enabled,
                            threshold: threshold
                        })
                    });

                    if (!response.ok) {
                        console.error('Failed to update auto speaker labelling settings');
                    }
                } catch (error) {
                    console.error('Error updating auto speaker labelling:', error);
                }
            }

            if (autoLabelToggle) {
                autoLabelToggle.addEventListener('change', updateAutoSpeakerLabelling);
            }
            if (autoLabelThreshold) {
                autoLabelThreshold.addEventListener('change', updateAutoSpeakerLabelling);
            }

            // Setup auto summarization toggle
            const autoSummarizationToggle = document.getElementById('autoSummarizationToggle');

            async function updateAutoSummarization() {
                if (!autoSummarizationToggle) return;

                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                try {
                    const response = await fetch('/api/user/auto-summarization', {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': csrfToken
                        },
                        body: JSON.stringify({
                            enabled: autoSummarizationToggle.checked
                        })
                    });

                    if (!response.ok) {
                        console.error('Failed to update auto summarization setting');
                    }
                } catch (error) {
                    console.error('Error updating auto summarization:', error);
                }
            }

            if (autoSummarizationToggle) {
                autoSummarizationToggle.addEventListener('change', updateAutoSummarization);
            }

            // "Sign out of all browsers when I sign out": saved when it is
            // changed. A refused or failed save puts the switch back.
            const signOutEverywhereToggle = document.getElementById('signOutEverywhereToggle');
            if (signOutEverywhereToggle && !signOutEverywhereToggle.disabled) {
                signOutEverywhereToggle.addEventListener('change', async () => {
                    const enabled = signOutEverywhereToggle.checked;
                    const failed = tf('account.signOutEverywhereFailed', 'Couldn\'t save this setting. Reload the page and try again.');
                    const body = new FormData();
                    body.append('sign_out_everywhere', enabled ? 'true' : 'false');
                    signOutEverywhereToggle.disabled = true;
                    try {
                        const response = await fetch('/account', {
                            method: 'POST',
                            headers: {
                                'X-Requested-With': 'XMLHttpRequest',
                                'X-CSRFToken': document.querySelector('meta[name=csrf-token]')?.getAttribute('content') || ''
                            },
                            body,
                            credentials: 'same-origin'
                        });
                        // A session that has ended is answered with the sign-in page, not with JSON.
                        const data = await response.json().catch(() => null);
                        if (!response.ok || !data || !data.success) throw new Error((data && data.error) || failed);
                        showToast(tf('account.preferencesSaved', 'Preferences saved'), 'success');
                    } catch (error) {
                        signOutEverywhereToggle.checked = !enabled;
                        showToast(error instanceof TypeError ? failed : error.message, 'error');
                    } finally {
                        signOutEverywhereToggle.disabled = false;
                    }
                });
            }

            // Setup merge modal event listeners
            const closeMergeModalBtn = document.getElementById('closeMergeModal');
            const cancelMergeBtn = document.getElementById('cancelMergeBtn');
            const executeMergeBtn = document.getElementById('executeMergeBtn');
            const mergeSpeakersModal = document.getElementById('mergeSpeakersModal');

            if (closeMergeModalBtn) {
                closeMergeModalBtn.addEventListener('click', () => {
                    mergeSpeakersModal.classList.add('hidden');
                });
            }

            if (cancelMergeBtn) {
                cancelMergeBtn.addEventListener('click', () => {
                    mergeSpeakersModal.classList.add('hidden');
                });
            }

            if (executeMergeBtn) {
                executeMergeBtn.addEventListener('click', () => {
                    executeSpeakerMerge();
                });
            }

            // Setup edit speaker modal event listeners
            const closeEditSpeakerModalBtn = document.getElementById('closeEditSpeakerModal');
            const cancelEditSpeakerBtn = document.getElementById('cancelEditSpeakerBtn');
            const saveEditSpeakerBtn = document.getElementById('saveEditSpeakerBtn');
            const editSpeakerModal = document.getElementById('editSpeakerModal');
            const editSpeakerNameInput = document.getElementById('editSpeakerNameInput');
            const editSpeakerError = document.getElementById('editSpeakerError');

            let currentEditingSpeakerId = null;

            function closeEditSpeakerModalFn() {
                editSpeakerModal.classList.add('hidden');
                editSpeakerNameInput.value = '';
                editSpeakerError.classList.add('hidden');
                currentEditingSpeakerId = null;
            }

            if (closeEditSpeakerModalBtn) {
                closeEditSpeakerModalBtn.addEventListener('click', closeEditSpeakerModalFn);
            }

            if (cancelEditSpeakerBtn) {
                cancelEditSpeakerBtn.addEventListener('click', closeEditSpeakerModalFn);
            }

            // Close modal when clicking outside
            editSpeakerModal.addEventListener('click', (event) => {
                if (event.target === editSpeakerModal) {
                    closeEditSpeakerModalFn();
                }
            });

            // Handle Enter key to save
            editSpeakerNameInput.addEventListener('keypress', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    saveEditSpeakerBtn.click();
                }
            });

            if (saveEditSpeakerBtn) {
                saveEditSpeakerBtn.addEventListener('click', async () => {
                    const newName = editSpeakerNameInput.value.trim();

                    if (!newName) {
                        editSpeakerError.textContent = tf('account.speakersTab.nameRequired', 'Speaker name cannot be empty');
                        editSpeakerError.classList.remove('hidden');
                        return;
                    }

                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const response = await fetch(`/speakers/${currentEditingSpeakerId}`, {
                            method: 'PUT',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': csrfToken
                            },
                            body: JSON.stringify({ name: newName })
                        });

                        const data = await response.json();

                        if (!response.ok) {
                            editSpeakerError.textContent = data.error || tf('account.speakersTab.updateFailed', 'Couldn\'t update speaker');
                            editSpeakerError.classList.remove('hidden');
                            return;
                        }

                        showToast(tf('account.speakersTab.nameUpdated', 'Speaker name updated'));
                        closeEditSpeakerModalFn();

                        // Reload speakers - reset flag to force reload
                        speakersTabLoaded = false;
                        await loadSpeakersTab();
                    } catch (error) {
                        console.error('Error updating speaker:', error);
                        editSpeakerError.textContent = tf('account.speakersTab.updateFailed', 'Couldn\'t update speaker');
                        editSpeakerError.classList.remove('hidden');
                    }
                });
            }

            // Setup delete selected speakers modal event listeners
            const cancelDeleteSelectedBtn = document.getElementById('cancelDeleteSelectedBtn');
            const confirmDeleteSelectedBtn = document.getElementById('confirmDeleteSelectedBtn');
            const deleteSelectedSpeakersModal = document.getElementById('deleteSelectedSpeakersModal');

            if (cancelDeleteSelectedBtn) {
                cancelDeleteSelectedBtn.addEventListener('click', () => {
                    deleteSelectedSpeakersModal.classList.add('hidden');
                });
            }

            if (confirmDeleteSelectedBtn) {
                confirmDeleteSelectedBtn.addEventListener('click', () => {
                    executeDeleteSelectedSpeakers();
                });
            }

            // Setup clear voice profiles modal event listeners
            const cancelClearVoiceProfilesBtn = document.getElementById('cancelClearVoiceProfilesBtn');
            const confirmClearVoiceProfilesBtn = document.getElementById('confirmClearVoiceProfilesBtn');
            const clearVoiceProfilesModal = document.getElementById('clearVoiceProfilesModal');

            if (cancelClearVoiceProfilesBtn) {
                cancelClearVoiceProfilesBtn.addEventListener('click', () => {
                    clearVoiceProfilesModal.classList.add('hidden');
                });
            }

            if (confirmClearVoiceProfilesBtn) {
                confirmClearVoiceProfilesBtn.addEventListener('click', () => {
                    executeClearVoiceProfiles();
                });
            }

            // Hide loading overlay
            if (window.AppLoader) {
                window.AppLoader.hide();
            }

            // Setup scroll indicators for tabs
            const tabsContainer = document.getElementById('tabs-container');
            const leftIndicator = document.getElementById('left-scroll-indicator');
            const rightIndicator = document.getElementById('right-scroll-indicator');

            function updateScrollIndicators() {
                if (tabsContainer && leftIndicator && rightIndicator) {
                    const scrollLeft = tabsContainer.scrollLeft;
                    const scrollWidth = tabsContainer.scrollWidth;
                    const clientWidth = tabsContainer.clientWidth;

                    // Show/hide left indicator
                    if (scrollLeft > 10) {
                        leftIndicator.classList.remove('opacity-0');
                        leftIndicator.classList.add('opacity-100');
                    } else {
                        leftIndicator.classList.add('opacity-0');
                        leftIndicator.classList.remove('opacity-100');
                    }

                    // Show/hide right indicator
                    if (scrollLeft < scrollWidth - clientWidth - 10) {
                        rightIndicator.classList.remove('opacity-0');
                        rightIndicator.classList.add('opacity-100');
                    } else {
                        rightIndicator.classList.add('opacity-0');
                        rightIndicator.classList.remove('opacity-100');
                    }
                }
            }

            if (tabsContainer) {
                tabsContainer.addEventListener('scroll', updateScrollIndicators);
                window.addEventListener('resize', updateScrollIndicators);
                // Initial check - run immediately and after a delay
                updateScrollIndicators();
                setTimeout(updateScrollIndicators, 100);
                setTimeout(updateScrollIndicators, 500);

                // Add click handlers for scroll indicators
                if (leftIndicator) {
                    leftIndicator.addEventListener('click', () => {
                        tabsContainer.scrollBy({ left: -200, behavior: 'smooth' });
                    });
                }
                if (rightIndicator) {
                    rightIndicator.addEventListener('click', () => {
                        tabsContainer.scrollBy({ left: 200, behavior: 'smooth' });
                    });
                }
            }

            const tabAccount = document.getElementById('tab-account');
            const tabPrompts = document.getElementById('tab-prompts');
            const tabShares = document.getElementById('tab-shares');
            const tabOrganize = document.getElementById('tab-organize');
            const tabTemplates = document.getElementById('tab-templates');
            const tabTokens = document.getElementById('tab-tokens');
            const tabWebhooks = document.getElementById('tab-webhooks');
            const tabCalendar = document.getElementById('tab-calendar');
            const tabAbout = document.getElementById('tab-about');
            const tabPreferences = document.getElementById('tab-preferences');
            const contentAccount = document.getElementById('content-account');
            const contentPrompts = document.getElementById('content-prompts');
            const contentPreferences = document.getElementById('content-preferences');
            const contentShares = document.getElementById('content-shares');
            const contentSpeakers = document.getElementById('content-speakers');
            const contentOrganize = document.getElementById('content-organize');
            const contentFolders = document.getElementById('content-folders');
            const contentTags = document.getElementById('content-tags');
            const contentTemplates = document.getElementById('content-templates');
            const contentTokens = document.getElementById('content-tokens');
            const contentWebhooks = document.getElementById('content-webhooks');
            const contentCalendar = document.getElementById('content-calendar');
            const contentAbout = document.getElementById('content-about');
            const sharesContainer = document.getElementById('shares-container');


            // Simplified tab switching
            const tabSpeakers = document.getElementById('tab-speakers');

            const tabs = [
                { tab: tabAccount, content: contentAccount, name: 'account' },
                { tab: tabPreferences, content: contentPreferences, name: 'preferences' },
                { tab: tabPrompts, content: contentPrompts, name: 'prompts' },
                { tab: tabShares, content: contentShares, name: 'shares' },
                { tab: tabSpeakers, content: contentSpeakers, name: 'speakers' },
                { tab: tabOrganize, content: contentOrganize, name: 'organize' },
                { tab: tabTemplates, content: contentTemplates, name: 'templates' },
                { tab: tabTokens, content: contentTokens, name: 'tokens' },
                { tab: tabCalendar, content: contentCalendar, name: 'calendar' },
                { tab: tabWebhooks, content: contentWebhooks, name: 'webhooks' },
                { tab: tabAbout, content: contentAbout, name: 'about' }
            ].filter(({ tab, content }) => tab && content); // Calendar is there only when the server offers it

            function switchToTab(targetName) {
                tabs.forEach(({ tab, content, name }) => {
                    if (name === targetName) {
                        tab.classList.add('is-active');
                        content.classList.remove('hidden');
                    } else {
                        tab.classList.remove('is-active');
                        content.classList.add('hidden');
                    }
                });

                // The address names the Calendar tab while it is open, so a
                // reload stays there.
                if ((window.location.hash === '#calendar') !== (targetName === 'calendar')) {
                    window.history.replaceState(null, '', window.location.pathname + window.location.search
                        + (targetName === 'calendar' ? '#calendar' : ''));
                }

                // Load content when switching tabs
                if (targetName === 'speakers') {
                    loadSpeakersTab();
                } else if (targetName === 'shares') {
                    loadShares();
                } else if (targetName === 'organize') {
                    setOrganizeSubtab(currentOrganizeSubtab);
                } else if (targetName === 'templates') {
                    loadTemplates();
                } else if (targetName === 'tokens') {
                    loadTokensTab();
                } else if (targetName === 'calendar') {
                    meetingCalendar.load();
                } else if (targetName === 'webhooks') {
                    loadWebhooks();
                } else if (targetName === 'about') {
                    loadSystemInfo();
                } else if (targetName === 'prompts') {
                    ensureInitialPromptTemplatesLoaded();
                    loadTimestampTemplatePickers();
                }
            }

            function showAccountTab() {
                switchToTab('account');
            }

            function showPreferencesTab() {
                switchToTab('preferences');
            }

            function showPromptsTab() {
                switchToTab('prompts');
            }

            function showSharesTab() {
                switchToTab('shares');
            }

            function showSpeakersTab() {
                switchToTab('speakers');
            }

            // Tags & Folders live in ONE tab with subtabs; these keep all
            // existing callers (hash routing, user-menu deep links) working.
            let currentOrganizeSubtab = 'tags';
            function setOrganizeSubtab(name) {
                if (name === 'folders' && !foldersEnabled) name = 'tags';
                currentOrganizeSubtab = name;
                const isTags = name === 'tags';
                if (contentTags) contentTags.classList.toggle('hidden', !isTags);
                if (contentFolders) contentFolders.classList.toggle('hidden', isTags);
                const tBtn = document.getElementById('subtab-org-tags');
                const fBtn = document.getElementById('subtab-org-folders');
                if (tBtn) tBtn.classList.toggle('is-active', isTags);
                if (fBtn) fBtn.classList.toggle('is-active', !isTags);
                if (isTags) loadTags(); else loadFolders();
            }

            // checkFeaturesEnabled() lives outside this closure and needs
            // to re-apply a #folders deep link once the feature flag loads.
            window.setOrganizeSubtab = setOrganizeSubtab;

            function showTagsTab() {
                currentOrganizeSubtab = 'tags';
                switchToTab('organize');
            }

            function showFoldersTab() {
                currentOrganizeSubtab = 'folders';
                switchToTab('organize');
            }

            function showTemplatesTab() {
                switchToTab('templates');
            }

            function showTokensTab() {
                switchToTab('tokens');
            }

            function showAboutTab() {
                switchToTab('about');
            }

            tabAccount.addEventListener('click', (e) => {
                e.preventDefault();
                showAccountTab();
            });

            if (tabPreferences) {
                tabPreferences.addEventListener('click', (e) => {
                    e.preventDefault();
                    showPreferencesTab();
                });
            }

            tabPrompts.addEventListener('click', (e) => {
                e.preventDefault();
                showPromptsTab();
            });

            tabShares.addEventListener('click', (e) => {
                e.preventDefault();
                showSharesTab();
            });

            tabSpeakers.addEventListener('click', (e) => {
                e.preventDefault();
                showSpeakersTab();
            });

            tabOrganize.addEventListener('click', (e) => {
                e.preventDefault();
                switchToTab('organize');
            });

            const subtabOrgTags = document.getElementById('subtab-org-tags');
            const subtabOrgFolders = document.getElementById('subtab-org-folders');
            if (subtabOrgTags) subtabOrgTags.addEventListener('click', () => setOrganizeSubtab('tags'));
            if (subtabOrgFolders) subtabOrgFolders.addEventListener('click', () => setOrganizeSubtab('folders'));

            tabTemplates.addEventListener('click', (e) => {
                e.preventDefault();
                showTemplatesTab();
            });

            tabTokens.addEventListener('click', (e) => {
                e.preventDefault();
                showTokensTab();
            });

            if (tabWebhooks) {
                tabWebhooks.addEventListener('click', (e) => {
                    e.preventDefault();
                    switchToTab('webhooks');
                });
            }

            tabAbout.addEventListener('click', (e) => {
                e.preventDefault();
                showAboutTab();
            });

            const meetingCalendar = initMeetingCalendar({
                tf,
                showToast: (message, type) => showToast(message, type),
            });
            if (tabCalendar) {
                tabCalendar.addEventListener('click', (e) => {
                    e.preventDefault();
                    switchToTab('calendar');
                });
            }

            // Load speakers for the Speakers Management tab
            let speakersTabData = [];
            let speakersTabLoaded = false;
            
            async function loadSpeakersTab() {
                // Don't reload if already loaded
                if (speakersTabLoaded) return;
                
                const speakersTabLoading = document.getElementById('speakersTabLoading');
                const speakersTabError = document.getElementById('speakersTabError');
                const speakersTabErrorMessage = document.getElementById('speakersTabErrorMessage');
                const speakersTabEmpty = document.getElementById('speakersTabEmpty');
                const speakersTabGrid = document.getElementById('speakersTabGrid');
                const speakersTabCount = document.getElementById('speakersTabCount');

                // Show loading state
                speakersTabLoading.classList.remove('hidden');
                speakersTabError.classList.add('hidden');
                speakersTabEmpty.classList.add('hidden');
                speakersTabGrid.classList.add('hidden');

                try {
                    const response = await fetch('/speakers');
                    if (!response.ok) {
                        throw new Error(tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                    }

                    speakersTabData = await response.json();
                    speakersTabLoaded = true;

                    // Hide loading state
                    speakersTabLoading.classList.add('hidden');

                    if (speakersTabData.length === 0) {
                        speakersTabEmpty.classList.remove('hidden');
                        speakersTabGrid.classList.add('hidden');
                    } else {
                        speakersTabEmpty.classList.add('hidden');
                        speakersTabGrid.classList.remove('hidden');
                        renderSpeakersTabGrid();
                    }
                    
                    // Update counts in all locations
                    document.querySelectorAll('.speakers-count').forEach(el => {
                        el.textContent = speakersTabData.length;
                    });
                    
                } catch (error) {
                    console.error('Error loading speakers:', error);
                    speakersTabLoading.classList.add('hidden');
                    speakersTabError.classList.remove('hidden');
                    speakersTabEmpty.classList.add('hidden');
                    speakersTabGrid.classList.add('hidden');
                    speakersTabErrorMessage.textContent = error.message;
                    document.querySelectorAll('.speakers-count').forEach(el => {
                        el.textContent = '0';
                    });
                }
            }
            
            function renderSpeakersTabGrid() {
                const speakersTabGrid = document.getElementById('speakersTabGrid');
                speakersTabGrid.innerHTML = '';

                // Re-apply active filter after render
                const searchInput = document.getElementById('speakerSearchInput');
                const activeFilter = searchInput ? searchInput.value : '';

                speakersTabData.forEach(speaker => {
                    const createdDate = parseInstant(speaker.created_at).toLocaleDateString(window.i18n?.getIntlLocale?.());
                    const lastUsedDate = parseInstant(speaker.last_used).toLocaleDateString(window.i18n?.getIntlLocale?.());

                    // Voice profile status
                    const hasVoiceProfile = speaker.embedding_count && speaker.embedding_count > 0;
                    const confidenceLevel = speaker.confidence_score
                        ? (speaker.confidence_score >= 0.8 ? 'high' : speaker.confidence_score >= 0.6 ? 'medium' : 'low')
                        : null;
                    const confidenceBadge = hasVoiceProfile && confidenceLevel
                        ? safeHtml`<span class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium ${confidenceLevel === 'high' ? 'bg-[var(--bg-success-light)] text-[var(--text-success-strong)]' : confidenceLevel === 'medium' ? 'bg-[var(--bg-warn-light)] text-[var(--text-warn-strong)]' : 'bg-[var(--bg-danger-light)] text-[var(--text-danger-strong)]'}">
                            <i class="fas fa-shield-alt mr-1"></i>${confidenceLevel}
                          </span>`
                        : '';

                    const speakerCard = document.createElement('div');
                    speakerCard.className = 'bg-[var(--bg-tertiary)] rounded-lg border border-[var(--border-primary)] hover:border-[var(--border-accent)] transition-colors duration-200';
                    speakerCard.dataset.speakerId = speaker.id;
                    speakerCard.dataset.speakerName = speaker.name.toLowerCase();

                    speakerCard.innerHTML = safeHtml`
                        <div class="p-3">
                            <!-- Header with checkbox, name, and action buttons -->
                            <div class="flex items-center justify-between mb-2">
                                <div class="flex items-center flex-1 min-w-0 gap-2">
                                    <input type="checkbox" class="speaker-select-checkbox rounded border-[var(--border-secondary)] text-[var(--text-accent)] focus:ring-[var(--border-focus)] flex-shrink-0"
                                           data-speaker-id="${speaker.id}" data-speaker-name="${speaker.name}"
                                           aria-label="${tf('account.speakersTab.selectSpeaker', 'Select ' + speaker.name, { name: speaker.name })}">
                                    <i class="fas fa-user text-[var(--text-accent)] text-sm flex-shrink-0"></i>
                                    <h3 class="font-medium text-sm text-[var(--text-primary)] truncate">${speaker.name}</h3>
                                </div>
                                <div class="flex gap-1 flex-shrink-0">
                                    <button class="edit-speaker-tab-btn p-1 text-[var(--text-accent)] hover:bg-[var(--bg-accent-light)] rounded transition-colors"
                                            data-speaker-id="${speaker.id}"
                                            data-speaker-name="${speaker.name}"
                                            title="${tf('account.speakersTab.editName', 'Edit speaker name')}">
                                        <i class="fas fa-edit text-xs"></i>
                                    </button>
                                    <button class="delete-speaker-tab-btn p-1 text-[var(--text-danger)] hover:bg-[var(--bg-danger-light)] rounded transition-colors"
                                            data-speaker-id="${speaker.id}"
                                            data-speaker-name="${speaker.name}"
                                            title="${tf('buttons.deleteSpeaker', 'Delete speaker')}">
                                        <i class="fas fa-trash text-xs"></i>
                                    </button>
                                </div>
                            </div>

                            <!-- Voice Profile Badge (if exists) -->
                            ${hasVoiceProfile ? safeHtml`
                            <div class="flex items-center justify-between gap-2 mb-2 px-2 py-1 bg-[var(--bg-secondary)] rounded">
                                <div class="flex items-center gap-1.5 min-w-0">
                                    <i class="fas fa-wave-square text-[var(--text-accent)] text-[10px] flex-shrink-0"></i>
                                    <span class="voice-summary-text text-[10px] text-[var(--text-muted)] truncate">${voiceSummaryText(speaker)}</span>
                                </div>
                                ${confidenceBadge}
                            </div>
                            ` : ''}

                            <!-- Stats in compact grid -->
                            <div class="grid grid-cols-2 gap-1 text-[10px] text-[var(--text-muted)] mb-2">
                                <div class="flex items-center gap-1">
                                    <i class="fas fa-chart-line opacity-60"></i>
                                    <span>${speaker.use_count}x</span>
                                </div>
                                <div class="flex items-center gap-1">
                                    <i class="fas fa-clock opacity-60"></i>
                                    <span class="truncate">${lastUsedDate}</span>
                                </div>
                            </div>

                            <!-- View Voice Samples Button -->
                            <button class="view-snippets-btn w-full px-2 py-1 text-[10px] bg-[var(--bg-secondary)] hover:bg-[var(--bg-primary)] text-[var(--text-secondary)] rounded border border-[var(--border-secondary)] transition-colors"
                                    data-speaker-id="${speaker.id}">
                                <i class="fas fa-volume-up mr-1"></i>
                                <span>${tf('account.speakersTab.voiceSamples', 'Voice samples')}</span>
                                <i class="fas fa-chevron-down ml-1 transition-transform duration-200"></i>
                            </button>

                            <!-- Snippets Container -->
                            <div class="snippets-container mt-2 hidden">
                                <div class="snippets-loading text-center py-3">
                                    <i class="fas fa-spinner fa-spin text-[var(--text-muted)] text-xs"></i>
                                </div>
                                <div class="snippets-content"></div>
                            </div>

                            ${hasVoiceProfile ? safeHtml`
                            <!-- Voice profile: the samples matching is built from -->
                            <button class="view-voice-samples-btn w-full mt-1 px-2 py-1 text-[10px] bg-[var(--bg-secondary)] hover:bg-[var(--bg-primary)] text-[var(--text-secondary)] rounded border border-[var(--border-secondary)] transition-colors"
                                    data-speaker-id="${speaker.id}">
                                <i class="fas fa-wave-square mr-1"></i>
                                <span>${vt('voiceProfiles.manage', 'Voice profile')}</span>
                                <i class="fas fa-chevron-down ml-1 transition-transform duration-200"></i>
                            </button>
                            <div class="voice-samples-container mt-2 hidden"></div>
                            ` : ''}
                        </div>
                    `;

                    // Add edit functionality
                    const editBtn = speakerCard.querySelector('.edit-speaker-tab-btn');
                    editBtn.addEventListener('click', () => openEditSpeakerModal(speaker.id, speaker.name));

                    // Add delete functionality
                    const deleteBtn = speakerCard.querySelector('.delete-speaker-tab-btn');
                    deleteBtn.addEventListener('click', () => deleteSpeakerFromTab(speaker.id, speaker.name));

                    // Add view snippets functionality
                    const viewSnippetsBtn = speakerCard.querySelector('.view-snippets-btn');
                    const snippetsContainer = speakerCard.querySelector('.snippets-container');
                    viewSnippetsBtn.addEventListener('click', () => toggleSpeakerSnippets(speaker.id, viewSnippetsBtn, snippetsContainer));

                    const voiceBtn = speakerCard.querySelector('.view-voice-samples-btn');
                    if (voiceBtn) {
                        const voiceContainer = speakerCard.querySelector('.voice-samples-container');
                        voiceBtn.addEventListener('click', () => toggleVoiceSamples(speaker, voiceBtn, voiceContainer, speakerCard));
                    }

                    speakersTabGrid.appendChild(speakerCard);
                });

                // Update bulk operation buttons state
                updateBulkOperationButtons();

                // Re-apply search filter if active
                if (activeFilter) {
                    filterSpeakers(activeFilter);
                }
            }
            
            function openEditSpeakerModal(speakerId, currentName) {
                currentEditingSpeakerId = speakerId;
                editSpeakerNameInput.value = currentName;
                editSpeakerError.classList.add('hidden');
                editSpeakerModal.classList.remove('hidden');
                // Focus input and select text for easy editing
                setTimeout(() => {
                    editSpeakerNameInput.focus();
                    editSpeakerNameInput.select();
                }, 100);
            }

            async function deleteSpeakerWithConfirm(speakerId, speakerName, onDeleted) {
                if (!(await confirmDialog({ message: tf('account.confirmDeleteNamed', `Are you sure you want to delete "${speakerName}"?`, { name: speakerName }), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) {
                    return;
                }

                try {
                    // Get CSRF token
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');

                    const headers = {};
                    if (csrfToken) {
                        headers['X-CSRFToken'] = csrfToken;
                    }

                    const response = await fetch(`/speakers/${speakerId}`, {
                        method: 'DELETE',
                        headers: headers
                    });

                    if (!response.ok) {
                        const errorData = await response.json();
                        throw new Error(errorData.error || tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                    }

                    onDeleted();
                    showToast(tf('account.speakersTab.deleted', `Speaker "${speakerName}" deleted successfully`, { name: speakerName }));
                } catch (error) {
                    console.error('Error deleting speaker:', error);
                    showToast(tf('account.speakersTab.deleteFailed', `Failed to delete speaker: ${error.message}`, { error: error.message }), 'error');
                }
            }

            async function deleteSpeakerFromTab(speakerId, speakerName) {
                await deleteSpeakerWithConfirm(speakerId, speakerName, () => {
                    // Remove from local array and re-render
                    speakersTabData = speakersTabData.filter(s => s.id !== speakerId);

                    if (speakersTabData.length === 0) {
                        document.getElementById('speakersTabEmpty').classList.remove('hidden');
                        document.getElementById('speakersTabGrid').classList.add('hidden');
                    } else {
                        renderSpeakersTabGrid();
                    }

                    document.querySelectorAll('.speakers-count').forEach(el => {
                        el.textContent = speakersTabData.length;
                    });
                });
            }

            // Toggle speaker snippets
            // ---- Voice profile samples ------------------------------------
            function vt(key, fallback, params) {
                if (window.i18n) {
                    const value = window.i18n.t(key, params || {});
                    if (value && value !== key) return value;
                }
                return fallback;
            }

            function voiceSummaryText(speaker) {
                const v = speaker.voice || {};
                const samples = v.current_space_samples != null ? v.current_space_samples : (speaker.embedding_count || 0);
                const variants = v.variant_count || (samples ? 1 : 0);
                let text = vt(samples === 1 ? 'voiceProfiles.samples' : 'voiceProfiles.samplesPlural',
                              `${samples} sample${samples === 1 ? '' : 's'}`, { count: samples });
                if (variants > 1) {
                    text += ' · ' + vt('voiceProfiles.variantsPlural', `${variants} voice variants`, { count: variants });
                }
                if (v.other_space_samples) {
                    text += ' · ' + vt('voiceProfiles.otherModel', `${v.other_space_samples} from another model`, { count: v.other_space_samples });
                }
                return text;
            }

            function formatSeconds(sec) {
                if (sec == null) return '';
                const m = Math.floor(sec / 60), s = Math.round(sec % 60);
                return `${m}:${String(s).padStart(2, '0')}`;
            }

            async function toggleVoiceSamples(speaker, button, container, card) {
                const chevron = button.querySelector('.fa-chevron-down');
                if (!container.classList.contains('hidden')) {
                    container.classList.add('hidden');
                    chevron.classList.remove('rotate-180');
                    return;
                }
                container.classList.remove('hidden');
                chevron.classList.add('rotate-180');
                await renderVoiceSamples(speaker, container, card);
            }

            async function renderVoiceSamples(speaker, container, card) {
                container.innerHTML = '<div class="text-center py-3"><i class="fas fa-spinner fa-spin text-[var(--text-muted)] text-xs"></i></div>';
                try {
                    const response = await fetch(`/speakers/${speaker.id}/voice_samples`);
                    if (!response.ok) throw new Error(tf('errors.serverErrorStatus', `HTTP ${response.status}`, { status: response.status }));
                    const data = await response.json();
                    const samples = data.samples || [];
                    container.innerHTML = '';
                    const hint = document.createElement('p');
                    hint.className = 'text-[10px] text-[var(--text-muted)] mb-1';
                    hint.textContent = vt('voiceProfiles.hint', 'New recordings are compared with these samples. Remove any that belong to someone else.');
                    container.appendChild(hint);
                    if (!samples.length) {
                        const empty = document.createElement('p');
                        empty.className = 'text-[10px] text-[var(--text-muted)] italic';
                        empty.textContent = vt('voiceProfiles.empty', 'No voice samples.');
                        container.appendChild(empty);
                        return;
                    }
                    samples.forEach(sample => {
                        const row = document.createElement('div');
                        row.className = 'flex items-center gap-2 py-1 border-t border-[var(--border-primary)] text-[10px]';
                        const info = document.createElement('div');
                        info.className = 'flex-1 min-w-0';
                        const title = document.createElement(sample.recording_id ? 'a' : 'span');
                        title.className = 'block truncate text-[var(--text-secondary)]' + (sample.recording_id ? ' hover:text-[var(--text-accent)]' : '');
                        if (sample.recording_id) title.href = `/recordings/${sample.recording_id}`;
                        title.textContent = sample.source === 'legacy'
                            ? vt('voiceProfiles.legacy', 'Earlier voice profile')
                            : (sample.recording_title || vt('voiceProfiles.deletedRecording', 'Deleted recording'));
                        const meta = document.createElement('span');
                        meta.className = 'block truncate text-[var(--text-muted)]';
                        const parts = [];
                        if (sample.label) parts.push(sample.label);
                        if (sample.speech_seconds != null) parts.push(formatSeconds(sample.speech_seconds));
                        parts.push(sample.source === 'auto' ? vt('voiceProfiles.auto', 'auto-labeled')
                                 : sample.source === 'legacy' ? vt('voiceProfiles.legacyWeight', `weight ${sample.weight}`, { count: sample.weight })
                                 : vt('voiceProfiles.confirmed', 'confirmed'));
                        if (!sample.in_current_space) parts.push(vt('voiceProfiles.anotherModel', 'another model'));
                        meta.textContent = parts.join(' · ');
                        info.appendChild(title);
                        info.appendChild(meta);
                        const remove = document.createElement('button');
                        remove.className = 'p-1 text-[var(--text-muted)] hover:text-[var(--text-danger)] rounded flex-shrink-0';
                        remove.title = vt('voiceProfiles.remove', 'Remove this sample');
                        remove.setAttribute('aria-label', remove.title);
                        remove.innerHTML = '<i class="fas fa-times"></i>';
                        remove.addEventListener('click', async () => {
                            remove.disabled = true;
                            try {
                                const csrf = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                                // The pre-sample profile has no row of its own: removing it
                                // clears the profile.
                                const r = sample.id == null
                                    ? await fetch(`/speakers/${speaker.id}/clear_embeddings`, {
                                        method: 'POST', headers: csrf ? { 'X-CSRFToken': csrf } : {} })
                                    : await fetch(`/speakers/${speaker.id}/voice_samples/${sample.id}`, {
                                        method: 'DELETE', headers: csrf ? { 'X-CSRFToken': csrf } : {} });
                                const body = await r.json();
                                if (!r.ok) throw new Error(body.error || tf('errors.serverErrorStatus', `HTTP ${r.status}`, { status: r.status }));
                                const voice = body.summary || { sample_count: 0, current_space_samples: 0, variant_count: 0, other_space_samples: 0 };
                                Object.assign(speaker, body.speaker || {}, { voice });
                                const summaryEl = card.querySelector('.voice-summary-text');
                                if (summaryEl) summaryEl.textContent = voiceSummaryText(speaker);
                                await renderVoiceSamples(speaker, container, card);
                            } catch (error) {
                                remove.disabled = false;
                                showToast(error.message, 'error');
                            }
                        });
                        row.appendChild(info);
                        row.appendChild(remove);
                        container.appendChild(row);
                    });
                } catch (error) {
                    container.innerHTML = '';
                    const err = document.createElement('p');
                    err.className = 'text-[10px] text-[var(--text-danger)]';
                    err.textContent = error.message;
                    container.appendChild(err);
                }
            }

            async function toggleSpeakerSnippets(speakerId, button, container) {
                const isExpanded = !container.classList.contains('hidden');
                const chevron = button.querySelector('.fa-chevron-down');

                if (isExpanded) {
                    container.classList.add('hidden');
                    chevron.classList.remove('rotate-180');
                    // Pause all audio players in this container
                    container.querySelectorAll('audio').forEach(audio => audio.pause());
                    return;
                }

                // Expand and load snippets
                container.classList.remove('hidden');
                chevron.classList.add('rotate-180');

                const loadingEl = container.querySelector('.snippets-loading');
                const contentEl = container.querySelector('.snippets-content');

                loadingEl.classList.remove('hidden');
                contentEl.classList.add('hidden');

                try {
                    const response = await fetch(`/speakers/${speakerId}/snippets?limit=3`);
                    if (!response.ok) throw new Error('Failed to load snippets');

                    const data = await response.json();
                    const snippets = data.snippets || [];

                    loadingEl.classList.add('hidden');
                    contentEl.classList.remove('hidden');

                    if (snippets.length === 0) {
                        contentEl.innerHTML = safeHtml`
                            <div class="text-xs text-[var(--text-muted)] text-center py-3 px-2">
                                <i class="fas fa-info-circle mb-2 text-[var(--text-accent)]"></i>
                                <p class="mb-1">${tf('account.speakersTab.noVoiceSamples', 'No voice samples found')}</p>
                                <p class="text-[10px] leading-relaxed">${tf('account.speakersTab.noVoiceSamplesHint', 'Voice samples are saved when you name speakers in recordings')}</p>
                            </div>
                        `;
                    } else {
                        contentEl.innerHTML = safeHtml`
                            <div class="space-y-2 mt-2">
                                ${snippets.map((snippet, idx) => safeHtml`
                                    <div class="bg-[var(--bg-secondary)] p-2 rounded border border-[var(--border-secondary)]">
                                        <!-- Compact audio player -->
                                        <div class="flex items-center gap-2">
                                            <div
                                                class="flex items-center justify-center w-5 h-5 rounded-full bg-[var(--bg-accent)] text-[var(--text-accent)] text-[10px] font-medium flex-shrink-0 cursor-help"
                                                title="${snippet.recording_title}">
                                                ${idx + 1}
                                            </div>
                                            <div class="snippet-audio-container">
                                                <button class="snippet-audio-btn snippet-play-btn" data-audio-id="snippet-${speakerId}-${idx}">
                                                    <i class="fas fa-play"></i>
                                                </button>
                                                <div class="snippet-audio-progress" data-audio-id="snippet-${speakerId}-${idx}">
                                                    <div class="snippet-audio-progress-bar"></div>
                                                </div>
                                                <div class="snippet-audio-time">
                                                    <span class="snippet-current-time">0:00</span>
                                                </div>
                                                <audio
                                                    class="snippet-audio"
                                                    id="snippet-${speakerId}-${idx}"
                                                    preload="none"
                                                    src="/speakers/snippet-audio/${snippet.recording_id}?start=${snippet.start_time}&duration=${snippet.duration}">
                                                </audio>
                                            </div>
                                        </div>
                                    </div>
                                `)}
                            </div>
                        `;

                        // Initialize custom audio players
                        initSnippetAudioPlayers(contentEl, speakerId);
                    }
                } catch (error) {
                    console.error('Error loading snippets:', error);
                    loadingEl.classList.add('hidden');
                    contentEl.classList.remove('hidden');
                    contentEl.innerHTML = safeHtml`<p class="text-xs text-[var(--text-danger)] text-center py-2">${tf('speakersManagement.failedToLoadSnippets', 'Couldn\'t load snippets')}</p>`;
                }
            }

            // Initialize custom audio players for snippets
            function initSnippetAudioPlayers(container, speakerId) {
                const savedVolume = window.vueApp?.playerVolume ?? 1.0;

                container.querySelectorAll('.snippet-audio').forEach(audio => {
                    const audioId = audio.id;
                    const playBtn = container.querySelector(`.snippet-play-btn[data-audio-id="${CSS.escape(String(audioId))}"]`);
                    const progressBar = container.querySelector(`.snippet-audio-progress[data-audio-id="${CSS.escape(String(audioId))}"]`);
                    const progressFill = progressBar.querySelector('.snippet-audio-progress-bar');
                    const timeDisplay = playBtn.closest('.snippet-audio-container').querySelector('.snippet-current-time');
                    const icon = playBtn.querySelector('i');

                    // Set volume
                    audio.volume = savedVolume;

                    // Play/pause button
                    playBtn.addEventListener('click', () => {
                        if (audio.paused) {
                            // Pause all other snippet audios
                            container.querySelectorAll('.snippet-audio').forEach(otherAudio => {
                                if (otherAudio !== audio && !otherAudio.paused) {
                                    otherAudio.pause();
                                }
                            });
                            audio.play();
                        } else {
                            audio.pause();
                        }
                    });

                    // Update play/pause icon
                    audio.addEventListener('play', () => {
                        icon.classList.remove('fa-play');
                        icon.classList.add('fa-pause');
                    });

                    audio.addEventListener('pause', () => {
                        icon.classList.remove('fa-pause');
                        icon.classList.add('fa-play');
                    });

                    // Update progress and time
                    audio.addEventListener('timeupdate', () => {
                        if (audio.duration) {
                            const percent = (audio.currentTime / audio.duration) * 100;
                            progressFill.style.width = percent + '%';
                            timeDisplay.textContent = formatTime(audio.currentTime);
                        }
                    });

                    // Reset on end
                    audio.addEventListener('ended', () => {
                        progressFill.style.width = '0%';
                        timeDisplay.textContent = '0:00';
                        icon.classList.remove('fa-pause');
                        icon.classList.add('fa-play');
                    });

                    // Seek by clicking progress bar
                    progressBar.addEventListener('click', (e) => {
                        const rect = progressBar.getBoundingClientRect();
                        const percent = (e.clientX - rect.left) / rect.width;
                        audio.currentTime = percent * audio.duration;
                    });
                });

                // Helper to format time
                function formatTime(seconds) {
                    const mins = Math.floor(seconds / 60);
                    const secs = Math.floor(seconds % 60);
                    return `${mins}:${secs.toString().padStart(2, '0')}`;
                }
            }

            // Update bulk operation buttons based on checkboxes
            function updateBulkOperationButtons() {
                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                const count = checkboxes.length;

                // Update all merge buttons
                document.querySelectorAll('.bulk-merge-btn').forEach(btn => {
                    btn.disabled = count < 2;
                    const btnText = btn.querySelector('span');
                    if (btnText) {
                        btnText.textContent = count >= 2
                            ? tf('account.speakersTab.mergeCount', `Merge (${count})`, { count })
                            : tf('account.speakersTab.merge', 'Merge');
                    }
                });

                // Update all delete buttons
                document.querySelectorAll('.bulk-delete-btn').forEach(btn => {
                    btn.disabled = count === 0;
                    const btnText = btn.querySelector('span');
                    if (btnText) {
                        btnText.textContent = count > 0
                            ? tf('account.speakersTab.deleteCount', `Delete (${count})`, { count })
                            : tf('common.delete', 'Delete');
                    }
                });

                // Update all clear profile buttons
                document.querySelectorAll('.bulk-clear-btn').forEach(btn => {
                    btn.disabled = count === 0;
                    const btnText = btn.querySelector('span');
                    if (btnText) {
                        btnText.textContent = count > 0
                            ? tf('account.speakersTab.clearCount', `Clear (${count})`, { count })
                            : tf('account.speakersTab.clearProfiles', 'Clear profiles');
                    }
                });

                // Update speaker counts (respect active filter)
                const searchInput = document.getElementById('speakerSearchInput');
                const currentFilter = searchInput ? searchInput.value.trim() : '';
                if (!currentFilter) {
                    document.querySelectorAll('.speakers-count').forEach(el => {
                        el.textContent = speakersTabData.length;
                    });
                }

                // Update select-all checkboxes state
                const allCheckboxes = document.querySelectorAll('.speaker-select-checkbox');
                const checkedCheckboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                const allSelected = allCheckboxes.length === checkedCheckboxes.length && allCheckboxes.length > 0;
                document.querySelectorAll('.select-all-checkbox').forEach(cb => {
                    cb.checked = allSelected;
                });
            }

            // Filter speakers by name
            function filterSpeakers(query) {
                const cards = document.querySelectorAll('#speakersTabGrid > div[data-speaker-name]');
                const lowerQuery = query.toLowerCase().trim();
                let visibleCount = 0;

                cards.forEach(card => {
                    const match = !lowerQuery || card.dataset.speakerName.includes(lowerQuery);
                    card.style.display = match ? '' : 'none';
                    if (match) visibleCount++;
                });

                const total = speakersTabData.length;
                const label = lowerQuery
                    ? tf('account.speakersTab.filteredCount', `${visibleCount} of ${total}`, { visible: visibleCount, total })
                    : `${total}`;
                document.querySelectorAll('.speakers-count').forEach(el => {
                    el.textContent = label;
                });
            }

            document.getElementById('speakerSearchInput').addEventListener('input', (e) => {
                filterSpeakers(e.target.value);
            });

            // Handle checkbox changes
            document.addEventListener('change', (e) => {
                // Handle select-all checkboxes
                if (e.target.classList.contains('select-all-checkbox')) {
                    const checkboxes = document.querySelectorAll('#speakersTabGrid > div[data-speaker-name]:not([style*="display: none"]) .speaker-select-checkbox');
                    checkboxes.forEach(cb => cb.checked = e.target.checked);
                    // Also uncheck hidden cards when unchecking all
                    if (!e.target.checked) {
                        document.querySelectorAll('.speaker-select-checkbox').forEach(cb => cb.checked = false);
                    }
                    // Sync all select-all checkboxes
                    document.querySelectorAll('.select-all-checkbox').forEach(cb => {
                        cb.checked = e.target.checked;
                    });
                    updateBulkOperationButtons();
                } else if (e.target.classList.contains('speaker-select-checkbox')) {
                    updateBulkOperationButtons();
                }
            });

            // Handle bulk operation button clicks
            document.addEventListener('click', (e) => {
                const btn = e.target.closest('.bulk-delete-btn, .bulk-clear-btn, .bulk-merge-btn');
                if (!btn) return;

                if (btn.classList.contains('bulk-delete-btn')) {
                    deleteSelectedSpeakers();
                } else if (btn.classList.contains('bulk-clear-btn')) {
                    clearSelectedVoiceProfiles();
                } else if (btn.classList.contains('bulk-merge-btn')) {
                    openMergeSpeakersModal();
                }
            });

            // Track selected target speaker for merge
            let mergeTargetSpeakerId = null;

            // Open merge modal
            async function openMergeSpeakersModal() {
                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                if (checkboxes.length < 2) {
                    showToast(tf('account.speakersTab.selectTwoToMerge', 'Select at least 2 speakers to merge'), 'error');
                    return;
                }

                const selectedSpeakers = Array.from(checkboxes).map(cb => ({
                    id: parseInt(cb.dataset.speakerId),
                    name: cb.dataset.speakerName
                }));

                const modal = document.getElementById('mergeSpeakersModal');
                const list = document.getElementById('mergeSpeakersList');
                const executeBtn = document.getElementById('executeMergeBtn');

                // Reset target selection
                mergeTargetSpeakerId = null;
                executeBtn.disabled = true;

                // Populate list with clickable cards
                list.innerHTML = safeHtml`${selectedSpeakers.map(s => safeHtml`
                    <div class="merge-speaker-card flex items-center justify-between px-4 py-3 bg-[var(--bg-tertiary)] hover:bg-[var(--bg-primary)] border-2 border-transparent rounded-lg cursor-pointer transition-all"
                         data-speaker-id="${s.id}">
                        <div class="flex items-center">
                            <i class="fas fa-user text-[var(--text-accent)] mr-3"></i>
                            <span class="text-[var(--text-primary)] font-medium">${s.name}</span>
                        </div>
                        <i class="fas fa-check text-green-500 text-lg hidden check-icon"></i>
                    </div>
                `)}`;

                // Add click handlers to speaker cards
                list.querySelectorAll('.merge-speaker-card').forEach(card => {
                    card.addEventListener('click', function() {
                        // Remove selection from all cards
                        list.querySelectorAll('.merge-speaker-card').forEach(c => {
                            c.classList.remove('border-green-500', 'bg-[var(--bg-accent)]', 'bg-opacity-10');
                            c.querySelector('.check-icon').classList.add('hidden');
                        });

                        // Select this card
                        this.classList.add('border-green-500', 'bg-[var(--bg-accent)]', 'bg-opacity-10');
                        this.querySelector('.check-icon').classList.remove('hidden');

                        mergeTargetSpeakerId = parseInt(this.dataset.speakerId);
                        executeBtn.disabled = false;
                    });
                });

                modal.classList.remove('hidden');
            }

            // Execute speaker merge
            async function executeSpeakerMerge() {
                const targetId = mergeTargetSpeakerId;

                if (!targetId) {
                    showToast(tf('account.speakersTab.selectTarget', 'Select which speaker to keep'), 'error');
                    return;
                }

                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                const allIds = Array.from(checkboxes).map(cb => parseInt(cb.dataset.speakerId));
                const sourceIds = allIds.filter(id => id !== targetId);

                if (sourceIds.length === 0) {
                    showToast(tf('account.speakersTab.noSourceSpeakers', 'No source speakers to merge'), 'error');
                    return;
                }

                try {
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');

                    const response = await fetch('/speakers/merge', {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': csrfToken
                        },
                        body: JSON.stringify({
                            target_id: targetId,
                            source_ids: sourceIds
                        })
                    });

                    const data = await response.json();
                    if (!response.ok) throw new Error(data.error || tf('speakersManagement.mergeFailed', 'Couldn\'t merge speakers'));

                    showToast(data.message || tf('speakersManagement.mergeSuccess', 'Speakers merged'));
                    document.getElementById('mergeSpeakersModal').classList.add('hidden');

                    // Reload speakers - reset flag to force reload
                    speakersTabLoaded = false;
                    await loadSpeakersTab();
                } catch (error) {
                    console.error('Error merging speakers:', error);
                    showToast(tf('account.speakersTab.mergeFailedWithError', `Failed to merge speakers: ${error.message}`, { error: error.message }), 'error');
                }
            }

            // Open delete selected speakers modal
            function deleteSelectedSpeakers() {
                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                if (checkboxes.length === 0) {
                    showToast(tf('account.speakersTab.selectToDelete', 'Select speakers to delete'), 'error');
                    return;
                }

                const selectedSpeakers = Array.from(checkboxes).map(cb => ({
                    id: parseInt(cb.dataset.speakerId),
                    name: cb.dataset.speakerName
                }));

                const modal = document.getElementById('deleteSelectedSpeakersModal');
                const countEl = document.getElementById('deleteSelectedCount');
                const listEl = document.getElementById('deleteSelectedSpeakersList');

                // Update count
                countEl.textContent = selectedSpeakers.length;

                // Populate list
                listEl.innerHTML = safeHtml`${selectedSpeakers.map(s => safeHtml`
                    <div class="flex items-center px-3 py-2 bg-[var(--bg-secondary)] rounded border border-[var(--border-secondary)]">
                        <i class="fas fa-user text-[var(--text-accent)] mr-2"></i>
                        <span class="text-[var(--text-primary)]">${s.name}</span>
                    </div>
                `)}`;

                modal.classList.remove('hidden');
            }

            // Execute deletion of selected speakers
            async function executeDeleteSelectedSpeakers() {
                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                const selectedSpeakers = Array.from(checkboxes).map(cb => ({
                    id: parseInt(cb.dataset.speakerId),
                    name: cb.dataset.speakerName
                }));

                // Hide modal
                document.getElementById('deleteSelectedSpeakersModal').classList.add('hidden');

                try{
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                    const headers = csrfToken ? { 'X-CSRFToken': csrfToken } : {};

                    const deletePromises = selectedSpeakers.map(speaker =>
                        fetch(`/speakers/${speaker.id}`, {
                            method: 'DELETE',
                            headers: headers
                        })
                    );

                    const results = await Promise.allSettled(deletePromises);
                    const failures = results.filter(result => result.status === 'rejected');

                    if (failures.length > 0) {
                        console.error('Some speakers failed to delete:', failures);
                        showToast(tf('account.speakersTab.bulkDeleteFailures', `${failures.length} speaker(s) failed to delete`, { count: failures.length }), 'error');
                    }

                    // Reset and reload
                    speakersTabLoaded = false;
                    await loadSpeakersTab();

                    const successCount = results.length - failures.length;
                    if (successCount > 0) {
                        showToast(tf('account.speakersTab.bulkDeleted', `${successCount} speaker(s) deleted successfully`, { count: successCount }));
                    }
                } catch (error) {
                    console.error('Error deleting speakers:', error);
                    showToast(tf('account.speakersTab.bulkDeleteFailed', `Failed to delete speakers: ${error.message}`, { error: error.message }), 'error');
                }
            }

            // Open clear voice profiles modal
            function clearSelectedVoiceProfiles() {
                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                if (checkboxes.length === 0) {
                    showToast(tf('account.speakersTab.selectToClear', 'Select the speakers whose voice profiles you want to clear'), 'error');
                    return;
                }

                const selectedSpeakers = Array.from(checkboxes).map(cb => ({
                    id: parseInt(cb.dataset.speakerId),
                    name: cb.dataset.speakerName
                }));

                const modal = document.getElementById('clearVoiceProfilesModal');
                const countEl = document.getElementById('clearVoiceProfilesCount');
                const listEl = document.getElementById('clearVoiceProfilesList');

                // Update count
                countEl.textContent = selectedSpeakers.length;

                // Populate list
                listEl.innerHTML = safeHtml`${selectedSpeakers.map(s => safeHtml`
                    <div class="flex items-center px-3 py-2 bg-[var(--bg-secondary)] rounded border border-[var(--border-secondary)]">
                        <i class="fas fa-user text-[var(--text-accent)] mr-2"></i>
                        <span class="text-[var(--text-primary)]">${s.name}</span>
                    </div>
                `)}`;

                modal.classList.remove('hidden');
            }

            // Execute clearing voice profiles
            async function executeClearVoiceProfiles() {
                const checkboxes = document.querySelectorAll('.speaker-select-checkbox:checked');
                const selectedSpeakers = Array.from(checkboxes).map(cb => ({
                    id: parseInt(cb.dataset.speakerId),
                    name: cb.dataset.speakerName
                }));

                // Hide modal
                document.getElementById('clearVoiceProfilesModal').classList.add('hidden');

                try {
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');

                    const clearPromises = selectedSpeakers.map(speaker =>
                        fetch(`/speakers/${speaker.id}/clear_embeddings`, {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': csrfToken
                            }
                        })
                    );

                    const results = await Promise.allSettled(clearPromises);
                    const failures = results.filter(result => result.status === 'rejected');

                    if (failures.length > 0) {
                        console.error('Some voice profiles failed to clear:', failures);
                        showToast(tf('account.speakersTab.bulkClearFailures', `${failures.length} voice profile(s) failed to clear`, { count: failures.length }), 'error');
                    }

                    // Reset and reload
                    speakersTabLoaded = false;
                    await loadSpeakersTab();

                    const successCount = results.length - failures.length;
                    if (successCount > 0) {
                        showToast(tf('account.speakersTab.bulkCleared', `${successCount} voice profile(s) cleared successfully`, { count: successCount }));
                    }
                } catch (error) {
                    console.error('Error clearing voice profiles:', error);
                    showToast(tf('account.speakersTab.bulkClearFailed', `Failed to clear voice profiles: ${error.message}`, { error: error.message }), 'error');
                }
            }

            async function loadSystemInfo() {
                try {
                    const response = await fetchSystemInfo();
                    if (!response.ok) {
                        throw new Error(tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                    }
                    
                    const data = await response.json();
                    
                    // Update version in multiple places
                    document.getElementById('system-version').textContent = data.version;
                    
                    // Update LLM info. Service addresses come only to administrators
                    // (#499); for everyone else the Endpoint rows are hidden.
                    const showEndpoint = (id, value) => {
                        const el = document.getElementById(id);
                        if (value) el.textContent = value;
                        else el.parentElement.style.display = 'none';
                    };
                    showEndpoint('llm-endpoint', data.llm_endpoint);
                    document.getElementById('llm-model').textContent = data.llm_model;
                    
                    // Update Speech Recognition info
                    // Display model name from connector info, with fallback
                    const transcriptionModel = data.transcription?.model || data.transcription?.connector || 'whisper-1';
                    document.getElementById('transcription-model').textContent = transcriptionModel;
                    // Show the active transcription endpoint (ASR or OpenAI depending on config)
                    showEndpoint('transcription-endpoint', data.transcription_endpoint || data.whisper_endpoint);
                } catch (error) {
                    document.getElementById('system-version').textContent = tf('account.loadFailed', 'Couldn\'t load');
                    document.getElementById('llm-endpoint').textContent = tf('account.loadFailed', 'Couldn\'t load');
                    document.getElementById('llm-model').textContent = tf('account.loadFailed', 'Couldn\'t load');
                    document.getElementById('transcription-model').textContent = tf('account.loadFailed', 'Couldn\'t load');
                    document.getElementById('transcription-endpoint').textContent = tf('account.loadFailed', 'Couldn\'t load');
                }
            }

            async function loadShares() {
                sharesContainer.innerHTML = '<div class="text-center"><i class="fas fa-spinner fa-spin text-2xl"></i></div>';
                try {
                    // Public links, recordings shared with people and groups,
                    // and recordings shared with this user (#416).
                    const response = await fetch('/api/shares/overview');
                    const overview = await response.json();
                    if (!response.ok) throw new Error(overview.error || tf('account.loadFailed', 'Couldn\'t load'));
                    const shares = overview.public_links || [];

                    sharesContainer.innerHTML = '';
                    const section = (icon, title) => {
                        const el = document.createElement('section');
                        el.className = 'space-y-3';
                        el.innerHTML = safeHtml`<h3 class="text-lg font-medium text-[var(--text-secondary)] flex items-center gap-2"><i class="fas ${icon}"></i>${title}</h3>`;
                        sharesContainer.appendChild(el);
                        return el;
                    };
                    const empty = (el, text) => {
                        const p = document.createElement('p');
                        p.className = 'text-sm text-[var(--text-muted)]';
                        p.textContent = text;
                        el.appendChild(p);
                    };
                    const permissions = (item) => (item.can_edit ? t('sharedTranscripts.canEdit') : t('sharedTranscripts.canView'))
                        + (item.can_reshare ? ' · ' + t('sharedTranscripts.canReshare') : '')
                        + (item.source && item.source.type !== 'manual'
                            ? ' · ' + t(item.source.type === 'group_tag' ? 'sharedTranscripts.viaGroupTag' : 'sharedTranscripts.viaGroupFolder', { name: item.source.name || '' })
                            : '');

                    const publicSection = section('fa-link', t('sharedTranscripts.publicLinks'));
                    if (shares.length === 0) empty(publicSection, t('sharedTranscripts.noPublicLinks'));

                    if (overview.internal_sharing_enabled) {
                        const peopleSection = section('fa-user-friends', t('sharedTranscripts.peopleAndGroups'));
                        if (!(overview.shared_by_me || []).length) empty(peopleSection, t('sharedTranscripts.noInternalShares'));
                        (overview.shared_by_me || []).forEach(entry => {
                            const card = document.createElement('div');
                            // Wide screens: the recording on the left, its people on the right.
                            card.className = 'bg-[var(--bg-tertiary)] px-4 py-3 rounded-lg border border-[var(--border-primary)] lg:grid lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)] lg:gap-x-6 lg:items-start';
                            card.innerHTML = safeHtml`<a href="/recordings/${entry.recording_id}" dir="auto" class="font-semibold hover:underline block truncate lg:py-2" title="${entry.recording_title}">${entry.recording_title}</a>
                                <ul class="mt-2 lg:mt-0 divide-y divide-[var(--border-primary)]">${entry.recipients.map(p => safeHtml`
                                    <li class="py-2" data-share-row="${p.share_id}">
                                        <div class="flex items-center justify-between gap-3">
                                        <div class="min-w-0"><p class="text-sm font-medium">${p.username || ''}</p>
                                        <p class="share-permissions-text text-xs text-[var(--text-muted)]">${permissions(p)}</p></div>
                                        ${p.revocable
                                            ? safeHtml`<div class="flex items-center gap-2 flex-shrink-0">${p.permissions_editable
                                                    ? safeHtml`<button type="button" data-share-id="${p.share_id}" aria-label="${t('sharing.changePermissionsFor', { name: p.username || '' })}" class="change-permissions-btn text-sm px-2 py-1 rounded border border-[var(--border-secondary)] hover:bg-[var(--bg-secondary)]"><i class="fas fa-user-cog mr-1" aria-hidden="true"></i>${t('sharing.changePermissions')}</button>`
                                                    : ''}<button data-internal-share-id="${p.share_id}" class="revoke-internal-btn text-sm px-2 py-1 rounded border border-[var(--border-secondary)] hover:bg-[var(--bg-secondary)]"><i class="fas fa-user-times mr-1"></i>${t('sharedTranscripts.revoke')}</button></div>`
                                            : safeHtml`<span class="text-xs text-[var(--text-muted)] text-right max-w-[12rem]">${t('sharedTranscripts.groupShareNote')}</span>`}
                                        </div>
                                    </li>`)}</ul>`;
                            // The flags and the grantor's own ceiling, for changing a share in place (D#517)
                            entry.recipients.forEach(p => {
                                const btn = card.querySelector(`.change-permissions-btn[data-share-id="${CSS.escape(String(p.share_id))}"]`);
                                if (btn) btn.addEventListener('click', () => openPermissionEditor(card, p, entry.grantable || {}));
                            });
                            peopleSection.appendChild(card);
                        });

                        const withMeSection = section('fa-inbox', t('sharedTranscripts.sharedWithMe'));
                        if (!(overview.shared_with_me || []).length) empty(withMeSection, t('sharedTranscripts.nothingSharedWithMe'));
                        (overview.shared_with_me || []).forEach(item => {
                            const row = document.createElement('div');
                            row.className = 'bg-[var(--bg-tertiary)] px-4 py-3 rounded-lg border border-[var(--border-primary)] flex items-center justify-between gap-3';
                            const from = item.owner_username ? t('sharedTranscripts.fromOwner', { name: item.owner_username }) + ' · ' : '';
                            row.innerHTML = safeHtml`<div class="min-w-0"><a href="/recordings/${item.recording_id}" dir="auto" class="font-semibold hover:underline">${item.recording_title}</a>
                                <p class="text-xs text-[var(--text-muted)]">${from + permissions(item)} · ${formatInstant(item.created_at)}</p></div>`;
                            withMeSection.appendChild(row);
                        });
                    }

                    document.querySelectorAll('.revoke-internal-btn').forEach(btn => {
                        btn.addEventListener('click', handleRevokeInternalShare);
                    });

                    shares.forEach(share => {
                        const shareEl = document.createElement('div');
                        // One row per link on wide screens: title and date, the
                        // content choices, the link, delete. Stacked when narrow.
                        shareEl.className = 'bg-[var(--bg-tertiary)] px-4 py-3 rounded-lg border border-[var(--border-primary)] grid grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-3 items-center lg:grid-cols-[minmax(0,3fr)_auto_minmax(0,2fr)_auto]';
                        shareEl.innerHTML = safeHtml`
                            <div class="min-w-0 order-1">
                                <a href="/recordings/${share.recording_id}" dir="auto" class="font-semibold hover:underline block truncate" title="${share.recording_title}">${share.recording_title}</a>
                                <p class="text-sm text-[var(--text-muted)]">${t('sharedTranscripts.sharedOn')}: ${formatInstant(share.created_at)}</p>
                            </div>
                            <div class="order-3 col-span-2 lg:order-2 lg:col-span-1 flex flex-wrap gap-x-4 gap-y-2 max-w-xs">
                                <label class="flex items-center text-sm">
                                    <input type="checkbox" data-share-id="${share.id}" data-share-prop="share_summary" class="share-checkbox h-4 w-4 rounded border-[var(--border-secondary)] text-[var(--text-accent)] focus:ring-[var(--border-focus)]" ${share.share_summary ? 'checked' : ''}>
                                    <span class="ml-2">${t('sharedTranscripts.shareSummary')}</span>
                                </label>
                                <label class="flex items-center text-sm">
                                    <input type="checkbox" data-share-id="${share.id}" data-share-prop="share_notes" class="share-checkbox h-4 w-4 rounded border-[var(--border-secondary)] text-[var(--text-accent)] focus:ring-[var(--border-focus)]" ${share.share_notes ? 'checked' : ''}>
                                    <span class="ml-2">${t('sharedTranscripts.shareNotes')}</span>
                                </label>
                                ${overview.can_share_attachments ? safeHtml`<label class="flex items-center text-sm">
                                    <input type="checkbox" data-share-id="${share.id}" data-share-prop="share_attachments" class="share-checkbox h-4 w-4 flex-shrink-0 rounded border-[var(--border-secondary)] text-[var(--text-accent)] focus:ring-[var(--border-focus)]" ${share.share_attachments ? 'checked' : ''}>
                                    <span class="ml-2">${t('attachments.share')}</span>
                                </label>` : ''}
                            </div>
                            <div class="order-4 col-span-2 lg:order-3 lg:col-span-1 relative min-w-0">
                                <input value="${pageData.urlRoot}share/${share.public_id}" readonly aria-label="${tf('sharedTranscripts.shareLinkFor', 'Share link for ' + share.recording_title, { title: share.recording_title })}" class="share-link-input w-full px-3 py-2 pr-12 bg-[var(--bg-input)] border border-[var(--border-secondary)] rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-[var(--border-accent)]">
                                <button class="copy-share-link-btn absolute right-1.5 top-1/2 -translate-y-1/2 w-7 h-7 flex items-center justify-center rounded bg-[var(--bg-button)] text-[var(--text-button)] hover:bg-[var(--bg-button-hover)] transition-colors" title="${t('buttons.copy')}">
                                    <i class="fas fa-copy text-xs"></i>
                                </button>
                            </div>
                            <button data-share-id="${share.id}" class="delete-share-btn order-2 lg:order-4 justify-self-end text-[var(--text-danger)] hover:opacity-80 p-1" title="${t('buttons.delete')}"><i class="fas fa-trash"></i></button>
                        `;
                        publicSection.appendChild(shareEl);
                    });

                    document.querySelectorAll('.delete-share-btn').forEach(btn => {
                        btn.addEventListener('click', handleDeleteShare);
                    });
                    document.querySelectorAll('.share-checkbox').forEach(box => {
                        box.addEventListener('change', handleUpdateShare);
                    });
                    document.querySelectorAll('.copy-share-link-btn').forEach(btn => {
                        btn.addEventListener('click', function(e) {
                            const button = e.currentTarget;
                            const input = button.previousElementSibling;

                            navigator.clipboard.writeText(input.value).then(() => {
                                const icon = button.querySelector('i');

                                // Change to success state
                                icon.className = 'fas fa-check text-xs';
                                button.style.transition = 'background-color 0.2s ease';
                                button.style.backgroundColor = 'var(--bg-success, #10b981)';

                                // Revert after delay
                                setTimeout(() => {
                                    button.style.backgroundColor = '';
                                    icon.className = 'fas fa-copy text-xs';
                                    setTimeout(() => {
                                        button.style.transition = '';
                                    }, 200);
                                }, 1500);
                            }).catch(err => {
                                console.error('Failed to copy:', err);
                            });
                        });
                    });

                } catch (error) {
                    // The message can come from the server: text, never markup (#623).
                    const failure = document.createElement('p');
                    failure.className = 'text-center text-[var(--text-danger)]';
                    failure.textContent = `${t('errors.loadingShares')}: ${error.message}`;
                    sharesContainer.replaceChildren(failure);
                }
            }

            // First click asks, second revokes (#416).
            // Change permissions of a manual share in place (D#517). A flag can be
            // switched on only when it is already on or the grantor holds it. The
            // owner of the recording only turns off what someone else granted.
            function openPermissionEditor(card, person, grantable) {
                const row = card.querySelector(`[data-share-row="${CSS.escape(String(person.share_id))}"]`);
                if (!row || row.querySelector('.permission-editor')) return;
                const box = (flag, label) => {
                    const disabled = !person[flag] && (person.permissions_lower_only || !grantable[flag]);
                    return safeHtml`<label class="flex items-center gap-2 text-sm"><input type="checkbox" data-flag="${flag}" class="h-4 w-4 rounded" ${person[flag] ? 'checked' : ''} ${disabled ? 'disabled' : ''}><span>${label}</span></label>`;
                };
                const editor = document.createElement('div');
                editor.className = 'permission-editor mt-2 space-y-1.5';
                editor.setAttribute('role', 'group');
                editor.setAttribute('aria-label', t('sharing.changePermissionsFor', { name: person.username || '' }));
                editor.innerHTML = safeHtml`${box('can_edit', t('unifiedShareModal.allowEditing'))}${box('can_reshare', t('unifiedShareModal.allowReshare'))}<div class="flex justify-end gap-2"><button type="button" class="perm-cancel text-sm px-2 py-1 rounded border border-[var(--border-secondary)] hover:bg-[var(--bg-secondary)]">${t('common.cancel')}</button><button type="button" class="perm-save text-sm px-2 py-1 rounded bg-[var(--bg-button)] text-[var(--text-button)] hover:bg-[var(--bg-button-hover)]">${t('common.save')}</button></div>`;
                row.appendChild(editor);
                editor.querySelector('input:not([disabled])')?.focus();
                editor.querySelector('.perm-cancel').addEventListener('click', () => editor.remove());
                editor.querySelector('.perm-save').addEventListener('click', async (event) => {
                    const saveButton = event.currentTarget;
                    const changes = {};
                    editor.querySelectorAll('input[data-flag]').forEach(input => {
                        if (input.checked !== Boolean(person[input.dataset.flag])) changes[input.dataset.flag] = input.checked;
                    });
                    if (!Object.keys(changes).length) { editor.remove(); return; }
                    saveButton.disabled = true;
                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const response = await fetch(`/api/internal-shares/${person.share_id}`, {
                            method: 'PATCH',
                            headers: Object.assign({ 'Content-Type': 'application/json' }, csrfToken ? { 'X-CSRFToken': csrfToken } : {}),
                            body: JSON.stringify(changes),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok) throw new Error(data.error || t('sharing.updateFailed'));
                        person.can_edit = Boolean(data.share.can_edit);
                        person.can_reshare = Boolean(data.share.can_reshare);
                        loadShares();
                        showToast(t('sharing.permissionsChanged'));
                    } catch (error) {
                        saveButton.disabled = false;
                        showToast(t('sharing.changePermissionsFailedWithError', { error: error.message }), 'error');
                    }
                });
            }

            async function handleRevokeInternalShare(event) {
                const button = event.currentTarget;
                if (!button.dataset.confirming) {
                    button.dataset.confirming = '1';
                    button.innerHTML = safeHtml`<i class="fas fa-user-times mr-1"></i>${t('sharedTranscripts.confirmRevoke')}`;
                    button.classList.add('text-[var(--text-danger)]');
                    return;
                }
                try {
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                    const response = await fetch(`/api/internal-shares/${button.dataset.internalShareId}`, {
                        method: 'DELETE',
                        headers: csrfToken ? { 'X-CSRFToken': csrfToken } : {},
                    });
                    if (!response.ok) throw new Error('Failed to revoke');
                    loadShares();
                } catch (error) {
                    alertDialog(t('sharedTranscripts.revokeFailed'));
                }
            }

            async function handleDeleteShare(event) {
                const shareId = event.currentTarget.dataset.shareId;
                if (!(await confirmDialog({ message: tf('dialogs.deleteShare.message', 'Delete this share link? The link stops working.'), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) return;
                
                try {
                    // Get CSRF token
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                    
                    const headers = {};
                    if (csrfToken) {
                        headers['X-CSRFToken'] = csrfToken;
                    }
                    
                    const response = await fetch(`/api/share/${shareId}`, { 
                        method: 'DELETE',
                        headers: headers
                    });
                    if (!response.ok) throw new Error('Failed to delete');
                    loadShares();
                } catch (error) {
                    alertDialog(tf('account.sharesTab.deleteFailed', 'Error deleting share.'));
                }
            }

            async function handleUpdateShare(event) {
                const input = event.currentTarget;
                const shareId = input.dataset.shareId;
                const prop = input.dataset.shareProp;
                const value = input.checked;
                input.disabled = true;

                try {
                    // Get CSRF token
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                    
                    const headers = { 'Content-Type': 'application/json' };
                    if (csrfToken) {
                        headers['X-CSRFToken'] = csrfToken;
                    }
                    
                    const response = await fetch(`/api/share/${shareId}`, {
                        method: 'PUT',
                        headers: headers,
                        body: JSON.stringify({ [prop]: value })
                    });
                    if (!response.ok) throw new Error('Failed to update');
                } catch (error) {
                    alertDialog(tf('account.sharesTab.updateFailed', 'Error updating share.'));
                    input.checked = !value;
                } finally {
                    input.disabled = false;
                }
            }

            // Backend INSTANT timestamps are naive UTC (see modules/utils/server-instant.js).
            function parseInstant(s) {
                return parseServerInstant(s);
            }
            function formatInstant(dateString) {
                if (!dateString) return '';
                const d = parseInstant(dateString);
                if (isNaN(d.getTime())) return dateString;
                return d.toLocaleString(window.i18n?.getIntlLocale?.());
            }

            // ---- AJAX form submission for the settings forms --------
            // Intercepts the three settings-tab forms (Account info,
            // Preferences, Custom Prompts) and submits them via fetch
            // + FormData so the page doesn't reload and the active tab
            // is preserved. Falls back to the browser's native submit
            // if fetch fails (network down etc.) so the user never
            // loses their edit. Give Prompt options its success message
            // here so a second submit handler cannot post the same form
            // again or report success after a validation error. The
            // message is a function, so it is translated when it is shown.
            // hooks.validate() runs before anything is sent and returns
            // the message of a problem, or nothing. hooks.rejected(data)
            // gets the JSON of a 4xx answer and returns true when it has
            // shown the error itself.
            function wireAjaxFormSubmit(formId, successMessage, hooks = {}) {
                const form = document.getElementById(formId);
                if (!form) return;
                form.addEventListener('submit', async (e) => {
                    e.preventDefault();
                    const problem = hooks.validate ? hooks.validate() : '';
                    if (problem) {
                        showToast(problem, 'error');
                        return;
                    }
                    const submitBtn = form.querySelector('[type=submit]')
                        || document.querySelector(`[form="${formId}"][type=submit]`);
                    if (submitBtn) submitBtn.disabled = true;
                    try {
                        const fd = new FormData(form);
                        const csrfToken = form.querySelector('[name=csrf_token]')?.value;
                        const response = await fetch(form.action || window.location.href, {
                            method: form.method || 'POST',
                            headers: {
                                'X-Requested-With': 'XMLHttpRequest',
                                ...(csrfToken ? { 'X-CSRFToken': csrfToken } : {})
                            },
                            body: fd,
                            credentials: 'same-origin'
                        });
                        if (response.status >= 400 && response.status < 500) {
                            // Validation rejection (e.g. a bad custom regex):
                            // surface the server's message inline instead of
                            // re-POSTing via the native-submit fallback, which
                            // reloaded the page, dropped the active tab, and
                            // double-submitted the invalid form.
                            let message = tf('account.saveSettingsFailed', `Could not save settings (HTTP ${response.status}).`, { status: response.status });
                            try {
                                const data = await response.json();
                                if (data && data.error) message = data.error;
                                if (data && hooks.rejected && hooks.rejected(data)) return;
                            } catch (_) { /* non-JSON body — keep generic message */ }
                            if (typeof showToast === 'function') {
                                showToast(message, 'error');
                            } else {
                                alertDialog(message);
                            }
                            return;
                        }
                        if (!response.ok) {
                            throw new Error(`HTTP ${response.status}`);
                        }
                        if (successMessage) showToast(successMessage(), 'success');
                    } catch (err) {
                        console.error('[settings save]', err);
                        // Network failure: fall back to a real submit
                        // so the user never loses their pending edits.
                        form.submit();
                    } finally {
                        if (submitBtn) submitBtn.disabled = false;
                    }
                });
            }
            wireAjaxFormSubmit('accountInfoForm');
            wireAjaxFormSubmit('preferencesForm');
            wireAjaxFormSubmit('customPromptsForm', () => tf('account.savedSuccess', 'Settings saved'), {
                validate: () => (correctionRules ? correctionRules.validate() : ''),
                rejected: (data) => Boolean(correctionRules && correctionRules.rejected(data)),
            });
            
            // Update footer with version. Writes the resolved string to
            // the --footer-version-text CSS variable on :root so every
            // .tab-footer's ::before pseudo-element picks it up
            // automatically — no markup duplication, no need to
            // refresh on tab switch.
            async function updateFooter() {
                try {
                    await updateFooterVersion(pageData.nowYear, { requireFooterText: true });
                } catch (error) {
                    console.log('Could not fetch version for footer');
                }
            }
            
            // Update footer on page load
            updateFooter();
        
        // The header's dark mode switch and user menu live in the shared
        // header (components/header-controls.html, static/js/global-header.js).
        
        // Change Password Modal functionality
        const changePasswordBtn = document.getElementById('changePasswordBtn');
        const changePasswordModal = document.getElementById('changePasswordModal');
        const closeModalBtn = document.getElementById('closeModalBtn');
        const cancelBtn = document.getElementById('cancelBtn');
        const changePasswordForm = document.getElementById('changePasswordForm');
        const newPasswordInput = document.getElementById('new_password');
        const confirmPasswordInput = document.getElementById('confirm_password');

        // Open modal (only if button exists)
        if (changePasswordBtn) {
            changePasswordBtn.addEventListener('click', () => {
                changePasswordModal.classList.remove('hidden');
                // Reset form
                changePasswordForm.reset();
            });
        }
        
        // Close modal functions
        function closeModal() {
            changePasswordModal.classList.add('hidden');
        }
        
        closeModalBtn.addEventListener('click', closeModal);
        cancelBtn.addEventListener('click', closeModal);
        
        // Close modal when clicking outside
        changePasswordModal.addEventListener('click', (event) => {
            if (event.target === changePasswordModal) {
                closeModal();
            }
        });
        
        // Form validation
        changePasswordForm.addEventListener('submit', (event) => {
            if (newPasswordInput.value !== confirmPasswordInput.value) {
                event.preventDefault();
                alertDialog(tf('account.passwordMismatch', 'New password and confirmation do not match.'));
            }
        });

        // Keep the modal functionality for backward compatibility if button still exists
        const manageSpeakersBtn = document.getElementById('manageSpeakersBtn');
        const manageSpeakersModal = document.getElementById('manageSpeakersModal');
        const closeSpeakersModalBtn = document.getElementById('closeSpeakersModalBtn');
        const closeSpeakersBtn = document.getElementById('closeSpeakersBtn');
        const deleteAllSpeakersBtn = document.getElementById('deleteAllSpeakersBtn');
        const deleteAllSpeakersModal = document.getElementById('deleteAllSpeakersModal');
        const cancelDeleteAllBtn = document.getElementById('cancelDeleteAllBtn');
        const confirmDeleteAllBtn = document.getElementById('confirmDeleteAllBtn');
        
        const speakersLoading = document.getElementById('speakersLoading');
        const speakersError = document.getElementById('speakersError');
        const speakersErrorMessage = document.getElementById('speakersErrorMessage');
        const speakersEmpty = document.getElementById('speakersEmpty');
        const speakersList = document.getElementById('speakersList');
        const speakersCount = document.getElementById('speakersCount');

        let speakers = [];

        // Open speakers modal only if button exists
        if (manageSpeakersBtn) {
            manageSpeakersBtn.addEventListener('click', () => {
                manageSpeakersModal.classList.remove('hidden');
                loadSpeakers();
            });
        }

        // Close speakers modal functions
        function closeSpeakersModal() {
            manageSpeakersModal.classList.add('hidden');
        }

        closeSpeakersModalBtn.addEventListener('click', closeSpeakersModal);
        closeSpeakersBtn.addEventListener('click', closeSpeakersModal);

        // Close modal when clicking outside
        manageSpeakersModal.addEventListener('click', (event) => {
            if (event.target === manageSpeakersModal) {
                closeSpeakersModal();
            }
        });

        // Load speakers from API
        async function loadSpeakers() {
            showLoadingState();
            
            try {
                const response = await fetch('/speakers');
                if (!response.ok) {
                    throw new Error(tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                }
                
                speakers = await response.json();
                displaySpeakers();
            } catch (error) {
                console.error('Error loading speakers:', error);
                showErrorState(error.message);
            }
        }

        // Show loading state
        function showLoadingState() {
            speakersLoading.classList.remove('hidden');
            speakersError.classList.add('hidden');
            speakersEmpty.classList.add('hidden');
            speakersList.classList.add('hidden');
        }

        // Show error state
        function showErrorState(message) {
            speakersLoading.classList.add('hidden');
            speakersError.classList.remove('hidden');
            speakersEmpty.classList.add('hidden');
            speakersList.classList.add('hidden');
            speakersErrorMessage.textContent = message;
            updateSpeakersCount(0);
        }

        // Display speakers
        function displaySpeakers() {
            speakersLoading.classList.add('hidden');
            speakersError.classList.add('hidden');
            
            if (speakers.length === 0) {
                speakersEmpty.classList.remove('hidden');
                speakersList.classList.add('hidden');
                deleteAllSpeakersBtn.disabled = true;
            } else {
                speakersEmpty.classList.add('hidden');
                speakersList.classList.remove('hidden');
                deleteAllSpeakersBtn.disabled = false;
                renderSpeakersList();
            }
            
            updateSpeakersCount(speakers.length);
        }

        // Render speakers list
        function renderSpeakersList() {
            speakersList.innerHTML = '';
            
            speakers.forEach(speaker => {
                const speakerItem = createSpeakerItem(speaker);
                speakersList.appendChild(speakerItem);
            });
        }

        // Create speaker item element
        function createSpeakerItem(speaker) {
            const div = document.createElement('div');
            div.className = 'flex items-center justify-between p-3 bg-[var(--bg-tertiary)] rounded-lg border border-[var(--border-primary)] hover:bg-[var(--bg-accent)] transition-colors duration-200';
            
            const createdDate = parseInstant(speaker.created_at).toLocaleDateString(window.i18n?.getIntlLocale?.());
            const lastUsedDate = parseInstant(speaker.last_used).toLocaleDateString(window.i18n?.getIntlLocale?.());
            
            div.innerHTML = safeHtml`
                <div class="flex-1">
                    <div class="flex items-center">
                        <i class="fas fa-user text-[var(--text-muted)] mr-2"></i>
                        <span class="font-medium text-[var(--text-primary)]">${speaker.name}</span>
                    </div>
                    <div class="text-xs text-[var(--text-muted)] mt-1">
                        ${tf('manageSpeakersModal.used', 'Used')} ${speaker.use_count} ${speaker.use_count !== 1 ? tf('manageSpeakersModal.times', 'times') : tf('speakersManagement.time', 'time')} • 
                        ${tf('manageSpeakersModal.lastUsed', 'Last used')}: ${lastUsedDate} • 
                        ${tf('manageSpeakersModal.created', 'Created')}: ${createdDate}
                    </div>
                </div>
                <button class="delete-speaker-btn ml-3 p-2 text-[var(--text-danger)] hover:bg-[var(--bg-danger-light)] rounded-md transition-colors duration-200" 
                        data-speaker-id="${speaker.id}" 
                        data-i18n-title="buttons.deleteSpeaker">
                    <i class="fas fa-trash text-sm"></i>
                </button>
            `;
            
            // Add delete functionality
            const deleteBtn = div.querySelector('.delete-speaker-btn');
            deleteBtn.addEventListener('click', () => deleteSpeaker(speaker.id, speaker.name));
            
            return div;
        }

        // Delete individual speaker
        async function deleteSpeaker(speakerId, speakerName) {
            await deleteSpeakerWithConfirm(speakerId, speakerName, () => {
                // Remove from local array
                speakers = speakers.filter(s => s.id !== speakerId);
                displaySpeakers();
            });
        }

        // Delete all speakers
        deleteAllSpeakersBtn.addEventListener('click', () => {
            deleteAllSpeakersModal.classList.remove('hidden');
        });

        // Cancel delete all
        cancelDeleteAllBtn.addEventListener('click', () => {
            deleteAllSpeakersModal.classList.add('hidden');
        });

        // Close delete all modal when clicking outside
        deleteAllSpeakersModal.addEventListener('click', (event) => {
            if (event.target === deleteAllSpeakersModal) {
                deleteAllSpeakersModal.classList.add('hidden');
            }
        });

        // Confirm delete all speakers
        confirmDeleteAllBtn.addEventListener('click', async () => {
            deleteAllSpeakersModal.classList.add('hidden');
            
            try {
                // Get CSRF token
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                
                const headers = {};
                if (csrfToken) {
                    headers['X-CSRFToken'] = csrfToken;
                }
                
                // Delete all speakers one by one
                const deletePromises = speakers.map(speaker => 
                    fetch(`/speakers/${speaker.id}`, { 
                        method: 'DELETE',
                        headers: headers
                    })
                );
                
                const results = await Promise.allSettled(deletePromises);
                
                // Check for any failures
                const failures = results.filter(result => result.status === 'rejected');
                if (failures.length > 0) {
                    console.error('Some speakers failed to delete:', failures);
                    showToast(tf('account.speakersTab.bulkDeleteFailures', `${failures.length} speaker(s) failed to delete`, { count: failures.length }), 'error');
                }
                
                // Reload speakers list
                await loadSpeakers();
                showToast(speakers.length === 0
                    ? tf('account.speakersTab.allDeleted', 'All speakers deleted')
                    : tf('account.speakersTab.bulkDeleted', `${results.length - failures.length} speaker(s) deleted successfully`, { count: results.length - failures.length }));
            } catch (error) {
                console.error('Error deleting all speakers:', error);
                showToast(tf('account.speakersTab.bulkDeleteFailed', `Failed to delete speakers: ${error.message}`, { error: error.message }), 'error');
            }
        });

        // Update speakers count
        function updateSpeakersCount(count) {
            speakersCount.textContent = count;
        }

        // ===== MODAL TAB SWITCHING =====
        function switchModalTab(navId, tabClass, contentClass, targetTabId) {
            const nav = document.getElementById(navId);
            if (!nav) return;
            // Update tab buttons
            nav.querySelectorAll('.' + tabClass).forEach(btn => {
                if (btn.dataset.tab === targetTabId) {
                    btn.classList.add('active', 'border-[var(--border-focus)]', 'text-[var(--text-accent)]');
                    btn.classList.remove('border-transparent', 'text-[var(--text-muted)]');
                } else {
                    btn.classList.remove('active', 'border-[var(--border-focus)]', 'text-[var(--text-accent)]');
                    btn.classList.add('border-transparent', 'text-[var(--text-muted)]');
                }
            });
            // Show/hide tab content
            document.querySelectorAll('.' + contentClass).forEach(panel => {
                panel.classList.toggle('hidden', panel.id !== targetTabId);
            });
        }

        // Attach tab click handlers for tag modal
        document.getElementById('tagModalTabs')?.addEventListener('click', function(e) {
            const btn = e.target.closest('.tag-modal-tab');
            if (btn && btn.dataset.tab) {
                switchModalTab('tagModalTabs', 'tag-modal-tab', 'tag-modal-tab-content', btn.dataset.tab);
            }
        });

        // Attach tab click handlers for folder modal
        document.getElementById('folderModalTabs')?.addEventListener('click', function(e) {
            const btn = e.target.closest('.folder-modal-tab');
            if (btn && btn.dataset.tab) {
                switchModalTab('folderModalTabs', 'folder-modal-tab', 'folder-modal-tab-content', btn.dataset.tab);
            }
        });

        // Show sharing tabs when internal sharing is enabled
        const isInternalSharingForTabs = pageData.enableInternalSharing;
        if (isInternalSharingForTabs) {
            document.getElementById('tagTabSharingBtn')?.classList.remove('hidden');
            document.getElementById('folderTabSharingBtn')?.classList.remove('hidden');
        }

        // ===== TAB "HAS CUSTOM SETTINGS" INDICATORS =====
        // Each tab in the tag/folder edit modals shows a small accent dot
        // when it contains any non-default setting, so the user can see at
        // a glance which tabs hold customisations for this tag/folder
        // without clicking through every tab. Field lists below map each
        // tab to the inputs that count as a "setting"; sharing only counts
        // the group assignment (the auto-share checkboxes default on and
        // are only meaningful once a group is chosen).
        const TAG_TAB_FIELDS = {
            tagTabTranscription: ['tagLanguage','tagMinSpeakers','tagMaxSpeakers','tagHotwords','tagInitialPrompt','tagTranscriptionModel','tagRetentionDays','tagProtectFromDeletion'],
            tagTabSummary: ['tagCustomPrompt','tagTitlePrompt','tagNamingTemplate','tagExportTemplate'],
            tagTabSharing: ['tagGroupId'],
        };
        const FOLDER_TAB_FIELDS = {
            folderTabTranscription: ['folderLanguage','folderMinSpeakers','folderMaxSpeakers','folderHotwords','folderInitialPrompt','folderTranscriptionModel','folderProtectFromDeletion'],
            folderTabSummary: ['folderCustomPrompt','folderTitlePrompt','folderNamingTemplate','folderExportTemplate'],
            folderTabSharing: ['folderGroupId'],
        };

        function fieldHasValue(id) {
            const el = document.getElementById(id);
            if (!el) return false;
            if (el.type === 'checkbox') return el.checked;
            // For text/number inputs and selects: a non-empty value is a
            // customisation. Selects use value="" for their default option.
            return (el.value || '').trim() !== '';
        }

        function refreshModalTabIndicators(navId, tabFields) {
            const nav = document.getElementById(navId);
            if (!nav) return;
            const dotTitle = (window.i18n && window.i18n.t)
                ? window.i18n.t('editTagModal.tabHasSettings')
                : 'Has custom settings';
            Object.entries(tabFields).forEach(([tabId, fields]) => {
                const btn = nav.querySelector('[data-tab="' + tabId + '"]');
                if (!btn) return;
                const dot = btn.querySelector('.tab-mod-dot');
                if (!dot) return;
                const modified = fields.some(fieldHasValue);
                dot.classList.toggle('hidden', !modified);
                dot.title = dotTitle;
            });
        }

        const refreshTagTabIndicators = () => refreshModalTabIndicators('tagModalTabs', TAG_TAB_FIELDS);
        const refreshFolderTabIndicators = () => refreshModalTabIndicators('folderModalTabs', FOLDER_TAB_FIELDS);
        // Expose so the async template-dropdown loaders can call back once
        // they've set their <select> values (which happens after open).
        window._refreshTagTabIndicators = refreshTagTabIndicators;
        window._refreshFolderTabIndicators = refreshFolderTabIndicators;

        // Live update as the user edits fields inside either modal.
        document.getElementById('tagModal')?.addEventListener('input', refreshTagTabIndicators);
        document.getElementById('tagModal')?.addEventListener('change', refreshTagTabIndicators);
        document.getElementById('folderModal')?.addEventListener('input', refreshFolderTabIndicators);
        document.getElementById('folderModal')?.addEventListener('change', refreshFolderTabIndicators);

        // ===== TAG MANAGEMENT FUNCTIONALITY =====

        // Tag management elements
        const createTagBtn = document.getElementById('createTagBtn');
        const tagModal = document.getElementById('tagModal');
        const closeTagModalBtn = document.getElementById('closeTagModalBtn');
        const cancelTagBtn = document.getElementById('cancelTagBtn');
        const tagForm = document.getElementById('tagForm');
        const tagModalTitle = document.getElementById('tagModalTitle');
        const saveTagBtn = document.getElementById('saveTagBtn');
        
        const tagsLoading = document.getElementById('tagsLoading');
        const tagsError = document.getElementById('tagsError');
        const tagsErrorMessage = document.getElementById('tagsErrorMessage');
        const tagsEmpty = document.getElementById('tagsEmpty');
        const tagsGrid = document.getElementById('tagsGrid');

        let tags = [];
        let isEditingTag = false;

        // Groups where current user is admin (passed from backend)
        let userAdminGroups = pageData.userAdminGroups;
        console.log('User admin groups:', userAdminGroups);

        // Update visibility of group selection based on whether user is admin of any groups.
        // When internal sharing is on but the user has no admin groups, surface an
        // empty state so the Sharing tab isn't visually blank.
        function updateGroupSelectionVisibility() {
            const groupSelectionSection = document.getElementById('tagGroupSelectionSection');
            const emptyState = document.getElementById('tagSharingEmptyState');
            const isInternalSharingEnabled = pageData.enableInternalSharing;
            const hasGroups = Array.isArray(userAdminGroups) && userAdminGroups.length > 0;

            if (groupSelectionSection) {
                if (isInternalSharingEnabled && hasGroups) {
                    groupSelectionSection.classList.remove('hidden');
                    populateGroupDropdown();
                } else {
                    groupSelectionSection.classList.add('hidden');
                }
            }
            if (emptyState) {
                if (isInternalSharingEnabled && !hasGroups) {
                    emptyState.classList.remove('hidden');
                } else {
                    emptyState.classList.add('hidden');
                }
            }
        }

        // Populate the group dropdown with groups where user is admin
        function populateGroupDropdown() {
            const groupSelect = document.getElementById('tagGroupId');
            if (!groupSelect) return;

            // Clear existing options except the first one
            while (groupSelect.options.length > 1) {
                groupSelect.remove(1);
            }

            // Add group options
            userAdminGroups.forEach(group => {
                const option = document.createElement('option');
                option.value = group.id;
                option.textContent = group.name;
                groupSelect.appendChild(option);
            });
        }

        // Toggle group settings section based on selection
        function toggleGroupSettings() {
            const groupSelect = document.getElementById('tagGroupId');
            const groupSettingsSection = document.getElementById('tagGroupSettingsSection');

            if (groupSelect && groupSettingsSection) {
                if (groupSelect.value) {
                    groupSettingsSection.classList.remove('hidden');
                } else {
                    groupSettingsSection.classList.add('hidden');
                }
            }
        }

        // Add event listener for group selection changes
        const tagGroupSelect = document.getElementById('tagGroupId');
        if (tagGroupSelect) {
            tagGroupSelect.addEventListener('change', toggleGroupSettings);
        }

        // Add event listener for protect from deletion checkbox
        const tagProtectCheckbox = document.getElementById('tagProtectFromDeletion');
        const tagRetentionDaysInput = document.getElementById('tagRetentionDays');

        if (tagProtectCheckbox && tagRetentionDaysInput) {
            tagProtectCheckbox.addEventListener('change', function() {
                if (this.checked) {
                    // When protect is enabled, disable retention field and set to -1
                    tagRetentionDaysInput.value = '';
                    tagRetentionDaysInput.disabled = true;
                    tagRetentionDaysInput.classList.add('opacity-50', 'cursor-not-allowed');
                    tagRetentionDaysInput.placeholder = tf('account.organizer.infiniteRetention', 'Infinite retention (protected)');
                } else {
                    // When protect is disabled, re-enable retention field
                    tagRetentionDaysInput.disabled = false;
                    tagRetentionDaysInput.classList.remove('opacity-50', 'cursor-not-allowed');
                    tagRetentionDaysInput.placeholder = tf('folderManagement.retentionPlaceholder', 'Leave empty to use global retention');
                }
            });
        }

        // Check if auto-deletion is enabled and show/hide the retention section
        function checkAutoDeletionEnabled() {
            const isAutoDeletionEnabled = pageData.enableAutoDeletion;
            const retentionSection = document.getElementById('tagRetentionSection');

            if (retentionSection && isAutoDeletionEnabled) {
                retentionSection.classList.remove('hidden');
            }
        }

        // Initialize visibility based on user's admin groups
        updateGroupSelectionVisibility();
        checkAutoDeletionEnabled();

        // Load tags from API
        // --- Shared organizer-section plumbing -------------------------------
        // Tags and Folders render identical section shells (loading / error /
        // empty / grid states and a card grid); one implementation serves
        // both so styling and behaviour can never drift apart again.
        function setOrganizerState(els, state, message) {
            const show = (el, on) => { if (el) el.classList.toggle('hidden', !on); };
            show(els.loading, state === 'loading');
            show(els.error, state === 'error');
            show(els.empty, state === 'empty');
            show(els.grid, state === 'grid');
            if (state === 'error' && els.errorMessage) {
                els.errorMessage.textContent = message || '';
            }
        }

        function displayOrganizer(els, items, buildCard) {
            if (!items || items.length === 0) {
                setOrganizerState(els, 'empty');
                return;
            }
            setOrganizerState(els, 'grid');
            els.grid.textContent = '';
            items.forEach((item) => els.grid.appendChild(buildCard(item)));
        }

        async function loadOrganizerItems(els, url) {
            setOrganizerState(els, 'loading');
            const response = await fetch(url);
            if (!response.ok) {
                throw new Error(tf('errors.serverErrorStatus', 'HTTP ' + response.status + ': ' + response.statusText, { status: response.status }));
            }
            return response.json();
        }
        // ---------------------------------------------------------------------

        const tagSectionEls = {
            loading: tagsLoading, error: tagsError, errorMessage: tagsErrorMessage,
            empty: tagsEmpty, grid: tagsGrid,
        };

        async function loadTags() {
            try {
                tags = await loadOrganizerItems(tagSectionEls, '/api/tags');
                displayTags();
            } catch (error) {
                console.error('Error loading tags:', error);
                setOrganizerState(tagSectionEls, 'error', error.message);
            }
        }

        function displayTags() {
            displayOrganizer(tagSectionEls, tags, createTagCard);
        }

        // Shared card builder for tags AND folders: both to_dicts expose the
        // same shape (color, group, retention, ASR defaults, naming template,
        // custom_prompt, recording_count), so one renderer keeps the two
        // subtabs visually identical. Per-entity behavior comes in via cfg.
        function createOrganizerCard(item, cfg) {
            const div = document.createElement('div');
            const isGroupItem = item.group_id !== null && item.group_id !== undefined;
            const canEdit = item.can_edit !== undefined ? item.can_edit : true;

            div.className = `bg-[var(--bg-tertiary)] rounded-lg border border-[var(--border-primary)] hover:shadow-md transition-shadow duration-200 overflow-hidden`;

            // Build metadata badges
            const metadata = [];

            // Protection/Retention badge
            if (item.protect_from_deletion || item.retention_days === -1) {
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #f59e0b; color: white;" title="${tf('account.organizer.protectedTitle', 'Protected with infinite retention')}">
                    <i class="fas fa-shield-alt"></i>
                    <span>∞</span>
                </span>`);
            } else if (item.retention_days && item.retention_days > 0) {
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #2563eb; color: white;" title="${tf('account.organizer.retentionTitle', `Retention: ${item.retention_days} days`, { days: item.retention_days })}">
                    <i class="fas fa-clock"></i>
                    <span>${item.retention_days}d</span>
                </span>`);
            }

            // Sharing badge for group-scoped items
            if (isGroupItem) {
                const shareIcon = item.auto_share_on_apply ? 'user-friends' : (item.share_with_group_lead ? 'user-tie' : 'user-lock');
                const shareText = item.auto_share_on_apply
                    ? tf('account.organizer.shareAllMembers', 'All members')
                    : (item.share_with_group_lead ? tf('account.organizer.shareAdminsOnly', 'Admins only') : tf('account.organizer.shareManual', 'Manual'));
                const shareTooltip = item.auto_share_on_apply
                    ? tf('account.organizer.shareAllMembersTitle', 'Shared with all group members')
                    : (item.share_with_group_lead ? tf('account.organizer.shareAdminsOnlyTitle', 'Shares with group admins only') : tf('account.organizer.shareManualTitle', 'Manual sharing only'));
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #9333ea; color: white;" title="${shareTooltip}">
                    <i class="fas fa-${shareIcon}"></i>
                    <span>${shareText}</span>
                </span>`);
            }

            // ASR defaults badges
            if (item.default_language) {
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #16a34a; color: white;" title="${tf('account.organizer.languageTitle', `Language: ${item.default_language}`, { language: item.default_language })}">
                    <i class="fas fa-language"></i>
                    <span>${String(item.default_language).toUpperCase()}</span>
                </span>`);
            }
            if (item.default_min_speakers || item.default_max_speakers) {
                const min = item.default_min_speakers || '?';
                const max = item.default_max_speakers || '?';
                // A single count is stored as min == max (#362); show one number.
                const speakerLabel = (min === max) ? String(min) : `${min}-${max}`;
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #0d9488; color: white;" title="${tf('account.organizer.speakersTitle', `Speakers: ${speakerLabel}`, { count: speakerLabel })}">
                    <i class="fas fa-users"></i>
                    <span>${speakerLabel}</span>
                </span>`);
            }

            // Naming template badge
            if (item.naming_template_name) {
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #6366f1; color: white;" title="${tf('account.organizer.namingTemplateTitle', `Naming template: ${item.naming_template_name}`, { name: item.naming_template_name })}">
                    <i class="fas fa-heading"></i>
                    <span class="truncate max-w-[8rem]">${item.naming_template_name}</span>
                </span>`);
            }

            // Watch-folder badge (tags only expose is_auto_process)
            if (item.is_auto_process) {
                metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium" style="background-color: #ea580c; color: white;" title="${item.auto_process_folder_name
                        ? tf('account.organizer.watchFolderTitleNamed', `Auto-processes files dropped in watch folder: ${item.auto_process_folder_name}`, { name: item.auto_process_folder_name })
                        : tf('account.organizer.watchFolderTitle', 'Files dropped in the watch folder are processed automatically')}">
                    <i class="fas fa-folder-open"></i>
                    <span>${tf('account.organizer.watchBadge', 'Watch')}</span>
                </span>`);
            }

            // Recording count badge (neutral, same box as the colored badges)
            const count = item.recording_count || 0;
            const countLabel = count === 1
                ? tf('account.organizer.recordingCount', `${count} recording`, { count })
                : tf('account.organizer.recordingCountPlural', `${count} recordings`, { count });
            metadata.push(safeHtml`<span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium bg-[var(--bg-secondary)] text-[var(--text-muted)]" title="${countLabel}">
                <i class="fas fa-microphone"></i>
                <span>${countLabel}</span>
            </span>`);

            // Custom prompt indicator
            const hasPrompt = item.custom_prompt && item.custom_prompt.trim().length > 0;

            div.innerHTML = safeHtml`
                <!-- Header with color indicator and name -->
                <div class="flex items-center justify-between gap-2 px-3 py-2 bg-[var(--bg-secondary)] border-b border-[var(--border-primary)]">
                    <div class="flex items-center gap-2 flex-1 min-w-0">
                        ${isGroupItem
                            ? safeHtml`<i class="fas fa-users flex-shrink-0 text-sm" style="color: ${item.color}"></i>`
                            : safeHtml`<div class="w-3 h-3 rounded-full flex-shrink-0 border border-white/20" style="background-color: ${item.color}"></div>`
                        }
                        <h3 class="font-semibold text-sm text-[var(--text-primary)] truncate" title="${item.name}">
                            ${isGroupItem ? safeHtml`<span class="text-xs font-normal text-[var(--text-secondary)]">${item.group_name || tf('sharing.teamBadge', 'Group')}:</span> ` : ''}${cfg.pathPrefix ? safeHtml`<span class="text-xs font-normal text-[var(--text-secondary)]">${cfg.pathPrefix} /</span> ` : ''}${item.name}
                        </h3>
                    </div>
                    <div class="flex items-center gap-1 flex-shrink-0">
                        ${!canEdit ? safeHtml`
                            <span class="px-1.5 py-0.5 text-[10px] text-[var(--text-muted)] bg-[var(--bg-secondary)] rounded border border-[var(--border-secondary)]" title="${cfg.lockTitle}">
                                <i class="fas fa-lock"></i>
                            </span>
                        ` : ''}
                        ${canEdit ? safeHtml`
                            <button class="edit-${cfg.kind}-btn p-1 text-[var(--text-muted)] hover:text-[var(--text-accent)] transition-colors rounded" data-${cfg.kind}-id="${item.id}" title="${cfg.editTitle}">
                                <i class="fas fa-edit text-xs"></i>
                            </button>
                            <button class="delete-${cfg.kind}-btn p-1 text-[var(--text-muted)] hover:text-[var(--text-danger)] transition-colors rounded" data-${cfg.kind}-id="${item.id}" title="${cfg.deleteTitle}">
                                <i class="fas fa-trash text-xs"></i>
                            </button>
                        ` : ''}
                    </div>
                </div>

                <!-- Metadata badges -->
                <div class="px-3 py-2 flex flex-wrap gap-1.5">
                    ${metadata}
                </div>

                <!-- Custom prompt section (collapsible) -->
                ${hasPrompt ? safeHtml`
                    <div class="border-t border-[var(--border-primary)]">
                        <button class="toggle-prompt-btn w-full px-3 py-2 flex items-center justify-between text-left hover:bg-[var(--bg-secondary)] transition-colors group" data-${cfg.kind}-id="${item.id}">
                            <span class="text-xs font-medium text-[var(--text-secondary)] flex items-center gap-1.5">
                                <i class="fas fa-message-lines text-[10px]"></i>
                                ${tf('tagManagement.customPrompt', 'Custom prompt')}
                            </span>
                            <i class="fas fa-chevron-down text-[10px] text-[var(--text-muted)] transition-transform group-hover:text-[var(--text-secondary)]"></i>
                        </button>
                        <div class="prompt-content hidden px-3 pb-2">
                            <div class="text-xs text-[var(--text-muted)] bg-[var(--bg-secondary)] rounded p-2 max-h-24 overflow-y-auto custom-scrollbar border border-[var(--border-secondary)]">
                                ${item.custom_prompt}
                            </div>
                        </div>
                    </div>
                ` : ''}
            `;

            // Add event listeners
            const editBtn = div.querySelector(`.edit-${cfg.kind}-btn`);
            const deleteBtn = div.querySelector(`.delete-${cfg.kind}-btn`);
            const toggleBtn = div.querySelector('.toggle-prompt-btn');

            if (editBtn) {
                editBtn.addEventListener('click', () => cfg.onEdit(item));
            }
            if (deleteBtn) {
                deleteBtn.addEventListener('click', () => cfg.onDelete(item));
            }
            if (toggleBtn) {
                toggleBtn.addEventListener('click', function(e) {
                    e.preventDefault();
                    const content = this.nextElementSibling;
                    const icon = this.querySelector('.fa-chevron-down');
                    content.classList.toggle('hidden');
                    icon.style.transform = content.classList.contains('hidden') ? 'rotate(0deg)' : 'rotate(180deg)';
                });
            }

            return div;
        }

        function createTagCard(tag) {
            return createOrganizerCard(tag, {
                kind: 'tag',
                lockTitle: tf('account.organizer.groupTagLocked', 'Group tag, read-only'),
                editTitle: tf('buttons.editTag', 'Edit tag'),
                deleteTitle: tf('buttons.deleteTag', 'Delete tag'),
                onEdit: (item) => editTag(item),
                onDelete: (item) => deleteTag(item.id, item.name),
            });
        }

        // Create tag modal functionality
        createTagBtn.addEventListener('click', () => {
            openTagModal();
        });

        // Close tag modal functions
        function closeTagModal() {
            tagModal.classList.add('hidden');
            tagForm.reset();
            isEditingTag = false;
            document.getElementById('tagId').value = '';
        }

        closeTagModalBtn.addEventListener('click', closeTagModal);
        cancelTagBtn.addEventListener('click', closeTagModal);

        // Close modal when clicking outside
        tagModal.addEventListener('click', (event) => {
            if (event.target === tagModal) {
                closeTagModal();
            }
        });

        // Open tag modal for create
        function openTagModal(tag = null) {
            if (tag) {
                // Edit mode
                isEditingTag = true;
                tagModalTitle.textContent = tf('editTagModal.editTitle', 'Edit tag');
                saveTagBtn.innerHTML = safeHtml`<i class="fas fa-save mr-2"></i> ${tf('editTagModal.updateTag', 'Update tag')}`;

                // Populate form
                document.getElementById('tagId').value = tag.id;
                document.getElementById('tagName').value = tag.name;
                document.getElementById('tagColor').value = tag.color;
                document.getElementById('tagCustomPrompt').value = tag.custom_prompt || '';
                document.getElementById('tagTitlePrompt').value = tag.title_prompt || '';

                // Populate group selection
                const groupIdSelect = document.getElementById('tagGroupId');
                const groupSelectionSection = document.getElementById('tagGroupSelectionSection');
                const isInternalSharingEnabled = pageData.enableInternalSharing;

                if (groupIdSelect && isInternalSharingEnabled) {
                    // If this tag has a group_id, force show the group selection section
                    if (tag.group_id) {
                        groupSelectionSection?.classList.remove('hidden');

                        // Ensure the current group is in the dropdown (in case async load hasn't finished)
                        if (tag.group_name) {
                            // Check if option already exists
                            const existingOption = Array.from(groupIdSelect.options).find(opt => opt.value == tag.group_id);
                            if (!existingOption) {
                                // Add the current group as an option
                                const option = document.createElement('option');
                                option.value = tag.group_id;
                                option.textContent = tag.group_name;
                                groupIdSelect.appendChild(option);
                            }
                        }
                    }

                    groupIdSelect.value = tag.group_id || '';
                    toggleGroupSettings();
                }

                // Populate group-specific settings
                if (document.getElementById('tagAutoShareOnApply')) {
                    document.getElementById('tagAutoShareOnApply').checked = tag.auto_share_on_apply !== undefined ? tag.auto_share_on_apply : true;
                }
                if (document.getElementById('tagShareWithGroupLead')) {
                    document.getElementById('tagShareWithGroupLead').checked = tag.share_with_group_lead !== undefined ? tag.share_with_group_lead : true;
                }

                // Populate retention settings
                // If retention_days is -1, it means protected from deletion
                const retentionDaysInput = document.getElementById('tagRetentionDays');
                const protectCheckbox = document.getElementById('tagProtectFromDeletion');

                if (tag.retention_days === -1 || tag.protect_from_deletion) {
                    // Protected from deletion
                    if (protectCheckbox) {
                        protectCheckbox.checked = true;
                    }
                    if (retentionDaysInput) {
                        retentionDaysInput.value = '';
                        retentionDaysInput.disabled = true;
                        retentionDaysInput.classList.add('opacity-50', 'cursor-not-allowed');
                        retentionDaysInput.placeholder = tf('account.organizer.infiniteRetention', 'Infinite retention (protected)');
                    }
                } else {
                    // Not protected
                    if (protectCheckbox) {
                        protectCheckbox.checked = false;
                    }
                    if (retentionDaysInput) {
                        retentionDaysInput.value = tag.retention_days || '';
                        retentionDaysInput.disabled = false;
                        retentionDaysInput.classList.remove('opacity-50', 'cursor-not-allowed');
                        retentionDaysInput.placeholder = tf('folderManagement.retentionPlaceholder', 'Leave empty to use global retention');
                    }
                }

                // Populate ASR settings
                window.SpeakrOrganizer.setLanguageValue('tagLanguage', tag.default_language);
                if (document.getElementById('tagMinSpeakers')) {
                    document.getElementById('tagMinSpeakers').value = tag.default_min_speakers || '';
                }
                if (document.getElementById('tagMaxSpeakers')) {
                    document.getElementById('tagMaxSpeakers').value = tag.default_max_speakers || '';
                }
                if (document.getElementById('tagHotwords')) {
                    document.getElementById('tagHotwords').value = tag.default_hotwords || '';
                }
                if (document.getElementById('tagInitialPrompt')) {
                    document.getElementById('tagInitialPrompt').value = tag.default_initial_prompt || '';
                }
                if (document.getElementById('tagTranscriptionModel')) {
                    const savedTagModel = tag.default_transcription_model || '';
                    document.getElementById('tagTranscriptionModel').value = savedTagModel;
                    if (typeof window.validateTranscriptionModelSelect === 'function') {
                        window.validateTranscriptionModelSelect('tagTranscriptionModel', savedTagModel);
                    }
                }

                // Populate naming template
                if (document.getElementById('tagNamingTemplate')) {
                    document.getElementById('tagNamingTemplate').value = tag.naming_template_id || '';
                }

                // Populate export template
                if (document.getElementById('tagExportTemplate')) {
                    document.getElementById('tagExportTemplate').value = tag.export_template_id || '';
                }

                // Populate auto-process toggle
                const autoProcessCheckbox = document.getElementById('tagAutoProcess');
                if (autoProcessCheckbox) {
                    autoProcessCheckbox.checked = tag.is_auto_process || false;
                    const pathEl = document.getElementById('tagAutoProcessPath');
                    const pathValueEl = document.getElementById('tagAutoProcessPathValue');
                    if (tag.is_auto_process && tag.auto_process_folder_name) {
                        pathEl?.classList.remove('hidden');
                        if (pathValueEl) pathValueEl.textContent = tag.auto_process_folder_name;
                    } else {
                        pathEl?.classList.add('hidden');
                    }
                    // Hide auto-process for group tags
                    const autoProcessRow = document.getElementById('tagAutoProcessRow');
                    if (autoProcessRow) {
                        autoProcessRow.style.display = tag.group_id ? 'none' : '';
                    }
                }
                refreshTagAutoProcessVariableWarning();
            } else {
                // Create mode
                isEditingTag = false;
                tagModalTitle.textContent = tf('editTagModal.createTitle', 'Create tag');
                saveTagBtn.innerHTML = safeHtml`<i class="fas fa-save mr-2"></i> ${tf('buttons.createTag', 'Create tag')}`;
                tagForm.reset();
                document.getElementById('tagColor').value = '#3B82F6';

                // Reset group selection
                if (document.getElementById('tagGroupId')) {
                    document.getElementById('tagGroupId').value = '';
                    toggleGroupSettings();
                }

                // Set default values for group settings
                if (document.getElementById('tagAutoShareOnApply')) {
                    document.getElementById('tagAutoShareOnApply').checked = true;
                }
                if (document.getElementById('tagShareWithGroupLead')) {
                    document.getElementById('tagShareWithGroupLead').checked = true;
                }

                // Clear retention settings and ensure field is enabled
                const retentionInput = document.getElementById('tagRetentionDays');
                const protectCheck = document.getElementById('tagProtectFromDeletion');

                if (retentionInput) {
                    retentionInput.value = '';
                    retentionInput.disabled = false;
                    retentionInput.classList.remove('opacity-50', 'cursor-not-allowed');
                    retentionInput.placeholder = tf('folderManagement.retentionPlaceholder', 'Leave empty to use global retention');
                }
                if (protectCheck) {
                    protectCheck.checked = false;
                }

                // Reset naming template
                if (document.getElementById('tagNamingTemplate')) {
                    document.getElementById('tagNamingTemplate').value = '';
                }

                // Reset export template
                if (document.getElementById('tagExportTemplate')) {
                    document.getElementById('tagExportTemplate').value = '';
                }

                // Reset auto-process
                const autoProcessCheckbox = document.getElementById('tagAutoProcess');
                if (autoProcessCheckbox) {
                    autoProcessCheckbox.checked = false;
                    document.getElementById('tagAutoProcessPath')?.classList.add('hidden');
                    const autoProcessRow = document.getElementById('tagAutoProcessRow');
                    if (autoProcessRow) autoProcessRow.style.display = '';
                }
                refreshTagAutoProcessVariableWarning();
            }

            // Load naming + export templates for dropdowns. These are
            // async (they fetch then restore the selected value), so
            // re-run the tab indicators once they settle to catch the
            // Summary tab's template selections.
            Promise.allSettled([
                loadTemplateOptionsInto('tagNamingTemplate', '/api/naming-templates', tf('editTagModal.noNamingTemplate', 'No template (your default, or a generated title)')),
                loadTemplateOptionsInto('tagExportTemplate', '/api/export-templates', tf('editTagModal.noExportTemplate', 'No template (your default)'), { markDefault: true })
            ]).then(refreshTagTabIndicators);

            // Reset to first tab
            switchModalTab('tagModalTabs', 'tag-modal-tab', 'tag-modal-tab-content', 'tagTabTranscription');

            // Mark which tabs hold custom settings. Run now for the
            // synchronously-populated fields; the naming/export template
            // loaders re-run it once their async <select> values are set.
            refreshTagTabIndicators();

            ensureInitialPromptTemplatesLoaded();
            tagModal.classList.remove('hidden');
        }

        // Load naming templates for the tag modal dropdown
        // Edit tag
        function editTag(tag) {
            openTagModal(tag);
        }

        // Delete tag
        async function deleteTag(tagId, tagName) {
            if (!(await confirmDialog({ message: tf('account.confirmDeleteNamed', `Are you sure you want to delete "${tagName}"?`, { name: tagName }), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) {
                return;
            }
            
            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                
                const headers = {};
                if (csrfToken) {
                    headers['X-CSRFToken'] = csrfToken;
                }
                
                const response = await fetch(`/api/tags/${tagId}`, {
                    method: 'DELETE',
                    headers: headers
                });
                
                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                }
                
                // Remove from local array
                tags = tags.filter(t => t.id !== tagId);
                displayTags();
                showToast(tf('account.organizer.tagDeleted', `Tag "${tagName}" deleted successfully`, { name: tagName }));
            } catch (error) {
                console.error('Error deleting tag:', error);
                showToast(tf('account.organizer.tagDeleteFailed', `Failed to delete tag: ${error.message}`, { error: error.message }), 'error');
            }
        }

        // Save tag form submission
        tagForm.addEventListener('submit', async (e) => {
            e.preventDefault();

            const formData = new FormData(tagForm);
            const tagData = window.SpeakrOrganizer.buildTagPayload(tagForm);

            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                
                const headers = { 'Content-Type': 'application/json' };
                if (csrfToken) {
                    headers['X-CSRFToken'] = csrfToken;
                }
                
                let url = '/api/tags';
                let method = 'POST';
                
                if (isEditingTag) {
                    url += `/${formData.get('tag_id')}`;
                    method = 'PUT';
                }
                
                const response = await fetch(url, {
                    method: method,
                    headers: headers,
                    body: JSON.stringify(tagData)
                });
                
                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('errors.serverErrorStatus', `HTTP ${response.status}: ${response.statusText}`, { status: response.status }));
                }
                
                const savedTag = await response.json();
                
                if (isEditingTag) {
                    // Update existing tag in local array
                    const index = tags.findIndex(t => t.id === savedTag.id);
                    if (index !== -1) {
                        tags[index] = savedTag;
                    }
                    showToast(tf('account.organizer.tagUpdated', `Tag "${savedTag.name}" updated successfully`, { name: savedTag.name }));
                } else {
                    // Add new tag to local array
                    tags.push(savedTag);
                    showToast(tf('account.organizer.tagCreated', `Tag "${savedTag.name}" created successfully`, { name: savedTag.name }));
                }

                // Show auto-process folder notifications
                if (savedTag.auto_process_folder_path) {
                    showToast(tf('editTagModal.watchFolderCreated', 'Watch folder created'));
                }
                if (savedTag.auto_process_folder_warning) {
                    showToast(tf('editTagModal.watchFolderError', 'Couldn\'t create watch folder'), 'error');
                }

                displayTags();
                closeTagModal();
            } catch (error) {
                console.error('Error saving tag:', error);
                showToast(tf('account.organizer.tagSaveFailed', `Failed to save tag: ${error.message}`, { error: error.message }), 'error');
            }
        });

        // ========== FOLDERS MANAGEMENT ==========
        let folders = [];
        let isEditingFolder = false;
        let foldersEnabled = false;

        // Folder management elements
        const createFolderBtn = document.getElementById('createFolderBtn');
        const folderModal = document.getElementById('folderModal');
        const closeFolderModalBtn = document.getElementById('closeFolderModalBtn');
        const cancelFolderBtn = document.getElementById('cancelFolderBtn');
        const folderForm = document.getElementById('folderForm');
        const folderModalTitle = document.getElementById('folderModalTitle');
        const saveFolderBtn = document.getElementById('saveFolderBtn');

        const foldersLoading = document.getElementById('foldersLoading');
        const foldersError = document.getElementById('foldersError');
        const foldersErrorMessage = document.getElementById('foldersErrorMessage');
        const foldersEmpty = document.getElementById('foldersEmpty');
        const foldersGrid = document.getElementById('foldersGrid');

        // Check if folders feature is enabled and show/hide the tab
        // Also check if auto-export is enabled for export templates sub-tab
        async function checkFeaturesEnabled() {
            try {
                const response = await fetch('/api/config');
                if (response.ok) {
                    const config = await response.json();
                    foldersEnabled = config.enable_folders === true;

                    if (foldersEnabled) {
                        const fSub = document.getElementById('subtab-org-folders');
                        if (fSub) fSub.style.display = '';
                        // A #folders deep link may have landed before this
                        // config arrived and been bounced to Tags; honour it.
                        if (window.location.hash === '#folders'
                            && !document.getElementById('content-organize').classList.contains('hidden')
                            && window.setOrganizeSubtab) {
                            window.setOrganizeSubtab('folders');
                        }
                    }

                    // Show export templates sub-tab if auto-export is enabled
                    const exportSubtab = document.getElementById('subtab-export');
                    if (config.enable_auto_export === true && exportSubtab) {
                        exportSubtab.style.display = '';
                    }

                    // Populate the per-tag and per-folder transcription-model
                    // dropdowns when the admin has configured a model list
                    // (issue #266).
                    const modelOptions = Array.isArray(config.transcription_model_options)
                        ? config.transcription_model_options : [];
                    window._transcriptionModelOptions = modelOptions;
                    window._transcriptionEnvironmentOption = config.transcription_environment_option || null;
                    if (modelOptions.length > 0) {
                        const populate = (selectId, sectionId) => {
                            const select = document.getElementById(selectId);
                            const section = document.getElementById(sectionId);
                            if (!select || !section) return;
                            for (const opt of modelOptions) {
                                const o = document.createElement('option');
                                o.value = opt.value;
                                o.textContent = opt.label || opt.value;
                                select.appendChild(o);
                            }
                            section.classList.remove('hidden');
                            select.addEventListener('change', () => {
                                window.validateTranscriptionModelSelect(selectId);
                            });
                        };
                        populate('tagTranscriptionModel', 'tagTranscriptionModelSection');
                        populate('folderTranscriptionModel', 'folderTranscriptionModelSection');
                    }
                }
            } catch (error) {
                console.error('Error checking features enabled status:', error);
            }
        }
        checkFeaturesEnabled();

        /**
         * If a tag or folder still has a `default_transcription_model` value
         * that has been removed from the admin-curated visible list, highlight
         * the dropdown and surface a compact warning. The user can pick a new
         * model or leave blank to fall back to the global default.
         *
         * `expectedValue` is the value the caller tried to set on the select.
         * Pass it from editTag/editFolder because HTML <select> silently
         * ignores a value that has no matching <option>, so reading
         * `select.value` after the assignment would not reveal the staleness.
         * Pass undefined or omit to validate against the current select.value
         * (e.g. from the change listener).
         */
        window.validateTranscriptionModelSelect = function (selectId, expectedValue) {
            const select = document.getElementById(selectId);
            if (!select) return;
            const visibleOptions = window._transcriptionModelOptions || [];

            const warningId = selectId + 'StaleWarning';
            let warning = document.getElementById(warningId);
            const errorClasses = ['ring-1', 'ring-[var(--text-danger)]'];
            const errorBorder = 'border-[var(--text-danger)]';

            // Read the value before the previous synthetic option goes, so a
            // value picked from that option is kept.
            const target = (expectedValue !== undefined ? expectedValue : (select.value || '')).trim();
            for (const previous of select.querySelectorAll('option[data-stale="1"], option[data-synthetic="1"]')) {
                previous.remove();
            }

            // A legacy model name that names a visible profile is that
            // profile; one that names the environment model is the
            // environment; the same rule the server applies (is_selectable).
            const match = window.SpeakrTranscriptionModelMatch
                ? window.SpeakrTranscriptionModelMatch.matchSavedModel(
                    target, visibleOptions, window._transcriptionEnvironmentOption)
                : { value: target, label: target, stale: target !== '' && !visibleOptions.some((o) => o.value === target), synthetic: false };
            const isStale = match.stale;

            if (!isStale && match.synthetic) {
                const option = document.createElement('option');
                option.value = match.value;
                option.textContent = match.label || match.value;
                option.dataset.synthetic = '1';
                select.appendChild(option);
            }
            if (!isStale) select.value = match.value;

            if (isStale) {
                const staleOption = document.createElement('option');
                staleOption.value = target;
                staleOption.textContent = tf('account.organizer.modelUnavailableOption', target + ' (no longer available)', { model: target });
                staleOption.dataset.stale = '1';
                select.appendChild(staleOption);
                select.value = target;
                select.classList.add(errorBorder, ...errorClasses);
                if (!warning) {
                    warning = document.createElement('p');
                    warning.id = warningId;
                    warning.className = 'text-xs text-[var(--text-danger)] mt-1';
                    select.parentNode.insertBefore(warning, select.nextSibling);
                }
                warning.textContent = tf('account.organizer.modelUnavailableWarning', '"' + target + '" is no longer available. Choose another model, or leave blank for the default.', { model: target });
            } else {
                select.classList.remove(errorBorder, ...errorClasses);
                if (warning) warning.remove();
            }
        };

        // Detect `{{name}}` placeholders so config-time guards can warn when
        // the prompt source has no UI for users to fill the values.
        const _PROMPT_VAR_RE = /\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}/;
        function promptHasVariables(text) {
            return typeof text === 'string' && _PROMPT_VAR_RE.test(text);
        }

        // Tag-edit form: warn when this tag is configured as an auto-process
        // watch folder AND its custom prompt contains template variables.
        // Drop-folder uploads have no UI to fill variables, so the
        // placeholders silently substitute to empty strings on first run.
        function refreshTagAutoProcessVariableWarning() {
            const warningEl = document.getElementById('tagAutoProcessVariableWarning');
            if (!warningEl) return;
            const promptEl = document.getElementById('tagCustomPrompt');
            const autoProcessEl = document.getElementById('tagAutoProcess');
            const isAutoProcess = !!(autoProcessEl && autoProcessEl.checked);
            const promptText = promptEl ? promptEl.value : '';
            const shouldShow = isAutoProcess && promptHasVariables(promptText);
            warningEl.classList.toggle('hidden', !shouldShow);
        }

        document.addEventListener('input', (e) => {
            if (e.target && e.target.id === 'tagCustomPrompt') {
                refreshTagAutoProcessVariableWarning();
            }
        });
        document.addEventListener('change', (e) => {
            if (e.target && e.target.id === 'tagAutoProcess') {
                refreshTagAutoProcessVariableWarning();
            }
        });

        // Load folders from API
        const folderSectionEls = {
            loading: foldersLoading, error: foldersError, errorMessage: foldersErrorMessage,
            empty: foldersEmpty, grid: foldersGrid,
        };

        async function loadFolders() {
            if (!foldersEnabled) {
                setOrganizerState(folderSectionEls, 'error', tf('account.organizer.foldersDisabled', 'Folders are turned off'));
                return;
            }
            try {
                folders = await loadOrganizerItems(folderSectionEls, '/api/folders');
                folders = window.SpeakrFolderTree ? window.SpeakrFolderTree.orderTree(folders) : folders;
                displayFolders();
            } catch (error) {
                console.error('Error loading folders:', error);
                setOrganizerState(folderSectionEls, 'error', error.message);
            }
        }

        function displayFolders() {
            displayOrganizer(folderSectionEls, folders, createFolderCard);
        }

        function createFolderCard(folder) {
            return createOrganizerCard(folder, {
                kind: 'folder',
                lockTitle: tf('account.organizer.groupFolderLocked', "You don't have permission to edit this group folder"),
                editTitle: tf('folderManagement.editFolder', 'Edit folder'),
                deleteTitle: tf('folderManagement.deleteFolder', 'Delete folder'),
                onEdit: (item) => openFolderModal(item),
                onDelete: (item) => deleteFolder(item.id, item.name),
                // A subfolder's card names its parents (#585).
                pathPrefix: folder.depth && Array.isArray(folder.path) ? folder.path.slice(0, -1).join(' / ') : '',
            });
        }

        // Close folder modal
        function closeFolderModal() {
            if (folderModal) folderModal.classList.add('hidden');
            if (folderForm) folderForm.reset();
            isEditingFolder = false;
            document.getElementById('folderId').value = '';
        }

        if (closeFolderModalBtn) closeFolderModalBtn.addEventListener('click', closeFolderModal);
        if (cancelFolderBtn) cancelFolderBtn.addEventListener('click', closeFolderModal);

        // Close modal when clicking outside
        if (folderModal) {
            folderModal.addEventListener('click', (event) => {
                if (event.target === folderModal) {
                    closeFolderModal();
                }
            });
        }

        // Open folder modal
        function openFolderModal(folder) {
            folder = folder || null;
            if (folder) {
                // Edit mode
                isEditingFolder = true;
                if (folderModalTitle) folderModalTitle.textContent = tf('folderManagement.editFolder', 'Edit folder');
                if (saveFolderBtn) {
                    saveFolderBtn.textContent = '';
                    const saveIcon = document.createElement('i');
                    saveIcon.className = 'fas fa-save mr-2';
                    saveFolderBtn.appendChild(saveIcon);
                    saveFolderBtn.appendChild(document.createTextNode(' ' + tf('account.organizer.updateFolder', 'Update folder')));
                }

                // Populate form
                document.getElementById('folderId').value = folder.id;
                document.getElementById('folderName').value = folder.name;
                document.getElementById('folderColor').value = folder.color;
                document.getElementById('folderCustomPrompt').value = folder.custom_prompt || '';
                document.getElementById('folderTitlePrompt').value = folder.title_prompt || '';
                window.SpeakrOrganizer.setLanguageValue('folderLanguage', folder.default_language);
                var minField = document.getElementById('folderMinSpeakers');
                if (minField) minField.value = folder.default_min_speakers || '';
                var maxField = document.getElementById('folderMaxSpeakers');
                if (maxField) maxField.value = folder.default_max_speakers || '';
                var hwField = document.getElementById('folderHotwords');
                if (hwField) hwField.value = folder.default_hotwords || '';
                var ipField = document.getElementById('folderInitialPrompt');
                if (ipField) ipField.value = folder.default_initial_prompt || '';
                var modelField = document.getElementById('folderTranscriptionModel');
                if (modelField) {
                    var savedFolderModel = folder.default_transcription_model || '';
                    modelField.value = savedFolderModel;
                    if (typeof window.validateTranscriptionModelSelect === 'function') {
                        window.validateTranscriptionModelSelect('folderTranscriptionModel', savedFolderModel);
                    }
                }

                // Group selection
                const folderGroupId = document.getElementById('folderGroupId');
                if (folderGroupId) {
                    folderGroupId.value = folder.group_id || '';
                    updateFolderGroupSettingsVisibility();
                }

                // Group settings
                var autoShare = document.getElementById('folderAutoShareOnApply');
                if (autoShare) autoShare.checked = folder.auto_share_on_apply !== false;
                var shareWithLead = document.getElementById('folderShareWithGroupLead');
                if (shareWithLead) shareWithLead.checked = folder.share_with_group_lead !== false;

                // Retention settings
                // Protection only: a folder's retention period is stored but
                // not applied yet, and the dialog does not offer it
                const folderProtectFromDeletion = document.getElementById('folderProtectFromDeletion');
                if (folderProtectFromDeletion) {
                    folderProtectFromDeletion.checked = folder.retention_days === -1 || !!folder.protect_from_deletion;
                }
            } else {
                // Create mode
                isEditingFolder = false;
                if (folderModalTitle) folderModalTitle.textContent = tf('folderManagement.createFolderTitle', 'Create folder');
                if (saveFolderBtn) {
                    saveFolderBtn.textContent = '';
                    const saveIcon = document.createElement('i');
                    saveIcon.className = 'fas fa-save mr-2';
                    saveFolderBtn.appendChild(saveIcon);
                    saveFolderBtn.appendChild(document.createTextNode(' ' + tf('buttons.saveFolder', 'Save folder')));
                }
                if (folderForm) folderForm.reset();
                document.getElementById('folderColor').value = '#10B981';
                document.getElementById('folderId').value = '';
            }

            // Load naming + export templates (async; restore selected
            // value), then re-run tab indicators so the Summary tab's
            // template selections are reflected once they settle.
            Promise.allSettled([
                loadTemplateOptionsInto('folderNamingTemplate', '/api/naming-templates', tf('folderManagement.namingTemplateNone', 'No template (your default, or a generated title)'), { selected: (folder && folder.naming_template_id) || '' }),
                loadTemplateOptionsInto('folderExportTemplate', '/api/export-templates', tf('folderManagement.exportTemplateNone', 'No template (your default)'), { selected: (folder && folder.export_template_id) || '', markDefault: true })
            ]).then(refreshFolderTabIndicators);

            // Parent folder choices for the folder's current group (#585).
            window.SpeakrOrganizer.setFolderParentOptions(folders, {
                editingId: folder ? folder.id : null,
                selectedId: folder ? folder.parent_id : null,
            });

            // Reset to first tab
            switchModalTab('folderModalTabs', 'folder-modal-tab', 'folder-modal-tab-content', 'folderTabTranscription');

            // Mark which tabs hold custom settings (async template loaders
            // re-run this once their <select> values are populated).
            refreshFolderTabIndicators();

            ensureInitialPromptTemplatesLoaded();
            if (folderModal) folderModal.classList.remove('hidden');
        }

        // Load naming templates for folder modal
        // Update folder group settings visibility
        function updateFolderGroupSettingsVisibility() {
            const folderGroupId = document.getElementById('folderGroupId');
            const folderGroupSettingsSection = document.getElementById('folderGroupSettingsSection');
            if (folderGroupId && folderGroupSettingsSection) {
                if (folderGroupId.value) {
                    folderGroupSettingsSection.classList.remove('hidden');
                } else {
                    folderGroupSettingsSection.classList.add('hidden');
                }
            }
        }

        // Folder group selection change
        const folderGroupIdSelect = document.getElementById('folderGroupId');
        if (folderGroupIdSelect) {
            folderGroupIdSelect.addEventListener('change', updateFolderGroupSettingsVisibility);
        }

        // Delete folder
        async function deleteFolder(folderId, folderName) {
            if (!(await confirmDialog({ message: tf('account.organizer.confirmDeleteFolder', 'Delete the folder "' + folderName + '"?\n\nThe recordings in it are kept.', { name: folderName }), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) {
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name=csrf-token]');
                const csrfValue = csrfToken ? csrfToken.getAttribute('content') : '';
                const response = await fetch('/api/folders/' + folderId, {
                    method: 'DELETE',
                    headers: {
                        'X-CSRFToken': csrfValue
                    }
                });

                if (!response.ok) {
                    const data = await response.json();
                    throw new Error(data.error || tf('errors.serverErrorStatus', 'HTTP ' + response.status, { status: response.status }));
                }

                // Subfolders move up a level on the server, so reload the list.
                await loadFolders();
                showToast(tf('account.organizer.folderDeleted', 'Folder "' + folderName + '" deleted', { name: folderName }));
            } catch (error) {
                console.error('Error deleting folder:', error);
                showToast(tf('account.organizer.folderDeleteFailed', 'Couldn\'t delete folder: ' + error.message, { error: error.message }), 'error');
            }
        }

        // Create folder button
        if (createFolderBtn) {
            createFolderBtn.addEventListener('click', function() { openFolderModal(); });
        }

        // Save folder form
        if (folderForm) {
            folderForm.addEventListener('submit', async function(e) {
                e.preventDefault();

                const folderId = document.getElementById('folderId').value;
                const folderName = document.getElementById('folderName').value.trim();

                if (!folderName) {
                    showToast(tf('account.organizer.folderNameRequired', 'Folder name is required'), 'error');
                    return;
                }

                const folderData = window.SpeakrOrganizer.buildFolderPayload();

                try {
                    const csrfToken = document.querySelector('meta[name=csrf-token]');
                    const csrfValue = csrfToken ? csrfToken.getAttribute('content') : '';
                    const url = isEditingFolder ? '/api/folders/' + folderId : '/api/folders';
                    const method = isEditingFolder ? 'PUT' : 'POST';

                    const response = await fetch(url, {
                        method: method,
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': csrfValue
                        },
                        body: JSON.stringify(folderData)
                    });

                    if (!response.ok) {
                        const data = await response.json();
                        throw new Error(data.error || tf('errors.serverErrorStatus', 'HTTP ' + response.status, { status: response.status }));
                    }

                    const savedFolder = await response.json();

                    if (isEditingFolder) {
                        showToast(tf('account.organizer.folderUpdated', 'Folder "' + savedFolder.name + '" updated', { name: savedFolder.name }));
                    } else {
                        showToast(tf('account.organizer.folderCreated', 'Folder "' + savedFolder.name + '" created', { name: savedFolder.name }));
                    }

                    // A move changes the tree and its counts, so reload the list.
                    await loadFolders();
                    closeFolderModal();
                } catch (error) {
                    console.error('Error saving folder:', error);
                    showToast(tf('account.organizer.folderSaveFailed', 'Couldn\'t save folder: ' + error.message, { error: error.message }), 'error');
                }
            });
        }

        // Check if auto-deletion is enabled for folder retention section
        function checkFolderAutoDeletionEnabled() {
            const isAutoDeletionEnabled = pageData.enableAutoDeletion;
            const retentionSection = document.getElementById('folderRetentionSection');

            if (retentionSection && isAutoDeletionEnabled) {
                retentionSection.classList.remove('hidden');
            }
        }
        checkFolderAutoDeletionEnabled();

        // Initialize folder group selection visibility. Mirror the tag-modal
        // behavior: surface an empty state inside the Sharing tab when
        // internal sharing is on but the user has no admin groups.
        function initFolderGroupSelection() {
            const folderGroupSection = document.getElementById('folderGroupSelectionSection');
            const emptyState = document.getElementById('folderSharingEmptyState');
            const isInternalSharingEnabled = pageData.enableInternalSharing;
            const hasGroups = Array.isArray(userAdminGroups) && userAdminGroups.length > 0;

            if (folderGroupSection && hasGroups) {
                folderGroupSection.classList.remove('hidden');

                // Populate folder group dropdown
                const folderGroupIdEl = document.getElementById('folderGroupId');
                if (folderGroupIdEl) {
                    folderGroupIdEl.textContent = '';
                    const defaultOpt = document.createElement('option');
                    defaultOpt.value = '';
                    defaultOpt.textContent = t('account.personalFolder');
                    folderGroupIdEl.appendChild(defaultOpt);
                    userAdminGroups.forEach(function(group) {
                        const option = document.createElement('option');
                        option.value = group.id;
                        option.textContent = group.name;
                        folderGroupIdEl.appendChild(option);
                    });
                }
            }
            if (emptyState) {
                if (isInternalSharingEnabled && !hasGroups) {
                    emptyState.classList.remove('hidden');
                } else {
                    emptyState.classList.add('hidden');
                }
            }
        }
        initFolderGroupSelection();

        // ========== END FOLDERS MANAGEMENT ==========

        // AJAX form submission for Account Information
        const accountInfoForm = document.getElementById('accountInfoForm');
        if (accountInfoForm) {
            accountInfoForm.addEventListener('submit', async function(e) {
                e.preventDefault();

                const formData = new FormData(accountInfoForm);

                try {
                    const response = await fetch('/account', {
                        method: 'POST',
                        body: formData
                    });

                    if (response.ok) {
                        showToast(tf('account.infoUpdated', 'Account information updated'), 'success');
                    } else {
                        var text = await response.text();
                        showToast(tf('account.infoUpdateFailed', 'Couldn\'t update account information'), 'error');
                    }
                } catch (error) {
                    showToast(tf('account.networkErrorWithMessage', 'Network error: ' + error.message, { error: error.message }), 'error');
                }
            });
        }
        
        // AJAX form submission for Preferences
        const preferencesForm = document.getElementById('preferencesForm');
        if (preferencesForm) {
            preferencesForm.addEventListener('submit', async (e) => {
                e.preventDefault();
                const formData = new FormData(preferencesForm);
                try {
                    const response = await fetch('/account', {
                        method: 'POST',
                        headers: { 'X-Requested-With': 'XMLHttpRequest' },
                        body: formData,
                    });
                    if (response.ok) {
                        showToast(tf('account.preferencesSaved', 'Preferences saved'), 'success');
                    } else {
                        showToast(tf('account.preferencesSaveFailed', 'Couldn\'t save preferences'), 'error');
                    }
                } catch (error) {
                    showToast(tf('account.networkErrorWithMessage', 'Network error: ' + error.message, { error: error.message }), 'error');
                }
            });
        }

        // Check for stored tab preference (from language change reload)
        const storedTab = localStorage.getItem('activeAccountTab');
        if (storedTab) {
            localStorage.removeItem('activeAccountTab'); // Clean up after use
        }
        
        // Check for URL hash and show appropriate tab
        const urlHash = window.location.hash.substring(1); // Remove the '#' symbol
        if (urlHash === 'preferences') {
            showPreferencesTab();
        } else if (urlHash === 'prompts') {
            showPromptsTab();
        } else if (urlHash === 'tags') {
            showTagsTab();
        } else if (urlHash === 'folders') {
            showFoldersTab();
        } else if (urlHash === 'shares') {
            showSharesTab();
        } else if (urlHash === 'about') {
            showAboutTab();
        } else if (urlHash === 'calendar' && tabCalendar) {
            // Also where the Microsoft sign-in returns to. The tab strip
            // scrolls on a narrow window and starts at its left end.
            switchToTab('calendar');
            tabCalendar.scrollIntoView({ block: 'nearest', inline: 'center' });
        } else if (storedTab) {
            // Restore previously active tab after language change
            if (storedTab === 'preferences') {
                showPreferencesTab();
            } else if (storedTab === 'prompts') {
                showPromptsTab();
            } else if (storedTab === 'tags') {
                showTagsTab();
            } else if (storedTab === 'shares') {
                showSharesTab();
            } else if (storedTab === 'about') {
                showAboutTab();
            } else {
                showAccountTab();
            }
        } else {
            // Default to account tab
            showAccountTab();
        }
        
        // Track original UI language to detect changes
        let currentUILanguage = document.getElementById('ui_language').value;
        const originalUILanguage = currentUILanguage;
        
        // Add immediate language change listener to the UI language dropdown
        const uiLanguageSelect = document.getElementById('ui_language');
        if (uiLanguageSelect) {
            uiLanguageSelect.addEventListener('change', async function(e) {
                const newLanguage = e.target.value;
                if (newLanguage !== currentUILanguage) {
                    await changeLanguageImmediately(newLanguage);
                    // Update the current language tracker
                    currentUILanguage = newLanguage;
                }
            });
        }
        
        // Add event listener to the account info form
        document.getElementById('accountInfoForm').addEventListener('submit', function(e) {
            const newUILanguage = document.getElementById('ui_language').value;
            if (newUILanguage !== originalUILanguage) {
                // Language has changed, store flag to reload main app
                localStorage.setItem('ui_language_changed', 'true');
                localStorage.setItem('preferredLanguage', newUILanguage);
            }
        });

        // API Tokens Management Functions
        let tokensData = [];
        let tokensTabLoaded = false;

        async function loadTokensTab() {
            if (tokensTabLoaded) return;

            const tokensLoading = document.getElementById('tokensLoading');
            const tokensContainer = document.getElementById('tokensContainer');

            try {
                tokensLoading.classList.remove('hidden');
                tokensContainer.classList.add('hidden');

                const response = await fetch('/api/tokens');
                if (!response.ok) {
                    throw new Error(tf('errors.serverErrorStatus', `HTTP ${response.status}`, { status: response.status }));
                }

                const data = await response.json();
                tokensData = data.tokens || [];

                renderTokensList();
                tokensTabLoaded = true;

                tokensLoading.classList.add('hidden');
                tokensContainer.classList.remove('hidden');
            } catch (error) {
                console.error('Error loading tokens:', error);
                tokensLoading.innerHTML = safeHtml`
                    <div class="text-center py-12">
                        <i class="fas fa-exclamation-triangle text-4xl text-[var(--text-danger)] mb-4"></i>
                        <p class="text-[var(--text-danger)]">${tf('account.tokensTab.loadFailed', `Failed to load tokens: ${error.message}`, { error: error.message })}</p>
                    </div>
                `;
            }
        }

        function renderTokensList() {
            const activeTokensSection = document.getElementById('activeTokensSection');
            const activeTokensList = document.getElementById('activeTokensList');
            const activeTokensCount = document.getElementById('activeTokensCount');
            const noTokensMessage = document.getElementById('noTokensMessage');

            // Filter active tokens
            const activeTokens = tokensData.filter(token => !token.revoked && !isTokenExpired(token));

            if (activeTokens.length > 0) {
                activeTokensSection.classList.remove('hidden');
                noTokensMessage.classList.add('hidden');
                activeTokensCount.textContent = `(${activeTokens.length})`;

                activeTokensList.innerHTML = safeHtml`${activeTokens.map(token => {
                    const statusClass = getTokenStatusClass(token);
                    const status = getTokenStatus(token);
                    const intlLocale = window.i18n?.getIntlLocale?.();
                    const created = window.SpeakrTokenDates.formatTokenDate(parseInstant(token.created_at), intlLocale);
                    const lastUsed = token.last_used_at ? window.SpeakrTokenDates.formatTokenDate(parseInstant(token.last_used_at), intlLocale) : null;
                    const ssoClient = token.sso_client_name || token.sso_client_id;
                    const labels = uploadLabels(token);

                    return safeHtml`
                        <div class="bg-[var(--bg-tertiary)] rounded-lg border border-[var(--border-primary)] hover:border-[var(--border-accent)] transition-colors duration-200">
                            <div class="p-3">
                                <!-- Header with name, status badge, and delete button -->
                                <div class="flex items-center justify-between mb-2">
                                    <div class="flex items-center gap-2 flex-1 min-w-0">
                                        <i class="fas fa-key text-[var(--text-accent)] text-sm flex-shrink-0"></i>
                                        <h4 class="font-medium text-sm text-[var(--text-primary)] truncate">${token.name}</h4>
                                    </div>
                                    <div class="flex items-center gap-1 flex-shrink-0">
                                        <span class="${statusClass} capitalize">${tf(TOKEN_STATUS_KEYS[status], status)}</span>
                                        ${canUpload(token.scopes) ? safeHtml`
                                        <button type="button" data-token-id="${token.id}"
                                                class="token-uploads-btn p-1 text-[var(--text-muted)] hover:bg-[var(--bg-secondary)] rounded transition-colors"
                                                title="${tf('account.tokensTab.uploadEditAction', 'Edit tags and folder for uploads')}"
                                                aria-label="${tf('account.tokensTab.uploadEditAction', 'Edit tags and folder for uploads')}">
                                            <i class="fas fa-tags text-xs"></i>
                                        </button>` : ''}
                                        <button type="button" data-token-id="${token.id}" data-token-name="${token.name}"
                                                class="revoke-token-btn p-1 text-[var(--text-danger)] hover:bg-[var(--bg-danger-light)] rounded transition-colors"
                                                title="${tf('account.tokensTab.revokeTitle', 'Revoke token')}">
                                            <i class="fas fa-trash text-xs"></i>
                                        </button>
                                    </div>
                                </div>

                                <!-- Compact stats grid -->
                                <div class="grid grid-cols-2 gap-1 text-[10px] text-[var(--text-muted)]">
                                    <div class="flex items-center gap-1">
                                        <i class="fas fa-calendar-plus opacity-60"></i>
                                        <span title="${created.title}">${created.text}</span>
                                    </div>
                                    <div class="flex items-center gap-1">
                                        <i class="fas fa-clock opacity-60"></i>
                                        ${lastUsed ? safeHtml`<span title="${lastUsed.title}">${lastUsed.text}</span>` : safeHtml`<span>${tf('apiTokens.neverUsed', 'Never used')}</span>`}
                                    </div>
                                </div>

                                ${token.sso_client_id ? safeHtml`
                                <div class="mt-2 text-[10px] text-[var(--text-muted)]">
                                    <i class="fas fa-id-badge opacity-60"></i>
                                    ${tf('account.tokensTab.createdBySso', 'Created through SSO by ' + ssoClient, { client: ssoClient })}
                                </div>` : ''}

                                <!-- Scopes -->
                                <div class="mt-2 text-[10px] text-[var(--text-muted)]">
                                    <i class="fas fa-shield-alt opacity-60"></i>
                                    ${(token.scopes || ['full']).includes('full') ? tf('account.tokensTab.fullAccess', 'Full access') : (token.scopes || []).join(', ')}
                                </div>

                                ${labels.tags ? safeHtml`
                                <div class="mt-2 text-[10px] text-[var(--text-muted)] truncate" title="${tf('account.tokensTab.uploadTagsLabel', 'Tags for uploads')}: ${labels.tags}">
                                    <i class="fas fa-tags opacity-60"></i>
                                    ${labels.tags}
                                </div>` : ''}
                                ${labels.folder ? safeHtml`
                                <div class="mt-2 text-[10px] text-[var(--text-muted)] truncate" title="${tf('account.tokensTab.uploadFolderLabel', 'Folder for uploads')}: ${labels.folder}">
                                    <i class="fas fa-folder opacity-60"></i>
                                    ${labels.folder}
                                </div>` : ''}

                                <!-- Expiration badge -->
                                <div class="mt-2">
                                    ${token.expires_at ? safeHtml`
                                        <span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-medium bg-blue-100 text-blue-800">
                                            <i class="fas fa-hourglass-half"></i>
                                            ${tf('apiTokens.expires', 'Expires')} ${parseInstant(token.expires_at).toLocaleDateString(window.i18n?.getIntlLocale?.())}
                                        </span>
                                    ` : safeHtml`
                                        <span class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-medium bg-gray-100 text-gray-600">
                                            <i class="fas fa-infinity"></i>
                                            ${tf('apiTokens.noExpiration', 'No expiration')}
                                        </span>
                                    `}
                                </div>
                            </div>
                        </div>
                    `;
                })}`;
                activeTokensList.querySelectorAll('.token-uploads-btn').forEach(button => {
                    button.addEventListener('click', () => openTokenUploadsModal(Number(button.dataset.tokenId)));
                });
                activeTokensList.querySelectorAll('.revoke-token-btn').forEach(button => {
                    button.addEventListener('click', () => revokeToken(Number(button.dataset.tokenId), button.dataset.tokenName));
                });
            } else {
                activeTokensSection.classList.add('hidden');
                noTokensMessage.classList.remove('hidden');
            }
        }

        function isTokenExpired(token) {
            if (!token.expires_at) return false;
            const expiryDate = parseInstant(token.expires_at);
            return expiryDate < new Date();
        }

        function formatTokenDate(dateString) {
            if (!dateString) return tf('account.tokensTab.never', 'Never');
            // Naive UTC from the server: read as UTC, show in local time (#412).
            const date = parseInstant(dateString);
            return date.toLocaleDateString(window.i18n?.getIntlLocale?.()) + ' ' + date.toLocaleTimeString(window.i18n?.getIntlLocale?.());
        }

        const TOKEN_STATUS_KEYS = {
            active: 'account.tokensTab.statusActive',
            expired: 'account.tokensTab.statusExpired',
            revoked: 'account.tokensTab.statusRevoked'
        };

        function getTokenStatus(token) {
            if (token.revoked) return 'revoked';
            if (isTokenExpired(token)) return 'expired';
            return 'active';
        }

        function getTokenStatusClass(token) {
            const status = getTokenStatus(token);
            const baseClasses = 'px-2 py-1 text-xs font-semibold rounded';

            switch (status) {
                case 'active':
                    return `${baseClasses} bg-green-100 text-green-800`;
                case 'expired':
                    return `${baseClasses} bg-yellow-100 text-yellow-800`;
                case 'revoked':
                    return `${baseClasses} bg-red-100 text-red-800`;
                default:
                    return `${baseClasses} bg-gray-100 text-gray-800`;
            }
        }

        // Token modal elements - same pattern as tag modal
        const createTokenModal = document.getElementById('createTokenModal');
        const tokenSecretModal = document.getElementById('tokenSecretModal');
        const createTokenForm = document.getElementById('createTokenForm');
        const createTokenBtn = document.getElementById('createTokenBtn');
        const createTokenBtnEmpty = document.getElementById('createTokenBtnEmpty');

        // Close create token modal
        function closeCreateTokenModal() {
            createTokenModal.classList.add('hidden');
            createTokenForm.reset();
        }

        // Close token secret modal
        function closeTokenSecretModal() {
            tokenSecretModal.classList.add('hidden');
        }

        // The tags and folders a token can have for its uploads, or null when
        // they could not be loaded.
        async function loadUploadChoices() {
            const load = async (url) => {
                const response = await fetch(url);
                if (!response.ok) throw new Error(`HTTP ${response.status}`);
                return response.json();
            };
            try {
                const [tagList, folderList] = await Promise.all([
                    load('/api/tags'), foldersEnabled ? load('/api/folders') : []]);
                return { tags: tagList, folders: folderList, foldersEnabled };
            } catch (error) {
                console.error('Error loading tags and folders:', error);
                showToast(tf('account.tokensTab.uploadLoadFailed', 'Couldn\'t load tags and folders'), 'error');
                return null;
            }
        }

        const createTokenUploads = document.getElementById('createTokenUploads');
        let createUploadChoices = null;

        function formScopes() {
            return chosenScopes(document.getElementById('tokenScopePreset').value,
                Array.from(document.querySelectorAll('.token-scope-box:checked')).map(b => b.value));
        }

        // The tags and the folder are shown only for a token that can upload
        function syncCreateTokenUploads() {
            createTokenUploads.classList.toggle('hidden', !createUploadChoices || !canUpload(formScopes()));
        }

        // Open create token modal
        async function openCreateTokenModal() {
            createTokenForm.reset();
            createUploadChoices = null;
            syncCreateTokenUploads();
            createTokenModal.classList.remove('hidden');
            const choices = await loadUploadChoices();
            if (!choices) return;
            fillUploadFields(createTokenUploads, choices);
            createUploadChoices = choices;
            syncCreateTokenUploads();
        }

        const tokenUploadsModal = document.getElementById('tokenUploadsModal');
        const editTokenUploads = document.getElementById('editTokenUploads');
        let editedToken = null;

        function closeTokenUploadsModal() {
            tokenUploadsModal.classList.add('hidden');
            editedToken = null;
        }

        async function openTokenUploadsModal(tokenId) {
            const choices = await loadUploadChoices();
            const token = tokensData.find(item => item.id === tokenId);
            if (!choices || !token) return;
            editedToken = { id: tokenId, foldersEnabled: choices.foldersEnabled };
            document.getElementById('tokenUploadsName').textContent = token.name;
            fillUploadFields(editTokenUploads, choices, token);
            tokenUploadsModal.classList.remove('hidden');
        }

        document.getElementById('closeTokenUploadsModal')?.addEventListener('click', closeTokenUploadsModal);
        document.getElementById('cancelTokenUploadsBtn')?.addEventListener('click', closeTokenUploadsModal);
        tokenUploadsModal?.addEventListener('click', (event) => {
            if (event.target === tokenUploadsModal) closeTokenUploadsModal();
        });
        document.getElementById('tokenUploadsForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            if (!editedToken) return;
            const { id, foldersEnabled: withFolder } = editedToken;
            const saveButton = document.getElementById('saveTokenUploadsBtn');
            saveButton.disabled = true;
            try {
                const response = await fetch(`/api/tokens/${id}`, {
                    method: 'PATCH',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': document.querySelector('meta[name="csrf-token"]')?.getAttribute('content')
                    },
                    body: JSON.stringify(readUploadFields(editTokenUploads, withFolder))
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok) {
                    throw new Error(data.error || tf('errors.serverErrorStatus', `HTTP ${response.status}`, { status: response.status }));
                }
                tokensData = tokensData.map(item => (item.id === id ? data : item));
                renderTokensList();
                closeTokenUploadsModal();
                showToast(tf('common.changesSaved', 'Changes saved'), 'success');
            } catch (error) {
                console.error('Error updating token:', error);
                showToast(tf('apiTokens.updateFailedWithError', 'Couldn\'t update token: ' + error.message, { error: error.message }), 'error');
            } finally {
                saveButton.disabled = false;
            }
        });

        // Show token secret modal
        function showTokenSecretModal(tokenValue, tokenName, expiresAt) {
            document.getElementById('newTokenValue').value = tokenValue;
            document.getElementById('newTokenInfo').innerHTML = safeHtml`
                <div class="flex justify-between">
                    <span class="text-[var(--text-muted)]">${tf('webhooks.nameLabel', 'Name')}:</span>
                    <span class="text-[var(--text-primary)] font-medium">${tokenName}</span>
                </div>
                <div class="flex justify-between">
                    <span class="text-[var(--text-muted)]">${tf('apiTokens.expires', 'Expires')}:</span>
                    <span class="text-[var(--text-primary)]">${expiresAt ? formatTokenDate(expiresAt) : tf('account.tokensTab.never', 'Never')}</span>
                </div>
            `;
            tokenSecretModal.classList.remove('hidden');
        }

        // Create token button click handlers
        if (createTokenBtn) {
            createTokenBtn.addEventListener('click', openCreateTokenModal);
        }
        if (createTokenBtnEmpty) {
            createTokenBtnEmpty.addEventListener('click', openCreateTokenModal);
        }

        // Close modal handlers
        document.getElementById('closeCreateTokenModal')?.addEventListener('click', closeCreateTokenModal);
        document.getElementById('cancelCreateTokenBtn')?.addEventListener('click', closeCreateTokenModal);
        document.getElementById('closeTokenSecretModal')?.addEventListener('click', closeTokenSecretModal);

        // Close modals when clicking outside (on the backdrop)
        createTokenModal?.addEventListener('click', (event) => {
            if (event.target === createTokenModal) {
                closeCreateTokenModal();
            }
        });
        tokenSecretModal?.addEventListener('click', (event) => {
            if (event.target === tokenSecretModal) {
                closeTokenSecretModal();
            }
        });

        // Copy token button
        document.getElementById('copyTokenBtn')?.addEventListener('click', async () => {
            const tokenValue = document.getElementById('newTokenValue').value;
            const copyBtn = document.getElementById('copyTokenBtn');
            const copyIcon = document.getElementById('copyTokenIcon');
            const copyText = document.getElementById('copyTokenText');

            try {
                await navigator.clipboard.writeText(tokenValue);

                // Visual feedback - change to success state
                copyIcon.classList.remove('fa-copy', 'text-[var(--text-muted)]');
                copyIcon.classList.add('fa-check', 'text-green-500');
                copyText.classList.remove('hidden', 'text-[var(--text-muted)]');
                copyText.classList.add('text-green-500');
                copyBtn.classList.add('bg-green-50', 'border-green-200');

                // Reset after 2 seconds
                setTimeout(() => {
                    copyIcon.classList.remove('fa-check', 'text-green-500');
                    copyIcon.classList.add('fa-copy', 'text-[var(--text-muted)]');
                    copyText.classList.add('hidden', 'text-[var(--text-muted)]');
                    copyText.classList.remove('text-green-500');
                    copyBtn.classList.remove('bg-green-50', 'border-green-200');
                }, 2000);

                showToast(tf('account.tokensTab.copied', 'Token copied to clipboard'), 'success');
            } catch (error) {
                console.error('Error copying token:', error);
                showToast(tf('account.tokensTab.copyFailed', 'Couldn\'t copy token to clipboard'), 'error');
            }
        });

        document.getElementById('tokenScopePreset')?.addEventListener('change', (e) => {
            document.getElementById('tokenScopeBoxes').classList.toggle('hidden', e.target.value !== 'custom');
            syncCreateTokenUploads();
        });
        document.getElementById('tokenScopeBoxes')?.addEventListener('change', syncCreateTokenUploads);

        // Form submission handler
        createTokenForm?.addEventListener('submit', async (e) => {
            e.preventDefault();

            const tokenName = document.getElementById('tokenNameInput').value.trim();
            const expiresInDays = parseInt(document.getElementById('tokenExpirationSelect').value);
            // Scopes (mailr spec G1): a preset, or the ticked boxes for Custom.
            const scopes = formScopes();
            if (!scopes.length) {
                showToast(tf('account.tokensTab.scopeRequired', 'Choose at least one kind of access'), 'error');
                return;
            }

            if (!tokenName) {
                showToast(tf('account.tokensTab.nameRequired', 'Enter a token name'), 'error');
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/tokens', {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify({
                        name: tokenName,
                        expires_in_days: expiresInDays,
                        scopes: scopes,
                        ...(createUploadChoices && canUpload(scopes)
                            ? readUploadFields(createTokenUploads, createUploadChoices.foldersEnabled) : {})
                    })
                });

                if (!response.ok) {
                    const errorData = await response.json();
                    // The account holds as many active tokens as the server allows (#484).
                    if (errorData.code === 'token_limit_reached') {
                        const key = 'apiTokens.limitReached';
                        const text = window.i18n ? window.i18n.t(key, { max: errorData.max_tokens }) : key;
                        showToast(text !== key ? text : errorData.error, 'error');
                        return;
                    }
                    throw new Error(errorData.error || tf('errors.serverErrorStatus', `HTTP ${response.status}`, { status: response.status }));
                }

                const data = await response.json();

                // Add to local list
                tokensData.unshift({
                    id: data.id,
                    name: data.name,
                    created_at: data.created_at,
                    last_used_at: data.last_used_at,
                    expires_at: data.expires_at,
                    revoked: data.revoked,
                    scopes: data.scopes,
                    default_tags: data.default_tags,
                    default_folder: data.default_folder
                });

                renderTokensList();

                // Close create modal and show secret modal
                closeCreateTokenModal();
                showTokenSecretModal(data.token, data.name, data.expires_at);

                showToast(tf('account.tokensTab.created', 'API token created'), 'success');
            } catch (error) {
                console.error('Error creating token:', error);
                showToast(tf('account.tokensTab.createFailed', 'Couldn\'t create token: ' + error.message, { error: error.message }), 'error');
            }
        });

        // Called by the revoke button of each token card (renderTokensList)
        window.revokeToken = async function(tokenId, tokenName) {
            if (!(await confirmDialog({ message: tf('account.tokensTab.confirmRevoke', `Are you sure you want to revoke the token "${tokenName}"? This action cannot be undone and any applications using this token will lose access.`, { name: tokenName }), confirmLabel: tf('common.revoke', 'Revoke'), danger: true }))) {
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch(`/api/tokens/${tokenId}`, {
                    method: 'DELETE',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('errors.serverErrorStatus', `HTTP ${response.status}`, { status: response.status }));
                }

                // Remove from local list
                tokensData = tokensData.filter(t => t.id !== tokenId);
                renderTokensList();

                showToast(tf('account.tokensTab.revoked', 'Token revoked'), 'success');
            } catch (error) {
                console.error('Error revoking token:', error);
                showToast(tf('account.tokensTab.revokeFailed', 'Couldn\'t revoke token: ' + error.message, { error: error.message }), 'error');
            }
        };

        // Template Management Functions
        let templates = [];
        let currentTemplate = null;
        let isEditingTemplate = false;

        async function loadTemplates() {
            try {
                const response = await fetch('/api/transcript-templates');
                if (!response.ok) {
                    throw new Error('Failed to load templates');
                }
                templates = await response.json();

                // Create default templates if none exist
                if (templates.length === 0) {
                    document.getElementById('createDefaultTemplatesBtn').style.display = 'block';
                } else {
                    document.getElementById('createDefaultTemplatesBtn').style.display = 'none';
                }

                renderTemplatesList();
            } catch (error) {
                console.error('Error loading templates:', error);
                showToast(tf('account.templatesTab.loadFailed', 'Couldn\'t load templates'), 'error');
            }
        }

        function renderTemplatesList() {
            const templatesList = document.getElementById('templatesList');
            templatesList.innerHTML = '';

            if (templates.length === 0) {
                templatesList.innerHTML = safeHtml`<p class="text-sm text-[var(--text-muted)] text-center py-4">${tf('account.templatesTab.noTemplates', 'No templates yet')}</p>`;
                return;
            }

            templates.forEach(template => {
                const templateItem = document.createElement('div');
                templateItem.className = 'p-3 bg-[var(--bg-primary)] rounded-md hover:bg-[var(--bg-tertiary)] cursor-pointer transition-colors border border-[var(--border-primary)]';
                if (template.is_default) {
                    templateItem.className += ' ring-2 ring-[var(--ring-focus)]';
                }

                templateItem.innerHTML = safeHtml`
                    <div class="flex items-start justify-between">
                        <div class="flex-1">
                            <h4 class="text-sm font-medium text-[var(--text-primary)]">${template.name}</h4>
                            ${template.description ? safeHtml`<p class="text-xs text-[var(--text-muted)] mt-1">${template.description}</p>` : ''}
                            ${template.is_default ? safeHtml`<span class="text-xs text-[var(--text-accent)] mt-1"><i class="fas fa-star mr-1"></i>${t('transcriptTemplates.default')}</span>` : ''}
                        </div>
                    </div>
                `;

                templateItem.addEventListener('click', () => selectTemplate(template));
                templatesList.appendChild(templateItem);
            });
        }

        function selectTemplate(template) {
            currentTemplate = template;
            isEditingTemplate = true;

            // Show editor, hide empty state
            document.getElementById('templateEditor').classList.remove('hidden');
            document.getElementById('templateEmptyState').classList.add('hidden');

            // Populate form
            document.getElementById('templateName').value = template.name;
            document.getElementById('templateDescription').value = template.description || '';
            document.getElementById('templateHeader').value = template.header || '';
            document.getElementById('templateContent').value = template.template;
            document.getElementById('templateIsDefault').checked = template.is_default;

            // Show delete button
            document.getElementById('deleteTemplateBtn').classList.remove('hidden');
        }

        function createNewTemplate() {
            currentTemplate = null;
            isEditingTemplate = false;

            // Show editor, hide empty state
            document.getElementById('templateEditor').classList.remove('hidden');
            document.getElementById('templateEmptyState').classList.add('hidden');

            // Clear form
            document.getElementById('templateForm').reset();

            // Hide delete button
            document.getElementById('deleteTemplateBtn').classList.add('hidden');
        }

        document.getElementById('createTemplateBtn')?.addEventListener('click', createNewTemplate);

        document.getElementById('cancelTemplateBtn')?.addEventListener('click', () => {
            // Hide editor, show empty state
            document.getElementById('templateEditor').classList.add('hidden');
            document.getElementById('templateEmptyState').classList.remove('hidden');
            currentTemplate = null;
            isEditingTemplate = false;
        });

        document.getElementById('templateForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();

            const templateData = {
                name: document.getElementById('templateName').value,
                description: document.getElementById('templateDescription').value,
                header: document.getElementById('templateHeader').value,
                template: document.getElementById('templateContent').value,
                is_default: document.getElementById('templateIsDefault').checked
            };

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const url = isEditingTemplate ? `/api/transcript-templates/${currentTemplate.id}` : '/api/transcript-templates';
                const method = isEditingTemplate ? 'PUT' : 'POST';

                const response = await fetch(url, {
                    method: method,
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify(templateData)
                });

                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('account.templatesTab.saveFailed', 'Couldn\'t save template'));
                }

                const savedTemplate = await response.json();

                if (isEditingTemplate) {
                    // Update existing template
                    const index = templates.findIndex(t => t.id === savedTemplate.id);
                    if (index !== -1) {
                        templates[index] = savedTemplate;
                    }
                } else {
                    // Add new template
                    templates.push(savedTemplate);
                }

                // Update default status for other templates if needed
                if (savedTemplate.is_default) {
                    templates.forEach(t => {
                        if (t.id !== savedTemplate.id) {
                            t.is_default = false;
                        }
                    });
                }

                renderTemplatesList();
                showToast(isEditingTemplate
                    ? tf('account.templatesTab.updated', 'Template updated')
                    : tf('account.templatesTab.created', 'Template created'), 'success');

                // Hide editor
                document.getElementById('templateEditor').classList.add('hidden');
                document.getElementById('templateEmptyState').classList.remove('hidden');
                currentTemplate = null;
                isEditingTemplate = false;
            } catch (error) {
                console.error('Error saving template:', error);
                showToast(error.message || tf('account.templatesTab.saveFailed', 'Couldn\'t save template'), 'error');
            }
        });

        document.getElementById('deleteTemplateBtn')?.addEventListener('click', async () => {
            if (!currentTemplate || !(await confirmDialog({ message: tf('account.templatesTab.confirmDelete', 'Delete this template?'), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) {
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch(`/api/transcript-templates/${currentTemplate.id}`, {
                    method: 'DELETE',
                    headers: {
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    throw new Error('Failed to delete template');
                }

                // Remove from local array
                templates = templates.filter(t => t.id !== currentTemplate.id);
                renderTemplatesList();

                // Hide editor
                document.getElementById('templateEditor').classList.add('hidden');
                document.getElementById('templateEmptyState').classList.remove('hidden');
                currentTemplate = null;
                isEditingTemplate = false;

                showToast(tf('account.templatesTab.deleted', 'Template deleted'), 'success');
            } catch (error) {
                console.error('Error deleting template:', error);
                showToast(tf('account.templatesTab.deleteFailed', 'Couldn\'t delete template'), 'error');
            }
        });

        document.getElementById('createDefaultTemplatesBtn')?.addEventListener('click', async () => {
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/transcript-templates/create-defaults', {
                    method: 'POST',
                    headers: {
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    throw new Error('Failed to create default templates');
                }

                const result = await response.json();
                templates = result.templates;
                renderTemplatesList();
                showToast(tf('account.templatesTab.defaultsCreated', 'Default templates created'), 'success');
            } catch (error) {
                console.error('Error creating default templates:', error);
                showToast(tf('account.templatesTab.defaultsFailed', 'Couldn\'t create default templates'), 'error');
            }
        });

        // ============================================
        // Initial-Prompt (Transcription) Templates
        // ============================================
        // var (not let) so these hoist: the prompts tab can be activated from a
        // #prompts hash during page init, before this line runs, and the handler
        // reads ipTemplatesLoaded — a `let` would throw a TDZ ReferenceError.
        var ipTemplates = [];
        var ipCurrentTemplate = null;
        var ipIsEditing = false;
        var ipTemplatesLoaded = false;

        async function loadInitialPromptTemplates() {
            try {
                const response = await fetch('/api/initial-prompt-templates');
                if (!response.ok) throw new Error('Failed to load prompts');
                ipTemplates = await response.json();
                ipTemplatesLoaded = true;
                const btn = document.getElementById('ipCreateDefaultTemplatesBtn');
                if (btn) btn.style.display = ipTemplates.length === 0 ? 'block' : 'none';
                renderIpTemplatesList();
                populateInitialPromptPickers();
            } catch (error) {
                console.error('Error loading initial-prompt templates:', error);
                showToast(tf('account.promptTemplatesTab.loadFailed', 'Couldn\'t load transcription prompts'), 'error');
            }
        }

        // Used by the account/tag/folder editors: fetch once, then just refresh
        // their "pick from saved" dropdowns on subsequent opens.
        async function ensureInitialPromptTemplatesLoaded() {
            if (ipTemplatesLoaded) {
                populateInitialPromptPickers();
                return;
            }
            await loadInitialPromptTemplates();
        }

        // Populate the per-feature timestamp-format dropdowns (#304) with the
        // user's transcript templates, preserving each one's saved selection.
        async function loadTimestampTemplatePickers() {
            const pickers = document.querySelectorAll('select.ts-template-picker');
            if (!pickers.length) return;
            try {
                const resp = await fetch('/api/transcript-templates');
                if (!resp.ok) return;
                const tts = await resp.json();
                pickers.forEach(sel => {
                    while (sel.options.length > 1) sel.remove(1);  // keep the "Default" option
                    tts.forEach(tpl => {
                        const opt = document.createElement('option');
                        opt.value = String(tpl.id);
                        opt.textContent = tpl.name;
                        sel.appendChild(opt);
                    });
                    sel.value = sel.dataset.selected || '';
                });
            } catch (_) { /* leave default-only */ }
        }

        function renderIpTemplatesList() {
            const list = document.getElementById('ipTemplatesList');
            if (!list) return;
            list.innerHTML = '';
            if (ipTemplates.length === 0) {
                list.innerHTML = safeHtml`<p class="text-sm text-[var(--text-muted)] text-center py-4">${tf('account.promptTemplatesTab.noPrompts', 'No prompts yet')}</p>`;
                return;
            }
            ipTemplates.forEach(template => {
                const item = document.createElement('div');
                item.className = 'p-3 bg-[var(--bg-primary)] rounded-md hover:bg-[var(--bg-tertiary)] cursor-pointer transition-colors border border-[var(--border-primary)]';
                if (template.is_default) item.className += ' ring-2 ring-[var(--ring-focus)]';
                // Build with textContent (not innerHTML) so user-supplied name /
                // description can never be interpreted as markup.
                const col = document.createElement('div');
                col.className = 'flex-1';
                const h4 = document.createElement('h4');
                h4.className = 'text-sm font-medium text-[var(--text-primary)]';
                h4.textContent = template.name;
                col.appendChild(h4);
                if (template.description) {
                    const p = document.createElement('p');
                    p.className = 'text-xs text-[var(--text-muted)] mt-1';
                    p.textContent = template.description;
                    col.appendChild(p);
                }
                if (template.is_default) {
                    const span = document.createElement('span');
                    span.className = 'text-xs text-[var(--text-accent)] mt-1';
                    span.innerHTML = '<i class="fas fa-star mr-1"></i>';
                    span.appendChild(document.createTextNode(t('initialPromptTemplates.default')));
                    col.appendChild(span);
                }
                const wrap = document.createElement('div');
                wrap.className = 'flex items-start justify-between';
                wrap.appendChild(col);
                item.appendChild(wrap);
                item.addEventListener('click', () => selectIpTemplate(template));
                list.appendChild(item);
            });
        }

        function selectIpTemplate(template) {
            ipCurrentTemplate = template;
            ipIsEditing = true;
            document.getElementById('ipTemplateEditor').classList.remove('hidden');
            document.getElementById('ipTemplateEmptyState').classList.add('hidden');
            document.getElementById('ipTemplateName').value = template.name;
            document.getElementById('ipTemplateDescription').value = template.description || '';
            document.getElementById('ipTemplateContent').value = template.template || '';
            document.getElementById('ipTemplateHotwords').value = template.hotwords || '';
            document.getElementById('ipTemplateIsDefault').checked = template.is_default;
            document.getElementById('ipDeleteTemplateBtn').classList.remove('hidden');
        }

        function createNewIpTemplate() {
            ipCurrentTemplate = null;
            ipIsEditing = false;
            document.getElementById('ipTemplateEditor').classList.remove('hidden');
            document.getElementById('ipTemplateEmptyState').classList.add('hidden');
            document.getElementById('ipTemplateForm').reset();
            document.getElementById('ipDeleteTemplateBtn').classList.add('hidden');
        }

        document.getElementById('ipCreateTemplateBtn')?.addEventListener('click', createNewIpTemplate);

        document.getElementById('ipCancelTemplateBtn')?.addEventListener('click', () => {
            document.getElementById('ipTemplateEditor').classList.add('hidden');
            document.getElementById('ipTemplateEmptyState').classList.remove('hidden');
            ipCurrentTemplate = null;
            ipIsEditing = false;
        });

        document.getElementById('ipTemplateForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const templateData = {
                name: document.getElementById('ipTemplateName').value,
                description: document.getElementById('ipTemplateDescription').value,
                template: document.getElementById('ipTemplateContent').value,
                hotwords: document.getElementById('ipTemplateHotwords').value,
                is_default: document.getElementById('ipTemplateIsDefault').checked
            };
            if (!templateData.name.trim() || !(templateData.template.trim() || templateData.hotwords.trim())) {
                showToast(tf('account.promptTemplatesTab.nameAndContentRequired', 'Enter a name and a prompt or hotwords'), 'error');
                return;
            }
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const url = ipIsEditing ? `/api/initial-prompt-templates/${ipCurrentTemplate.id}` : '/api/initial-prompt-templates';
                const method = ipIsEditing ? 'PUT' : 'POST';
                const response = await fetch(url, {
                    method,
                    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken },
                    body: JSON.stringify(templateData)
                });
                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('account.promptTemplatesTab.saveFailed', 'Couldn\'t save prompt'));
                }
                const saved = await response.json();
                if (ipIsEditing) {
                    const index = ipTemplates.findIndex(t => t.id === saved.id);
                    if (index !== -1) ipTemplates[index] = saved;
                } else {
                    ipTemplates.push(saved);
                }
                if (saved.is_default) {
                    ipTemplates.forEach(t => { if (t.id !== saved.id) t.is_default = false; });
                }
                renderIpTemplatesList();
                populateInitialPromptPickers();
                showToast(ipIsEditing
                    ? tf('account.promptTemplatesTab.updated', 'Prompt updated')
                    : tf('account.promptTemplatesTab.created', 'Prompt created'), 'success');
                document.getElementById('ipTemplateEditor').classList.add('hidden');
                document.getElementById('ipTemplateEmptyState').classList.remove('hidden');
                ipCurrentTemplate = null;
                ipIsEditing = false;
            } catch (error) {
                console.error('Error saving initial-prompt template:', error);
                showToast(error.message || tf('account.promptTemplatesTab.saveFailed', 'Couldn\'t save prompt'), 'error');
            }
        });

        document.getElementById('ipDeleteTemplateBtn')?.addEventListener('click', async () => {
            if (!ipCurrentTemplate || !(await confirmDialog({ message: tf('account.promptTemplatesTab.confirmDelete', 'Delete this prompt?'), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) return;
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch(`/api/initial-prompt-templates/${ipCurrentTemplate.id}`, {
                    method: 'DELETE',
                    headers: { 'X-CSRFToken': csrfToken }
                });
                if (!response.ok) throw new Error('Failed to delete prompt');
                ipTemplates = ipTemplates.filter(t => t.id !== ipCurrentTemplate.id);
                renderIpTemplatesList();
                populateInitialPromptPickers();
                document.getElementById('ipTemplateEditor').classList.add('hidden');
                document.getElementById('ipTemplateEmptyState').classList.remove('hidden');
                ipCurrentTemplate = null;
                ipIsEditing = false;
                showToast(tf('account.promptTemplatesTab.deleted', 'Prompt deleted'), 'success');
            } catch (error) {
                console.error('Error deleting initial-prompt template:', error);
                showToast(tf('account.promptTemplatesTab.deleteFailed', 'Couldn\'t delete prompt'), 'error');
            }
        });

        document.getElementById('ipCreateDefaultTemplatesBtn')?.addEventListener('click', async () => {
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/initial-prompt-templates/create-defaults', {
                    method: 'POST',
                    headers: { 'X-CSRFToken': csrfToken }
                });
                if (!response.ok) throw new Error('Failed to create starter prompts');
                const result = await response.json();
                if (result.templates) {
                    ipTemplates = result.templates;
                    renderIpTemplatesList();
                    populateInitialPromptPickers();
                }
                showToast(tf('account.promptTemplatesTab.startersCreated', 'Starter prompts created'), 'success');
            } catch (error) {
                console.error('Error creating starter prompts:', error);
                showToast(tf('account.promptTemplatesTab.startersFailed', 'Couldn\'t create starter prompts'), 'error');
            }
        });

        // Fill any <select class="ip-template-picker"> with the saved prompts so
        // account/tag/folder editors can pick one to drop into their textarea.
        // Each picker declares its target textarea id via data-target.
        function populateInitialPromptPickers() {
            document.querySelectorAll('select.ip-template-picker').forEach(sel => {
                // Only show the picker once the user actually has saved prompts,
                // so single-prompt users keep a clean editor.
                sel.style.display = ipTemplates.length ? '' : 'none';
                sel.innerHTML = safeHtml`<option value="">${tf('initialPromptTemplates.pickPlaceholder', 'Insert a saved template…')}</option>`;
                ipTemplates.forEach(tpl => {
                    const opt = document.createElement('option');
                    opt.value = String(tpl.id);
                    opt.textContent = tpl.name;
                    sel.appendChild(opt);
                });
            });
        }

        // Delegated handler: choosing a saved template fills BOTH the picker's
        // target prompt field (data-target) and its hotwords field
        // (data-target-hotwords), so a transcription template applies prompt +
        // hotwords together.
        document.addEventListener('change', (e) => {
            const sel = e.target;
            if (!sel.classList || !sel.classList.contains('ip-template-picker')) return;
            const tpl = ipTemplates.find(t => String(t.id) === sel.value);
            if (tpl) {
                const promptTarget = document.getElementById(sel.dataset.target);
                if (promptTarget) {
                    promptTarget.value = tpl.template || '';
                    promptTarget.dispatchEvent(new Event('input', { bubbles: true }));
                }
                const hotwordsTarget = sel.dataset.targetHotwords
                    ? document.getElementById(sel.dataset.targetHotwords) : null;
                if (hotwordsTarget) {
                    hotwordsTarget.value = tpl.hotwords || '';
                    hotwordsTarget.dispatchEvent(new Event('input', { bubbles: true }));
                }
            }
            sel.value = '';
        });

        // ============================================
        // Templates Sub-tabs (Transcript / Export / Naming)
        // ============================================
        const subtabTranscript = document.getElementById('subtab-transcript');
        const subtabExport = document.getElementById('subtab-export');
        const subtabNaming = document.getElementById('subtab-naming');
        const subtabInitialPrompts = document.getElementById('subtab-initial-prompts');
        const subcontentTranscript = document.getElementById('subcontent-transcript');
        const subcontentExport = document.getElementById('subcontent-export');
        const subcontentNaming = document.getElementById('subcontent-naming');
        const subcontentInitialPrompts = document.getElementById('subcontent-initial-prompts');

        function switchTemplateSubtab(tab) {
            // The .tab CSS drives the active underline off the `is-active` class
            // (same as the main account tabs), so toggle that — not ad-hoc border
            // utilities — otherwise the first tab stays underlined permanently.
            const subtabMap = {
                transcript: [subtabTranscript, subcontentTranscript],
                export: [subtabExport, subcontentExport],
                naming: [subtabNaming, subcontentNaming],
                'initial-prompts': [subtabInitialPrompts, subcontentInitialPrompts],
            };
            Object.values(subtabMap).forEach(([btn, panel]) => {
                btn?.classList.remove('is-active');
                panel?.classList.add('hidden');
            });
            const [activeBtn, activePanel] = subtabMap[tab] || [];
            activeBtn?.classList.add('is-active');
            activePanel?.classList.remove('hidden');

            if (tab === 'export') loadExportTemplates();
            else if (tab === 'naming') loadNamingTemplates();
            else if (tab === 'initial-prompts') loadInitialPromptTemplates();
        }

        subtabTranscript?.addEventListener('click', () => switchTemplateSubtab('transcript'));
        subtabExport?.addEventListener('click', () => switchTemplateSubtab('export'));
        subtabNaming?.addEventListener('click', () => switchTemplateSubtab('naming'));
        subtabInitialPrompts?.addEventListener('click', () => switchTemplateSubtab('initial-prompts'));

        // ============================================
        // Copy Variable Button Handler
        // ============================================
        document.querySelectorAll('.copy-var-btn').forEach(btn => {
            btn.addEventListener('click', async function(e) {
                e.preventDefault();
                const textToCopy = this.getAttribute('data-copy');
                try {
                    await navigator.clipboard.writeText(textToCopy);
                    // Visual feedback - change icon temporarily
                    const icon = this.querySelector('i');
                    if (icon) {
                        icon.classList.remove('fa-copy');
                        icon.classList.add('fa-check');
                        icon.classList.remove('text-[var(--text-muted)]');
                        icon.classList.add('text-green-500');
                        setTimeout(() => {
                            icon.classList.remove('fa-check');
                            icon.classList.add('fa-copy');
                            icon.classList.remove('text-green-500');
                            icon.classList.add('text-[var(--text-muted)]');
                        }, 1000);
                    }
                } catch (err) {
                    console.error('Failed to copy:', err);
                }
            });
        });

        // ============================================
        // Export Templates Management
        // ============================================
        let exportTemplates = [];
        let currentExportTemplate = null;
        let isEditingExportTemplate = false;
        let exportTemplatesLoaded = false;

        async function loadExportTemplates() {
            if (exportTemplatesLoaded) return;

            try {
                const response = await fetch('/api/export-templates');
                if (!response.ok) {
                    throw new Error('Failed to load export templates');
                }
                exportTemplates = await response.json();
                exportTemplatesLoaded = true;

                // Show/hide create defaults button
                if (exportTemplates.length === 0) {
                    document.getElementById('createDefaultExportTemplatesBtn').style.display = 'block';
                } else {
                    document.getElementById('createDefaultExportTemplatesBtn').style.display = 'none';
                }

                renderExportTemplatesList();
            } catch (error) {
                console.error('Error loading export templates:', error);
                showToast(tf('account.exportTemplatesTab.loadFailed', 'Couldn\'t load export templates'), 'error');
            }
        }

        function renderExportTemplatesList() {
            const list = document.getElementById('exportTemplatesList');
            if (!list) return;
            list.textContent = '';

            if (exportTemplates.length === 0) {
                const emptyMsg = document.createElement('p');
                emptyMsg.className = 'text-sm text-[var(--text-muted)] text-center py-4';
                emptyMsg.textContent = tf('account.templatesTab.noTemplates', 'No templates yet');
                list.appendChild(emptyMsg);
                return;
            }

            exportTemplates.forEach(template => {
                const item = document.createElement('div');
                item.className = 'p-3 bg-[var(--bg-primary)] rounded-md hover:bg-[var(--bg-tertiary)] cursor-pointer transition-colors border border-[var(--border-primary)]';
                if (template.is_default) {
                    item.className += ' ring-2 ring-[var(--ring-focus)]';
                }

                const wrapper = document.createElement('div');
                wrapper.className = 'flex items-start justify-between';

                const inner = document.createElement('div');
                inner.className = 'flex-1';

                const nameEl = document.createElement('h4');
                nameEl.className = 'text-sm font-medium text-[var(--text-primary)]';
                nameEl.textContent = template.name;
                inner.appendChild(nameEl);

                if (template.description) {
                    const descEl = document.createElement('p');
                    descEl.className = 'text-xs text-[var(--text-muted)] mt-1';
                    descEl.textContent = template.description;
                    inner.appendChild(descEl);
                }

                if (template.is_default) {
                    const defaultEl = document.createElement('span');
                    defaultEl.className = 'text-xs text-[var(--text-accent)] mt-1';
                    const starIcon = document.createElement('i');
                    starIcon.className = 'fas fa-star mr-1';
                    defaultEl.appendChild(starIcon);
                    defaultEl.appendChild(document.createTextNode(t('exportTemplates.default')));
                    inner.appendChild(defaultEl);
                }

                wrapper.appendChild(inner);
                item.appendChild(wrapper);

                item.addEventListener('click', () => selectExportTemplate(template));
                list.appendChild(item);
            });
        }

        function selectExportTemplate(template) {
            currentExportTemplate = template;
            isEditingExportTemplate = true;

            // Show editor, hide empty state
            document.getElementById('exportTemplateEditor').classList.remove('hidden');
            document.getElementById('exportTemplateEmptyState').classList.add('hidden');

            // Populate form
            document.getElementById('exportTemplateName').value = template.name;
            document.getElementById('exportTemplateDescription').value = template.description || '';
            document.getElementById('exportTemplateContent').value = template.template;
            document.getElementById('exportTemplateIsDefault').checked = template.is_default;

            // Show delete button
            document.getElementById('deleteExportTemplateBtn').classList.remove('hidden');
        }

        function createNewExportTemplate() {
            currentExportTemplate = null;
            isEditingExportTemplate = false;

            // Show editor, hide empty state
            document.getElementById('exportTemplateEditor').classList.remove('hidden');
            document.getElementById('exportTemplateEmptyState').classList.add('hidden');

            // Clear form
            document.getElementById('exportTemplateForm').reset();

            // Hide delete button
            document.getElementById('deleteExportTemplateBtn').classList.add('hidden');
        }

        document.getElementById('createExportTemplateBtn')?.addEventListener('click', createNewExportTemplate);

        document.getElementById('cancelExportTemplateBtn')?.addEventListener('click', () => {
            document.getElementById('exportTemplateEditor').classList.add('hidden');
            document.getElementById('exportTemplateEmptyState').classList.remove('hidden');
            currentExportTemplate = null;
            isEditingExportTemplate = false;
        });

        document.getElementById('exportTemplateForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();

            const templateData = {
                name: document.getElementById('exportTemplateName').value,
                description: document.getElementById('exportTemplateDescription').value,
                template: document.getElementById('exportTemplateContent').value,
                is_default: document.getElementById('exportTemplateIsDefault').checked
            };

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const url = isEditingExportTemplate ? `/api/export-templates/${currentExportTemplate.id}` : '/api/export-templates';
                const method = isEditingExportTemplate ? 'PUT' : 'POST';

                const response = await fetch(url, {
                    method: method,
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify(templateData)
                });

                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('account.exportTemplatesTab.saveFailed', 'Couldn\'t save export template'));
                }

                const savedTemplate = await response.json();

                if (isEditingExportTemplate) {
                    const index = exportTemplates.findIndex(t => t.id === savedTemplate.id);
                    if (index !== -1) {
                        exportTemplates[index] = savedTemplate;
                    }
                } else {
                    exportTemplates.push(savedTemplate);
                }

                // Update default status for other templates if needed
                if (savedTemplate.is_default) {
                    exportTemplates.forEach(t => {
                        if (t.id !== savedTemplate.id) {
                            t.is_default = false;
                        }
                    });
                }

                renderExportTemplatesList();
                showToast(isEditingExportTemplate
                    ? tf('account.exportTemplatesTab.updated', 'Export template updated')
                    : tf('account.exportTemplatesTab.created', 'Export template created'), 'success');

                document.getElementById('exportTemplateEditor').classList.add('hidden');
                document.getElementById('exportTemplateEmptyState').classList.remove('hidden');
                currentExportTemplate = null;
                isEditingExportTemplate = false;
            } catch (error) {
                console.error('Error saving export template:', error);
                showToast(error.message || tf('account.exportTemplatesTab.saveFailed', 'Couldn\'t save export template'), 'error');
            }
        });

        document.getElementById('deleteExportTemplateBtn')?.addEventListener('click', async () => {
            if (!currentExportTemplate || !(await confirmDialog({ message: tf('account.exportTemplatesTab.confirmDelete', 'Delete this export template?'), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) {
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch(`/api/export-templates/${currentExportTemplate.id}`, {
                    method: 'DELETE',
                    headers: {
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    throw new Error('Failed to delete export template');
                }

                exportTemplates = exportTemplates.filter(t => t.id !== currentExportTemplate.id);
                renderExportTemplatesList();

                document.getElementById('exportTemplateEditor').classList.add('hidden');
                document.getElementById('exportTemplateEmptyState').classList.remove('hidden');
                currentExportTemplate = null;
                isEditingExportTemplate = false;

                showToast(tf('account.exportTemplatesTab.deleted', 'Export template deleted'), 'success');
            } catch (error) {
                console.error('Error deleting export template:', error);
                showToast(tf('account.exportTemplatesTab.deleteFailed', 'Couldn\'t delete export template'), 'error');
            }
        });

        document.getElementById('createDefaultExportTemplatesBtn')?.addEventListener('click', async () => {
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/export-templates/create-defaults', {
                    method: 'POST',
                    headers: {
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    throw new Error('Failed to create default export template');
                }

                const result = await response.json();
                exportTemplates = result.templates;
                renderExportTemplatesList();
                document.getElementById('createDefaultExportTemplatesBtn').style.display = 'none';
                showToast(tf('account.exportTemplatesTab.defaultCreated', 'Default export template created'), 'success');
            } catch (error) {
                console.error('Error creating default export template:', error);
                showToast(tf('account.exportTemplatesTab.defaultFailed', 'Couldn\'t create default export template'), 'error');
            }
        });

        // Bulk-export existing recordings to the auto-export directory. Reuses
        // the same server-side writer as auto-export; only present when the
        // server has auto-export enabled (the card is Jinja-gated).
        document.getElementById('bulkExportBtn')?.addEventListener('click', async (e) => {
            const btn = e.currentTarget;
            const statusEl = document.getElementById('bulkExportStatus');
            const original = btn.innerHTML;
            btn.disabled = true;
            btn.innerHTML = safeHtml`<i class="fas fa-spinner fa-spin mr-2"></i><span>${t('exportTemplates.bulkExportRunning')}</span>`;
            if (statusEl) { statusEl.classList.add('hidden'); }
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/recordings/export-existing', {
                    method: 'POST',
                    headers: { 'X-CSRFToken': csrfToken }
                });
                const result = await response.json();
                if (!response.ok) {
                    throw new Error(result.error || t('exportTemplates.bulkExportFailed'));
                }
                const msg = t('exportTemplates.bulkExportResult', { exported: result.exported, total: result.total });
                if (statusEl) {
                    statusEl.textContent = msg;
                    statusEl.classList.remove('hidden', 'text-red-500');
                    statusEl.style.color = 'var(--text-secondary)';
                }
                showToast(msg, 'success');
            } catch (error) {
                console.error('Bulk export error:', error);
                const msg = (error && error.message) || t('exportTemplates.bulkExportFailed');
                if (statusEl) {
                    statusEl.textContent = msg;
                    statusEl.classList.remove('hidden');
                    statusEl.style.color = 'var(--color-danger, #ef4444)';
                }
                showToast(t('exportTemplates.bulkExportFailed'), 'error');
            } finally {
                btn.disabled = false;
                btn.innerHTML = original;
            }
        });

        // Export filename template (#348): saves via the /account settings
        // form branch (field presence selects the branch server-side). When
        // the template changed, surface a note that previously exported
        // files keep their names until "Rename existing exports" is used.
        (function () {
            const form = document.getElementById('exportFilenameForm');
            if (!form) return;
            const input = document.getElementById('exportFilenameTemplateInput');
            const statusEl = document.getElementById('exportFilenameStatus');
            let savedValue = input.value.trim();

            const showFilenameStatus = (msg, isError) => {
                if (!statusEl) return;
                statusEl.textContent = msg;
                statusEl.classList.remove('hidden');
                statusEl.style.color = isError ? 'var(--color-danger, #ef4444)' : 'var(--text-secondary)';
            };

            form.addEventListener('submit', async (e) => {
                e.preventDefault();
                const submitBtn = form.querySelector('[type=submit]');
                if (submitBtn) submitBtn.disabled = true;
                try {
                    const fd = new FormData(form);
                    const csrfToken = form.querySelector('[name=csrf_token]')?.value;
                    const response = await fetch(form.action || window.location.href, {
                        method: 'POST',
                        headers: {
                            'X-Requested-With': 'XMLHttpRequest',
                            ...(csrfToken ? { 'X-CSRFToken': csrfToken } : {})
                        },
                        body: fd,
                        credentials: 'same-origin'
                    });
                    const result = await response.json().catch(() => ({}));
                    if (!response.ok) {
                        throw new Error(result.error || t('exportTemplates.filenameTemplateInvalid'));
                    }
                    const changed = input.value.trim() !== savedValue;
                    savedValue = input.value.trim();
                    if (changed) {
                        showFilenameStatus(t('exportTemplates.filenameSavedRenameNote'), false);
                    } else if (statusEl) {
                        statusEl.classList.add('hidden');
                    }
                    showToast(t('exportTemplates.filenameTemplateSaved'), 'success');
                } catch (err) {
                    console.error('[export filename template]', err);
                    const msg = (err && err.message) || t('exportTemplates.filenameTemplateInvalid');
                    showFilenameStatus(msg, true);
                    showToast(msg, 'error');
                } finally {
                    if (submitBtn) submitBtn.disabled = false;
                }
            });

            document.getElementById('renameExportsBtn')?.addEventListener('click', async (e) => {
                // Read before the question: the event has no currentTarget once the handler has waited
                const btn = e.currentTarget;
                if (!(await confirmDialog({ message: t('exportTemplates.renameConfirm'), confirmLabel: t('common.rename'), danger: false }))) return;
                btn.disabled = true;
                try {
                    const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                    const response = await fetch('/api/export/apply-filename-template', {
                        method: 'POST',
                        headers: { 'X-CSRFToken': csrfToken }
                    });
                    const result = await response.json();
                    if (!response.ok) {
                        throw new Error(result.error || t('exportTemplates.renameFailed'));
                    }
                    const msg = t('exportTemplates.renameResult', {
                        renamed: result.renamed,
                        skipped: result.skipped,
                        errors: result.errors
                    });
                    showFilenameStatus(msg, false);
                    showToast(msg, 'success');
                } catch (error) {
                    console.error('Rename exports error:', error);
                    showFilenameStatus((error && error.message) || t('exportTemplates.renameFailed'), true);
                    showToast(t('exportTemplates.renameFailed'), 'error');
                } finally {
                    btn.disabled = false;
                }
            });
        })();

        // ============================================
        // Naming Templates Management
        // ============================================
        let namingTemplates = [];
        let currentNamingTemplate = null;
        let isEditingNamingTemplate = false;
        let userDefaultNamingTemplateId = null;

        async function loadNamingTemplates() {
            try {
                const [templatesRes, defaultRes] = await Promise.all([
                    fetch('/api/naming-templates'),
                    fetch('/api/naming-templates/default')
                ]);

                if (!templatesRes.ok) {
                    throw new Error('Failed to load naming templates');
                }

                namingTemplates = await templatesRes.json();

                if (defaultRes.ok) {
                    const defaultData = await defaultRes.json();
                    userDefaultNamingTemplateId = defaultData.default_naming_template_id;
                }

                // Show/hide create defaults button
                if (namingTemplates.length === 0) {
                    document.getElementById('createDefaultNamingTemplatesBtn').style.display = 'block';
                } else {
                    document.getElementById('createDefaultNamingTemplatesBtn').style.display = 'none';
                }

                renderNamingTemplatesList();
                updateUserDefaultSelect();
            } catch (error) {
                console.error('Error loading naming templates:', error);
                showToast(tf('account.namingTemplatesTab.loadFailed', 'Couldn\'t load naming templates'), 'error');
            }
        }

        function renderNamingTemplatesList() {
            const list = document.getElementById('namingTemplatesList');
            list.innerHTML = '';

            if (namingTemplates.length === 0) {
                list.innerHTML = safeHtml`<p class="text-sm text-[var(--text-muted)] text-center py-4">${tf('account.templatesTab.noTemplates', 'No templates yet')}</p>`;
                return;
            }

            namingTemplates.forEach(template => {
                const item = document.createElement('div');
                item.className = 'p-3 bg-[var(--bg-primary)] rounded-md hover:bg-[var(--bg-tertiary)] cursor-pointer transition-colors border border-[var(--border-primary)]';
                if (userDefaultNamingTemplateId === template.id) {
                    item.className += ' ring-2 ring-[var(--ring-focus)]';
                }

                const nameEl = document.createElement('h4');
                nameEl.className = 'text-sm font-medium text-[var(--text-primary)]';
                nameEl.textContent = template.name;

                const templateEl = document.createElement('p');
                templateEl.className = 'text-xs text-[var(--text-muted)] mt-1 font-mono';
                templateEl.textContent = template.template;

                const wrapper = document.createElement('div');
                wrapper.className = 'flex items-start justify-between';
                const inner = document.createElement('div');
                inner.className = 'flex-1';
                inner.appendChild(nameEl);
                inner.appendChild(templateEl);

                if (template.description) {
                    const descEl = document.createElement('p');
                    descEl.className = 'text-xs text-[var(--text-muted)] mt-1';
                    descEl.textContent = template.description;
                    inner.appendChild(descEl);
                }

                if (userDefaultNamingTemplateId === template.id) {
                    const defaultEl = document.createElement('span');
                    defaultEl.className = 'text-xs text-[var(--text-accent)] mt-1';
                    defaultEl.innerHTML = safeHtml`<i class="fas fa-star mr-1"></i>${tf('transcriptTemplates.default', 'Default')}`;
                    inner.appendChild(defaultEl);
                }

                wrapper.appendChild(inner);
                item.appendChild(wrapper);

                item.addEventListener('click', () => selectNamingTemplate(template));
                list.appendChild(item);
            });
        }

        function updateUserDefaultSelect() {
            const select = document.getElementById('userDefaultNamingTemplate');
            select.innerHTML = safeHtml`<option value="">${tf('namingTemplates.noDefault', 'No default (generated title)')}</option>`;

            namingTemplates.forEach(template => {
                const option = document.createElement('option');
                option.value = template.id;
                option.textContent = template.name;
                if (userDefaultNamingTemplateId === template.id) {
                    option.selected = true;
                }
                select.appendChild(option);
            });
        }

        document.getElementById('userDefaultNamingTemplate')?.addEventListener('change', async (e) => {
            const templateId = e.target.value ? parseInt(e.target.value) : null;

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/naming-templates/default', {
                    method: 'PUT',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify({ template_id: templateId })
                });

                if (!response.ok) {
                    throw new Error('Failed to update default template');
                }

                userDefaultNamingTemplateId = templateId;
                renderNamingTemplatesList();
                showToast(tf('account.namingTemplatesTab.defaultUpdated', 'Default naming template updated'), 'success');
            } catch (error) {
                console.error('Error updating default template:', error);
                showToast(tf('account.namingTemplatesTab.defaultUpdateFailed', 'Couldn\'t update default template'), 'error');
            }
        });

        function selectNamingTemplate(template) {
            currentNamingTemplate = template;
            isEditingNamingTemplate = true;

            document.getElementById('namingTemplateEditor').classList.remove('hidden');
            document.getElementById('namingTemplateEmptyState').classList.add('hidden');

            document.getElementById('namingTemplateName').value = template.name;
            document.getElementById('namingTemplateDescription').value = template.description || '';
            document.getElementById('namingTemplateContent').value = template.template;

            // Populate regex patterns
            renderRegexPatterns(template.regex_patterns || {});

            document.getElementById('deleteNamingTemplateBtn').classList.remove('hidden');
        }

        function createNewNamingTemplate() {
            currentNamingTemplate = null;
            isEditingNamingTemplate = false;

            document.getElementById('namingTemplateEditor').classList.remove('hidden');
            document.getElementById('namingTemplateEmptyState').classList.add('hidden');

            document.getElementById('namingTemplateForm').reset();
            renderRegexPatterns({});

            document.getElementById('deleteNamingTemplateBtn').classList.add('hidden');
        }

        function renderRegexPatterns(patterns) {
            const container = document.getElementById('regexPatternsContainer');
            container.innerHTML = '';

            Object.entries(patterns).forEach(([varName, pattern]) => {
                addRegexPatternRow(varName, pattern);
            });
        }

        function addRegexPatternRow(varName = '', pattern = '') {
            const container = document.getElementById('regexPatternsContainer');
            const row = document.createElement('div');
            row.className = 'flex gap-2 items-center';

            const varInput = document.createElement('input');
            varInput.type = 'text';
            varInput.placeholder = tf('account.namingTemplatesTab.variableNamePlaceholder', 'Variable name');
            varInput.value = varName;
            varInput.className = 'flex-1 px-2 py-1 text-sm bg-[var(--bg-primary)] text-[var(--text-primary)] border border-[var(--border-primary)] rounded-md regex-var-name';

            const patternInput = document.createElement('input');
            patternInput.type = 'text';
            patternInput.placeholder = tf('account.namingTemplatesTab.regexPlaceholder', 'Regex pattern');
            patternInput.value = pattern;
            patternInput.className = 'flex-2 px-2 py-1 text-sm bg-[var(--bg-primary)] text-[var(--text-primary)] border border-[var(--border-primary)] rounded-md regex-pattern font-mono';

            const removeBtn = document.createElement('button');
            removeBtn.type = 'button';
            removeBtn.className = 'text-[var(--text-danger)] hover:text-[var(--text-danger-hover)] remove-regex-btn';
            removeBtn.innerHTML = '<i class="fas fa-times"></i>';
            removeBtn.addEventListener('click', () => row.remove());

            row.appendChild(varInput);
            row.appendChild(patternInput);
            row.appendChild(removeBtn);
            container.appendChild(row);
        }

        document.getElementById('addRegexPatternBtn')?.addEventListener('click', () => addRegexPatternRow());

        document.getElementById('createNamingTemplateBtn')?.addEventListener('click', createNewNamingTemplate);

        document.getElementById('cancelNamingTemplateBtn')?.addEventListener('click', () => {
            document.getElementById('namingTemplateEditor').classList.add('hidden');
            document.getElementById('namingTemplateEmptyState').classList.remove('hidden');
            currentNamingTemplate = null;
            isEditingNamingTemplate = false;
        });

        document.getElementById('namingTemplateForm')?.addEventListener('submit', async (e) => {
            e.preventDefault();

            // Collect regex patterns
            const regexPatterns = {};
            document.querySelectorAll('#regexPatternsContainer > div').forEach(row => {
                const varName = row.querySelector('.regex-var-name').value.trim();
                const pattern = row.querySelector('.regex-pattern').value.trim();
                if (varName && pattern) {
                    regexPatterns[varName] = pattern;
                }
            });

            const templateData = {
                name: document.getElementById('namingTemplateName').value,
                description: document.getElementById('namingTemplateDescription').value,
                template: document.getElementById('namingTemplateContent').value,
                regex_patterns: regexPatterns
            };

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const url = isEditingNamingTemplate ? `/api/naming-templates/${currentNamingTemplate.id}` : '/api/naming-templates';
                const method = isEditingNamingTemplate ? 'PUT' : 'POST';

                const response = await fetch(url, {
                    method: method,
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify(templateData)
                });

                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('account.namingTemplatesTab.saveFailed', 'Couldn\'t save naming template'));
                }

                const savedTemplate = await response.json();

                if (isEditingNamingTemplate) {
                    const index = namingTemplates.findIndex(t => t.id === savedTemplate.id);
                    if (index !== -1) {
                        namingTemplates[index] = savedTemplate;
                    }
                } else {
                    namingTemplates.push(savedTemplate);
                }

                renderNamingTemplatesList();
                updateUserDefaultSelect();
                showToast(isEditingNamingTemplate
                    ? tf('account.namingTemplatesTab.updated', 'Naming template updated')
                    : tf('account.namingTemplatesTab.created', 'Naming template created'), 'success');

                document.getElementById('namingTemplateEditor').classList.add('hidden');
                document.getElementById('namingTemplateEmptyState').classList.remove('hidden');
                currentNamingTemplate = null;
                isEditingNamingTemplate = false;
            } catch (error) {
                console.error('Error saving naming template:', error);
                showToast(error.message || tf('account.namingTemplatesTab.saveFailed', 'Couldn\'t save naming template'), 'error');
            }
        });

        document.getElementById('deleteNamingTemplateBtn')?.addEventListener('click', async () => {
            if (!currentNamingTemplate || !(await confirmDialog({ message: tf('account.namingTemplatesTab.confirmDelete', 'Delete this naming template?'), confirmLabel: tf('common.delete', 'Delete'), danger: true }))) {
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch(`/api/naming-templates/${currentNamingTemplate.id}`, {
                    method: 'DELETE',
                    headers: {
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    const errorData = await response.json();
                    throw new Error(errorData.error || tf('account.namingTemplatesTab.deleteFailed', 'Couldn\'t delete naming template'));
                }

                namingTemplates = namingTemplates.filter(t => t.id !== currentNamingTemplate.id);

                if (userDefaultNamingTemplateId === currentNamingTemplate.id) {
                    userDefaultNamingTemplateId = null;
                }

                renderNamingTemplatesList();
                updateUserDefaultSelect();

                document.getElementById('namingTemplateEditor').classList.add('hidden');
                document.getElementById('namingTemplateEmptyState').classList.remove('hidden');
                currentNamingTemplate = null;
                isEditingNamingTemplate = false;

                showToast(tf('account.namingTemplatesTab.deleted', 'Naming template deleted'), 'success');
            } catch (error) {
                console.error('Error deleting naming template:', error);
                showToast(error.message || tf('account.namingTemplatesTab.deleteFailed', 'Couldn\'t delete naming template'), 'error');
            }
        });

        document.getElementById('createDefaultNamingTemplatesBtn')?.addEventListener('click', async () => {
            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch('/api/naming-templates/create-defaults', {
                    method: 'POST',
                    headers: {
                        'X-CSRFToken': csrfToken
                    }
                });

                if (!response.ok) {
                    throw new Error('Failed to create default naming templates');
                }

                const result = await response.json();
                namingTemplates = result.templates;
                renderNamingTemplatesList();
                updateUserDefaultSelect();
                showToast(tf('account.namingTemplatesTab.defaultsCreated', 'Default naming templates created'), 'success');
            } catch (error) {
                console.error('Error creating default naming templates:', error);
                showToast(tf('account.namingTemplatesTab.defaultsFailed', 'Couldn\'t create default naming templates'), 'error');
            }
        });

        document.getElementById('testNamingTemplateBtn')?.addEventListener('click', async () => {
            const templateId = currentNamingTemplate?.id;
            const testFilename = document.getElementById('testFilename').value || 'sample-file.mp3';

            if (!templateId) {
                showToast(tf('account.namingTemplatesTab.saveBeforeTest', 'Save the template first to test it'), 'info');
                return;
            }

            try {
                const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
                const response = await fetch(`/api/naming-templates/${templateId}/test`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify({ filename: testFilename, ai_title: 'Sample AI Title' })
                });

                if (!response.ok) {
                    throw new Error('Failed to test template');
                }

                const result = await response.json();
                document.getElementById('testResult').classList.remove('hidden');
                document.getElementById('testResultText').textContent = result.result;
            } catch (error) {
                console.error('Error testing template:', error);
                showToast(tf('account.namingTemplatesTab.testFailed', 'Couldn\'t test template'), 'error');
            }
        });

        // The toasts of the app (static/js/modules/utils/toast.js): an error
        // stays until it is closed, everything else goes by itself.
        function showToast(message, type = 'info') {
            showAppToast(message, undefined, undefined, type);
        }
    });
    

        // Meeting bot preferences (the fieldset #meetingBotPrefs): shown and
        // sent only when the feature is on for this account. An empty name
        // means the name the administrator set; any other name follows the
        // rule the form of "Record a meeting" and the server apply.
        {
            const box = document.getElementById('meetingBotPrefs');
            const input = document.getElementById('meeting_bot_name');
            const error = document.getElementById('meetingBotNameError');
            if (box && input && error) {
                const translate = (key, params) => (window.i18n && window.i18n.t ? window.i18n.t(key, params) : key);
                const check = () => {
                    const value = input.value.trim();
                    const problem = value ? nameProblem(value) : null;
                    const message = problem ? translate(nameProblemKey(problem), { max: NAME_MAX_LENGTH }) : '';
                    input.setCustomValidity(message);
                    input.setAttribute('aria-invalid', message ? 'true' : 'false');
                    error.textContent = message;
                    error.hidden = !message;
                };
                input.addEventListener('input', check);
                fetch('/api/meeting-bots/config', { headers: { Accept: 'application/json' } })
                    .then((response) => (response.ok ? response.json() : null))
                    .then((config) => {
                        if (!config || !config.enabled) return;
                        if (config.default_name) input.placeholder = config.default_name;
                        box.disabled = false;
                        box.classList.remove('hidden');
                        check();
                    })
                    .catch(() => { /* the section stays hidden */ });
            }
    
        }

        // Automatic transcript corrections (#828): the rule editor of the
        // Prompt options tab. The rules are stored as text, one "original =>
        // replacement" per line, in the hidden field #transcription_corrections,
        // which goes with the form. The rows are built from that field, and
        // the field is written again after every change. The checks are
        // those of modules/utils/correction-rules.js, which the server
        // repeats. null: the administrator turned the feature off, so the
        // section is not on the page.
        const correctionRules = (() => {
            const box = document.getElementById('correctionRules');
            const store = document.getElementById('transcription_corrections');
            if (!box || !store) return null;
            const list = document.getElementById('correctionRulesList');
            const head = document.getElementById('correctionRulesHead');
            const empty = document.getElementById('correctionRulesEmpty');
            const addButton = document.getElementById('correctionRulesAdd');
            const counter = document.getElementById('correctionRulesCount');
            const listError = document.getElementById('correctionRulesError');
            const SIDES = ['original', 'replacement'];
            let serial = 0;

            const rowElements = () => Array.from(list.children);
            const inputOf = (row, side) => row.querySelector(`[data-rule-side="${side}"]`);
            const readRows = () => rowElements().map((row) => ({
                original: inputOf(row, 'original').value,
                replacement: inputOf(row, 'replacement').value,
            }));

            function problemText(problem) {
                switch (problem) {
                    case 'incomplete':
                        return tf('account.correctionsErrorIncomplete', 'Fill in both sides, or remove the rule.');
                    case 'separator':
                        return tf('account.correctionsErrorSeparator', 'A rule cannot contain "=>".');
                    case 'tooLong':
                        return tf('account.correctionsErrorTooLong', `Each side can have up to ${MAX_TERM} characters.`, { max: MAX_TERM });
                    case 'duplicate':
                        return tf('account.correctionsErrorDuplicate', 'Another rule already has this text under "Transcribed as".');
                    case 'tooMany':
                        return tf('account.correctionsErrorTooMany', `There can be up to ${MAX_RULES} rules.`, { max: MAX_RULES });
                    case 'tooMuch':
                        return tf('account.correctionsErrorTooMuch', `The rules are too long in total. All rules together can have up to ${MAX_CHARACTERS} characters.`, { max: MAX_CHARACTERS });
                    default:
                        return '';
                }
            }

            function buildRow(rule) {
                serial += 1;
                const row = document.createElement('div');
                row.className = 'rule-row';
                const fields = document.createElement('div');
                fields.className = 'rule-row__fields';
                const error = document.createElement('p');
                error.className = 'rule-row__error';
                error.id = `correction-error-${serial}`;
                error.setAttribute('role', 'alert');
                error.hidden = true;
                const cells = {};
                for (const side of SIDES) {
                    const input = document.createElement('input');
                    input.type = 'text';
                    input.id = `correction-${side}-${serial}`;
                    input.className = `field rule-row__input--${side}`;
                    input.dir = 'auto';
                    input.autocomplete = 'off';
                    input.spellcheck = false;
                    input.setAttribute('autocapitalize', 'off');
                    input.dataset.ruleSide = side;
                    input.setAttribute('aria-describedby', error.id);
                    input.value = rule ? rule[side] : '';
                    const label = document.createElement('label');
                    label.className = `rule-row__label rule-row__label--${side}`;
                    label.htmlFor = input.id;
                    cells[side] = [label, input];
                }
                const arrow = document.createElement('i');
                arrow.className = 'fas fa-arrow-right rule-row__arrow';
                arrow.setAttribute('aria-hidden', 'true');
                const remove = document.createElement('button');
                remove.type = 'button';
                remove.className = 'btn btn--icon btn--sm rule-row__remove';
                remove.dataset.ruleRemove = '';
                const cross = document.createElement('i');
                cross.className = 'fas fa-times';
                cross.setAttribute('aria-hidden', 'true');
                remove.appendChild(cross);
                fields.append(...cells.original, arrow, ...cells.replacement, remove);
                row.append(fields, error);
                return row;
            }

            // Numbers, names, problems, the count and the stored text, after
            // every change. A row shows its problem once it was left, saved
            // or named by the server, and loses it as soon as it is put right.
            function refresh() {
                const rows = readRows();
                const problems = rowProblems(rows);
                rowElements().forEach((row, index) => {
                    const number = index + 1;
                    const names = {
                        original: [tf('account.correctionsOriginal', 'Transcribed as'),
                            tf('account.correctionsOriginalLabel', `Transcribed as, rule ${number}`, { number })],
                        replacement: [tf('account.correctionsReplacement', 'Replace with'),
                            tf('account.correctionsReplacementLabel', `Replace with, rule ${number}`, { number })],
                    };
                    const problem = row.dataset.checked ? problems[index] : null;
                    const wrong = row.dataset.serverError ? SIDES : problemSides(rows[index], problem);
                    for (const side of SIDES) {
                        const input = inputOf(row, side);
                        row.querySelector(`.rule-row__label--${side}`).textContent = names[side][0];
                        input.setAttribute('aria-label', names[side][1]);
                        input.setAttribute('aria-invalid', wrong.includes(side) ? 'true' : 'false');
                    }
                    const remove = row.querySelector('[data-rule-remove]');
                    const removeName = tf('account.correctionsRemove', `Remove rule ${number}`, { number });
                    remove.setAttribute('aria-label', removeName);
                    remove.title = removeName;
                    const error = row.querySelector('.rule-row__error');
                    error.textContent = row.dataset.serverError || problemText(problem);
                    error.hidden = !error.textContent;
                });
                const count = countRules(rows);
                empty.hidden = rows.length > 0;
                head.hidden = rows.length === 0;
                counter.textContent = tf('account.correctionsCount', `${count} of ${MAX_RULES} rules`, { count, max: MAX_RULES });
                addButton.disabled = !canAddRule(rows);
                const whole = listProblem(rows);
                listError.textContent = box.dataset.serverError || problemText(whole);
                listError.hidden = !listError.textContent;
                store.value = serializeRules(rows);
                return { rows, problems, whole };
            }

            function addRow(rule, focus) {
                if (!canAddRule(readRows())) return;
                const row = buildRow(rule);
                list.appendChild(row);
                refresh();
                if (focus) inputOf(row, 'original').focus();
            }

            addButton.addEventListener('click', () => addRow(null, true));

            list.addEventListener('input', (event) => {
                const row = event.target.closest('.rule-row');
                if (row) delete row.dataset.serverError;
                delete box.dataset.serverError;
                refresh();
            });

            // A row is checked when the focus leaves it, not while the
            // second field is still to be filled in. A problem adds a line
            // below its row and moves what follows down. While a button of
            // the editor is being pressed, that waits for the release:
            // otherwise the button would move away under the pointer and
            // the click on "Add rule" or on a remove button would be lost.
            let pressing = false;
            box.addEventListener('pointerdown', (event) => {
                pressing = Boolean(event.target.closest('button'));
            });
            for (const type of ['pointerup', 'pointercancel']) {
                document.addEventListener(type, () => {
                    if (!pressing) return;
                    pressing = false;
                    setTimeout(refresh, 0);
                });
            }
            list.addEventListener('focusout', (event) => {
                const row = event.target.closest('.rule-row');
                if (!row || row.contains(event.relatedTarget) || !row.isConnected) return;
                row.dataset.checked = '1';
                if (!pressing) refresh();
            });

            // Enter never sends the form from a rule: it goes to the next
            // row, and in the last row it adds one.
            list.addEventListener('keydown', (event) => {
                if (event.key !== 'Enter' || event.isComposing || !event.target.matches('input')) return;
                event.preventDefault();
                const rows = rowElements();
                const index = rows.indexOf(event.target.closest('.rule-row'));
                if (index < rows.length - 1) {
                    inputOf(rows[index + 1], 'original').focus();
                } else if (countRules([readRows()[index]]) > 0) {
                    addRow(null, true);
                }
            });

            list.addEventListener('click', (event) => {
                const button = event.target.closest('[data-rule-remove]');
                if (!button) return;
                const rows = rowElements();
                const index = rows.indexOf(button.closest('.rule-row'));
                rows[index].remove();
                delete box.dataset.serverError;
                refresh();
                const next = rowElements()[Math.min(index, rows.length - 2)];
                if (next) inputOf(next, 'original').focus();
                else addButton.focus();
            });

            parseRules(store.value).forEach((rule) => list.appendChild(buildRow(rule)));
            refresh();
            // The names of the rows are written here, so they are written
            // again once the translations have loaded.
            if (window.i18n && window.i18n.ready) window.i18n.ready.then(refresh);
            window.addEventListener('i18nReady', refresh);

            return {
                // Before the form is sent: every row is checked. Returns the
                // message for the toast when a rule stops the save.
                validate() {
                    rowElements().forEach((row) => { row.dataset.checked = '1'; });
                    const { problems, whole } = refresh();
                    const first = problems.findIndex(Boolean);
                    if (first === -1 && !whole) return '';
                    if (first !== -1) {
                        const row = rowElements()[first];
                        (row.querySelector('[aria-invalid="true"]') || inputOf(row, 'original')).focus();
                    } else {
                        listError.scrollIntoView({ block: 'nearest' });
                    }
                    return tf('account.correctionsErrorFix', 'Check the marked rule. Nothing was saved.');
                },
                // A 4xx answer of the server: its message goes to the row of
                // the line it names, or below the list. Returns true when the
                // answer was about the rules.
                rejected(data) {
                    if (data.field !== 'transcription_corrections') return false;
                    const row = rowElements()[rowOfLine(readRows(), data.line)];
                    if (row) {
                        row.dataset.checked = '1';
                        row.dataset.serverError = data.error;
                    } else {
                        box.dataset.serverError = data.error;
                    }
                    refresh();
                    if (row) inputOf(row, 'original').focus();
                    else listError.scrollIntoView({ block: 'nearest' });
                    return true;
                },
            };
        })();

        // Timezone select (#412): every zone the browser knows; "Automatic"
        // follows this device. The detected zone goes with the form.
        (function () {
            var sel = document.getElementById('timezone_select');
            if (!sel) return;
            var detected = '';
            try { detected = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) {}
            document.getElementById('detected_timezone').value = detected;
            var auto = document.getElementById('timezone_auto_option');
            if (detected) auto.dataset.detected = detected;
            var zones = [];
            try { zones = Intl.supportedValuesOf('timeZone'); } catch (e) {}
            var current = sel.dataset.current;
            if (current && zones.indexOf(current) === -1) zones.push(current);
            zones.forEach(function (z) {
                var o = document.createElement('option');
                o.value = z;
                o.textContent = z.replace(/_/g, ' ');
                sel.appendChild(o);
            });
            sel.value = (sel.dataset.mode === 'fixed' && current) ? current : 'auto';
            function label() {
                var base = (window.i18n && window.i18n.t) ? window.i18n.t('account.timezoneAutomatic') : 'Automatic (this device)';
                auto.textContent = detected ? base + ': ' + detected.replace(/_/g, ' ') : base;
            }
            // Set after translations load (the label carries the detected zone,
            // so it is not a plain data-i18n element).
            label();
            if (window.i18n && window.i18n.ready) window.i18n.ready.then(label);
            window.addEventListener('i18nReady', label);
        })();
    

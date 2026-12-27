// Admin dashboard behaviour, extracted from templates/admin.html.
// The template carries only the bootstrap JSON below and loads this module.

// Pure schema, label and payload helpers for the Transcription models
// panel, in a module so static/js tests can import the same file. A static
// import: when the file cannot be fetched, this module's script element
// fires "error", which the startup supervisor of
// templates/includes/loading_overlay.html answers with a reload (#712).
import * as AsrModels from '../modules/admin/asr-models.js';
import { localVoiceLine, showLocalSpaceCard } from '../modules/admin/local-voice.js';
import { loadChartJs } from '../modules/utils/chartjs-loader.js';
import { parseServerInstant } from '../modules/utils/server-instant.js';
import { updateFooterVersion } from '../modules/utils/system-info.js';

const pageData = JSON.parse(document.getElementById('admin-bootstrap').textContent);

        // Initialize i18n
        let t = (key) => key; // Default fallback
        
        async function initializeI18n() {
            const userLanguage = pageData.userLanguage;
            
            // Initialize the global i18n instance
            if (window.i18n) {
                await window.i18n.init(userLanguage);
                
                // Create a shorthand translation function
                t = (key, params) => window.i18n.t(key, params);
                
                // Update all elements with data-i18n attribute
                document.querySelectorAll('[data-i18n]').forEach(el => {
                    const key = el.getAttribute('data-i18n');
                    el.textContent = t(key) || el.textContent; // empty while English is fetched (i18n.js)
                });
                
                // Update all elements with data-i18n-placeholder attribute
                document.querySelectorAll('[data-i18n-placeholder]').forEach(el => {
                    const key = el.getAttribute('data-i18n-placeholder');
                    el.placeholder = t(key) || el.placeholder;
                });
            }
        }

        // The header's controls are driven by static/js/global-header.js.
        document.addEventListener('DOMContentLoaded', () => {
            // Update the tab-footer version string (see modules/utils/system-info.js).
            (async () => {
                try {
                    await updateFooterVersion(pageData.nowYear);
                } catch (e) { /* leave the fallback "Speakr" string */ }
            })();
        });
    

window.AsrModels = AsrModels;

        const { createApp, ref, computed, onMounted, watch, nextTick } = Vue
        
        // Initialize i18n before Vue app creation
        // The Jobs tab (static/js/modules/admin/jobs.js) is a module; the page
        // is built once it and the translations are loaded.
        Promise.all([initializeI18n(), import(pageData.jobsModuleUrl)]).then(([, AdminJobs]) => {
            // Get the i18n instance to properly bind the t function
            const i18nInstance = window.i18n;
            
            createApp({
            setup() {
                
                // State
                const isTeamAdminOnly = ref(pageData.isGroupAdminOnly);
                const activeTab = ref(pageData.isGroupAdminOnly ? 'teams' : 'users');
                const users = ref([]);
                const stats = ref({
                    total_users: 0,
                    total_recordings: 0,
                    total_storage: 0,
                    ai_requests_month: 0,
                    completed_recordings: 0,
                    processing_recordings: 0,
                    transcribing_recordings: 0,
                    summarizing_recordings: 0,
                    pending_recordings: 0,
                    failed_recordings: 0,
                    audio_removed_recordings: 0,
                    archived_recordings: 0,
                    jobs: { queued: 0, running: 0, failed_7d: 0 },
                    top_users: []
                });
                const statsDays = ref(30);
                const overview = ref(null);
                const overviewLoading = ref(false);
                const statsSort = ref({ key: 'storage', dir: -1 });
                // Voice embedding compatibility (#380). Reads the stored verdict;
                // a probe costs a real transcription so it only runs on the button.
                const voiceEmbedding = ref({ status: 'unknown', supported: null, dimension: null, checked_at: null, detail: null });
                const voiceEmbeddingBusy = ref(false);
                const settings = ref([]);
                // Settings that are managed by dedicated UI panels
                // elsewhere and should not appear as raw editable cards
                // in the catch-all settings list below. Editing those
                // values here would duplicate the dedicated editor and
                // risk the two getting out of sync.
                //   - transcription_* : managed by the Transcription
                //     Models panel above.
                //   - admin_default_summary_prompt : managed by the
                //     dedicated "Default Prompts" tab, which is the
                //     authoritative editor (reset-to-default, prompt
                //     hierarchy explainer, full prompt-structure
                //     preview). Both used to write the same key, so the
                //     raw card here was a redundant second editor.
                // User defaults (#584): GET /admin/user-defaults lists each
                // default with its value in effect and its accepted values.
                const userDefaults = ref([]);
                const userDefaultSaving = ref('');
                const userDefaultMessage = ref('');
                const userDefaultError = ref(false);
                const userDefaultKeys = computed(() => new Set(userDefaults.value.map(row => row.key)));
                const USER_DEFAULT_LABELS = {
                    default_ui_theme: 'uiTheme.title',
                    default_color_scheme: 'modal.colorScheme',
                    default_audio_player_position: 'display.audioPlayerPositionLabel',
                    default_ui_language: 'account.interfaceLanguage',
                    default_transcription_language: 'account.transcriptionLanguage',
                    default_output_language: 'account.preferredOutputLanguage',
                    default_timezone_mode: 'adminDashboard.userDefaults.timezoneMode',
                    default_timezone: 'adminDashboard.userDefaults.timezone',
                    default_auto_summarization: 'adminDashboard.userDefaults.autoSummarization',
                    default_auto_speaker_labelling: 'adminDashboard.userDefaults.autoSpeakerLabelling',
                    default_extract_events: 'eventExtraction.title'
                };
                // The options of a select, labeled as on the Account page.
                // The language lists are the shared ones (asr-languages.js
                // and the lists of the server); none is repeated here.
                const userDefaultOptions = (row) => {
                    const languages = window.SpeakrASRLanguages;
                    const locale = window.i18n?.currentLocale || 'en';
                    const byLabel = (a, b) => a.label.localeCompare(b.label, locale);
                    switch (row.key) {
                        case 'default_ui_theme':
                            return row.choices.map(id => ({ value: id, label: t(`uiTheme.themes.${id}.name`) }));
                        case 'default_color_scheme':
                            return row.choices.map(id => ({ value: id, label: t(`colorScheme.themes.light.${id}.name`) }));
                        case 'default_audio_player_position':
                            return row.choices.map(id => ({ value: id, label: t(id === 'top' ? 'display.playerPositionTop' : 'display.playerPositionBottom') }));
                        case 'default_ui_language':
                            return row.options;
                        case 'default_transcription_language':
                            return [{ value: 'auto', label: t('languages.autoDetect') },
                                    ...(languages ? languages.buildOptions(locale) : []).map(o => ({ value: o.value, label: `${o.label} (${o.value})` }))];
                        case 'default_output_language':
                            return [{ value: 'auto', label: t('languages.defaultModelDecides') },
                                    ...row.options.map(o => ({ value: o.value, label: languages ? languages.outputLabel(o.value, o.code, locale) : o.value })).sort(byLabel)];
                        case 'default_timezone_mode':
                            return row.choices.map(id => ({ value: id, label: t(id === 'fixed' ? 'adminDashboard.userDefaults.timezoneFixed' : 'adminDashboard.userDefaults.timezoneAuto') }));
                        case 'default_timezone':
                            return (timezoneOptions.includes(row.value) ? timezoneOptions : [row.value, ...timezoneOptions])
                                .map(zone => ({ value: zone, label: zone.replace(/_/g, ' ') }));
                        default:
                            return (row.choices || []).map(id => ({ value: id, label: id }));
                    }
                };
                const userDefaultRows = computed(() => userDefaults.value.map(row => ({
                    ...row,
                    label: t(USER_DEFAULT_LABELS[row.key] || row.key),
                    hint: row.key === 'default_timezone' ? t('adminDashboard.defaultTimezoneHelp') : '',
                    options: row.setting_type === 'boolean' ? [] : userDefaultOptions(row)
                })));
                const userDefaultValueLabel = (row, value) => {
                    if (row.setting_type === 'boolean') return t(value === 'true' ? 'webhooks.enabled' : 'adminDashboard.disabled');
                    const option = row.options.find(o => o.value === value);
                    return option ? option.label : value;
                };
                const loadUserDefaults = async () => {
                    try {
                        const response = await fetch('/admin/user-defaults');
                        if (!response.ok) throw new Error('Failed to load user defaults');
                        userDefaults.value = (await response.json()).defaults || [];
                    } catch (error) {
                        console.error('Error loading user defaults:', error);
                    }
                };
                // The control goes back to the default that is still in effect.
                const restoreUserDefaultControl = (row, control) => {
                    if (control.type === 'checkbox') control.checked = row.value === 'true';
                    else control.value = row.value;
                };
                // A changed default. The number of accounts that still have
                // the previous default is read first; above zero, the dialog
                // asks whether those accounts get the new default too.
                const changeUserDefault = async (row, value, control) => {
                    if (value === row.value || userDefaultSaving.value) return;
                    userDefaultSaving.value = row.key;
                    userDefaultMessage.value = '';
                    userDefaultError.value = false;
                    try {
                        const counted = await fetch(`/admin/user-defaults/${encodeURIComponent(row.key)}/accounts`);
                        if (!counted.ok) throw new Error(t('adminDashboard.updateSettingFailed'));
                        const { count } = await counted.json();
                        let applyToExisting = false;
                        if (count > 0) {
                            // Three outcomes: the accounts too, new accounts
                            // only, or (Cancel, Esc, a click beside the
                            // dialog) no change at all.
                            const shown = count.toLocaleString(window.i18n?.getIntlLocale?.());
                            const plural = count === 1 ? '' : 'Plural';
                            const answer = await confirmDialog({
                                title: t('adminDashboard.userDefaults.confirmTitle'),
                                message: t('adminDashboard.userDefaults.confirmMessage' + plural, {
                                    count: shown,
                                    value: userDefaultValueLabel(row, row.value)
                                }),
                                confirmLabel: t('adminDashboard.userDefaults.applyToCount' + plural, { count: shown }),
                                alternateLabel: t('adminDashboard.userDefaults.newAccountsOnly')
                            });
                            if (answer === false) {
                                restoreUserDefaultControl(row, control);
                                return;
                            }
                            applyToExisting = answer === true;
                        }
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const headers = { 'Content-Type': 'application/json' };
                        if (csrfToken) headers['X-CSRFToken'] = csrfToken;
                        const response = await fetch('/admin/settings', {
                            method: 'POST',
                            headers,
                            body: JSON.stringify({ key: row.key, value, setting_type: row.setting_type, apply_to_existing: applyToExisting })
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok) throw new Error(data.error || t('adminDashboard.updateSettingFailed'));
                        await loadSettings();
                        // loadSettings starts the reload of the defaults and
                        // does not wait for it. The message is shown when the
                        // control has the saved default.
                        await loadUserDefaults();
                        userDefaultMessage.value = data.users_updated > 0
                            ? t('adminDashboard.userDefaults.savedUpdated', { count: data.users_updated.toLocaleString(window.i18n?.getIntlLocale?.()) })
                            : t('adminDashboard.userDefaults.saved');
                    } catch (error) {
                        console.error('Error saving user default:', error);
                        restoreUserDefaultControl(row, control);
                        userDefaultError.value = true;
                        userDefaultMessage.value = error.message;
                    } finally {
                        userDefaultSaving.value = '';
                    }
                };

                const HIDDEN_SETTING_KEYS = new Set([
                    // Configured models and role assignments: managed by the
                    // Language Models section above, never as raw JSON.
                    // Transcription providers and default: managed by the
                    // Transcription models section above, never as raw JSON.
                    'llm_config_json',
                    'asr_config_json',
                    'transcription_models_visible_json',
                    'transcription_default_model',
                    'admin_default_summary_prompt',
                    // Managed by the dedicated "Default transcription hints"
                    // editor in the Default Prompts tab — hidden here so the
                    // raw card isn't a redundant second editor.
                    'admin_default_initial_prompt',
                    'admin_default_hotwords',
                    // Managed by the dedicated title prompt editor in the
                    // Default Prompts tab (#400).
                    'admin_default_title_prompt',
                    // Managed by the dedicated contextual-speaker-prompt editor
                    // in the Default Prompts tab.
                    'admin_default_contextual_speaker_prompt',
                    // Managed by the generation temperature editor in the
                    // Default Prompts tab (#411).
                    'llm_temperature_summary', 'llm_temperature_title',
                    'llm_temperature_chat', 'llm_temperature_event',
                    // Internal state for voice profiles (#380): which voice
                    // embedding space is in use, and the reference embedding
                    // used to detect a change of embedding model. Written by
                    // Speakr; editing them by hand breaks voice matching.
                    'voice_space_current', 'voice_space_legacy', 'voice_space_local',
                    'voice_embedding_reference',
                ]);
                // The settings of the User defaults panel are edited there.
                const displayedSettings = computed(() =>
                    (settings.value || []).filter(s => !HIDDEN_SETTING_KEYS.has(s.key) && !userDefaultKeys.value.has(s.key)).slice().sort((a, b) => String(a.key).localeCompare(String(b.key)))
                );
                // Transcription models: one list of profiles, the environment
                // fallback and the default. The schema mapping and payload
                // rules live in static/js/modules/admin/asr-models.js so they
                // can be unit tested.
                const asrModels = ref([]);
                const asrDefault = ref(null);
                const asrConnectors = ref([]);
                const asrEnvironment = ref(null);
                const asrModelLimit = ref(12);
                // False when a recording without a chosen model has no
                // connector: no default is marked and the environment
                // configures no transcription service.
                const asrConfigured = ref(true);
                const asrLoading = ref(true);
                const asrStatus = ref('');
                const asrStatusError = ref(false);
                const asrModalOpen = ref(false);
                const asrEditingId = ref(null);
                const asrTesting = ref(false);
                const asrSaving = ref(false);
                const asrDiscovering = ref(false);
                const asrTestMessage = ref('');
                const asrTestError = ref(false);
                const asrTestWarning = ref(false);
                const asrDiscoveryMessage = ref('');
                const asrDiscoveryError = ref(false);
                const asrDiscoveryWarning = ref(false);
                const asrForm = ref({
                    label: '', labelTouched: false, connector: '', originalConnector: '',
                    values: {}, visible: true, clearSecrets: false, secretVisible: {},
                    storedSecrets: false,
                    showAdvanced: false, modelChoice: '__other__', discovered: null,
                    storedConfig: {},
                });

                const asrLib = () => window.AsrModels || {};
                const asrSchema = (connectorName) => {
                    const connector = (asrConnectors.value || []).find(c => c.name === connectorName);
                    return (connector && connector.config_schema) || { properties: {} };
                };
                const asrConnector = (name) => (asrConnectors.value || []).find(c => c.name === name) || null;
                const asrConnectorDisplay = (model) => {
                    const connector = asrConnector(model && model.connector);
                    return (connector && connector.display_name) || (model && model.connector) || '';
                };
                const asrConnectorDescription = () => {
                    const connector = asrConnector(asrForm.value.connector);
                    return (connector && connector.description) || t('adminDashboard.connectorHelp');
                };
                const asrRequiredFields = computed(() => {
                    const lib = asrLib();
                    return lib.requiredFields ? lib.requiredFields(asrSchema(asrForm.value.connector)) : [];
                });
                const asrFieldEntries = computed(() => {
                    const lib = asrLib();
                    if (!lib.classifyFields) return [];
                    const schema = asrSchema(asrForm.value.connector);
                    const groups = lib.classifyFields(schema);
                    const entries = groups.common.map(([key, property]) => ({ key, property }));
                    if (groups.model) entries.push({ key: 'model', property: groups.model[1] });
                    groups.advanced.forEach(([key, property], index) => {
                        entries.push({ key, property, advanced: true, firstAdvanced: index === 0 });
                    });
                    return entries;
                });
                const asrControl = (entry) => {
                    const lib = asrLib();
                    return lib.schemaControl ? lib.schemaControl(entry.property) : 'text';
                };
                const asrFieldLabel = (key) => {
                    const id = `adminDashboard.asrFields.${key}`;
                    const text = t(id);
                    if (text && text !== id) return text;
                    return asrLib().fieldLabel ? asrLib().fieldLabel(key) : key;
                };
                const asrFieldExamples = (entry) => {
                    const examples = entry && entry.property && entry.property.examples;
                    return Array.isArray(examples) && examples.length ? examples.join(', ') : null;
                };
                const asrVisibleLocked = computed(() =>
                    Boolean(asrEditingId.value) && asrEditingId.value === asrDefault.value);
                const asrAddDisabled = computed(() => asrLoading.value
                    || asrConnectors.value.length === 0
                    || asrModels.value.length >= asrModelLimit.value);
                const asrUrlChangeWarning = computed(() => {
                    if (!asrEditingId.value || !asrForm.value.storedSecrets) return false;
                    const lib = asrLib();
                    return Boolean(lib.urlChangeDropsSecret
                        && lib.urlChangeDropsSecret(asrSchema(asrForm.value.connector),
                            asrForm.value.storedConfig || {}, asrForm.value.values));
                });
                const asrRowIsDefault = (model) => asrDefault.value === (model && model.id);
                const asrRowModel = (model) => {
                    const value = model && model.config && model.config.model;
                    return value ? String(value) : t('adminDashboard.serverDefault');
                };
                const asrRowModelClass = (model) => (model && model.config && model.config.model
                    ? 'font-mono text-[var(--text-secondary)]' : 'text-[var(--text-muted)]');
                const asrRowBaseUrl = (model) => {
                    const config = (model && model.config) || {};
                    return config.base_url || config.endpoint || '—';
                };
                const asrRowHasSecret = (model) => {
                    const lib = asrLib();
                    if (!lib.hasStoredSecret) return false;
                    return lib.hasStoredSecret(asrSchema(model && model.connector), (model && model.config) || {});
                };
                const asrCsrfHeaders = (json) => {
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                    const headers = {};
                    if (json) headers['Content-Type'] = 'application/json';
                    if (csrfToken) headers['X-CSRFToken'] = csrfToken;
                    return headers;
                };
                const asrErrorDetail = (body) => (asrLib().errorDetail
                    ? asrLib().errorDetail(body, t)
                    : (body && (body.detail || body.error)) || '');

                const asrSetStatus = (message, error = false) => {
                    asrStatus.value = message || '';
                    asrStatusError.value = Boolean(error);
                };
                const asrResetTest = () => {
                    asrTestMessage.value = '';
                    asrTestError.value = false;
                    asrTestWarning.value = false;
                };
                const asrResetDiscovery = () => {
                    asrDiscoveryMessage.value = '';
                    asrDiscoveryError.value = false;
                    asrDiscoveryWarning.value = false;
                };
                const asrAutoLabel = () => {
                    if (asrForm.value.labelTouched) return;
                    asrForm.value.label = asrLib().defaultLabel
                        ? asrLib().defaultLabel(asrForm.value.connector, asrForm.value.values.model)
                        : `${asrForm.value.connector}:${String(asrForm.value.values.model || '').toLowerCase()}`;
                };
                const asrDefaultLabelFor = (profileId) => {
                    if (profileId === null || profileId === undefined) {
                        return (asrEnvironment.value && asrEnvironment.value.label) || t('adminDashboard.environment');
                    }
                    const model = asrModels.value.find(item => item.id === profileId);
                    return (model && model.label) || profileId;
                };
                const asrFormConfig = () => {
                    const lib = asrLib();
                    if (!lib.buildConfigPayload) throw new Error(t('adminDashboard.saveFailed'));
                    return lib.buildConfigPayload(asrSchema(asrForm.value.connector),
                        asrForm.value.values, {
                            clearSecrets: Boolean(asrForm.value.clearSecrets),
                        });
                };
                const asrLookupDiscovered = (model) => {
                    const choices = asrForm.value.discovered || [];
                    return choices.some(item => item.id === model);
                };
                const asrPrepareDiscovered = () => {
                    const current = asrForm.value.values.model;
                    asrForm.value.modelChoice = asrLookupDiscovered(current) ? current : '__other__';
                };
                const asrSortSecretVisibility = () => {
                    const lib = asrLib();
                    const fields = lib.secretFields ? lib.secretFields(asrSchema(asrForm.value.connector)) : [];
                    const visible = {};
                    fields.forEach(field => { visible[field] = false; });
                    asrForm.value.secretVisible = visible;
                };

                const openAsrAdd = () => {
                    if (asrAddDisabled.value) return;
                    const connector = asrConnectors.value[0];
                    if (!connector) return;
                    const lib = asrLib();
                    const schema = connector.config_schema || { properties: {} };
                    const values = lib.formValuesFromConfig
                        ? lib.formValuesFromConfig(schema, lib.schemaDefaults ? lib.schemaDefaults(schema) : {})
                        : {};
                    asrForm.value = {
                        label: lib.defaultLabel
                            ? lib.defaultLabel(connector.name, values.model)
                            : `${connector.name}:${String(values.model || '').toLowerCase()}`,
                        labelTouched: false,
                        connector: connector.name,
                        originalConnector: connector.name,
                        values,
                        visible: true,
                        clearSecrets: false,
                        secretVisible: {},
                        storedSecrets: false,
                        showAdvanced: false,
                        modelChoice: '__other__',
                        discovered: null,
                        storedConfig: {},
                    };
                    asrResetTest();
                    asrResetDiscovery();
                    asrSortSecretVisibility();
                    asrEditingId.value = null;
                    asrModalOpen.value = true;
                };

                const openAsrEdit = (model) => {
                    const lib = asrLib();
                    const connector = model.connector;
                    const schema = asrSchema(connector);
                    asrForm.value = {
                        label: model.label || '',
                        labelTouched: true,
                        connector,
                        originalConnector: connector,
                        values: lib.formValuesForEdit
                            ? lib.formValuesForEdit(schema, model.config || {})
                            : {},
                        visible: model.visible !== false,
                        clearSecrets: false,
                        secretVisible: {},
                        storedSecrets: asrRowHasSecret(model),
                        showAdvanced: false,
                        modelChoice: '__other__',
                        discovered: null,
                        storedConfig: JSON.parse(JSON.stringify(model.config || {})),
                    };
                    asrResetTest();
                    asrResetDiscovery();
                    asrSortSecretVisibility();
                    asrEditingId.value = model.id;
                    asrModalOpen.value = true;
                };

                const editAsrEnvironment = () => {
                    const environment = asrEnvironment.value;
                    if (!environment) return;
                    const lib = asrLib();
                    const schema = asrSchema(environment.connector);
                    asrForm.value = {
                        label: environment.label || '',
                        labelTouched: false,
                        connector: environment.connector,
                        originalConnector: environment.connector,
                        values: lib.formValuesForEdit
                            ? lib.formValuesForEdit(schema, environment.config || {})
                            : {},
                        visible: true,
                        clearSecrets: false,
                        secretVisible: {},
                        storedSecrets: asrRowHasSecret(environment),
                        showAdvanced: false,
                        modelChoice: '__other__',
                        discovered: null,
                        storedConfig: JSON.parse(JSON.stringify(environment.config || {})),
                        // The environment secrets reach the browser masked;
                        // the server fills them in for this form.
                        fromEnvironment: true,
                    };
                    asrResetTest();
                    asrResetDiscovery();
                    asrSortSecretVisibility();
                    asrEditingId.value = null;
                    asrModalOpen.value = true;
                };

                const closeAsrModal = () => {
                    if (asrSaving.value || asrTesting.value) return;
                    asrModalOpen.value = false;
                    asrEditingId.value = null;
                };

                const asrFormIsDirty = () => {
                    const lib = asrLib();
                    const schema = asrSchema(asrForm.value.originalConnector);
                    const defaults = lib.formValuesFromConfig
                        ? lib.formValuesFromConfig(schema, lib.schemaDefaults ? lib.schemaDefaults(schema) : {})
                        : {};
                    const secrets = lib.secretFields ? lib.secretFields(schema) : [];
                    return Object.keys(asrForm.value.values).some(key => {
                        if (secrets.includes(key)) {
                            return Boolean(String(asrForm.value.values[key] || '').trim());
                        }
                        return String(asrForm.value.values[key] ?? '') !== String(defaults[key] ?? '');
                    });
                };

                const changeAsrConnector = async (value) => {
                    const previous = asrForm.value.originalConnector;
                    if (!value || value === previous) return;
                    if (asrFormIsDirty()) {
                        const confirmed = await confirmDialog({
                            message: t('adminDashboard.connectorChangeConfirm'),
                            confirmLabel: t('common.continue'),
                        }).catch(() => false);
                        if (!confirmed) {
                            asrForm.value.connector = previous;
                            return;
                        }
                    }
                    const lib = asrLib();
                    const schema = asrSchema(value);
                    asrForm.value.connector = value;
                    asrForm.value.originalConnector = value;
                    asrForm.value.values = lib.formValuesFromConfig
                        ? lib.formValuesFromConfig(schema, lib.schemaDefaults ? lib.schemaDefaults(schema) : {})
                        : {};
                    asrForm.value.storedConfig = {};
                    asrForm.value.discovered = null;
                    asrForm.value.modelChoice = '__other__';
                    asrForm.value.clearSecrets = false;
                    asrForm.value.storedSecrets = false;
                    asrSortSecretVisibility();
                    asrResetTest();
                    asrResetDiscovery();
                    asrAutoLabel();
                };

                const chooseAsrModel = () => {
                    const choice = asrForm.value.modelChoice;
                    if (choice === '__other__') return;
                    asrForm.value.values.model = choice;
                    asrAutoLabel();
                };

                const asrProbePayload = () => {
                    const payload = {
                        connector: asrForm.value.connector,
                        config: asrFormConfig().config,
                    };
                    if (asrEditingId.value) payload.profile_id = asrEditingId.value;
                    else if (asrForm.value.fromEnvironment) payload.from_environment = true;
                    return payload;
                };

                const asrHandleTestProbe = (response, body) => {
                    if (!response.ok) {
                        asrTestError.value = true;
                        asrTestWarning.value = false;
                        asrTestMessage.value = `${t('adminDashboard.testFailed')} ${asrErrorDetail(body)}`.trim();
                        return;
                    }
                    if (body.unsupported || body.ok === false) {
                        asrTestError.value = false;
                        asrTestWarning.value = true;
                        asrTestMessage.value = body.message || t('adminDashboard.testUnsupported');
                        return;
                    }
                    asrTestError.value = false;
                    asrTestWarning.value = false;
                    const models = Array.isArray(body.models) ? body.models : [];
                    asrTestMessage.value = models.length
                        ? t('adminDashboard.testSuccess', { count: models.length })
                        : t('adminDashboard.testNoModels');
                };

                const discoverAsrModels = async () => {
                    asrDiscovering.value = true;
                    asrResetTest();
                    asrResetDiscovery();
                    try {
                        const response = await fetch('/admin/asr-config/discover', {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify(asrProbePayload()),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            asrDiscoveryError.value = true;
                            asrDiscoveryWarning.value = false;
                            asrDiscoveryMessage.value = `${t('adminDashboard.testFailed')} ${asrErrorDetail(body)}`.trim();
                            return;
                        }
                        if (body.unsupported || body.ok === false) {
                            asrDiscoveryError.value = false;
                            asrDiscoveryWarning.value = true;
                            asrDiscoveryMessage.value = body.message || t('adminDashboard.testUnsupported');
                            return;
                        }
                        const models = Array.isArray(body.models) ? body.models : [];
                        if (!models.length) {
                            asrForm.value.discovered = null;
                            asrForm.value.modelChoice = '__other__';
                            asrDiscoveryError.value = false;
                            asrDiscoveryWarning.value = true;
                            asrDiscoveryMessage.value = t('adminDashboard.discoveryEmpty');
                            return;
                        }
                        asrForm.value.discovered = models.map(item => {
                            if (typeof item === 'string') return { id: item, label: item };
                            const id = item.id || item.name || '';
                            return { id, label: item.label || id };
                        }).filter(item => item.id);
                        asrPrepareDiscovered();
                        asrDiscoveryError.value = false;
                        asrDiscoveryWarning.value = false;
                        asrDiscoveryMessage.value = t('adminDashboard.pickDiscoveredModel', {
                            count: asrForm.value.discovered.length,
                        });
                    } catch (error) {
                        asrDiscoveryError.value = true;
                        asrDiscoveryWarning.value = false;
                        asrDiscoveryMessage.value = `${t('adminDashboard.testFailed')} ${error.message}`.trim();
                    } finally {
                        asrDiscovering.value = false;
                    }
                };

                const testAsrForm = async () => {
                    asrTesting.value = true;
                    asrResetTest();
                    try {
                        asrFormConfig();
                        const response = await fetch('/admin/asr-config/test', {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify(asrProbePayload()),
                        });
                        const body = await response.json().catch(() => ({}));
                        asrHandleTestProbe(response, body);
                    } catch (error) {
                        asrTestError.value = true;
                        asrTestWarning.value = false;
                        asrTestMessage.value = error.message;
                    } finally {
                        asrTesting.value = false;
                    }
                };

                const testAsrStored = async (model) => {
                    asrResetTest();
                    try {
                        const response = await fetch('/admin/asr-config/test', {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify({ profile_id: model.id }),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            asrSetStatus(`${t('adminDashboard.testFailed')} ${asrErrorDetail(body)}`.trim(), true);
                        } else if (body.unsupported) {
                            asrSetStatus(body.message || t('adminDashboard.testUnsupported'));
                        } else if (body.ok) {
                            const count = Array.isArray(body.models) ? body.models.length : 0;
                            asrSetStatus(count
                                ? t('adminDashboard.testSuccess', { count })
                                : t('adminDashboard.testNoModels'));
                        } else {
                            asrSetStatus(body.message || t('adminDashboard.testFailed'), true);
                        }
                    } catch (error) {
                        asrSetStatus(`${t('adminDashboard.testFailed')} ${error.message}`.trim(), true);
                    }
                };

                const testAsrEnvironment = async () => {
                    const environment = asrEnvironment.value;
                    if (!environment) return;
                    asrResetTest();
                    try {
                        const response = await fetch('/admin/asr-config/test', {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify({ connector: environment.connector, config: environment.config || {}, from_environment: true }),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            asrSetStatus(`${t('adminDashboard.testFailed')} ${asrErrorDetail(body)}`.trim(), true);
                        } else if (body.unsupported) {
                            asrSetStatus(body.message || t('adminDashboard.testUnsupported'));
                        } else {
                            const count = Array.isArray(body.models) ? body.models.length : 0;
                            asrSetStatus(count
                                ? t('adminDashboard.testSuccess', { count })
                                : t('adminDashboard.testNoModels'));
                        }
                    } catch (error) {
                        asrSetStatus(`${t('adminDashboard.testFailed')} ${error.message}`.trim(), true);
                    }
                };

                const saveAsrForm = async () => {
                    asrSaving.value = true;
                    asrResetTest();
                    try {
                        const built = asrFormConfig();
                        const payload = {
                            label: asrLib().completeLabel
                                ? asrLib().completeLabel(asrForm.value.label, asrForm.value.values.model)
                                : String(asrForm.value.label || '').trim(),
                            connector: asrForm.value.connector,
                            config: built.config,
                            visible: Boolean(asrForm.value.visible),
                            clear_secrets: built.clearSecrets,
                        };
                        if (!asrEditingId.value && asrForm.value.fromEnvironment) payload.from_environment = true;
                        const url = asrEditingId.value
                            ? '/admin/asr-config/models/' + encodeURIComponent(asrEditingId.value)
                            : '/admin/asr-config/models';
                        const response = await fetch(url, {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify(payload),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok || !body.success) {
                            asrTestError.value = true;
                            asrTestWarning.value = false;
                            asrTestMessage.value = asrErrorDetail(body) || t('adminDashboard.saveFailed');
                            return;
                        }
                        const saved = (body.model && body.model.label) || payload.label;
                        asrModalOpen.value = false;
                        asrEditingId.value = null;
                        asrSetStatus(t('adminDashboard.saved', { label: saved }));
                        await loadAsrConfig();
                    } catch (error) {
                        asrTestError.value = true;
                        asrTestWarning.value = false;
                        asrTestMessage.value = error.message;
                    } finally {
                        asrSaving.value = false;
                    }
                };

                const changeAsrVisible = async (model, checked) => {
                    try {
                        const response = await fetch('/admin/asr-config/models/' + encodeURIComponent(model.id), {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify({ visible: checked }),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            await loadAsrConfig();
                            asrSetStatus(`${t('adminDashboard.visibleFailed')} ${asrErrorDetail(body)}`.trim(), true);
                            return;
                        }
                        model.visible = checked;
                        asrSetStatus(t('adminDashboard.visibleChanged'));
                    } catch (error) {
                        await loadAsrConfig();
                        asrSetStatus(`${t('adminDashboard.visibleFailed')} ${error.message}`.trim(), true);
                    }
                };

                const changeAsrDefault = async (profileId) => {
                    try {
                        const response = await fetch('/admin/asr-config/default', {
                            method: 'POST',
                            headers: asrCsrfHeaders(true),
                            body: JSON.stringify({ profile_id: profileId }),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            await loadAsrConfig();
                            asrSetStatus(`${t('adminDashboard.defaultFailed')} ${asrErrorDetail(body)}`.trim(), true);
                            return;
                        }
                        asrDefault.value = body.default === undefined ? profileId : body.default;
                        asrSetStatus(t('adminDashboard.defaultChanged', {
                            label: asrDefaultLabelFor(asrDefault.value),
                        }));
                    } catch (error) {
                        await loadAsrConfig();
                        asrSetStatus(`${t('adminDashboard.defaultFailed')} ${error.message}`.trim(), true);
                    }
                };

                const deleteAsrModel = async (model) => {
                    const label = model.label || model.id;
                    const confirmed = await confirmDialog({
                        message: t('adminDashboard.deleteConfirm', { label }),
                        confirmLabel: t('common.delete'),
                    }).catch(() => false);
                    if (!confirmed) return;
                    try {
                        const response = await fetch('/admin/asr-config/models/' + encodeURIComponent(model.id), {
                            method: 'DELETE',
                            headers: asrCsrfHeaders(false),
                        });
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            await loadAsrConfig();
                            asrSetStatus(`${t('adminDashboard.deleteFailed')} ${asrErrorDetail(body)}`.trim(), true);
                            return;
                        }
                        asrSetStatus(t('adminDashboard.deleted', { label }));
                        await loadAsrConfig();
                    } catch (error) {
                        asrSetStatus(`${t('adminDashboard.deleteFailed')} ${error.message}`.trim(), true);
                    }
                };

                // Language Models: the configured profiles and the model each
                // role uses. Everything goes through /admin/llm-config; the
                // browser never talks to the provider directly.
                const LLM_ROLES = [
                    { role: 'text', icon: 'fas fa-file-lines',
                      nameKey: 'adminDashboard.llmModels.roleText',
                      hintKey: 'adminDashboard.llmModels.roleTextHint' },
                    { role: 'chat', icon: 'fas fa-comments',
                      nameKey: 'adminDashboard.llmModels.roleChat',
                      hintKey: 'adminDashboard.llmModels.roleChatHint' },
                    { role: 'translation', icon: 'fas fa-language',
                      nameKey: 'adminDashboard.llmModels.roleTranslation',
                      hintKey: 'adminDashboard.llmModels.roleTranslationHint' },
                ];
                const LLM_ROLE_ENV_PREFIX = {
                    text: 'TEXT_MODEL',
                    chat: 'CHAT_MODEL',
                    translation: 'TRANSLATION_MODEL',
                };
                const llmConfig = ref({ models: [], assignments: {}, roles: {} });
                const llmConfigLoading = ref(false);
                const llmConfigError = ref('');
                const llmConfigMessage = ref('');
                const llmConfigMessageError = ref(false);
                const llmBusy = ref('');
                const llmRoleBusy = ref('');
                const llmAssignmentsAttention = ref(false);
                const llmTestStatus = ref(null);
                const showLlmModelModal = ref(false);
                const llmEditingModel = ref(null);
                // API keys are write-only: the form never holds the stored
                // key, only whether there is one (#661).
                const llmEditingHasKey = ref(false);
                const llmEditingBaseUrl = ref('');
                const llmApiKeyVisible = ref(false);
                const llmModelSaving = ref(false);
                const llmModelFormError = ref('');
                const llmDiscovery = ref({ loading: false, error: '', models: [], loaded: false });
                const emptyLlmModelForm = () => ({
                    label: '',
                    base_url: 'https://openrouter.ai/api/v1',
                    api_key: '',
                    model_name: '',
                    extra_body: '',
                    gpt5_force: false,
                    gpt5_reasoning_effort: 'medium',
                    gpt5_verbosity: 'medium',
                    clear_api_key: false,
                });
                const llmModelForm = ref(emptyLlmModelForm());
                let llmAssignmentsTimer = null;
                const llmModels = computed(() => llmConfig.value.models || []);
                const llmModelLimit = computed(() => llmConfig.value.model_limit || 12);
                const llmModelLimitMessage = computed(() =>
                    t('server.apiError.llm_model_limit_reached', { limit: llmModelLimit.value }));
                // A stored key shows as the mask of the models list; an empty
                // field keeps it.
                const llmApiKeyPlaceholder = computed(() => {
                    if (llmEditingHasKey.value) return '********';
                    return llmEditingModel.value ? t('adminDashboard.llmModels.apiKeyPlaceholder') : '';
                });
                // The saved key is removed on save when the URL moved and the
                // field holds no new key.
                const llmKeyRemovedOnSave = computed(() => {
                    if (!llmEditingModel.value || llmModelForm.value.clear_api_key) return false;
                    const urlChanged = (llmModelForm.value.base_url || '').replace(/\/+$/, '')
                        !== llmEditingBaseUrl.value.replace(/\/+$/, '');
                    return urlChanged && llmEditingHasKey.value && !llmModelForm.value.api_key;
                });
                // Built here because a Vue interpolation ends at the first
                // closing brace, so object parameters cannot live in ${ ... }.
                const llmDiscoveryPickLabel = computed(() =>
                    t('adminDashboard.llmModels.pickDiscoveredModel', { count: llmDiscovery.value.models.length }));
                const llmHeaders = () => {
                    const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                    const headers = { 'Content-Type': 'application/json' };
                    if (csrfToken) headers['X-CSRFToken'] = csrfToken;
                    return headers;
                };
                const llmRoleEnvVars = (role, config) => {
                    if (!config || config.source !== 'environment' || config.uses_text_model || !config.configured) return [];
                    const prefix = LLM_ROLE_ENV_PREFIX[role];
                    const vars = [];
                    if (config.model_name) vars.push(`${prefix}_NAME=${config.model_name}`);
                    if (config.base_url_explicit) vars.push(`${prefix}_BASE_URL=${config.base_url}`);
                    if (config.api_key) vars.push(`${prefix}_API_KEY`);
                    return vars;
                };
                const llmRoleRows = computed(() => LLM_ROLES.map(meta => {
                    const config = llmConfig.value.roles[meta.role] || {};
                    return {
                        role: meta.role,
                        icon: meta.icon,
                        name: t(meta.nameKey),
                        hint: t(meta.hintKey),
                        config,
                        assigned: !!(llmConfig.value.assignments || {})[meta.role],
                        envVars: llmRoleEnvVars(meta.role, config),
                    };
                }));
                // What is effective now: the assigned profile, the text model
                // a role inherits, its own environment, or nothing at all.
                const llmRoleBadge = (row) => {
                    const config = row.config || {};
                    // Checked before source: a chat or translation role that
                    // inherits text carries the text profile too, with
                    // uses_text_model set.
                    if (config.uses_text_model) {
                        return { text: t('adminDashboard.llmModels.usesTextModel'), tone: 'inherit' };
                    }
                    if (config.source === 'model' && config.profile) {
                        return { text: config.profile.label || config.model_name, tone: 'model' };
                    }
                    if (config.configured) {
                        return { text: t('adminDashboard.llmModels.environment'), tone: 'environment' };
                    }
                    return { text: t('adminDashboard.llmModels.notConfigured'), tone: 'none' };
                };
                // "Uses the text model" and "Not configured" add to what the
                // select shows; the model or environment name would repeat it.
                const llmRoleBadgeShown = (row) => ['inherit', 'none'].includes(llmRoleBadge(row).tone);
                const llmRoleBadgeClass = (row) => ({
                    model: 'bg-[var(--bg-success-light)] text-[var(--text-success-strong)]',
                    environment: 'bg-[var(--bg-tertiary)] text-[var(--text-secondary)]',
                    inherit: 'bg-[var(--bg-pending-light)] text-[var(--text-pending-strong)]',
                    none: 'bg-[var(--bg-danger-light)] text-[var(--text-danger-strong)]',
                }[llmRoleBadge(row).tone]);
                const applyLlmRoles = (data) => {
                    if (!data) return;
                    llmConfig.value = {
                        ...llmConfig.value,
                        assignments: data.assignments || llmConfig.value.assignments,
                        roles: data.roles || llmConfig.value.roles,
                    };
                };
                const loadLlmConfig = async () => {
                    llmConfigLoading.value = true;
                    llmConfigError.value = '';
                    try {
                        const response = await fetch('/admin/llm-config');
                        if (!response.ok) throw new Error(t('adminDashboard.llmModels.loadFailed'));
                        const data = await response.json();
                        llmConfig.value = {
                            models: data.models || [],
                            assignments: data.assignments || {},
                            roles: data.roles || {},
                        };
                    } catch (error) {
                        console.error('Error loading the language models:', error);
                        llmConfigError.value = error.message;
                    } finally {
                        llmConfigLoading.value = false;
                    }
                };
                // The deletion of a model in use points at the assignment
                // block instead of retrying: the roles must be reassigned.
                const focusLlmAssignments = () => {
                    llmAssignmentsAttention.value = true;
                    nextTick(() => {
                        document.getElementById('llm-role-assignments')?.scrollIntoView({ behavior: 'smooth', block: 'center' });
                    });
                    if (llmAssignmentsTimer) clearTimeout(llmAssignmentsTimer);
                    llmAssignmentsTimer = setTimeout(() => { llmAssignmentsAttention.value = false; }, 3000);
                };
                const openLlmModelModal = (model = null) => {
                    llmEditingModel.value = model ? model.id : null;
                    llmEditingHasKey.value = !!(model && model.api_key);
                    llmEditingBaseUrl.value = model ? (model.base_url || '') : '';
                    llmApiKeyVisible.value = false;
                    llmModelForm.value = model ? {
                        label: model.label || '',
                        base_url: model.base_url || '',
                        api_key: '',
                        model_name: model.model_name || '',
                        extra_body: (model.extra_body && Object.keys(model.extra_body).length)
                            ? JSON.stringify(model.extra_body, null, 2) : '',
                        gpt5_force: !!model.gpt5_force,
                        gpt5_reasoning_effort: model.gpt5_reasoning_effort || 'medium',
                        gpt5_verbosity: model.gpt5_verbosity || 'medium',
                        clear_api_key: false,
                    } : emptyLlmModelForm();
                    llmModelFormError.value = '';
                    llmDiscovery.value = { loading: false, error: '', models: [], loaded: false };
                    showLlmModelModal.value = true;
                };
                const closeLlmModelModal = () => {
                    if (llmModelSaving.value) return;
                    llmApiKeyVisible.value = false;
                    showLlmModelModal.value = false;
                };
                const discoverLlmModels = async () => {
                    llmDiscovery.value = { loading: true, error: '', models: [], loaded: false };
                    try {
                        const payload = { base_url: llmModelForm.value.base_url };
                        if (llmModelForm.value.api_key && !llmModelForm.value.clear_api_key) payload.api_key = llmModelForm.value.api_key;
                        // A saved profile supplies its stored key when the
                        // field is left empty.
                        if (llmEditingModel.value && !llmModelForm.value.clear_api_key) {
                            payload.model_id = llmEditingModel.value;
                        }
                        const response = await fetch('/admin/llm-config/test', {
                            method: 'POST',
                            headers: llmHeaders(),
                            body: JSON.stringify(payload),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok || data.success === false) {
                            throw new Error(data.error || t('adminDashboard.llmModels.discoveryFailed'));
                        }
                        llmDiscovery.value = { loading: false, error: '', models: data.models || [], loaded: true };
                    } catch (error) {
                        llmDiscovery.value = { loading: false, error: error.message, models: [], loaded: true };
                    }
                };
                const pickDiscoveredModel = (event) => {
                    const id = event.target.value;
                    if (id) llmModelForm.value.model_name = id;
                    event.target.value = '';
                };
                const saveLlmModel = async () => {
                    llmModelFormError.value = '';
                    const form = llmModelForm.value;
                    // Extra Body is checked here first so an invalid value is
                    // caught before saving; the backend stays authoritative.
                    let extraBody = {};
                    const rawExtra = (form.extra_body || '').trim();
                    if (rawExtra) {
                        try {
                            extraBody = JSON.parse(rawExtra);
                        } catch (error) {
                            llmModelFormError.value = t('adminDashboard.llmModels.extraBodyInvalid');
                            return;
                        }
                        if (!extraBody || typeof extraBody !== 'object' || Array.isArray(extraBody)) {
                            llmModelFormError.value = t('adminDashboard.llmModels.extraBodyInvalid');
                            return;
                        }
                    }
                    llmModelSaving.value = true;
                    try {
                        const payload = {
                            label: form.label,
                            base_url: form.base_url,
                            model_name: form.model_name,
                            extra_body: extraBody,
                            gpt5_force: !!form.gpt5_force,
                            gpt5_reasoning_effort: form.gpt5_reasoning_effort || 'medium',
                            gpt5_verbosity: form.gpt5_verbosity || 'medium',
                        };
                        // An empty field keeps the stored key; only the
                        // checkbox removes it.
                        if (form.api_key && !form.clear_api_key) payload.api_key = form.api_key;
                        if (llmEditingModel.value && form.clear_api_key) payload.clear_api_key = true;
                        const url = llmEditingModel.value
                            ? `/admin/llm-config/models/${encodeURIComponent(llmEditingModel.value)}`
                            : '/admin/llm-config/models';
                        const response = await fetch(url, {
                            method: 'POST',
                            headers: llmHeaders(),
                            body: JSON.stringify(payload),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            llmModelFormError.value = data.error || t('adminDashboard.llmModels.saveFailed');
                            return;
                        }
                        const savedLabel = (data.model && data.model.label) || form.label;
                        showLlmModelModal.value = false;
                        llmApiKeyVisible.value = false;
                        llmConfigMessageError.value = false;
                        llmConfigMessage.value = t('adminDashboard.llmModels.modelSaved', { label: savedLabel });
                        llmTestStatus.value = null;
                        await loadLlmConfig();
                    } catch (error) {
                        llmModelFormError.value = error.message;
                    } finally {
                        llmModelSaving.value = false;
                    }
                };
                const deleteLlmModel = async (model) => {
                    const confirmed = await confirmDialog({
                        message: t('adminDashboard.llmModels.deleteConfirm', { label: model.label }),
                        confirmLabel: t('common.delete'),
                        danger: true,
                    });
                    if (!confirmed) return;
                    llmBusy.value = model.id;
                    llmConfigMessage.value = '';
                    try {
                        const response = await fetch(`/admin/llm-config/models/${encodeURIComponent(model.id)}`, {
                            method: 'DELETE',
                            headers: llmHeaders(),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (response.status === 409) {
                            // Still assigned: name the roles and take the
                            // administrator where they can reassign them.
                            llmConfigMessageError.value = true;
                            llmConfigMessage.value = data.error || t('adminDashboard.llmModels.inUse');
                            focusLlmAssignments();
                            return;
                        }
                        if (!response.ok) throw new Error(data.error || t('adminDashboard.llmModels.deleteFailed'));
                        llmConfigMessageError.value = false;
                        llmConfigMessage.value = t('adminDashboard.llmModels.modelDeleted', { label: model.label });
                        llmTestStatus.value = null;
                        await loadLlmConfig();
                    } catch (error) {
                        llmConfigMessageError.value = true;
                        llmConfigMessage.value = error.message;
                    } finally {
                        llmBusy.value = '';
                    }
                };
                const testLlmModel = async (model) => {
                    llmBusy.value = model.id;
                    llmTestStatus.value = null;
                    try {
                        const response = await fetch(`/admin/llm-config/models/${encodeURIComponent(model.id)}/test`, {
                            method: 'POST',
                            headers: llmHeaders(),
                            body: '{}',
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok || data.success === false) {
                            throw new Error(data.error || t('adminDashboard.llmModels.testFailed'));
                        }
                        llmTestStatus.value = {
                            label: model.label,
                            message: t('adminDashboard.llmModels.testSuccess', { count: (data.models || []).length }),
                            error: false,
                        };
                    } catch (error) {
                        llmTestStatus.value = { label: model.label, message: error.message, error: true };
                    } finally {
                        llmBusy.value = '';
                    }
                };
                const assignLlmModel = async (role, modelId) => {
                    const value = modelId || null;
                    llmRoleBusy.value = role;
                    llmConfigMessage.value = '';
                    try {
                        const response = await fetch(`/admin/llm-config/assignments/${role}`, {
                            method: 'POST',
                            headers: llmHeaders(),
                            body: JSON.stringify({ model_id: value }),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok) throw new Error(data.error || t('adminDashboard.llmModels.assignFailed'));
                        applyLlmRoles(data);
                        const row = llmRoleRows.value.find(item => item.role === role);
                        const roleName = row ? row.name : role;
                        const model = value ? llmModels.value.find(item => item.id === value) : null;
                        llmConfigMessageError.value = false;
                        llmConfigMessage.value = model
                            ? t('adminDashboard.llmModels.roleAssigned', { role: roleName, model: model.label })
                            : t('adminDashboard.llmModels.roleReverted', { role: roleName });
                    } catch (error) {
                        llmConfigMessageError.value = true;
                        llmConfigMessage.value = error.message;
                        await loadLlmConfig();
                    } finally {
                        llmRoleBusy.value = '';
                    }
                };
                const revertLlmRole = async (role) => {
                    llmRoleBusy.value = role;
                    llmConfigMessage.value = '';
                    try {
                        const response = await fetch(`/admin/llm-config/assignments/${role}`, {
                            method: 'DELETE',
                            headers: llmHeaders(),
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok) throw new Error(data.error || t('adminDashboard.llmModels.assignFailed'));
                        applyLlmRoles(data);
                        const row = llmRoleRows.value.find(item => item.role === role);
                        llmConfigMessageError.value = false;
                        llmConfigMessage.value = t('adminDashboard.llmModels.roleReverted', { role: row ? row.name : role });
                    } catch (error) {
                        llmConfigMessageError.value = true;
                        llmConfigMessage.value = error.message;
                        await loadLlmConfig();
                    } finally {
                        llmRoleBusy.value = '';
                    }
                };

                const loadAsrConfig = async () => {
                    if (!asrModels.value.length && !asrEnvironment.value) asrLoading.value = true;
                    try {
                        const response = await fetch('/admin/asr-config');
                        const body = await response.json().catch(() => ({}));
                        if (!response.ok) {
                            asrSetStatus(body.error || t('adminDashboard.loadFailed'), true);
                            return;
                        }
                        asrModels.value = body.models || [];
                        asrDefault.value = body.default === undefined ? null : body.default;
                        asrConnectors.value = body.connectors || [];
                        asrEnvironment.value = body.environment || null;
                        asrModelLimit.value = body.model_limit || 12;
                        asrConfigured.value = body.configured !== false;
                    } catch (error) {
                        asrSetStatus(t('adminDashboard.loadFailed'), true);
                    } finally {
                        asrLoading.value = false;
                    }
                };
                // The notice above the tabs leads to the Transcription models panel.
                const showAsrModels = () => {
                    activeTab.value = 'settings';
                    nextTick(() => {
                        document.getElementById('asr-models')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
                    });
                };
                const isLoadingUsers = ref(true);
                const isLoadingSettings = ref(false);
                const userSearchQuery = ref('');
                const userApprovalFilter = ref('');
                const userPage = ref(1);
                const userPerPage = ref(15);
                const userTotal = ref(0);
                const userTotalPages = ref(1);
                const userHasNext = ref(false);
                const userHasPrev = ref(false);
                const memberSearchQuery = ref('');
                const memberSearchResults = ref([]);
                const selectedMemberUser = ref(null);
                const isDarkMode = ref(false);
                const isUserMenuOpen = ref(false);
                
                // Modal state
                const showAddUserModal = ref(false);
                const showEditUserModal = ref(false);
                const showDeleteUserModal = ref(false);
                const newUser = ref({
                    username: '',
                    email: '',
                    password: '',
                    confirmPassword: '',
                    isAdmin: false,
                    monthlyTokenBudget: null,
                    monthlyTranscriptionBudgetMinutes: null,
                    storageQuotaMb: null
                });
                const editingUser = ref(null);
                const userToDelete = ref(null);
                
                // Inquire Mode state
                const inquireModeEnabled = ref(pageData.inquireModeEnabled);
                const inquireStatus = ref({
                    total_completed_recordings: 0,
                    recordings_with_transcriptions: 0,
                    processed_for_inquire: 0,
                    need_processing: 0,
                    total_chunks: 0,
                    embeddings_available: false
                });
                const isProcessingRecordings = ref(false);
                const processingResult = ref(null);

                // Teams state
                const groups = ref([]);
                const showTeamModal = ref(false);
                const showManageTeamModal = ref(false);
                const showDeleteTeamModal = ref(false);
                const showSyncSharesModal = ref(false);
                const showSyncResultsModal = ref(false);
                const syncResults = ref({ shares_created: 0, recordings_processed: 0 });
                const editingTeam = ref(null);
                const teamToDelete = ref(null);
                const currentTeam = ref(null);
                const teamForm = ref({ name: '', description: '' });
                const teamError = ref('');
                const teamMembers = ref([]);
                const newMemberUserId = ref('');
                const newMemberRole = ref('member');
                const teamMemberError = ref('');

                // Group Tags state
                const showManageTeamTagsModal = ref(false);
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
                const globalRetentionDays = ref(pageData.globalRetentionDays);

                // Default Prompts state
                const defaultSummaryPrompt = ref('');
                const isSavingPrompt = ref(false);
                const promptSaveMessage = ref('');
                const promptSaveError = ref(false);
                const showFullPromptStructure = ref(false);
                // Default transcription hints (managed in the Default Prompts tab)
                const defaultInitialPrompt = ref('');
                const defaultHotwords = ref('');
                const isSavingHints = ref(false);
                const hintsSaveMessage = ref('');
                const hintsSaveError = ref(false);
                // Contextual speaker-labelling guidance (managed in this tab)
                const contextualSpeakerPrompt = ref('');
                const defaultTitlePrompt = ref('');
                const isSavingTitlePrompt = ref(false);
                const titlePromptSaveMessage = ref('');
                const titlePromptSaveError = ref(false);
                const isSavingContextualPrompt = ref(false);
                const contextualPromptSaveMessage = ref('');
                const contextualPromptSaveError = ref(false);
                const originalDefaultPrompt = `Generate a comprehensive summary that includes the following sections:
- **Key Issues Discussed**: A bulleted list of the main topics
- **Key Decisions Made**: A bulleted list of any decisions reached
- **Action Items**: A bulleted list of tasks assigned, including who is responsible if mentioned`;

                // Render a prompt-preview string with placeholder chips:
                //   { var }   -> blue chip ("system-replaced", e.g. {transcript_text})
                //   {{ var }} -> amber chip ("user value at upload time")
                // HTML-escape the source first so any stray markup is rendered as text.
                const _escapeHtml = (s) => String(s).replace(/[&<>"']/g, c => ({
                    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
                }[c]));
                const formatPromptPreview = (text) => {
                    if (!text) return '';
                    return _escapeHtml(text)
                        // Amber for {{user_var}} — substituted at upload/reprocess time. Match
                        // first because it is the longer pattern; prevents single-brace pass
                        // from biting into the inner {var}.
                        .replace(/\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}/g,
                            '<span class="pill-status pill-status--warn font-mono" title="' + _escapeHtml(t('adminDashboard.userVariableTooltip')) + '">{{$1}}</span>')
                        // Blue for {system_var} — replaced by the framework (current_date,
                        // tag_names, transcript_text, ...). Only match identifier-shaped
                        // names so we don't mangle JSON-looking literals.
                        .replace(/\{(\s*[A-Za-z_][A-Za-z0-9_]*\s*)\}/g,
                            '<span class="pill-status pill-status--info font-mono" title="' + _escapeHtml(t('adminDashboard.systemPlaceholderTooltip')) + '">{$1}</span>');
                };
                
                // Computed properties
                // Methods
                let userSearchTimer = null;
                // Sort of the user list. The list is paged and searched on the
                // server, so every column is sorted there. A first click on a
                // text column or on the ID gives ascending order (the ID
                // ascending is the order of the list without a sort); a first
                // click on a count, a permission or "Last active" gives the
                // largest, the allowed or the most recent first. The next
                // click on the same column reverses the order.
                const USER_SORT_STORAGE_KEY = 'speakr.adminUserSort';
                const USER_SORT_FIRST_ORDER = {
                    id: 'asc', username: 'asc', email: 'asc',
                    is_admin: 'desc', can_share_publicly: 'desc',
                    recordings_count: 'desc', storage_used: 'desc', last_active: 'desc',
                };
                const DEFAULT_USER_SORT = { key: 'id', order: 'asc' };
                const validUserSort = (value) => !!value
                    && Object.prototype.hasOwnProperty.call(USER_SORT_FIRST_ORDER, value.key)
                    && (value.order === 'asc' || value.order === 'desc');
                // The sort is remembered in this browser. The page works the
                // same without the storage (private window, blocked site data).
                const readStoredUserSort = () => {
                    try {
                        const saved = JSON.parse(window.localStorage.getItem(USER_SORT_STORAGE_KEY) || 'null');
                        if (validUserSort(saved)) return { key: saved.key, order: saved.order };
                    } catch (e) { /* no storage, or a value that is not JSON */ }
                    return { ...DEFAULT_USER_SORT };
                };
                const storeUserSort = (value) => {
                    try {
                        window.localStorage.setItem(USER_SORT_STORAGE_KEY, JSON.stringify(value));
                    } catch (e) { /* no storage */ }
                };
                // userSort is what the headers show: the requested sort while
                // a page is loading, then the sort reported in the response.
                const userSort = ref(readStoredUserSort());
                let appliedUserSort = { ...DEFAULT_USER_SORT };
                let announceUserSort = false;
                const userSortAnnouncement = ref('');
                const userSortColumns = computed(() => [
                    { key: 'id', label: _t('adminDashboard.id') },
                    { key: 'username', label: _t('adminDashboard.username') },
                    { key: 'email', label: _t('adminDashboard.email') },
                    { key: 'is_admin', label: _t('adminDashboard.admin') },
                    { key: 'can_share_publicly', label: _t('adminDashboard.publicShare') },
                    { key: 'recordings_count', label: _t('adminDashboard.recordings') },
                    { key: 'storage_used', label: _t('adminDashboard.storageUsed') },
                    { key: 'last_active', label: _t('adminDashboard.lastActive') },
                ]);
                // A change of the sort starts at the first page; the search
                // and the number of rows per page are kept.
                const requestUserSort = (key, order) => {
                    if (!validUserSort({ key, order })) return;
                    userSort.value = { key, order };
                    announceUserSort = true;
                    loadUsers(1);
                };
                const reversedUserOrder = () => (userSort.value.order === 'asc' ? 'desc' : 'asc');
                const sortUserListBy = (key) => requestUserSort(
                    key, userSort.value.key === key ? reversedUserOrder() : USER_SORT_FIRST_ORDER[key]);
                const setUserSortKey = (key) => requestUserSort(key, USER_SORT_FIRST_ORDER[key]);
                const reverseUserSort = () => requestUserSort(userSort.value.key, reversedUserOrder());
                // Only the response to the latest request is shown: an earlier
                // request is cancelled, and its response is dropped if it
                // arrives all the same.
                let userListRequest = 0;
                let userListAbort = null;
                const loadUsers = async (page) => {
                    const targetPage = (page === undefined || page === null) ? userPage.value : page;
                    const requestId = ++userListRequest;
                    if (userListAbort) userListAbort.abort();
                    userListAbort = typeof AbortController === 'function' ? new AbortController() : null;
                    isLoadingUsers.value = true;
                    try {
                        const params = new URLSearchParams();
                        params.set('page', targetPage);
                        params.set('per_page', userPerPage.value);
                        if (userSearchQuery.value) params.set('search', userSearchQuery.value);
                        if (userApprovalFilter.value) params.set('approved', userApprovalFilter.value);
                        params.set('sort', userSort.value.key);
                        params.set('order', userSort.value.order);
                        const response = await fetch('/admin/users?' + params.toString(),
                            userListAbort ? { signal: userListAbort.signal } : undefined);
                        if (!response.ok) throw new Error('Failed to load users');

                        const data = await response.json();
                        if (requestId !== userListRequest) return;
                        users.value = data.users || [];
                        const p = data.pagination || {};
                        userPage.value = p.page != null ? p.page : targetPage;
                        userPerPage.value = p.per_page != null ? p.per_page : userPerPage.value;
                        userTotal.value = p.total != null ? p.total : 0;
                        userTotalPages.value = p.total_pages != null ? p.total_pages : 1;
                        userHasNext.value = !!p.has_next;
                        userHasPrev.value = !!p.has_prev;
                        // The headers show the sort that was applied.
                        const applied = { key: data.sort, order: data.order };
                        if (validUserSort(applied)) {
                            appliedUserSort = applied;
                            userSort.value = { ...applied };
                            storeUserSort(applied);
                            if (announceUserSort) {
                                const column = userSortColumns.value.find(col => col.key === applied.key);
                                userSortAnnouncement.value = _t(
                                    applied.order === 'asc' ? 'adminDashboard.sortedAscending' : 'adminDashboard.sortedDescending',
                                    { column: column ? column.label : applied.key });
                            }
                        }
                        announceUserSort = false;
                    } catch (error) {
                        if (requestId !== userListRequest) return;
                        console.error('Error loading users:', error);
                        // The rows on screen are still in the earlier order.
                        userSort.value = { ...appliedUserSort };
                        announceUserSort = false;
                    } finally {
                        if (requestId === userListRequest) isLoadingUsers.value = false;
                    }
                };

                watch(userSearchQuery, () => {
                    if (userSearchTimer) clearTimeout(userSearchTimer);
                    userSearchTimer = setTimeout(() => { loadUsers(1); }, 300);
                });

                watch(userApprovalFilter, () => { loadUsers(1); });

                const changeUserPerPage = (val) => {
                    userPerPage.value = parseInt(val, 10) || 15;
                    loadUsers(1);
                };

                let memberSearchTimer = null;
                watch(memberSearchQuery, (q) => {
                    if (memberSearchTimer) clearTimeout(memberSearchTimer);
                    if (!q) { memberSearchResults.value = []; return; }
                    memberSearchTimer = setTimeout(async () => {
                        try {
                            const params = new URLSearchParams();
                            params.set('search', q);
                            params.set('per_page', 25);
                            const r = await fetch('/admin/users?' + params.toString());
                            if (r.ok) {
                                const d = await r.json();
                                const memberIds = new Set(teamMembers.value.map(m => m.user_id));
                                memberSearchResults.value = (d.users || []).filter(u => !memberIds.has(u.id));
                            }
                        } catch (e) { console.error(e); }
                    }, 300);
                });

                const selectMemberUser = (u) => {
                    selectedMemberUser.value = u;
                    newMemberUserId.value = u.id;
                    memberSearchQuery.value = '';
                    memberSearchResults.value = [];
                };
                
                const loadVoiceEmbedding = async () => {
                    try {
                        const r = await fetch('/admin/voice-embeddings/status');
                        if (r.ok) voiceEmbedding.value = await r.json();
                    } catch (e) { /* card just keeps its last state */ }
                };
                const _voiceEmbeddingPost = async (path) => {
                    voiceEmbeddingBusy.value = true;
                    try {
                        const r = await fetch(path, {
                            method: 'POST',
                            headers: { 'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').getAttribute('content') },
                        });
                        const data = await r.json();
                        if (!r.ok) throw new Error(data.error || t('errors.requestFailed', { status: r.status }));
                        voiceEmbedding.value = data;
                    } catch (e) {
                        alertDialog(e.message);   // how every other action on this page reports failure
                    } finally {
                        voiceEmbeddingBusy.value = false;
                    }
                };
                const checkVoiceEmbedding = () => _voiceEmbeddingPost('/admin/voice-embeddings/check');
                // Voice vectors computed on this server (local_speaker_embeddings):
                // the line under the setting, and whether the space card is
                // shown for a service that returns no vectors. The rules are
                // in static/js/modules/admin/local-voice.js.
                const localVoiceStatus = computed(() => localVoiceLine(voiceEmbedding.value));
                const localVoiceCard = computed(() => showLocalSpaceCard(voiceEmbedding.value));
                const rebaselineVoiceEmbedding = async () => {
                    // Discards the reference the existing profiles were built
                    // against; restoring the old backend cannot undo it.
                    if (!(await confirmDialog({ message: t('adminDashboard.voiceEmbedding.rebaselineConfirm'), confirmLabel: t('common.continue'), danger: true }))) return;
                    return _voiceEmbeddingPost('/admin/voice-embeddings/rebaseline');
                };

                const loadStats = async () => {
                    try {
                        const response = await fetch('/admin/stats');
                        if (!response.ok) throw new Error('Failed to load statistics');
                        
                        const data = await response.json();
                        stats.value = data;
                    } catch (error) {
                        console.error('Error loading statistics:', error);
                        // Show error notification
                    }
                };
                
                // Meeting bot: the service named by GET /api/meeting-bots/config
                // (empty when none is set up) and the result of Test connection.
                const meetingBotProvider = ref('');
                const meetingBotTesting = ref(false);
                // Whether the calendars need more bots at the same time than allowed
                const meetingBotForecast = ref(null);
                const meetingBotWarnings = computed(() => [['instance', 'forecastInstance'], ['user', 'forecastUser']]
                    .filter(([part]) => meetingBotForecast.value && meetingBotForecast.value[part])
                    .map(([part, key]) => {
                        const { needed, allowed, at } = meetingBotForecast.value[part];
                        const time = new Intl.DateTimeFormat(window.i18n?.getIntlLocale?.(), { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }).format(new Date(at));
                        return { part, text: t('adminDashboard.meetingBot.' + key, { time, needed, allowed }) };
                    }));
                const meetingBotTestResult = ref(null);
                const meetingBotPanelShown = computed(() => !!meetingBotProvider.value
                    || (settings.value || []).some(setting => String(setting.key).startsWith('meeting_bot_')));
                const loadMeetingBotConfig = async () => {
                    try {
                        const response = await fetch('/api/meeting-bots/config', { headers: { Accept: 'application/json' } });
                        if (!response.ok) return;
                        const data = await response.json();
                        meetingBotProvider.value = data.provider || '';
                        meetingBotForecast.value = data.forecast || null;
                    } catch (error) { /* the panel says that no service is set up */ }
                };
                const testMeetingBotConnection = async () => {
                    meetingBotTesting.value = true;
                    meetingBotTestResult.value = null;
                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const headers = { 'Content-Type': 'application/json' };
                        if (csrfToken) headers['X-CSRFToken'] = csrfToken;
                        const response = await fetch('/admin/meeting-bots/test', { method: 'POST', headers, body: '{}' });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok || data.success === false) {
                            throw new Error(data.error || t('adminDashboard.meetingBot.testFailed'));
                        }
                        meetingBotTestResult.value = { ok: true, message: data.message || t('adminDashboard.meetingBot.testOk') };
                    } catch (error) {
                        meetingBotTestResult.value = { ok: false, message: error.message || t('adminDashboard.meetingBot.testFailed') };
                    } finally {
                        meetingBotTesting.value = false;
                    }
                };

                const loadSettings = async () => {
                    isLoadingSettings.value = true;
                    try {
                        loadUserDefaults();
                        loadLlmConfig();
                        const response = await fetch('/admin/settings');
                        if (response.status === 429) {
                            throw new Error('Rate limit exceeded. Please wait a moment and try again.');
                        }
                        if (!response.ok) throw new Error('Failed to load settings');

                        const data = await response.json();
                        // Sort so related settings are grouped together
                        const settingOrder = [
                            'transcript_length_limit',
                            'max_file_size_mb',
                            'max_audio_only_video_size_mb',
                            'enable_attachments',
                            'max_attachment_size_mb',
                            'max_attachments_per_recording',
                            'allowed_attachment_extensions',
                            'allow_public_attachments',
                            'default_storage_quota_mb',
                            'asr_timeout_seconds',
                            'asr_async_jobs',
                            'match_speakers_across_chunks',
                            'enable_live_text',
                            'live_text_as_transcript',
                            'transcript_corrections',
                            'local_speaker_embeddings',
                            'login_max_failed_attempts',
                            'login_lockout_minutes',
                            'admin_default_summary_prompt',
                            'recording_disclaimer',
                            'upload_disclaimer',
                            'custom_banner',
                            'disable_auto_summarization',
                            'disable_auto_translation',
                            'disable_browser_recording',
                            'replay_duplicate_uploads',
                            'enable_folders',
                            'show_whats_new',
                            'firefox_direct_pages',
                            'meeting_bot_default_name',
                            'meeting_bot_max_minutes',
                            'meeting_bot_max_concurrent',
                            'meeting_bot_image',
                            'meeting_bot_shared_recording',
                            'meeting_calendar_enabled',
                            'meeting_calendar_lead_seconds'
                        ];
                        data.sort((a, b) => {
                            const ai = settingOrder.indexOf(a.key);
                            const bi = settingOrder.indexOf(b.key);
                            // Unknown keys go to the end in original order
                            const aOrder = ai === -1 ? settingOrder.length : ai;
                            const bOrder = bi === -1 ? settingOrder.length : bi;
                            return aOrder - bOrder;
                        });
                        settings.value = data;
                    } catch (error) {
                        console.error('Error loading settings:', error);
                        // Show error notification
                    } finally {
                        isLoadingSettings.value = false;
                    }
                };

                // System Statistics: one read for a range of days, compared
                // with the range before it.
                const _t = (key, params) => i18nInstance ? i18nInstance.t(key, params) : key;
                let overviewRequest = 0;
                const loadOverview = async () => {
                    const request = ++overviewRequest;
                    overviewLoading.value = true;
                    try {
                        const response = await fetch(`/admin/stats/overview?days=${statsDays.value}`);
                        if (!response.ok) throw new Error('Failed to load statistics');
                        const data = await response.json();
                        if (request !== overviewRequest) return;
                        overview.value = data;
                        // The overview is also fetched on mount while another
                        // tab is visible; Chart.js is only needed once the
                        // Statistics tab itself is shown.
                        if (activeTab.value !== 'stats') return;
                        try {
                            await loadChartJs();
                        } catch (error) {
                            console.error('Error loading the chart library:', error);
                            return;
                        }
                        if (request !== overviewRequest || activeTab.value !== 'stats') return;
                        await nextTick();
                        if (request !== overviewRequest || activeTab.value !== 'stats') return;
                        renderStatsCharts();
                    } catch (error) {
                        if (request === overviewRequest) console.error('Error loading statistics:', error);
                    } finally {
                        if (request === overviewRequest) overviewLoading.value = false;
                    }
                };
                const setStatsDays = (days) => {
                    if (statsDays.value === days) return;
                    statsDays.value = days;
                    loadOverview();
                };
                const refreshStats = () => { loadStats(); loadOverview(); };

                const formatCompact = (n) => {
                    n = Number(n) || 0;
                    if (n < 1000) return n.toLocaleString(window.i18n?.getIntlLocale?.());
                    return new Intl.NumberFormat(window.i18n?.getIntlLocale?.(), { notation: 'compact', maximumFractionDigits: 1 }).format(n);
                };
                const formatCost = (v) => {
                    v = Number(v) || 0;
                    if (v === 0) return '$0';
                    return '$' + (v < 1 ? v.toFixed(v < 0.01 ? 4 : 3) : v.toFixed(2));
                };
                // A model that costs nothing and runs locally reads "Local", not $0.
                const formatModelCost = (m) => {
                    const local = overview.value && (m.kind === 'embedding' ? overview.value.usage.embeddings_local : overview.value.usage.models_local);
                    return m.cost === 0 && local ? _t('adminDashboard.tokenUsage.local') : formatCost(m.cost);
                };
                const formatSeconds = (s) => {
                    s = Math.round(Number(s) || 0);
                    if (s < 60) return _t('adminDashboard.statsPage.seconds', { count: s });
                    const m = Math.floor(s / 60), r = s % 60;
                    return r ? _t('adminDashboard.statsPage.minSec', { min: m, sec: r }) : _t('adminDashboard.statsPage.minutesShort', { count: m });
                };
                const formatMinutes = (min) => {
                    min = Math.round(Number(min) || 0);
                    if (min < 60) return _t('adminDashboard.statsPage.minutesShort', { count: min });
                    return _t('adminDashboard.statsPage.hoursMinutes', { h: Math.floor(min / 60), m: min % 60 });
                };
                // "2026-10-02" read as a calendar day, not as UTC midnight.
                const formatDay = (iso) => {
                    if (!iso) return '';
                    const [y, m, d] = String(iso).slice(0, 10).split('-').map(Number);
                    return new Date(y, m - 1, d).toLocaleDateString(window.i18n?.getIntlLocale?.(), { day: 'numeric', month: 'short', year: 'numeric' });
                };
                const _change = (cur, prev) => {
                    if (!prev) return cur ? _t('adminDashboard.statsPage.newInRange') : _t('adminDashboard.statsPage.noChange');
                    const pct = Math.round((cur - prev) / prev * 100);
                    if (pct === 0) return _t('adminDashboard.statsPage.noChange');
                    return _t('adminDashboard.statsPage.vsPrevious', {
                        pct: window.i18n?.formatPercent
                            ? window.i18n.formatPercent(pct, { signDisplay: 'exceptZero' })
                            : (pct > 0 ? '+' : '') + pct + '%',
                    });
                };
                const overviewCards = computed(() => {
                    const o = overview.value && overview.value.overview;
                    if (!o) return [];
                    const costLocal = o.ai_cost.current === 0 && overview.value.usage.models_local;
                    return [
                        { key: 'recordings', icon: 'fas fa-file-audio', label: _t('adminDashboard.statsPage.recordings'),
                          value: o.recordings.current.toLocaleString(window.i18n?.getIntlLocale?.()), note: _change(o.recordings.current, o.recordings.previous) },
                        { key: 'audio', icon: 'fas fa-microphone', label: _t('adminDashboard.statsPage.audioTranscribed'),
                          value: formatMinutes(o.audio_minutes.current), note: _change(o.audio_minutes.current, o.audio_minutes.previous) },
                        { key: 'requests', icon: 'fas fa-comments', label: _t('adminDashboard.statsPage.aiRequests'),
                          value: o.ai_requests.current.toLocaleString(window.i18n?.getIntlLocale?.()), note: _change(o.ai_requests.current, o.ai_requests.previous) },
                        { key: 'cost', icon: 'fas fa-dollar-sign', label: _t('adminDashboard.statsPage.aiCost'),
                          value: costLocal ? _t('adminDashboard.tokenUsage.local') : formatCost(o.ai_cost.current),
                          note: costLocal ? '' : _change(o.ai_cost.current, o.ai_cost.previous) },
                        { key: 'users', icon: 'fas fa-users', label: _t('adminDashboard.statsPage.activeUsers'),
                          value: o.active_users.current.toLocaleString(window.i18n?.getIntlLocale?.()), note: _t('adminDashboard.statsPage.ofTotal', { total: o.active_users.total }) },
                        { key: 'storage', icon: 'fas fa-database', label: _t('adminDashboard.totalStorage'),
                          value: formatFileSize(o.storage), note: _t('adminDashboard.statsPage.allRecordings', { count: stats.value.total_recordings || 0 }) },
                    ];
                });
                const STATUS_COLORS = { completed: '#16a34a', transcribing: '#d97706', summarizing: '#ca8a04', pending: '#6366f1',
                                        failed: '#dc2626', audioRemoved: '#94a3b8', archived: '#64748b' };
                const statusRows = computed(() => [
                    { key: 'completed', label: _t('adminDashboard.completedRecordings'), value: stats.value.completed_recordings },
                    { key: 'transcribing', label: _t('adminDashboard.transcribingRecordings'), value: stats.value.transcribing_recordings },
                    { key: 'summarizing', label: _t('adminDashboard.summarizingRecordings'), value: stats.value.summarizing_recordings },
                    { key: 'pending', label: _t('adminDashboard.pendingRecordings'), value: stats.value.pending_recordings },
                    { key: 'failed', label: _t('adminDashboard.failedRecordings'), value: stats.value.failed_recordings },
                    { key: 'audioRemoved', label: _t('adminDashboard.audioRemovedRecordings'), value: stats.value.audio_removed_recordings },
                    { key: 'archived', label: _t('adminDashboard.archivedRecordings'), value: stats.value.archived_recordings },
                ].map(r => ({ ...r, color: STATUS_COLORS[r.key] })));

                const userColumns = computed(() => [
                    { key: 'username', label: _t('adminDashboard.statsPage.user') },
                    { key: 'recordings', label: _t('adminDashboard.statsPage.recordings'), align: 'right' },
                    { key: 'storage', label: _t('adminDashboard.statsPage.storage'), align: 'right' },
                    { key: 'last_recording_at', label: _t('adminDashboard.statsPage.lastRecording') },
                    { key: 'tokens_month', label: _t('adminDashboard.statsPage.tokensMonth'), align: 'right' },
                    { key: 'minutes_month', label: _t('adminDashboard.statsPage.minutesMonth'), align: 'right' },
                    { key: 'cost_month', label: _t('adminDashboard.statsPage.costMonth'), align: 'right' },
                ]);
                const sortUsersBy = (key) => {
                    statsSort.value = statsSort.value.key === key
                        ? { key, dir: -statsSort.value.dir }
                        : { key, dir: key === 'username' ? 1 : -1 };
                };
                const sortedStatsUsers = computed(() => {
                    const rows = overview.value ? [...overview.value.users] : [];
                    const { key, dir } = statsSort.value;
                    return rows.sort((a, b) => {
                        const x = a[key], y = b[key];
                        if (x == null && y == null) return 0;
                        if (x == null) return 1;
                        if (y == null) return -1;
                        return (typeof x === 'string' ? x.localeCompare(y) : x - y) * dir;
                    });
                });
                // Storage used against a quota in MB, as a percentage (#413).
                // The quota of a user in bytes. The page asks for it here, so the
                // template has no long number that iPhone Safari could turn into
                // a telephone link (#840).
                const quotaBytes = (u) => (u && u.storage_quota_mb ? u.storage_quota_mb * 1048576 : 0);
                const storagePct = (u) => u && u.storage_quota_mb
                    ? Math.round((u.storage_used || 0) / quotaBytes(u) * 1000) / 10 : 0;
                // The colour of a budget or storage meter from the level the
                // server sends with it (src/services/budget.py): 'warning',
                // 'exceeded' or null. No percentage is compared here.
                const levelTextClass = (level) => level === 'exceeded' ? 'text-[var(--text-danger-strong)]'
                    : (level === 'warning' ? 'text-[var(--text-warn-strong)]' : '');
                const budgetBarClass = (level) => level === 'exceeded' ? 'bg-[var(--text-danger-strong)]'
                    : (level === 'warning' ? 'bg-[var(--text-warn-strong)]' : 'bg-[var(--text-success-strong)]');

                // Charts live outside Vue's reactivity; Chart.js mutates them.
                const statsCharts = {};
                const OP_COLORS = ['79, 70, 229', '22, 163, 74', '217, 119, 6', '219, 39, 119', '8, 145, 178',
                                   '147, 51, 234', '220, 38, 38', '101, 163, 13', '100, 116, 139'];
                const _bar = (canvasId, labels, datasets, { stacked = false, legend = false, yTicks } = {}) => {
                    const ctx = document.getElementById(canvasId);
                    if (!ctx || !window.Chart) return;
                    if (statsCharts[canvasId]) statsCharts[canvasId].destroy();
                    const isDark = document.documentElement.classList.contains('dark');
                    const textColor = isDark ? '#9ca3af' : '#6b7280';
                    const gridColor = isDark ? '#374151' : '#e5e7eb';
                    statsCharts[canvasId] = new window.Chart(ctx, {
                        type: 'bar',
                        data: {
                            labels,
                            datasets: datasets.map(d => ({ ...d, backgroundColor: `rgba(${d.rgb}, 0.75)`,
                                                          borderColor: `rgba(${d.rgb}, 1)`, borderWidth: 1 }))
                        },
                        options: {
                            responsive: true,
                            maintainAspectRatio: false,
                            locale: window.i18n?.getIntlLocale?.(),
                            plugins: {
                                legend: { display: legend, position: 'bottom', labels: { color: textColor, boxWidth: 10, boxHeight: 10 } },
                                tooltip: { mode: 'index', intersect: false,
                                           filter: (item) => !stacked || item.raw > 0,
                                           callbacks: yTicks ? { label: (c) => `${c.dataset.label}: ${yTicks(c.raw)}` } : {} }
                            },
                            scales: {
                                x: { stacked, ticks: { color: textColor, maxRotation: 0, autoSkip: true, maxTicksLimit: 8 }, grid: { display: false } },
                                y: { stacked, beginAtZero: true, grid: { color: gridColor },
                                     ticks: { color: textColor, precision: yTicks ? undefined : 0, callback: yTicks || ((v) => formatCompact(v)) } }
                            }
                        }
                    });
                };
                const _dayLabel = (iso) => {
                    const [y, m, d] = String(iso).split('-').map(Number);
                    return new Date(y, m - 1, d).toLocaleDateString(window.i18n?.getIntlLocale?.(), { month: 'short', day: 'numeric' });
                };
                const renderStatsCharts = () => {
                    const o = overview.value;
                    if (!o) return;
                    const recDays = o.activity.daily;
                    const sources = [['upload', '79, 70, 229'], ['recording', '22, 163, 74'], ['merge', '217, 119, 6'], ['other', '100, 116, 139']];
                    _bar('statsRecordingsChart', recDays.map(d => _dayLabel(d.date)),
                         sources.filter(([k]) => recDays.some(d => d[k] > 0) || k === 'upload')
                                .map(([k, rgb]) => ({ label: _t('adminDashboard.statsPage.source.' + k), data: recDays.map(d => d[k]), rgb })),
                         { stacked: true, legend: true });

                    const useDays = o.usage.daily;
                    const labels = useDays.map(d => _dayLabel(d.date));
                    _bar('statsOperationsChart', labels,
                         o.usage.operations.map((op, i) => ({
                             label: op.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()),
                             data: useDays.map(d => d.operations[op] || 0),
                             rgb: OP_COLORS[i % OP_COLORS.length] })),
                         { stacked: true, legend: true });
                    _bar('statsMinutesChart', labels,
                         [{ label: _t('adminDashboard.statsPage.minutes'), data: useDays.map(d => d.minutes), rgb: '8, 145, 178' }]);
                    _bar('statsEmbeddingChart', labels,
                         [{ label: _t('adminDashboard.statsPage.embeddingTokens'), data: useDays.map(d => d.embedding_tokens), rgb: '22, 163, 74' }]);

                    const months = o.usage.monthly;
                    const monthLabels = months.map((m, i) => {
                        const name = new Date(m.year, m.month - 1, 1).toLocaleDateString(window.i18n?.getIntlLocale?.(), { month: 'short' });
                        return i === 0 || m.month === 1 ? `${name} ${m.year}` : name;
                    });
                    _bar('statsMonthlyCostChart', monthLabels, [
                        { label: _t('adminDashboard.statsPage.kind.llm'), data: months.map(m => m.llm_cost), rgb: '79, 70, 229' },
                        { label: _t('adminDashboard.statsPage.kind.embedding'), data: months.map(m => m.embedding_cost), rgb: '22, 163, 74' },
                        { label: _t('adminDashboard.statsPage.kind.transcription'), data: months.map(m => m.transcription_cost), rgb: '8, 145, 178' },
                    ], { stacked: true, legend: true, yTicks: (v) => formatCost(v) });
                };

                const showEditSettingModal = ref(false);
                const editingSetting = ref(null);
                const settingNewValue = ref('');
                // IANA zones for the default_timezone picker (#412)
                const timezoneOptions = (() => {
                    let zones = [];
                    try { zones = Intl.supportedValuesOf('timeZone'); } catch (e) { /* older browser */ }
                    return zones.includes('UTC') ? zones : ['UTC', ...zones];
                })();
                const settingUseNoLimit = ref(false);
                const settingTimeoutMinutes = ref(30);
                const settingTimeoutSeconds = ref(0);
                const settingError = ref('');
                
                const editSetting = (setting) => {
                    editingSetting.value = { ...setting };
                    settingError.value = '';
                    
                    // Initialize form values based on setting type and key
                    if (setting.key === 'transcript_length_limit') {
                        if (setting.value === '-1') {
                            settingUseNoLimit.value = true;
                            settingNewValue.value = 30000; // Default if unchecked
                        } else {
                            settingUseNoLimit.value = false;
                            settingNewValue.value = parseInt(setting.value) || 30000;
                        }
                    } else if (setting.key === 'asr_timeout_seconds') {
                        const totalSeconds = parseInt(setting.value) || 1800;
                        settingTimeoutMinutes.value = Math.floor(totalSeconds / 60);
                        settingTimeoutSeconds.value = totalSeconds % 60;
                    } else if (setting.setting_type === 'boolean') {
                        settingNewValue.value = setting.value || 'false';
                    } else {
                        settingNewValue.value = setting.value || '';
                    }
                    
                    showEditSettingModal.value = true;
                };
                
                const saveSettingValue = async () => {
                    settingError.value = '';
                    
                    let finalValue;
                    
                    // Validate and prepare the value based on setting type
                    if (editingSetting.value.key === 'transcript_length_limit') {
                        if (settingUseNoLimit.value) {
                            finalValue = '-1';
                        } else {
                            const num = parseInt(settingNewValue.value);
                            if (isNaN(num) || num < 1000) {
                                settingError.value = t('adminDashboard.errors.minCharacters');
                                return;
                            }
                            finalValue = num.toString();
                        }
                    } else if (['max_attachment_size_mb', 'max_attachments_per_recording'].includes(editingSetting.value.key)) {
                        const mb = Number(settingNewValue.value);
                        if (!Number.isSafeInteger(mb) || mb < 1) {
                            settingError.value = t('server.apiError.positive_integer_required');
                            return;
                        }
                        finalValue = String(mb);
                    } else if (editingSetting.value.key === 'max_file_size_mb') {
                        const num = parseInt(settingNewValue.value);
                        if (isNaN(num) || num < 1 || num > 10000) {
                            settingError.value = t('adminDashboard.errors.invalidFileSize');
                            return;
                        }
                        finalValue = num.toString();
                    } else if (editingSetting.value.key === 'asr_timeout_seconds') {
                        const totalSeconds = (settingTimeoutMinutes.value * 60) + settingTimeoutSeconds.value;
                        if (totalSeconds < 60) {
                            settingError.value = t('adminDashboard.errors.minTimeout');
                            return;
                        }
                        if (totalSeconds > 36000) {
                            settingError.value = t('adminDashboard.errors.maxTimeout');
                            return;
                        }
                        finalValue = totalSeconds.toString();
                    } else if (editingSetting.value.setting_type === 'integer') {
                        const num = parseInt(settingNewValue.value);
                        if (isNaN(num)) {
                            settingError.value = t('adminDashboard.errors.invalidInteger');
                            return;
                        }
                        finalValue = num.toString();
                    } else if (editingSetting.value.setting_type === 'float') {
                        const num = parseFloat(settingNewValue.value);
                        if (isNaN(num)) {
                            settingError.value = t('adminDashboard.errors.invalidNumber');
                            return;
                        }
                        finalValue = num.toString();
                    } else {
                        finalValue = settingNewValue.value;
                    }
                    
                    // Save the setting
                    await updateSetting(
                        editingSetting.value.key,
                        finalValue,
                        editingSetting.value.description,
                        editingSetting.value.setting_type
                    );
                    
                    showEditSettingModal.value = false;
                };
                
                const useEnvSettingValue = async () => {
                    settingError.value = '';
                    await updateSetting(
                        editingSetting.value.key,
                        null,
                        editingSetting.value.description,
                        editingSetting.value.setting_type
                    );
                    showEditSettingModal.value = false;
                };

                const updateSetting = async (key, value, description, settingType) => {
                    try {
                        // Get CSRF token
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        
                        const headers = {
                            'Content-Type': 'application/json'
                        };
                        
                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }
                        
                        const response = await fetch('/admin/settings', {
                            method: 'POST',
                            headers: headers,
                            body: JSON.stringify({
                                key: key,
                                value: value,
                                description: description,
                                setting_type: settingType
                            })
                        });
                        
                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || t('adminDashboard.updateSettingFailed'));
                        }
                        
                        // Reload settings
                        await loadSettings();
                        // The line under local_speaker_embeddings follows its switch.
                        loadVoiceEmbedding();
                        
                    } catch (error) {
                        console.error('Error updating setting:', error);
                        alertDialog(error.message);
                    }
                };
                
                // Backend INSTANT timestamps are naive UTC (see modules/utils/server-instant.js).
                const parseInstant = parseServerInstant;
                const formatDate = (dateString) => {
                    if (!dateString) return t('adminDashboard.never');
                    const date = parseInstant(dateString);
                    // Guard against unparseable input so we never render the
                    // literal "Invalid Date Invalid Date".
                    if (isNaN(date.getTime())) return t('adminDashboard.never');
                    return date.toLocaleDateString(window.i18n?.getIntlLocale?.()) + ' ' + date.toLocaleTimeString(window.i18n?.getIntlLocale?.());
                };
                // Elapsed time for the "Last active" cell ("3 hours ago"). The
                // full date and time stay available in the cell's title. Templates
                // cannot reach window.i18n (Vue resolves names against the
                // component), so the i18n call is exposed through setup.
                const formatRelativeTime = (dateString) => i18nInstance.formatRelativeTime(dateString);
                
                // Settings that hold the mode of a named permission (#576)
                const permissionModes = ['admins', 'selected', 'everyone'];
                const permissionModeKeys = {
                    admins: 'adminDashboard.permissionModeAdmins',
                    selected: 'adminDashboard.permissionModeSelected',
                    everyone: 'adminDashboard.permissionModeEveryone'
                };
                const isPermissionModeSetting = (key) => key === 'permission_create_groups';
                const permissionModeLabel = (mode) => permissionModeKeys[mode] ? t(permissionModeKeys[mode]) : (mode || '');

                // Levels of user_search_scope: who users can find when sharing
                const userSearchScopes = ['everyone', 'groups', 'exact'];
                const userSearchScopeKeys = {
                    everyone: 'adminDashboard.userSearchScopeEveryone',
                    groups: 'adminDashboard.userSearchScopeGroups',
                    exact: 'adminDashboard.userSearchScopeExact'
                };
                const userSearchScopeLabel = (scope) => userSearchScopeKeys[scope] ? t(userSearchScopeKeys[scope]) : (scope || '');

                // Modes of sign_out_everywhere: whether a sign-out ends every browser session
                const signOutModes = ['default_off', 'default_on', 'always'];
                const signOutModeKeys = {
                    default_off: 'adminDashboard.signOutEverywhereDefaultOff',
                    default_on: 'adminDashboard.signOutEverywhereDefaultOn',
                    always: 'adminDashboard.signOutEverywhereAlways'
                };
                const signOutModeLabel = (mode) => signOutModeKeys[mode] ? t(signOutModeKeys[mode]) : (mode || '');

                const getSettingDescription = (setting) => {
                    // Map setting keys to translation keys
                    const descriptionKeys = {
                        'transcript_length_limit': 'adminDashboard.settings.transcriptLengthLimitDesc',
                        'max_file_size_mb': 'adminDashboard.settings.maxFileSizeDesc',
                        'enable_attachments': 'adminDashboard.settings.enableAttachmentsDesc',
                        'max_attachment_size_mb': 'adminDashboard.settings.maxAttachmentSizeDesc',
                        'max_attachments_per_recording': 'adminDashboard.settings.maxAttachmentsPerRecordingDesc',
                        'allowed_attachment_extensions': 'adminDashboard.settings.allowedAttachmentExtensionsDesc',
                        'allow_public_attachments': 'adminDashboard.settings.allowPublicAttachmentsDesc',
                        'max_audio_only_video_size_mb': 'adminDashboard.settings.maxAudioOnlyVideoSizeDesc',
                        'asr_timeout_seconds': 'adminDashboard.settings.asrTimeoutDesc',
                        'job_failed_retention_hours': 'adminDashboard.settings.jobFailedRetentionHoursDesc',
                        'login_max_failed_attempts': 'adminDashboard.settings.loginMaxFailedAttemptsDesc',
                        'login_lockout_minutes': 'adminDashboard.settings.loginLockoutMinutesDesc',
                        'admin_default_summary_prompt': 'adminDashboard.settings.defaultSummaryPromptDesc',
                        'recording_disclaimer': 'adminDashboard.settings.recordingDisclaimerDesc',
                        'upload_disclaimer': 'adminDashboard.settings.uploadDisclaimerDesc',
                        'custom_banner': 'adminDashboard.settings.customBannerDesc',
                        'disable_auto_translation': 'adminDashboard.settings.disableAutoTranslationDesc',
                        'disable_browser_recording': 'adminDashboard.settings.disableBrowserRecordingDesc',
                        'replay_duplicate_uploads': 'adminDashboard.settings.replayDuplicateUploadsDesc',
                        'sso_api_tokens_enabled': 'adminDashboard.settings.ssoApiTokensEnabledDesc',
                        'sso_api_allowed_clients': 'adminDashboard.settings.ssoApiAllowedClientsDesc',
                        'sso_api_exchange_clients': 'adminDashboard.settings.ssoApiExchangeClientsDesc',
                        'sso_api_scopes': 'adminDashboard.settings.ssoApiScopesDesc',
                        'sso_api_client_names': 'adminDashboard.settings.ssoApiClientNamesDesc',
                        'sso_api_client_scopes': 'adminDashboard.settings.ssoApiClientScopesDesc',
                        'sso_api_subject_claim': 'adminDashboard.settings.ssoApiSubjectClaimDesc',
                        'permission_create_groups': 'adminDashboard.settings.permissionCreateGroupsDesc',
                        'user_search_scope': 'adminDashboard.settings.userSearchScopeDesc',
                        'sign_out_everywhere': 'adminDashboard.settings.signOutEverywhereDesc',
                        'meeting_bot_max_minutes': 'adminDashboard.settings.meetingBotMaxMinutesDesc',
                        'meeting_bot_max_concurrent': 'adminDashboard.settings.meetingBotMaxConcurrentDesc',
                        'meeting_bot_default_name': 'adminDashboard.settings.meetingBotDefaultNameDesc',
                        'meeting_bot_image': 'adminDashboard.settings.meetingBotImageDesc',
                        'meeting_bot_shared_recording': 'adminDashboard.settings.meetingBotSharedRecordingDesc',
                        'firefox_direct_pages': 'adminDashboard.settings.firefoxDirectPagesDesc',
                        'meeting_calendar_enabled': 'adminDashboard.settings.meetingCalendarEnabledDesc',
                        'meeting_calendar_lead_seconds': 'adminDashboard.settings.meetingCalendarLeadSecondsDesc',
                        'enable_voice_identify': 'adminDashboard.settings.enableVoiceIdentifyDesc',
                        'enable_live_text': 'adminDashboard.settings.liveTextDesc',
                        'live_text_as_transcript': 'adminDashboard.settings.liveTextAsTranscriptDesc',
                        'match_speakers_across_chunks': 'adminDashboard.settings.matchSpeakersAcrossChunksDesc',
                        'transcript_corrections': 'adminDashboard.settings.transcriptCorrectionsDesc',
                        'local_speaker_embeddings': 'adminDashboard.settings.localSpeakerEmbeddingsDesc'
                    };
                    
                    const key = descriptionKeys[setting.key];
                    return key ? t(key) : setting.description || t('adminDashboard.noDescriptionAvailable');
                };
                
                const addUser = async () => {
                    if (newUser.value.password !== newUser.value.confirmPassword) {
                        alertDialog(t('adminDashboard.passwordsDoNotMatch'));
                        return;
                    }
                    
                    try {
                        // Get CSRF token
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        
                        const headers = {
                            'Content-Type': 'application/json'
                        };
                        
                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }
                        
                        const response = await fetch('/admin/users', {
                            method: 'POST',
                            headers: headers,
                            body: JSON.stringify({
                                username: newUser.value.username,
                                email: newUser.value.email,
                                password: newUser.value.password,
                                is_admin: newUser.value.isAdmin,
                                monthly_token_budget: newUser.value.monthlyTokenBudget || null,
                                monthly_transcription_budget: newUser.value.monthlyTranscriptionBudgetMinutes ? Math.round(newUser.value.monthlyTranscriptionBudgetMinutes * 60) : null,
                                // Left empty, the server applies the default for new accounts.
                                ...(newUser.value.storageQuotaMb ? { storage_quota_mb: newUser.value.storageQuotaMb } : {})
                            })
                        });
                        
                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || t('adminDashboard.addUserFailed'));
                        }
                        
                        // Reset form and close modal
                        newUser.value = {
                            username: '',
                            email: '',
                            password: '',
                            confirmPassword: '',
                            isAdmin: false,
                            monthlyTokenBudget: null,
                            monthlyTranscriptionBudgetMinutes: null,
                            storageQuotaMb: null
                        };
                        showAddUserModal.value = false;
                        
                        // Reload users
                        await loadUsers();
                        await loadStats();
                        
                    } catch (error) {
                        console.error('Error adding user:', error);
                        alertDialog(error.message);
                    }
                };
                
                const editUser = (user) => {
                    editingUser.value = { ...user, password: '' };
                    showEditUserModal.value = true;
                };
                
                const updateUser = async () => {
                    try {
                        // Convert transcription budget from minutes to seconds
                        const transcriptionBudgetSeconds = editingUser.value.monthly_transcription_budget_minutes
                            ? Math.round(editingUser.value.monthly_transcription_budget_minutes * 60)
                            : null;

                        const payload = {
                            username: editingUser.value.username,
                            email: editingUser.value.email,
                            is_admin: editingUser.value.is_admin,
                            create_groups_granted: !!editingUser.value.create_groups_granted,
                            monthly_token_budget: editingUser.value.monthly_token_budget || null,
                            monthly_transcription_budget: transcriptionBudgetSeconds,
                            storage_quota_mb: editingUser.value.storage_quota_mb || null
                        };

                        // The meeting bot permission, where the toggle is offered
                        if (meetingBotProvider.value || 'can_use_meeting_bot' in editingUser.value) {
                            payload.can_use_meeting_bot = !!editingUser.value.can_use_meeting_bot;
                        }
                        // The voice identification permission (#705)
                        payload.can_use_voice_identify = !!editingUser.value.can_use_voice_identify;

                        // Only include password if it was changed
                        if (editingUser.value.password) {
                            payload.password = editingUser.value.password;
                        }
                        
                        // Get CSRF token
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        
                        const headers = {
                            'Content-Type': 'application/json'
                        };
                        
                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }
                        
                        const response = await fetch(`/admin/users/${editingUser.value.id}`, {
                            method: 'PUT',
                            headers: headers,
                            body: JSON.stringify(payload)
                        });
                        
                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || t('adminDashboard.updateUserFailed'));
                        }
                        
                        // Close modal and reload users
                        showEditUserModal.value = false;
                        await loadUsers();
                        
                    } catch (error) {
                        console.error('Error updating user:', error);
                        alertDialog(error.message);
                    }
                };
                
                // Ends the login lock without saving the rest of the form (#529)
                const unlockUserLogin = async () => {
                    const user = editingUser.value;
                    if (!user) return;
                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const headers = { 'Content-Type': 'application/json' };
                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }
                        const response = await fetch(`/admin/users/${user.id}`, {
                            method: 'PUT',
                            headers: headers,
                            body: JSON.stringify({ unlock_login: true })
                        });
                        if (!response.ok) {
                            const errorData = await response.json().catch(() => ({}));
                            throw new Error(errorData.error || t('adminDashboard.updateUserFailed'));
                        }
                        user.login_locked = false;
                        const row = users.value.find(u => u.id === user.id);
                        if (row) row.login_locked = false;
                    } catch (error) {
                        console.error('Error unlocking user login:', error);
                        alertDialog(error.message);
                    }
                };

                const confirmDeleteUser = (user) => {
                    userToDelete.value = user;
                    showDeleteUserModal.value = true;
                };
                
                const deleteUser = async () => {
                    try {
                        // Get CSRF token
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        
                        const headers = {};
                        
                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }
                        
                        const response = await fetch(`/admin/users/${userToDelete.value.id}`, {
                            method: 'DELETE',
                            headers: headers
                        });
                        
                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || t('adminDashboard.deleteUserFailed'));
                        }
                        
                        // Close modal and reload users
                        showDeleteUserModal.value = false;
                        await loadUsers();
                        await loadStats();
                        
                    } catch (error) {
                        console.error('Error deleting user:', error);
                        alertDialog(error.message);
                    }
                };
                
                const toggleAdminStatus = async (user) => {
                    try {
                        // Get CSRF token
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');

                        const headers = {};

                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }

                        const response = await fetch(`/admin/users/${user.id}/toggle-admin`, {
                            method: 'POST',
                            headers: headers
                        });

                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || t('adminDashboard.toggleAdminFailed'));
                        }

                        // Reload users
                        await loadUsers();

                    } catch (error) {
                        console.error('Error toggling admin status:', error);
                        alertDialog(error.message);
                    }
                };

                const togglePublicSharingPermission = async (user) => {
                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const headers = { 'Content-Type': 'application/json' };

                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }

                        const response = await fetch(`/admin/users/${user.id}`, {
                            method: 'PUT',
                            headers: headers,
                            body: JSON.stringify({
                                can_share_publicly: !user.can_share_publicly
                            })
                        });

                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || t('adminDashboard.togglePublicSharingFailed'));
                        }

                        // Reload users
                        await loadUsers();

                    } catch (error) {
                        console.error('Error toggling public sharing permission:', error);
                        alertDialog(error.message);
                    }
                };

                const approveUser = async (user) => {
                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const headers = { 'Content-Type': 'application/json' };

                        if (csrfToken) {
                            headers['X-CSRFToken'] = csrfToken;
                        }

                        const response = await fetch(`/admin/users/${user.id}`, {
                            method: 'PUT',
                            headers: headers,
                            body: JSON.stringify({
                                approved: true
                            })
                        });

                        if (!response.ok) {
                            const errorData = await response.json();
                            throw new Error(errorData.error || 'Failed to approve user');
                        }

                        // Reload users
                        await loadUsers();

                    } catch (error) {
                        console.error('Error approving user:', error);
                        alertDialog(error.message);
                    }
                };

                // Group Management Functions
                const loadGroups = async () => {
                    try {
                        const response = await fetch('/api/admin/groups');
                        if (!response.ok) throw new Error('Failed to load groups');
                        const data = await response.json();
                        groups.value = data.groups || [];
                    } catch (error) {
                        console.error('Error loading teams:', error);
                    }
                };

                const openCreateTeamModal = () => {
                    editingTeam.value = null;
                    teamForm.value = { name: '', description: '', members_create_groups_granted: false };
                    teamError.value = '';
                    showTeamModal.value = true;
                };

                const openEditTeamModal = (group) => {
                    editingTeam.value = group;
                    teamForm.value = { name: group.name, description: group.description || '',
                                       members_create_groups_granted: !!group.members_create_groups_granted };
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
                    newMemberUserId.value = '';
                    newMemberRole.value = 'member';
                    teamMemberError.value = '';
                    showManageTeamModal.value = true;
                    await loadTeamMembers(group.id);
                };

                const closeManageTeamModal = () => {
                    showManageTeamModal.value = false;
                    currentTeam.value = null;
                    teamMembers.value = [];
                    newMemberUserId.value = '';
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
                    if (!newMemberUserId.value) return;

                    teamMemberError.value = '';
                    try {
                        const csrfToken = document.querySelector('meta[name=csrf-token]')?.getAttribute('content');
                        const headers = { 'Content-Type': 'application/json' };
                        if (csrfToken) headers['X-CSRFToken'] = csrfToken;

                        const response = await fetch(`/api/admin/groups/${currentTeam.value.id}/members`, {
                            method: 'POST',
                            headers,
                            body: JSON.stringify({
                                user_id: parseInt(newMemberUserId.value),
                                role: newMemberRole.value
                            })
                        });

                        if (!response.ok) {
                            const error = await response.json();
                            throw new Error(error.error || t('groups.addMemberFailed'));
                        }

                        newMemberUserId.value = '';
                        selectedMemberUser.value = null;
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

                // Localized number and units (#481)
                // Without i18n.js (not loaded yet) the page still shows a size.
                const formatFileSize = (bytes) => (window.i18n?.formatFileSize ? window.i18n.formatFileSize(bytes) : `${Number(bytes) || 0} bytes`);
                const formatPercent = (pct, options) => (window.i18n?.formatPercent ? window.i18n.formatPercent(pct, options) : `${Math.round((Number(pct) || 0) * 10) / 10}%`);
                const formatNumber = (n, options) => (window.i18n?.formatNumber ? window.i18n.formatNumber(n, options) : String(n));
                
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
                
                // Initialize dark mode
                const initializeDarkMode = () => {
                    const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
                    const savedMode = localStorage.getItem('darkMode');

                    if (savedMode === 'true' || (savedMode === null && prefersDark)) {
                        isDarkMode.value = true;
                        document.documentElement.classList.add('dark');
                    } else {
                        isDarkMode.value = false;
                        document.documentElement.classList.remove('dark');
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

                // Inquire Mode methods
                // Default Prompts methods
                const loadDefaultPrompt = async () => {
                    try {
                        // Use already loaded settings if available, otherwise load them
                        let settingsData = settings.value;
                        
                        if (!settingsData || settingsData.length === 0) {
                            const response = await fetch('/admin/settings');
                            if (response.status === 429) {
                                throw new Error('Rate limit exceeded. Please wait a moment and try again.');
                            }
                            if (!response.ok) throw new Error('Failed to load settings');
                            settingsData = await response.json();
                            settings.value = settingsData;
                        }
                        
                        const promptSetting = settingsData.find(s => s.key === 'admin_default_summary_prompt');
                        if (promptSetting) {
                            defaultSummaryPrompt.value = promptSetting.value || '';
                        }

                        // Default transcription hints share this tab.
                        const ipSetting = settingsData.find(s => s.key === 'admin_default_initial_prompt');
                        defaultInitialPrompt.value = ipSetting ? (ipSetting.value || '') : '';
                        const hwSetting = settingsData.find(s => s.key === 'admin_default_hotwords');
                        defaultHotwords.value = hwSetting ? (hwSetting.value || '') : '';
                        const cspSetting = settingsData.find(s => s.key === 'admin_default_contextual_speaker_prompt');
                        contextualSpeakerPrompt.value = cspSetting ? (cspSetting.value || '') : '';
                        const titleSetting = settingsData.find(s => s.key === 'admin_default_title_prompt');
                        defaultTitlePrompt.value = titleSetting ? (titleSetting.value || '') : '';
                        loadTemperatures();
                    } catch (error) {
                        console.error('Error loading default prompt:', error);
                        promptSaveMessage.value = t('adminDashboard.errors.failedToLoadPrompt');
                        promptSaveError.value = true;
                    }
                };

                const saveDefaultHints = async () => {
                    isSavingHints.value = true;
                    hintsSaveMessage.value = '';
                    hintsSaveError.value = false;

                    const csrf = document.querySelector('meta[name="csrf-token"]').content;
                    const putSetting = async (key, value, description) => {
                        const response = await fetch('/admin/settings', {
                            method: 'POST',
                            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
                            body: JSON.stringify({ key, value, description, setting_type: 'string' })
                        });
                        if (!response.ok) throw new Error('Failed to save ' + key);
                    };

                    try {
                        await putSetting(
                            'admin_default_initial_prompt',
                            defaultInitialPrompt.value,
                            'Global initial prompt injected into all transcription requests. Applied when users have not set their own initial prompt.'
                        );
                        await putSetting(
                            'admin_default_hotwords',
                            defaultHotwords.value,
                            'Global hotwords injected into all transcription requests. Comma-separated. Applied when users have not set their own hotwords.'
                        );

                        // Keep the cached settings list in sync so the hidden
                        // raw cards don't show stale values if revisited.
                        const sync = (key, value) => {
                            const row = (settings.value || []).find(s => s.key === key);
                            if (row) row.value = value;
                        };
                        sync('admin_default_initial_prompt', defaultInitialPrompt.value);
                        sync('admin_default_hotwords', defaultHotwords.value);

                        hintsSaveMessage.value = t('adminDashboard.promptSavedSuccessfully');
                        hintsSaveError.value = false;
                        setTimeout(() => { hintsSaveMessage.value = ''; }, 3000);
                    } catch (error) {
                        console.error('Error saving default hints:', error);
                        hintsSaveMessage.value = t('adminDashboard.errors.failedToSavePrompt');
                        hintsSaveError.value = true;
                    } finally {
                        isSavingHints.value = false;
                    }
                };
                
                const saveDefaultPrompt = async () => {
                    isSavingPrompt.value = true;
                    promptSaveMessage.value = '';
                    promptSaveError.value = false;
                    
                    try {
                        const response = await fetch('/admin/settings', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content
                            },
                            body: JSON.stringify({
                                key: 'admin_default_summary_prompt',
                                value: defaultSummaryPrompt.value,
                                description: 'Default summarization prompt used when users have not set their own prompt. This serves as the base prompt for all users.',
                                setting_type: 'string'
                            })
                        });
                        
                        if (!response.ok) throw new Error('Failed to save prompt');
                        
                        promptSaveMessage.value = t('adminDashboard.promptSavedSuccessfully');
                        promptSaveError.value = false;
                        
                        // Clear message after 3 seconds
                        setTimeout(() => {
                            promptSaveMessage.value = '';
                        }, 3000);
                    } catch (error) {
                        console.error('Error saving default prompt:', error);
                        promptSaveMessage.value = t('adminDashboard.errors.failedToSavePrompt');
                        promptSaveError.value = true;
                    } finally {
                        isSavingPrompt.value = false;
                    }
                };
                
                const resetDefaultPrompt = () => {
                    defaultSummaryPrompt.value = originalDefaultPrompt;
                    promptSaveMessage.value = t('adminDashboard.promptResetMessage');
                    promptSaveError.value = false;
                };

                // ---- Generation temperatures (#411) ----
                const temperatureKinds = ['summary', 'title', 'chat', 'event'];
                const temperatureStatus = ref({});
                const temperatureInputs = ref({ summary: '', title: '', chat: '', event: '' });
                const isSavingTemperatures = ref(false);
                const temperatureSaveMessage = ref('');
                const temperatureSaveError = ref(false);

                const applyTemperatureStatus = (status) => {
                    temperatureStatus.value = status || {};
                    const inputs = {};
                    temperatureKinds.forEach(kind => {
                        const st = temperatureStatus.value[kind];
                        inputs[kind] = st && st.source === 'admin' ? String(st.value) : '';
                    });
                    temperatureInputs.value = inputs;
                };

                const loadTemperatures = async () => {
                    try {
                        const response = await fetch('/admin/llm-temperatures');
                        if (!response.ok) return;
                        const data = await response.json();
                        applyTemperatureStatus(data.temperatures);
                    } catch (error) {
                        console.error('Error loading temperatures:', error);
                    }
                };

                const temperatureSourceText = (kind) => {
                    const st = temperatureStatus.value[kind];
                    if (!st) return '';
                    const key = 'adminDashboard.temperatures.source' + st.source.charAt(0).toUpperCase() + st.source.slice(1);
                    return t(key, { value: st.value, default: st.default });
                };

                const postTemperatures = async (values) => {
                    isSavingTemperatures.value = true;
                    temperatureSaveMessage.value = '';
                    temperatureSaveError.value = false;
                    try {
                        const response = await fetch('/admin/llm-temperatures', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content
                            },
                            body: JSON.stringify({ values })
                        });
                        const data = await response.json().catch(() => ({}));
                        if (!response.ok) throw new Error(data.error || 'save failed');
                        applyTemperatureStatus(data.temperatures);
                        temperatureSaveMessage.value = t('adminDashboard.temperatures.saved');
                        setTimeout(() => { temperatureSaveMessage.value = ''; }, 3000);
                    } catch (error) {
                        console.error('Error saving temperatures:', error);
                        temperatureSaveMessage.value = t('adminDashboard.temperatures.invalid');
                        temperatureSaveError.value = true;
                    } finally {
                        isSavingTemperatures.value = false;
                    }
                };

                const saveTemperatures = () => {
                    const values = {};
                    temperatureKinds.forEach(kind => {
                        const raw = temperatureInputs.value[kind];
                        values[kind] = raw === '' || raw === null || raw === undefined ? null : raw;
                    });
                    return postTemperatures(values);
                };

                const resetTemperature = (kind) => {
                    const values = {};
                    values[kind] = null;
                    return postTemperatures(values);
                };

                const saveDefaultTitlePrompt = async () => {
                    isSavingTitlePrompt.value = true;
                    titlePromptSaveMessage.value = '';
                    titlePromptSaveError.value = false;
                    try {
                        const response = await fetch('/admin/settings', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content
                            },
                            body: JSON.stringify({
                                key: 'admin_default_title_prompt',
                                value: defaultTitlePrompt.value,
                                description: 'Default instructions for AI-generated recording titles, used when no tag, folder or user title prompt is set.',
                                setting_type: 'string'
                            })
                        });
                        if (!response.ok) throw new Error('Failed to save prompt');
                        const row = (settings.value || []).find(s => s.key === 'admin_default_title_prompt');
                        if (row) row.value = defaultTitlePrompt.value;
                        titlePromptSaveMessage.value = t('adminDashboard.promptSavedSuccessfully');
                        titlePromptSaveError.value = false;
                        setTimeout(() => { titlePromptSaveMessage.value = ''; }, 3000);
                    } catch (error) {
                        console.error('Error saving default title prompt:', error);
                        titlePromptSaveMessage.value = t('adminDashboard.errors.failedToSavePrompt');
                        titlePromptSaveError.value = true;
                    } finally {
                        isSavingTitlePrompt.value = false;
                    }
                };

                const saveContextualSpeakerPrompt = async () => {
                    isSavingContextualPrompt.value = true;
                    contextualPromptSaveMessage.value = '';
                    contextualPromptSaveError.value = false;
                    try {
                        const response = await fetch('/admin/settings', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').content
                            },
                            body: JSON.stringify({
                                key: 'admin_default_contextual_speaker_prompt',
                                value: contextualSpeakerPrompt.value,
                                description: 'Guidance for contextual speaker labelling (used when a recording has no voice embeddings). Only the guidance is editable; the candidate list and JSON format are fixed in code. Leave blank to use the built-in default.',
                                setting_type: 'string'
                            })
                        });
                        if (!response.ok) throw new Error('Failed to save prompt');
                        // Keep the cached settings row in sync.
                        const row = (settings.value || []).find(s => s.key === 'admin_default_contextual_speaker_prompt');
                        if (row) row.value = contextualSpeakerPrompt.value;
                        contextualPromptSaveMessage.value = t('adminDashboard.promptSavedSuccessfully');
                        contextualPromptSaveError.value = false;
                        setTimeout(() => { contextualPromptSaveMessage.value = ''; }, 3000);
                    } catch (error) {
                        console.error('Error saving contextual speaker prompt:', error);
                        contextualPromptSaveMessage.value = t('adminDashboard.errors.failedToSavePrompt');
                        contextualPromptSaveError.value = true;
                    } finally {
                        isSavingContextualPrompt.value = false;
                    }
                };
                
                const loadInquireStatus = async () => {
                    try {
                        const response = await fetch('/admin/inquire/status');
                        if (!response.ok) throw new Error('Failed to load inquire status');
                        
                        const data = await response.json();
                        inquireStatus.value = data;
                    } catch (error) {
                        console.error('Error loading inquire status:', error);
                    }
                };
                
                const processAllRecordings = async () => {
                    if (isProcessingRecordings.value) return;
                    
                    isProcessingRecordings.value = true;
                    processingResult.value = null;
                    
                    try {
                        const response = await fetch('/admin/inquire/process-recordings', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').getAttribute('content')
                            },
                            body: JSON.stringify({})
                        });
                        
                        if (!response.ok) throw new Error('Failed to process recordings');
                        
                        const data = await response.json();
                        processingResult.value = data;
                        
                        // Reload status after processing
                        await loadInquireStatus();
                    } catch (error) {
                        console.error('Error processing recordings:', error);
                        processingResult.value = {
                            success: false,
                            message: t('adminDashboard.processRecordingsFailed')
                        };
                    } finally {
                        isProcessingRecordings.value = false;
                    }
                };
                
                const reembedAllRecordings = async () => {
                    if (isProcessingRecordings.value) return;
                    if (!(await confirmDialog({ message: t('adminDashboard.reembedConfirm'), confirmLabel: t('common.continue'), danger: false }))) {
                        return;
                    }
                    isProcessingRecordings.value = true;
                    processingResult.value = null;
                    try {
                        const response = await fetch('/admin/inquire/process-recordings', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').getAttribute('content')
                            },
                            body: JSON.stringify({ force: true })
                        });
                        if (!response.ok) throw new Error('Failed to re-embed recordings');
                        const data = await response.json();
                        processingResult.value = data;
                        await loadInquireStatus();
                    } catch (error) {
                        console.error('Error re-embedding:', error);
                        processingResult.value = { success: false, message: t('adminDashboard.reembedFailed') };
                    } finally {
                        isProcessingRecordings.value = false;
                    }
                };

                const processBatchRecordings = async (batchSize) => {
                    if (isProcessingRecordings.value) return;
                    
                    isProcessingRecordings.value = true;
                    processingResult.value = null;
                    
                    try {
                        const response = await fetch('/admin/inquire/process-recordings', {
                            method: 'POST',
                            headers: {
                                'Content-Type': 'application/json',
                                'X-CSRFToken': document.querySelector('meta[name="csrf-token"]').getAttribute('content')
                            },
                            body: JSON.stringify({ max_recordings: batchSize })
                        });
                        
                        if (!response.ok) throw new Error('Failed to process recordings');
                        
                        const data = await response.json();
                        processingResult.value = data;
                        
                        // Reload status after processing
                        await loadInquireStatus();
                    } catch (error) {
                        console.error('Error processing recordings:', error);
                        processingResult.value = {
                            success: false,
                            message: t('adminDashboard.processRecordingsFailed')
                        };
                    } finally {
                        isProcessingRecordings.value = false;
                    }
                };
                
                const getProcessingProgress = () => {
                    const total = (inquireStatus.value.processed_for_inquire || 0) + (inquireStatus.value.need_processing || 0);
                    if (total === 0) return 100;
                    return Math.round((inquireStatus.value.processed_for_inquire / total) * 100);
                };

                // Built outside the template so the inline ${...} interpolation
                // does not have to contain a JS object literal. Vue's custom
                // ${...} delimiter does not track nested braces, so embedding
                // `{ count: ... }` inside the interpolation breaks compilation.
                const recordingsNeedProcessingMessage = computed(() =>
                    t('adminDashboard.recordingsNeedProcessing', {
                        count: inquireStatus.value.need_processing || 0,
                    })
                );
                
                // Lifecycle hooks - MUST be registered before any await statements
                onMounted(async () => {
                    // Only load admin-specific data if user is full admin
                    if (!isTeamAdminOnly.value) {
                        loadUsers();
                        loadStats();
                        loadVoiceEmbedding();
                        loadOverview();

                        // Load settings first, then default prompt can use that data
                        if (activeTab.value === 'settings' || activeTab.value === 'prompts') {
                            await loadSettings();
                        }
                        loadDefaultPrompt();
                        loadAsrConfig();
                        loadMeetingBotConfig();

                        if (inquireModeEnabled.value) {
                            loadInquireStatus();
                        }
                    } else {
                        // Group admins only need users list (for adding members) and groups
                        loadUsers();
                        loadGroups();
                    }

                    initializeDarkMode();
                    setupGlobalClickHandler();

                    // Setup scroll indicators for tabs
                    const tabsContainer = document.getElementById('admin-tabs-container');
                    const leftIndicator = document.getElementById('admin-left-scroll-indicator');
                    const rightIndicator = document.getElementById('admin-right-scroll-indicator');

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
                                leftIndicator.classList.remove('opacity-100');
                                leftIndicator.classList.add('opacity-0');
                            }

                            // Show/hide right indicator
                            if (scrollWidth - scrollLeft - clientWidth > 10) {
                                rightIndicator.classList.remove('opacity-0');
                                rightIndicator.classList.add('opacity-100');
                            } else {
                                rightIndicator.classList.remove('opacity-100');
                                rightIndicator.classList.add('opacity-0');
                            }
                        }
                    }

                    if (tabsContainer) {
                        tabsContainer.addEventListener('scroll', updateScrollIndicators);
                        window.addEventListener('resize', updateScrollIndicators);
                        // Initial check
                        updateScrollIndicators();
                        setTimeout(updateScrollIndicators, 100);
                        setTimeout(updateScrollIndicators, 500);
                    }
                });
                
                // --- Audit log tab -------------------------------------------------
                // One page of /admin/audit-log at a time, newest first. The
                // filters are applied on the server; "Older" and "Newer" page by
                // the id of the last and the first row shown.
                const auditGroups = ['auth', 'access', 'change', 'share', 'admin', 'incognito', 'audit'];
                const auditOutcomes = ['success', 'denied', 'failed'];
                const auditActorKinds = ['session', 'api_token', 'sso_token', 'public_link', 'system', 'anonymous'];
                const emptyAuditFilters = () => ({ from: '', to: '', user: '', group: '', recording_id: '', outcome: '', actor_kind: '' });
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
                let auditRequest = 0;

                const auditHasFilters = computed(() => Object.values(auditFilters.value).some(v => v !== '' && v != null));

                // The filters as query parameters. A date is a day in the
                // browser's time zone, sent as its start and end in UTC.
                const auditFilterParams = () => {
                    const f = auditFilters.value;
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
                };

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
                const auditOutcomeClass = (outcome) => ({
                    success: 'bg-[var(--bg-success-light)] text-[var(--text-success-strong)]',
                    denied: 'bg-[var(--bg-danger-light)] text-[var(--text-danger-strong)]',
                    failed: 'bg-[var(--bg-warn-light)] text-[var(--text-warn-strong)]',
                }[outcome] || 'bg-[var(--bg-pending-light)] text-[var(--text-pending-strong)]');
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

                // "View activity" on a user row: the tab, filtered to that account.
                const viewUserActivity = (user) => {
                    auditFilters.value = { ...emptyAuditFilters(), user: String(user.id) };
                    activeTab.value = 'audit';
                };

                // The Jobs tab. A group administrator has none.
                const jobsTab = AdminJobs.useAdminJobs({
                    ref, computed, watch, nextTick, activeTab,
                    t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
                    enabled: !isTeamAdminOnly.value,
                    formatDate, formatNumber,
                    openUser: (username) => {
                        userSearchQuery.value = username;
                        activeTab.value = 'users';
                    },
                });

                // Watch for tab changes to reload data
                watch(activeTab, async (newTab) => {
                    // Only allow full admins to load admin-specific data
                    if (!isTeamAdminOnly.value) {
                        if (newTab === 'users') {
                            loadUsers();
                        } else if (newTab === 'stats') {
                            loadStats();
                            loadOverview();
                        } else if (newTab === 'settings') {
                            await loadSettings();
                        } else if (newTab === 'prompts') {
                            // If settings aren't loaded, load them first
                            if (!settings.value || settings.value.length === 0) {
                                await loadSettings();
                            }
                            loadDefaultPrompt();
                        } else if (newTab === 'vectorstore' && inquireModeEnabled.value) {
                            loadInquireStatus();
                        } else if (newTab === 'audit') {
                            if (auditFilterTimer) clearTimeout(auditFilterTimer);
                            loadAuditLog();
                        }
                    }

                    // Both full admins and group admins can access teams
                    if (newTab === 'groups') {
                        loadGroups();
                        loadUsers(); // Load users for member selection
                    }
                });
                
                return {
                    // i18n - bind to i18n instance to maintain context
                    t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
                    // The interface locale for toLocale*String calls in the template (#480)
                    uiLocale: () => window.i18n?.getIntlLocale?.(),

                    // State
                    isTeamAdminOnly,
                    activeTab,
                    meetingBotProvider, meetingBotTesting, meetingBotTestResult, meetingBotPanelShown, meetingBotWarnings,
                    testMeetingBotConnection,
                    ...jobsTab,
                    users,
                    stats,
                    voiceEmbedding, voiceEmbeddingBusy, checkVoiceEmbedding, rebaselineVoiceEmbedding,
                    localVoiceStatus, localVoiceCard,
                    statsDays, overview, overviewLoading, overviewCards, statusRows,
                    userColumns, statsSort, sortUsersBy, sortedStatsUsers, budgetBarClass, storagePct, quotaBytes, levelTextClass,
                    formatCompact, formatCost, formatModelCost, formatSeconds, formatDay,
                    settings,
                    displayedSettings,
                    userDefaultRows, userDefaultSaving, userDefaultMessage, userDefaultError, changeUserDefault,
                    isLoadingUsers,
                    isLoadingSettings,
                    auditGroups, auditOutcomes, auditActorKinds, auditFilters, auditEvents,
                    auditHasOlder, auditHasNewer, auditOpenRow, auditNotice, auditNoticeText,
                    auditEnabled, auditLoaded, auditError, isLoadingAudit, auditHasFilters,
                    auditExportUrl, loadAuditLog, clearAuditFilters, toggleAuditRow, auditUserName,
                    auditActor, auditEventText, auditOutcomeClass, auditDetailValue, dismissAuditNotice, viewUserActivity,
                    userSearchQuery,
                    userApprovalFilter,
                    userPage,
                    userPerPage,
                    userTotal,
                    userTotalPages,
                    userHasNext,
                    userHasPrev,
                    memberSearchQuery,
                    memberSearchResults,
                    selectedMemberUser,
                    isDarkMode,
                    isUserMenuOpen,
                    
                    // Modal state
                    showAddUserModal,
                    showEditUserModal,
                    showDeleteUserModal,
                    newUser,
                    editingUser,
                    userToDelete,
                    
                    // Settings modal state
                    showEditSettingModal,
                    editingSetting,
                    settingNewValue,
                    timezoneOptions,
                    settingUseNoLimit,
                    settingTimeoutMinutes,
                    settingTimeoutSeconds,
                    settingError,
                    
                    // Inquire Mode state
                    inquireModeEnabled,
                    inquireStatus,
                    isProcessingRecordings,
                    processingResult,

                    // Teams state
                    groups,
                    showTeamModal,
                    showManageTeamModal,
                    showDeleteTeamModal,
                    showSyncSharesModal,
                    showSyncResultsModal,
                    syncResults,
                    editingTeam,
                    teamToDelete,
                    currentTeam,
                    teamForm,
                    teamError,
                    teamMembers,
                    newMemberUserId,
                    newMemberRole,
                    teamMemberError,

                    // Group Tags state
                    showManageTeamTagsModal,
                    teamTags,
                    editingTeamTagId,
                    newTeamTag,
                    teamTagError,
                    globalRetentionDays,

                    // Default Prompts state
                    defaultSummaryPrompt,
                    isSavingPrompt,
                    promptSaveMessage,
                    promptSaveError,
                    showFullPromptStructure,
                    originalDefaultPrompt,
                    formatPromptPreview,
                    defaultInitialPrompt,
                    defaultHotwords,
                    isSavingHints,
                    hintsSaveMessage,
                    hintsSaveError,
                    contextualSpeakerPrompt,
                    defaultTitlePrompt, isSavingTitlePrompt, titlePromptSaveMessage, titlePromptSaveError,
                    temperatureKinds, temperatureStatus, temperatureInputs, isSavingTemperatures, temperatureSaveMessage, temperatureSaveError,
                    temperatureSourceText, saveTemperatures, resetTemperature,
                    isSavingContextualPrompt,
                    contextualPromptSaveMessage,
                    contextualPromptSaveError,

                    // Computed
                    getProcessingProgress,
                    recordingsNeedProcessingMessage,

                    // Methods
                    loadUsers,
                    changeUserPerPage,
                    selectMemberUser,
                    loadStats,
                    loadSettings,
                    useEnvSettingValue,
                    loadOverview, setStatsDays, refreshStats,
                    editSetting,
                    saveSettingValue,
                    updateSetting,
                    formatDate,
                    formatRelativeTime,
                    userSort, userSortColumns, userSortAnnouncement,
                    sortUserListBy, setUserSortKey, reverseUserSort,
                    parseInstant,
                    getSettingDescription,
                    permissionModes,
                    isPermissionModeSetting,
                    permissionModeLabel,
                    userSearchScopes,
                    userSearchScopeLabel,
                    signOutModes,
                    signOutModeLabel,
                    addUser,
                    editUser,
                    updateUser,
                    unlockUserLogin,
                    confirmDeleteUser,
                    deleteUser,
                    toggleAdminStatus,
                    togglePublicSharingPermission,
                    approveUser,
                    formatFileSize,
                    formatPercent,
                    formatNumber,
                    toggleDarkMode,

                    // Group Management methods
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

                    // Group Tags methods
                    openManageTeamTagsModal,
                    closeManageTeamTagsModal,
                    loadTeamTags,
                    saveTeamTag,
                    editTeamTag,
                    cancelEditTeamTag,
                    deleteTeamTag,

                    // Inquire Mode methods
                    loadInquireStatus,
                    processAllRecordings,
                    processBatchRecordings,
                    reembedAllRecordings,

                    // Language Models
                    llmConfig,
                    llmModels,
                    llmConfigLoading,
                    llmConfigError,
                    llmConfigMessage,
                    llmConfigMessageError,
                    llmBusy,
                    llmRoleBusy,
                    llmAssignmentsAttention,
                    llmTestStatus,
                    llmRoleRows,
                    llmRoleBadge,
                    llmRoleBadgeShown,
                    llmRoleBadgeClass,
                    showLlmModelModal,
                    llmEditingModel,
                    llmEditingHasKey,
                    llmModelForm,
                    llmApiKeyVisible,
                    llmApiKeyPlaceholder,
                    llmKeyRemovedOnSave,
                    llmModelLimit,
                    llmModelLimitMessage,
                    llmDiscoveryPickLabel,
                    llmModelFormError,
                    llmModelSaving,
                    llmDiscovery,
                    loadLlmConfig,
                    openLlmModelModal,
                    closeLlmModelModal,
                    discoverLlmModels,
                    pickDiscoveredModel,
                    saveLlmModel,
                    deleteLlmModel,
                    testLlmModel,
                    assignLlmModel,
                    revertLlmRole,
                    // Transcription models
                    asrModels,
                    asrDefault,
                    asrConnectors,
                    asrEnvironment,
                    asrModelLimit,
                    asrConfigured,
                    showAsrModels,
                    asrLoading,
                    asrStatus,
                    asrStatusError,
                    asrTesting,
                    asrSaving,
                    asrDiscovering,
                    asrTestMessage,
                    asrTestError,
                    asrTestWarning,
                    asrDiscoveryMessage,
                    asrDiscoveryError,
                    asrDiscoveryWarning,
                    asrModalOpen,
                    asrEditingId,
                    asrForm,
                    asrRequiredFields,
                    asrFieldEntries,
                    asrControl,
                    asrFieldLabel,
                    asrFieldExamples,
                    asrVisibleLocked,
                    asrAddDisabled,
                    asrUrlChangeWarning,
                    asrConnectorDescription,
                    asrConnectorDisplay,
                    asrRowIsDefault,
                    asrRowModel,
                    asrRowModelClass,
                    asrRowBaseUrl,
                    asrRowHasSecret,
                    loadAsrConfig,
                    openAsrAdd,
                    openAsrEdit,
                    asrAutoLabel,
                    editAsrEnvironment,
                    closeAsrModal,
                    changeAsrConnector,
                    chooseAsrModel,
                    discoverAsrModels,
                    testAsrForm,
                    testAsrStored,
                    testAsrEnvironment,
                    saveAsrForm,
                    changeAsrVisible,
                    changeAsrDefault,
                    deleteAsrModel,

                    // Default Prompts methods
                    loadDefaultPrompt,
                    saveDefaultPrompt,
                    resetDefaultPrompt,
                    saveDefaultHints,
                    saveContextualSpeakerPrompt,
                    saveDefaultTitlePrompt
                };
            },
            delimiters: ['${', '}'] // Use different delimiters to avoid conflict with Flask's Jinja2
        }).mount('#app');

        // Hide loading overlay after Vue is mounted
        Vue.nextTick(() => {
            if (window.AppLoader) {
                window.AppLoader.hide();
            }
        });
        }); // End of Promise.all([initializeI18n(), ...]).then()
    

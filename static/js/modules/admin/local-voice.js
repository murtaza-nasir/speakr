/**
 * Voice vectors computed on this server (the local_speaker_embeddings
 * setting): what the admin page says about them.
 *
 * The server reports one state (src/services/local_voice_embeddings.py):
 *   active             the vectors are computed
 *   off                the switch is off
 *   no_model_path      LOCAL_SPEAKER_EMBEDDING_MODEL is not set
 *   package_missing    the image was built without the speaker model package
 *   model_missing      no file at the configured path
 *   model_invalid      a file that is not the expected model
 *   model_load_failed  the expected file, and the library could not load it
 *
 * Pure functions, so the rules are tested without the page.
 */

const KEYS = {
    active: 'adminDashboard.localVoice.active',
    off: 'adminDashboard.localVoice.off',
    no_model_path: 'adminDashboard.localVoice.noModelPath',
    package_missing: 'adminDashboard.localVoice.packageMissing',
    model_missing: 'adminDashboard.localVoice.modelMissing',
    model_invalid: 'adminDashboard.localVoice.modelInvalid',
    model_load_failed: 'adminDashboard.localVoice.modelLoadFailed',
};

const TONE_OK = 'text-[var(--text-success-strong)]';
const TONE_WARN = 'text-[var(--text-warn-strong)]';
const TONE_MUTED = 'text-[var(--text-muted)]';

/**
 * The status line under the setting:
 *   { state, key, params, tone, icon, guide }
 * `key` and `params` are a translation, `tone` a text color class, `icon` a
 * Font Awesome class and `guide` whether the link to the setup guide is
 * shown. null while the status has not arrived.
 */
export function localVoiceLine(voiceEmbedding) {
    const local = voiceEmbedding && voiceEmbedding.local;
    if (!local || !KEYS[local.state]) return null;
    const state = local.state;
    const params = { path: local.model_path || '' };
    if (state === 'active') {
        // The default model has vectors of its own: the local ones are
        // computed only for a recording of a model that returns none.
        const fallback = voiceEmbedding.supported === true;
        return { state, key: fallback ? 'adminDashboard.localVoice.activeFallback' : KEYS.active, params,
                 tone: TONE_OK, icon: 'fas fa-check-circle', guide: false };
    }
    if (state === 'off') {
        return { state, key: KEYS.off, params, tone: TONE_MUTED, icon: 'fas fa-circle-minus', guide: false };
    }
    return { state, key: KEYS[state], params, tone: TONE_WARN, icon: 'fas fa-exclamation-triangle', guide: true };
}

/**
 * Whether the voice space card is shown although the transcription service
 * returns no vectors: the vectors are computed here, or a space of the local
 * model holds samples from the time they were.
 */
export function showLocalSpaceCard(voiceEmbedding) {
    if (!voiceEmbedding) return false;
    if (voiceEmbedding.local && voiceEmbedding.local.state === 'active') return true;
    return (voiceEmbedding.spaces || []).some(space => space.local);
}

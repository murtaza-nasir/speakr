import { saveError, versionOf } from './text-conflict.js';

/**
 * Save fields of a recording through the inline-edit / meeting-date endpoint.
 * Only the fields given are sent, so that a page opened earlier cannot put
 * back an older value of another field. Returns the parsed response data;
 * throws the server's message (or the caller's translated failure message)
 * when the request is refused.
 */
export async function saveRecordingFields(recordingId, fields, failureMessage, baseVersions = null) {
    const csrfTokenValue = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
    const response = await fetch('/save', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrfTokenValue
        },
        body: JSON.stringify({ id: recordingId, ...fields, ...(baseVersions ? { base_versions: baseVersions } : {}) })
    });

    const data = await response.json();
    if (!response.ok) throw saveError(data, failureMessage);
    return data;
}

/** Load a recording again and put it where the page shows it. */
export async function reloadRecording(recordingId, { selectedRecording, recordings }) {
    const response = await fetch(`/api/recordings/${recordingId}`);
    if (!response.ok) return null;
    const full = await response.json();
    if (selectedRecording.value && selectedRecording.value.id === recordingId) selectedRecording.value = full;
    const index = recordings.value.findIndex((r) => r.id === recordingId);
    if (index !== -1) recordings.value[index] = { ...recordings.value[index], ...full };
    return full;
}

/** Take the versions of a reply over into the recording shown. */
export function adoptVersions(recording, reply, fields) {
    if (!recording || !reply || !reply.text_versions) return;
    recording.text_versions = { ...recording.text_versions };
    for (const field of fields) recording.text_versions[field] = versionOf(reply, field);
}

/**
 * Save the recording metadata fields through the inline-edit / meeting-date
 * endpoint. Returns the parsed response data; throws the server's message (or
 * the caller's translated failure message) when the request is refused.
 */
export async function saveRecordingMetadata(recording, failureMessage) {
    const fullPayload = {
        id: recording.id,
        title: recording.title,
        participants: recording.participants,
        notes: recording.notes,
        summary: recording.summary,
        meeting_date: recording.meeting_date
    };

    const csrfTokenValue = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
    const response = await fetch('/save', {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            'X-CSRFToken': csrfTokenValue
        },
        body: JSON.stringify(fullPayload)
    });

    const data = await response.json();
    if (!response.ok) throw new Error(data.error || failureMessage);
    return data;
}

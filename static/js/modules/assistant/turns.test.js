/** The messages of a saved chat as turns, and the texts of their states (turns.js). */
import { describe, expect, it } from 'vitest';
import { chatErrorText, isOlderThan, newClientMessageId, turnFromServer, turnStatusText } from './turns.js';

const texts = {
    'chatHistory.errors.chat_error': 'The answer failed.', 'server.apiError.recording_not_found': 'No such recording.',
    'chatExport.noticeInterrupted': 'The answer was interrupted.', 'chatHistory.status.stopping': 'Stopping...',
};
const t = (key) => texts[key] || key;
const answer = (fields) => turnFromServer({ id: 2, seq: 2, role: 'assistant', content: 'Text', status: 'complete', ...fields });

describe('turnFromServer', () => {
    it('has the steps, the reasoning and the sources of an answer', () => {
        const segment = { n: 1, kind: 'segment', marker: '[S2]' };
        const library = { n: 2, kind: 'library', recording_id: 7 };
        expect(answer({ thinking: 'Hm', steps: [{ id: 's1' }], steps_label: '1 step', activity_summary: '1 search',
            agent_step_count: 1, keyword_search: true, sources: [segment, library] })).toMatchObject({
            id: 2, seq: 2, thinking: 'Hm', steps: [{ id: 's1' }], stepsLabel: '1 step', activitySummary: '1 search',
            agentStepCount: 1, keywordSearch: true, streaming: false, failed: false, notice: null,
            segmentSources: [{ ...segment, stored: true }], librarySources: [{ ...library, stored: true }],
        });
    });

    it('makes a partial answer a notice, the same as for a chat in the tab', () => {
        for (const code of ['stopped', 'interrupted', 'truncated']) {
            expect(answer({ status: code }).notice).toEqual({ code });
        }
        expect(answer({ status: 'streaming' }).streaming).toBe(true);
    });

    it('keeps the identifier of a question', () => {
        expect(turnFromServer({ id: 1, seq: 1, role: 'user', content: 'q', client_message_id: 'abc' }))
            .toMatchObject({ role: 'user', clientMessageId: 'abc', notSent: false });
    });
});

describe('the line under an answer', () => {
    it('is there only when the answer itself does not say it', () => {
        expect(turnStatusText(answer({}), t)).toBe('');
        expect(turnStatusText(answer({ status: 'interrupted' }), t)).toBe('');
        expect(turnStatusText(answer({ status: 'interrupted', content: '' }), t)).toBe('The answer was interrupted.');
        expect(turnStatusText(answer({ status: 'streaming', stop_requested: true }), t)).toBe('Stopping...');
        expect(turnStatusText(answer({ status: 'failed', error_code: 'nobody_knows' }), t)).toBe('The answer failed.');
        expect(turnStatusText({ role: 'assistant', failed: true, content: 'An error of a chat in the tab' }, t)).toBe('');
    });
});

it('finds the text of an error code', () => {
    expect(chatErrorText('recording_not_found', t)).toBe('No such recording.');
    expect(chatErrorText(undefined, t)).toBe('The answer failed.');
});

it('compares an answer with the time the transcript changed', () => {
    const turn = answer({ created_at: '2026-12-30T10:00:00Z' });
    expect(isOlderThan(turn, null)).toBe(false);
    expect(isOlderThan(turn, '2026-12-30T10:00:00.5Z')).toBe(true);
    expect(isOlderThan(turn, '2026-12-30T10:00:00Z')).toBe(false);
});

it('makes identifiers the server accepts', () => {
    expect(newClientMessageId()).toMatch(/^[0-9a-f]{32}$/);
    expect(newClientMessageId()).not.toBe(newClientMessageId());
});

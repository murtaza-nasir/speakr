import { describe, it, expect } from 'vitest';
import {
    isInProgressStatus, isPipelineStatus, isResettableStatus,
    isSettledStatus, isTranscriptionPendingStatus, isTranscriptStoredStatus, PIPELINE_STATUSES,
} from './recording-status.js';

describe('recording status sets', () => {
    it('answers each question for the statuses it names', () => {
        for (const status of ['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING']) {
            expect(isInProgressStatus(status)).toBe(true);
        }
        expect(isInProgressStatus('COMPLETED')).toBe(false);
        expect(isInProgressStatus('FAILED')).toBe(false);
        expect(isPipelineStatus('QUEUED')).toBe(true);
        expect(isPipelineStatus('STITCHING')).toBe(false);
        expect(isTranscriptionPendingStatus('PROCESSING')).toBe(true);
        expect(isTranscriptionPendingStatus('SUMMARIZING')).toBe(false);
        expect(isTranscriptStoredStatus('SUMMARIZING')).toBe(true);
        expect(isTranscriptStoredStatus('FAILED')).toBe(false);
        expect(isSettledStatus('FAILED')).toBe(true);
        expect(isSettledStatus('SUMMARIZING')).toBe(false);
        expect(isResettableStatus('QUEUED')).toBe(true);
        expect(isResettableStatus('STITCHING')).toBe(true);
        expect(isResettableStatus('COMPLETED')).toBe(false);
    });

    it('treats a missing status as in no set', () => {
        for (const check of [isInProgressStatus, isPipelineStatus, isTranscriptionPendingStatus,
            isTranscriptStoredStatus, isSettledStatus, isResettableStatus]) {
            expect(check(undefined)).toBe(false);
            expect(check(null)).toBe(false);
        }
    });

    it('cannot be changed by a caller', () => {
        expect(Object.isFrozen(PIPELINE_STATUSES)).toBe(true);
    });
});

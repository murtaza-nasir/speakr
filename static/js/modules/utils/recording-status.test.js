import { describe, it, expect } from 'vitest';
import {
    isBusyDisplayStatus, isPipelineStatus, isResettableStatus, isRunningStatus,
    isSettledStatus, isTranscriptionPendingStatus, isTranscriptStoredStatus, PIPELINE_STATUSES,
} from './recording-status.js';

describe('recording status sets', () => {
    it('answers each question for the statuses it names', () => {
        expect(isRunningStatus('SUMMARIZING')).toBe(true);
        expect(isRunningStatus('QUEUED')).toBe(false);
        expect(isPipelineStatus('QUEUED')).toBe(true);
        expect(isPipelineStatus('STITCHING')).toBe(false);
        expect(isTranscriptionPendingStatus('PROCESSING')).toBe(true);
        expect(isTranscriptionPendingStatus('SUMMARIZING')).toBe(false);
        expect(isTranscriptStoredStatus('SUMMARIZING')).toBe(true);
        expect(isTranscriptStoredStatus('FAILED')).toBe(false);
        expect(isSettledStatus('FAILED')).toBe(true);
        expect(isSettledStatus('SUMMARIZING')).toBe(false);
        expect(isResettableStatus('QUEUED')).toBe(true);
        expect(isResettableStatus('COMPLETED')).toBe(false);
        expect(isBusyDisplayStatus('PENDING')).toBe(true);
        expect(isBusyDisplayStatus('QUEUED')).toBe(false);
    });

    it('treats a missing status as in no set', () => {
        for (const check of [isRunningStatus, isPipelineStatus, isTranscriptionPendingStatus,
            isTranscriptStoredStatus, isSettledStatus, isResettableStatus, isBusyDisplayStatus]) {
            expect(check(undefined)).toBe(false);
            expect(check(null)).toBe(false);
        }
    });

    it('cannot be changed by a caller', () => {
        expect(Object.isFrozen(PIPELINE_STATUSES)).toBe(true);
    });
});

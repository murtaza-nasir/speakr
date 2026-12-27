// The pure rules of the audit log tab: the filters as query parameters
// (a date is a day in the browser's time zone, sent as its start and end
// in UTC) and the classes of the outcome pill.
import { describe, expect, it } from 'vitest';
import { auditOutcomeClass, buildAuditFilterParams, emptyAuditFilters } from './audit-log.js';

describe('emptyAuditFilters', () => {
    it('starts with every filter empty, in a fresh object', () => {
        const a = emptyAuditFilters();
        expect(a).toEqual({ from: '', to: '', user: '', group: '', recording_id: '', outcome: '', actor_kind: '' });
        a.user = 'someone';
        expect(emptyAuditFilters().user).toBe('');
    });
});

describe('buildAuditFilterParams', () => {
    it('sends no parameter for an untouched form', () => {
        expect(buildAuditFilterParams(emptyAuditFilters()).toString()).toBe('');
    });

    it('sends the set filters and keeps a recording id of 0', () => {
        const params = buildAuditFilterParams({
            ...emptyAuditFilters(), user: '42', group: 'auth', recording_id: '0',
            outcome: 'denied', actor_kind: 'api_token',
        });
        expect(params.get('user')).toBe('42');
        expect(params.get('group')).toBe('auth');
        expect(params.get('recording_id')).toBe('0');
        expect(params.get('outcome')).toBe('denied');
        expect(params.get('actor_kind')).toBe('api_token');
    });

    it('sends a from day at its start and a to day at its end, in UTC', () => {
        const params = buildAuditFilterParams({ ...emptyAuditFilters(), from: '2026-01-15', to: '2026-01-16' });
        expect(params.get('from')).toBe(new Date(2026, 0, 15).toISOString());
        expect(params.get('to')).toBe(new Date(2026, 0, 17).toISOString());
    });

    it('drops a date that is not a day', () => {
        const params = buildAuditFilterParams({ ...emptyAuditFilters(), from: '15/01/2026', to: '2026-01' });
        expect(params.get('from')).toBeNull();
        expect(params.get('to')).toBeNull();
    });
});

describe('auditOutcomeClass', () => {
    it('tones each outcome and falls back to pending', () => {
        expect(auditOutcomeClass('success')).toContain('bg-success-light');
        expect(auditOutcomeClass('denied')).toContain('bg-danger-light');
        expect(auditOutcomeClass('failed')).toContain('bg-warn-light');
        expect(auditOutcomeClass('other')).toContain('bg-pending-light');
        expect(auditOutcomeClass(undefined)).toContain('bg-pending-light');
    });
});

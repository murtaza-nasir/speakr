import { describe, it, expect } from 'vitest';
import { localVoiceLine, showLocalSpaceCard } from './local-voice.js';

const status = (state, extra = {}) => ({
    supported: false, spaces: [], local: { state, enabled: state !== 'off', model_path: '/models/campplus.onnx', space_id: null },
    ...extra,
});

describe('localVoiceLine', () => {
    it('is empty until the status has arrived or for an unknown state', () => {
        expect(localVoiceLine(null)).toBeNull();
        expect(localVoiceLine({ supported: false })).toBeNull();
        expect(localVoiceLine(status('something_new'))).toBeNull();
    });

    it('says active in the success tone without a guide link', () => {
        const line = localVoiceLine(status('active'));
        expect(line).toMatchObject({ state: 'active', key: 'adminDashboard.localVoice.active', guide: false });
        expect(line.tone).toContain('--text-success-strong');
    });

    it('says when the default model returns vectors itself', () => {
        expect(localVoiceLine(status('active', { supported: true })).key).toBe('adminDashboard.localVoice.activeFallback');
    });

    it('is quiet when the switch is off', () => {
        const line = localVoiceLine(status('off'));
        expect(line).toMatchObject({ key: 'adminDashboard.localVoice.off', guide: false });
        expect(line.tone).toContain('--text-muted');
    });

    it.each([
        ['no_model_path', 'noModelPath'],
        ['package_missing', 'packageMissing'],
        ['model_missing', 'modelMissing'],
        ['model_invalid', 'modelInvalid'],
        ['model_load_failed', 'modelLoadFailed'],
    ])('names the cause for %s, with the path and the guide', (state, key) => {
        const line = localVoiceLine(status(state));
        expect(line.key).toBe(`adminDashboard.localVoice.${key}`);
        expect(line.params.path).toBe('/models/campplus.onnx');
        expect(line.guide).toBe(true);
        expect(line.tone).toContain('--text-warn-strong');
    });
});

describe('showLocalSpaceCard', () => {
    it('is false for a service without vectors and no local space', () => {
        expect(showLocalSpaceCard(null)).toBe(false);
        expect(showLocalSpaceCard(status('off'))).toBe(false);
        expect(showLocalSpaceCard(status('model_missing', { spaces: [{ id: 1, local: false }] }))).toBe(false);
    });

    it('is true while the vectors are computed or a local space exists', () => {
        expect(showLocalSpaceCard(status('active'))).toBe(true);
        expect(showLocalSpaceCard(status('off', { spaces: [{ id: 2, local: true }] }))).toBe(true);
    });
});

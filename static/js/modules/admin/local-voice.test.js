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

    it.each(['active', 'off', 'model_missing'])('says that the service returns the embeddings itself, whatever the state (%s)', (state) => {
        const line = localVoiceLine(status(state, { supported: true }));
        expect(line).toMatchObject({ state: 'service', key: 'adminDashboard.localVoice.service', guide: false });
        expect(line.tone).toContain('--text-muted');
    });

    it('is neutral when the switch is off, which is the default', () => {
        const line = localVoiceLine(status('off'));
        expect(line).toMatchObject({ key: 'adminDashboard.localVoice.off', guide: false });
        expect(line.tone).toContain('--text-muted');
    });

    it.each([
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

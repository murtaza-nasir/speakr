import { describe, it, expect } from 'vitest';
import * as rules from './recording-rules.js';

const rec = (fields = {}) => ({ id: 1, status: 'COMPLETED', transcription: 'text', ...fields });
const viewer = { can_edit: false };

describe('status', () => {
    it('names the statuses the pages show', () => {
        expect(rules.isCompleted(rec())).toBe(true);
        expect(rules.isCompleted(rec({ status: 'FAILED' }))).toBe(false);
        expect(rules.isFailed(rec({ status: 'FAILED' }))).toBe(true);
        expect(rules.isTranscribing(rec({ status: 'PROCESSING' }))).toBe(true);
        expect(rules.isTranscribing(rec({ status: 'QUEUED' }))).toBe(false);
        expect(rules.isSummarizing(rec({ status: 'SUMMARIZING' }))).toBe(true);
    });

    it('reads the status sets of recording-status.js', () => {
        for (const status of ['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING']) {
            expect(rules.isProcessing(rec({ status }))).toBe(true);
        }
        expect(rules.isProcessing(rec({ status: 'FAILED' }))).toBe(false);
        expect(rules.isTranscriptNotReady(rec({ status: 'STITCHING' }))).toBe(true);
        expect(rules.isTranscriptNotReady(rec({ status: 'SUMMARIZING' }))).toBe(false);
    });

    it('answers no for a missing recording', () => {
        for (const name of ['isCompleted', 'isFailed', 'isProcessing', 'isTranscriptNotReady', 'canEditRecording',
            'canDeleteRecording', 'canShareRecording', 'canAssignFolder', 'canReprocessTranscription',
            'canReprocessSummary', 'canTranslate', 'canResetRecording', 'hasReprocessActions', 'canRegenerateTitle',
            'canDeleteAudio', 'isVideoRecording', 'showsVideoMark', 'hasForeignFolder', 'showsFolderChip',
            'showsListFolderChip', 'showsListForeignFolder', 'hasListChips', 'hasDetailChips', 'hasSharingBadge',
            'isSharedOut', 'hasPublicLinks', 'isTranscribing', 'isSummarizing',
            'hasTranscription', 'hasTranslation']) {
            expect(rules[name](null, { foldersEnabled: true, canDeleteRecordings: true }), name).toBe(false);
        }
        expect(rules.listChipCount(null, { foldersEnabled: true })).toBe(0);
    });
});

describe('permissions', () => {
    it('grants edit and delete unless the server says no', () => {
        expect(rules.canEditRecording(rec())).toBe(true);
        expect(rules.canEditRecording(rec(viewer))).toBe(false);
        expect(rules.canDeleteRecording(rec(), { canDeleteRecordings: true })).toBe(true);
        expect(rules.canDeleteRecording(rec(), { canDeleteRecordings: false })).toBe(false);
        expect(rules.canDeleteRecording(rec({ can_delete: false }), { canDeleteRecordings: true })).toBe(false);
    });

    it('shares an own recording, or a shared one that may be reshared', () => {
        expect(rules.canShareRecording(rec())).toBe(true);
        expect(rules.canShareRecording(rec({ is_shared: true }))).toBe(false);
        expect(rules.canShareRecording(rec({ is_shared: true, share_info: { can_reshare: true } }))).toBe(true);
    });

    it('offers the folder picker to an editor while folders are on', () => {
        expect(rules.canAssignFolder(rec(), { foldersEnabled: true })).toBe(true);
        expect(rules.canAssignFolder(rec(), { foldersEnabled: false })).toBe(false);
        expect(rules.canAssignFolder(rec(viewer), { foldersEnabled: true })).toBe(false);
        expect(rules.canAssignFolder(rec({ incognito: true }), { foldersEnabled: true })).toBe(false);
    });
});

describe('reprocessing', () => {
    it('offers the reprocess actions on finished work to an editor', () => {
        const done = rec();
        expect(rules.canReprocessTranscription(done)).toBe(true);
        expect(rules.canReprocessSummary(done)).toBe(true);
        expect(rules.canTranslate(done)).toBe(true);
        expect(rules.canResetRecording(done)).toBe(false);
        expect(rules.canRegenerateTitle(done)).toBe(true);
        expect(rules.hasReprocessActions(done)).toBe(true);
    });

    it('transcribes again only with the audio', () => {
        expect(rules.canReprocessTranscription(rec({ audio_deleted_at: '2026-01-01' }))).toBe(false);
        expect(rules.canReprocessSummary(rec({ audio_deleted_at: '2026-01-01' }))).toBe(true);
    });

    it('translates a stored transcript of a saved recording', () => {
        expect(rules.canTranslate(rec({ transcription: '' }))).toBe(false);
        expect(rules.canTranslate(rec({ incognito: true }))).toBe(false);
        expect(rules.canTranslate(rec({ status: 'SUMMARIZING' }))).toBe(false);
    });

    it('reads the transcript and translation flags of a metadata record', () => {
        const meta = { id: 4, status: 'COMPLETED', has_transcription: true, has_transcription_translation: false };
        expect(rules.hasTranscription(meta)).toBe(true);
        expect(rules.hasTranslation(meta)).toBe(false);
        expect(rules.canTranslate(meta)).toBe(true);
        expect(rules.hasTranscription({ ...meta, has_transcription: false })).toBe(false);
        expect(rules.canTranslate({ ...meta, has_transcription: false })).toBe(false);
        expect(rules.hasTranslation({ ...meta, has_transcription_translation: true })).toBe(true);
        expect(rules.hasTranslation({ ...meta, has_translation: true })).toBe(true);
        // A full record answers from its stored text, not a stale flag.
        expect(rules.hasTranscription({ id: 4, transcription: '' , has_transcription: true })).toBe(false);
        expect(rules.hasTranslation({ id: 4, transcription_translation: '', has_transcription_translation: true })).toBe(false);
        expect(rules.hasTranslation({ id: 4, transcription_translation: '[]' })).toBe(true);
    });

    it('resets stuck or failed work, and offers nothing else while it runs', () => {
        const stuck = rec({ status: 'QUEUED' });
        expect(rules.canResetRecording(stuck)).toBe(true);
        expect(rules.canReprocessSummary(stuck)).toBe(false);
        expect(rules.hasReprocessActions(stuck)).toBe(true);
        expect(rules.canResetRecording(rec({ status: 'FAILED' }))).toBe(true);
        expect(rules.canRegenerateTitle(rec({ status: 'FAILED' }))).toBe(false);
    });

    it('offers no reprocess action, and no reset, without edit rights (as the server)', () => {
        for (const status of ['COMPLETED', 'FAILED', 'QUEUED', 'STITCHING']) {
            expect(rules.hasReprocessActions(rec({ ...viewer, status })), status).toBe(false);
            expect(rules.canResetRecording(rec({ ...viewer, status })), status).toBe(false);
        }
    });

    it('removes the audio of finished work that still has it', () => {
        const context = { canDeleteRecordings: true };
        expect(rules.canDeleteAudio(rec(), context)).toBe(true);
        expect(rules.canDeleteAudio(rec({ status: 'PROCESSING' }), context)).toBe(false);
        expect(rules.canDeleteAudio(rec({ audio_deleted_at: 'x' }), context)).toBe(false);
        expect(rules.canDeleteAudio(rec({ can_delete: false }), context)).toBe(false);
        expect(rules.canDeleteAudio(rec(), { canDeleteRecordings: false })).toBe(false);
    });
});

describe('marks', () => {
    it('marks a video that still has its media', () => {
        const video = rec({ mime_type: 'video/mp4' });
        expect(rules.isVideoRecording(video)).toBe(true);
        expect(rules.showsVideoMark(video)).toBe(true);
        expect(rules.showsVideoMark({ ...video, audio_deleted_at: 'x' })).toBe(false);
        expect(rules.showsVideoMark({ ...video, incognito: true })).toBe(false);
        expect(rules.isVideoRecording(rec({ mime_type: 'audio/mpeg' }))).toBe(false);
    });

    it('shows a folder chip while folders are on, and in a list only outside a folder', () => {
        const filed = rec({ folder_id: 3, tags: [] });
        const on = { foldersEnabled: true, filterFolder: '' };
        expect(rules.showsFolderChip(filed, on)).toBe(true);
        expect(rules.showsFolderChip(filed, { foldersEnabled: false })).toBe(false);
        expect(rules.showsListFolderChip(filed, on)).toBe(true);
        expect(rules.showsListFolderChip(filed, { ...on, filterFolder: 3 })).toBe(false);
        expect(rules.hasListChips(filed, on)).toBe(true);
        expect(rules.listChipCount(filed, on)).toBe(1);
        expect(rules.hasListChips(filed, { ...on, filterFolder: 3 })).toBe(false);
        expect(rules.hasDetailChips(filed, on)).toBe(true);
    });

    it('gives a shared folder its own chip', () => {
        const shared = rec({ folder_id: 3, folder: { is_foreign: true }, tags: [{ id: 1 }] });
        const on = { foldersEnabled: true, filterFolder: '' };
        expect(rules.hasForeignFolder(shared)).toBe(true);
        expect(rules.showsListForeignFolder(shared)).toBe(true);
        expect(rules.showsListFolderChip(shared, on)).toBe(false);
        expect(rules.listChipCount(shared, on)).toBe(2);
    });

    it('marks sharing in both directions', () => {
        expect(rules.hasSharingBadge(rec())).toBe(false);
        expect(rules.hasSharingBadge(rec({ public_share_count: 1 }))).toBe(true);
        expect(rules.isSharedOut(rec({ shared_with_count: 2 }))).toBe(true);
        expect(rules.isSharedOut(rec({ is_shared: true, shared_with_count: 2 }))).toBe(false);
        expect(rules.hasPublicLinks(rec({ public_share_count: 1 }))).toBe(true);
        expect(rules.hasPublicLinks(rec({ is_shared: true, public_share_count: 1 }))).toBe(false);
    });
});

import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { fileURLToPath } from 'node:url';

import { IN_PROGRESS_STATUSES, SETTLED_STATUSES } from '../utils/recording-status.js';

// The themes (templates/themes/), the phone layout (templates/components/phone/)
// and the other Vue templates name the rules they apply to a recording or to
// the list: canReprocessSummary(recording), isProcessing(recording),
// showsFolderFilter. The rules are written once, in utils/recording-rules.js
// and utils/list-filters.js (bound in composables/recording-rules.js and
// composables/list-filters.js) and in composables/folders.js. Each theme used
// to spell them out again, and the copies drifted. These checks fail when a
// template compares a recording status with a literal, calls a status set
// helper itself, or writes out a rule that has a name.

const ROOT = fileURLToPath(new URL('../../../../', import.meta.url));
// TEMPLATE_RULES_ROOT points the scan at another checkout's templates (to
// show that a tree from before the rules had names fails it).
const TEMPLATES = join(process.env.TEMPLATE_RULES_ROOT || ROOT, 'templates');

function walk(dir) {
    const out = [];
    for (const name of readdirSync(dir)) {
        const full = join(dir, name);
        if (statSync(full).isDirectory()) out.push(...walk(full));
        else if (name.endsWith('.html')) out.push(full);
    }
    return out;
}

const STATUS = [...IN_PROGRESS_STATUSES, ...SETTLED_STATUSES].join('|');

// [rule name, pattern of a copy, a copy it must find, the named form it must not find]
const COPIES = [
    ['a status rule of recording-rules.js (isCompleted, isFailed, isTranscribing, ...)',
        new RegExp(`\\.status\\s*[!=]==?\\s*['"](?:${STATUS})['"]|['"](?:${STATUS})['"]\\s*[!=]==?\\s*[\\w.?]*\\.status\\b`),
        `v-if="recording.status !== 'COMPLETED'"`, `v-if="!isCompleted(recording)"`],
    ['a status rule of recording-rules.js, not a status set helper',
        /\bis(?:InProgress|Pipeline|TranscriptionPending|TranscriptNotReady|TranscriptStored|Settled|Resettable)Status\s*\(/,
        `:disabled="isTranscriptNotReadyStatus(selectedRecording?.status)"`, `:disabled="isTranscriptNotReady(selectedRecording)"`],
    ['a status rule of recording-rules.js, not a list of statuses',
        new RegExp(`\\[\\s*['"](?:${STATUS})['"]\\s*,|\\.includes\\(\\s*[\\w.?]+\\.status\\s*\\)`),
        `v-if="['PENDING', 'QUEUED'].includes(r.status)"`, `v-if="isProcessing(r)"`],
    ['canEditRecording',
        /\.can_edit\s*[!=]==?\s*false/, `v-if="selectedRecording.can_edit !== false"`, `v-if="canEditRecording(selectedRecording)"`],
    ['canDeleteRecording / canDeleteAudio',
        /\.can_delete\s*[!=]==?\s*false|\bcanDeleteRecordings\b/,
        `v-if="canDeleteRecordings && selectedRecording.can_delete !== false"`, `v-if="canDeleteRecording(selectedRecording)"`],
    ['canShareRecording',
        /\bshare_info\s*&&\s*[\w.]*share_info\.can_reshare|\.is_shared\s*\|\|\s*\(?\s*[\w.]*share_info/,
        `v-if="!r.is_shared || (r.share_info && r.share_info.can_reshare)"`, `v-if="canShareRecording(r)"`],
    ['isVideoRecording / showsVideoMark',
        /mime_type\s*\.\s*startsWith\(\s*['"]video\//, `v-if="r.mime_type && r.mime_type.startsWith('video/')"`,
        `v-if="isVideoRecording(r)"`],
    ['hasForeignFolder / showsListForeignFolder',
        /\.folder\s*&&\s*[\w.]+\.folder\.is_foreign/, `v-if="r.folder && r.folder.is_foreign"`, `v-if="hasForeignFolder(r)"`],
    ['canAssignFolder, showsFolderChip, showsListFolderChip, showsFolderFilter or canIncludeSubfolders',
        /\bfoldersEnabled\s*&&\s*(?:!\s*filterFolder\s*&&\s*)?(?:[\w.]+\.(?:can_edit|folder_id)\b|availableFolders\b|selectedFolderHasChildren\b)/,
        `v-if="foldersEnabled && availableFolders.length > 0"`, `v-if="showsFolderFilter"`],
    ['canIncludeSubfolders',
        /\bselectedFolderHasChildren\b/, `<label v-if="selectedFolderHasChildren">`, `<label v-if="canIncludeSubfolders">`],
    ['hasSharingBadge, isSharedOut or hasPublicLinks',
        /\b(?:shared_with_count|public_share_count)\s*>\s*0/, `v-if="!r.is_shared && r.shared_with_count > 0"`, `v-if="isSharedOut(r)"`],
    ['listFiltersActive',
        /(?:\|\||&&)\s*!?\s*filterDateRange\.(?:start|end)\b|\bfilterDateRange\.(?:start|end)\s*(?:\|\||&&)/,
        `v-if="filterDatePreset || filterDateRange.start || filterDateRange.end"`, `v-if="listFiltersActive"`],
    ['listFilterCount / filterPanelCount / phoneFilterCount',
        /\(\s*filter\w+(?:\.length\s*>\s*0)?\s*(?:\|\|\s*dateRangeActive\s*)?\?\s*1\s*:\s*0\s*\)/,
        `(filterSpeakers.length > 0 ? 1 : 0) + (filterAudioRemoved ? 1 : 0)`, `v-text="filterPanelCount"`],
    ['showsTagFilterSearch / showsSpeakerFilterSearch',
        /\bavailable(?:Tags|Speakers)\.length\s*>\s*5\b/, `v-if="availableTags.length > 5"`, `v-if="showsTagFilterSearch"`],
    ['queueFloatShown',
        /queuePlace\s*===\s*['"]float['"]\s*&&\s*queuePopupShown\s*&&\s*queuePanelOpen/,
        `v-if="queuePlace === 'float' && queuePopupShown && queuePanelOpen"`, `v-if="queueFloatShown"`],
    ['recordingActionsShown',
        /currentView\s*===\s*['"]detail['"]\s*&&\s*selectedRecording\s*&&\s*!\s*selectedRecording\.incognito/,
        `v-if="currentView === 'detail' && selectedRecording && !selectedRecording.incognito"`, `v-if="recordingActionsShown"`],
];

describe('the templates name each rule and keep no copy of it', () => {
    const files = walk(TEMPLATES);

    it('finds the templates', () => {
        expect(files.some((file) => file.includes(join('themes', 'workspace')))).toBe(true);
        expect(files.some((file) => file.includes(join('components', 'phone')))).toBe(true);
    });

    it.each(COPIES)('no template writes out %s', (_rule, pattern) => {
        const hits = [];
        for (const file of files) {
            readFileSync(file, 'utf8').split('\n').forEach((line, index) => {
                if (pattern.test(line)) hits.push(`${relative(TEMPLATES, file)}:${index + 1}: ${line.trim().slice(0, 140)}`);
            });
        }
        expect(hits).toEqual([]);
    });

    it.each(COPIES)('the check for %s finds a copy and passes the named form', (_rule, pattern, copy, named) => {
        expect(pattern.test(copy)).toBe(true);
        expect(pattern.test(named)).toBe(false);
    });
});

// Every name the checks point to is given to the templates.
describe('the named rules reach the templates', () => {
    const ref = (value) => ({ value });
    beforeAll(() => {
        globalThis.Vue = { ref, computed: (fn) => ({ get value() { return fn(); } }) };
    });
    afterAll(() => { delete globalThis.Vue; });

    it('from the rule composables', async () => {
        const { useRecordingRules } = await import('./recording-rules.js');
        const { useListFilters } = await import('./list-filters.js');
        const { useFolders } = await import('./folders.js');
        const recordingRules = useRecordingRules({
            foldersEnabled: ref(true), canDeleteRecordings: ref(true), filterFolder: ref(''),
            currentView: ref('detail'), selectedRecording: ref({ id: 1, status: 'COMPLETED' }),
        });
        const listFilters = useListFilters({
            searchQuery: ref(''), filterTags: ref([]), filterSpeakers: ref(['a']), filterDatePreset: ref(''),
            filterDateRange: ref({ start: '', end: '' }), filterTextQuery: ref(''), filterStarred: ref(true),
            filterInbox: ref(false), filterAudioRemoved: ref(false), filterNeedsTranscription: ref(false),
            filterNeedsSummary: ref(false), filterNeedsSpeakers: ref(false), availableTags: ref([]),
            availableSpeakers: ref([1, 2, 3, 4, 5, 6]),
        });
        const folders = useFolders({
            recordings: ref([]), availableFolders: ref([{ id: 1 }]), filterFolder: ref(''), foldersEnabled: ref(true),
            selectedRecording: ref(null), showToast: () => {}, setGlobalError: () => {},
        });
        const names = { ...recordingRules, ...listFilters, ...folders };
        for (const name of ['isCompleted', 'isFailed', 'isTranscribing', 'isSummarizing', 'isProcessing',
            'isTranscriptNotReady', 'canEditRecording', 'canDeleteRecording', 'canDeleteAudio', 'canShareRecording',
            'canAssignFolder', 'canReprocessTranscription', 'canReprocessSummary', 'canTranslate',
            'hasTranscription', 'hasTranslation', 'canResetRecording',
            'hasReprocessActions', 'canRegenerateTitle', 'isVideoRecording', 'showsVideoMark', 'hasForeignFolder',
            'showsFolderChip', 'showsListFolderChip', 'showsListForeignFolder', 'hasListChips', 'listChipCount',
            'hasDetailChips', 'hasSharingBadge', 'isSharedOut', 'hasPublicLinks', 'recordingActionsShown',
            'listFiltersActive', 'listFilterCount', 'filterPanelCount', 'phoneFilterCount', 'showsTagFilterSearch',
            'showsSpeakerFilterSearch', 'showsFolderFilter', 'canIncludeSubfolders']) {
            expect(names, name).toHaveProperty(name);
        }
        // The bound rules read the page's settings
        expect(recordingRules.canAssignFolder({ id: 1 })).toBe(true);
        expect(recordingRules.canDeleteAudio({ id: 1, status: 'FAILED' })).toBe(true);
        expect(recordingRules.recordingActionsShown.value).toBe(true);
        expect(listFilters.listFiltersActive.value).toBe(true);
        expect(listFilters.listFilterCount.value).toBe(2);
        expect(listFilters.filterPanelCount.value).toBe(1);
        expect(listFilters.phoneFilterCount.value).toBe(1);
        expect(listFilters.showsSpeakerFilterSearch.value).toBe(true);
        expect(folders.showsFolderFilter.value).toBe(true);
    });
});

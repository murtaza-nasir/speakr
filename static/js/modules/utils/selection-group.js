/**
 * The master checkboxes of the sidebar list in selection mode: one for the
 * whole list and one in the header of each date group ("This week").
 */

/**
 * How much of a group is selected.
 * @param {Array} ids     ids of the recordings in the group
 * @param {Set} selected  ids currently selected
 * @returns {'none'|'some'|'all'}  'none' also for a group without recordings
 */
export function groupSelectionState(ids, selected) {
    let count = 0;
    for (const id of ids) if (selected.has(id)) count += 1;
    if (count === 0) return 'none';
    return count === ids.length ? 'all' : 'some';
}

/**
 * A click on the master checkbox of a group. A group that is selected in
 * full is cleared; any other group is selected in full. Recordings outside
 * the group keep their state.
 * @returns {Set} the new selection
 */
export function toggleGroup(ids, selected) {
    const next = new Set(selected);
    if (groupSelectionState(ids, selected) === 'all') {
        for (const id of ids) next.delete(id);
    } else {
        for (const id of ids) next.add(id);
    }
    return next;
}

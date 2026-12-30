/** The list of the version history: days, times and the tags of each version. */

const instant = (value) => new Date(value);
const dayOf = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());

export const clock = (value, locale) => instant(value).toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });

/**
 * The texts from the current one to the earliest one kept. The server lists
 * changes, each with the text from before the change. A row here is the text
 * after a change: `change` is what made the text, and `restore` is the id
 * that holds the text. The current text has no `restore`, the earliest no
 * `change`.
 */
export function snapshots(changes) {
    if (!changes.length) return [];
    return [...changes, null].map((change, index) => ({
        key: change ? change.id : 'earliest', change, restore: index ? changes[index - 1].id : null,
    }));
}

/** [{ key, label, rows }] with the newest day first, in the time of the browser. */
export function byDay(rows, { t, locale, now = new Date() }) {
    const days = [];
    for (const row of rows) {
        if (!row.change) {
            days.push({ key: 'earliest', label: '', rows: [row] });
            continue;
        }
        const day = dayOf(instant(row.change.changed_at));
        const last = days[days.length - 1];
        if (last && last.key === day.getTime()) {
            last.rows.push(row);
            continue;
        }
        const ago = Math.round((dayOf(now) - day) / 86400000);
        const label = ago === 0 ? t('versionHistory.today') : ago === 1 ? t('versionHistory.yesterday')
            : day.toLocaleDateString(locale, { month: 'long', day: 'numeric', ...(day.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }) });
        days.push({ key: day.getTime(), label, rows: [row] });
    }
    return days;
}

/** [{ key, text, icon }] for what the change was, and who made it when it was not the user. */
export function tagsOf({ change, restore }, t) {
    const tags = restore ? [] : [{ key: 'current', text: t('versionHistory.current') }];
    if (!change) return tags;
    tags.push(...change.kinds.map((kind) => ({ key: kind, text: t(`versionHistory.kinds.${kind}`) })));
    if (change.token) tags.push({ key: 'who', icon: 'fa-plug', text: change.token });
    else if (change.by && !change.by_me) tags.push({ key: 'who', icon: 'fa-user', text: change.by });
    return tags;
}

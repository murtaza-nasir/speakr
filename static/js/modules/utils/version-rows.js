/** The list of the version history: days, times and what replaced a version. */

const instant = (value) => new Date(value);
const dayOf = (date) => new Date(date.getFullYear(), date.getMonth(), date.getDate());

export const clock = (value, locale) => instant(value).toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });

/** [{ label, versions }] with the newest day first, in the time of the browser. */
export function byDay(versions, { t, locale, now = new Date() }) {
    const days = [];
    for (const version of versions) {
        const day = dayOf(instant(version.replaced_at));
        const last = days[days.length - 1];
        if (last && last.key === day.getTime()) {
            last.versions.push(version);
            continue;
        }
        const ago = Math.round((dayOf(now) - day) / 86400000);
        const label = ago === 0 ? t('versionHistory.today') : ago === 1 ? t('versionHistory.yesterday')
            : day.toLocaleDateString(locale, { month: 'long', day: 'numeric', ...(day.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }) });
        days.push({ key: day.getTime(), label, versions: [version] });
    }
    return days;
}

const ICONS = {
    edit: 'fa-pen', speakers: 'fa-user-tag', transcribe: 'fa-redo-alt', summarize: 'fa-sync-alt', restore: 'fa-clock-rotate-left',
};

/** { icon, text } for what replaced the version. */
export function replacedBy(version, t) {
    const text = (key, params) => t(`versionHistory.before.${key}`, params);
    if (version.token) return { icon: 'fa-plug', text: text('token', { name: version.token }) };
    const icon = ICONS[version.reason] || ICONS.edit;
    if (version.reason !== 'edit') return { icon, text: text(version.reason) };
    if (version.by_me) return { icon, text: text('mine') };
    return { icon, text: version.by ? text('edit', { name: version.by }) : text('unknown') };
}

/**
 * The rule editor of Account > Prompt options > Automatic transcript
 * corrections (#828): the stored text as rows and back, and the problems of
 * the rows.
 *
 * The rules are stored as text, one "original => replacement" per line, and
 * are parsed and checked on the server (src/services/transcript_corrections.py).
 * The checks here are the same ones, so a problem is shown on its row before
 * the form is sent.
 *
 * Pure functions, no DOM. The editor is wired in static/js/account/main.js;
 * its markup is in templates/account.html.
 */

/** The most rules the server accepts. */
export const MAX_RULES = 100;
/** The most characters on one side of a rule. */
export const MAX_TERM = 120;
/** The most characters of all rules as stored text. */
export const MAX_CHARACTERS = 8000;
/** The separator of the stored text. A side of a rule cannot contain it. */
export const SEPARATOR = '=>';

// The server refuses a line with one of these. A single-line input cannot
// hold a line break, but a pasted tab stays; it is read as a space.
const CONTROL = /[\x00-\x1f\x7f-\x9f\u2028\u2029]+/g;

/** One side of a rule as it is stored: control characters as spaces, no outer whitespace. */
export function cleanTerm(value) {
    return String(value == null ? '' : value).replace(CONTROL, ' ').trim();
}

// Characters as the server counts them: code points, not UTF-16 units.
const length = (text) => Array.from(text).length;

/**
 * The stored text as rows of { original, replacement }. Blank lines are
 * skipped. A line that is no rule is kept, with the text before the first
 * separator on the left and the rest on the right, so that nothing saved
 * disappears from the editor.
 */
export function parseRules(text) {
    const rows = [];
    for (const line of String(text == null ? '' : text).split(/\r?\n/)) {
        if (!line.trim()) continue;
        const at = line.indexOf(SEPARATOR);
        rows.push(at === -1
            ? { original: cleanTerm(line), replacement: '' }
            : { original: cleanTerm(line.slice(0, at)), replacement: cleanTerm(line.slice(at + SEPARATOR.length)) });
    }
    return rows;
}

const isBlank = (row) => !cleanTerm(row.original) && !cleanTerm(row.replacement);

/** The rows as stored text. A row with both sides empty is left out. */
export function serializeRules(rows) {
    return rows.filter((row) => !isBlank(row))
        .map((row) => `${cleanTerm(row.original)} ${SEPARATOR} ${cleanTerm(row.replacement)}`)
        .join('\n');
}

/** The number of rules: the rows that are not empty. */
export function countRules(rows) {
    return rows.filter((row) => !isBlank(row)).length;
}

/**
 * The problem of each row, or null: 'incomplete' (one side is empty),
 * 'separator' (a side contains "=>"), 'tooLong' (a side has more than
 * MAX_TERM characters) or 'duplicate' (an earlier row has the same
 * original; the comparison is exact, as the matching is). An empty row has
 * no problem: it is not saved.
 */
export function rowProblems(rows) {
    const seen = new Set();
    return rows.map((row) => {
        if (isBlank(row)) return null;
        const original = cleanTerm(row.original);
        const replacement = cleanTerm(row.replacement);
        if (!original || !replacement) return 'incomplete';
        if (original.includes(SEPARATOR) || replacement.includes(SEPARATOR)) return 'separator';
        if (length(original) > MAX_TERM || length(replacement) > MAX_TERM) return 'tooLong';
        if (seen.has(original)) return 'duplicate';
        seen.add(original);
        return null;
    });
}

/**
 * The problem of the list as a whole, or null: 'tooMany' (more than
 * MAX_RULES rules) or 'tooMuch' (the stored text has more than
 * MAX_CHARACTERS characters).
 */
export function listProblem(rows) {
    if (countRules(rows) > MAX_RULES) return 'tooMany';
    if (length(serializeRules(rows)) > MAX_CHARACTERS) return 'tooMuch';
    return null;
}

/** Whether a row can be added: the limit is not reached. */
export function canAddRule(rows) {
    return rows.length < MAX_RULES;
}

/**
 * The index of the row that a line number of a server error names. The
 * server counts the lines of the stored text from 1, and empty rows are
 * not part of that text. -1 when there is no such row.
 */
export function rowOfLine(rows, line) {
    const number = Number(line);
    if (!Number.isInteger(number) || number < 1) return -1;
    let seen = 0;
    for (let index = 0; index < rows.length; index += 1) {
        if (isBlank(rows[index])) continue;
        seen += 1;
        if (seen === number) return index;
    }
    return -1;
}

/**
 * The sides of a row that a problem is about, for marking the fields:
 * 'original', 'replacement' or both. None without a problem.
 */
export function problemSides(row, problem) {
    const terms = { original: cleanTerm(row.original), replacement: cleanTerm(row.replacement) };
    const sides = Object.keys(terms);
    switch (problem) {
        case 'incomplete': return sides.filter((side) => !terms[side]);
        case 'separator': return sides.filter((side) => terms[side].includes(SEPARATOR));
        case 'tooLong': return sides.filter((side) => length(terms[side]) > MAX_TERM);
        case 'duplicate': return ['original'];
        default: return [];
    }
}

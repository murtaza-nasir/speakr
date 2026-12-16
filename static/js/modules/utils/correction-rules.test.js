import { describe, it, expect } from 'vitest';
import {
    MAX_CHARACTERS, MAX_RULES, MAX_TERM, canAddRule, cleanTerm, countRules, listProblem, parseRules,
    problemSides, rowOfLine, rowProblems, serializeRules,
} from './correction-rules.js';

const row = (original, replacement) => ({ original, replacement });

describe('the stored text as rows', () => {
    it('reads one rule per line and skips blank lines', () => {
        expect(parseRules('Acme Labz => Acme Labs\r\n\r\n  Kora Lin  =>  Cora Lin \n')).toEqual([
            row('Acme Labz', 'Acme Labs'), row('Kora Lin', 'Cora Lin'),
        ]);
    });

    it('has no rows for nothing', () => {
        expect(parseRules('')).toEqual([]);
        expect(parseRules(null)).toEqual([]);
        expect(parseRules(undefined)).toEqual([]);
        expect(parseRules(' \n\t\n')).toEqual([]);
    });

    it('keeps a line that is no rule, so that nothing saved disappears', () => {
        expect(parseRules('no separator')).toEqual([row('no separator', '')]);
        expect(parseRules('a => b => c')).toEqual([row('a', 'b => c')]);
        expect(parseRules('=> b')).toEqual([row('', 'b')]);
    });

    it('reads terms without spaces around the separator and in any script', () => {
        expect(parseRules('C++=>C plus plus\n李名 => 李明')).toEqual([row('C++', 'C plus plus'), row('李名', '李明')]);
    });
});

describe('the rows as stored text', () => {
    it('writes one "original => replacement" per line', () => {
        expect(serializeRules([row('Acme Labz', 'Acme Labs'), row('Kora Lin', 'Cora Lin')]))
            .toBe('Acme Labz => Acme Labs\nKora Lin => Cora Lin');
    });

    it('leaves out empty rows and trims each side', () => {
        expect(serializeRules([row('', ''), row('  Kora  ', ' Cora '), row('   ', '\t')])).toBe('Kora => Cora');
        expect(serializeRules([])).toBe('');
        expect(serializeRules([row('', '')])).toBe('');
    });

    it('reads a pasted tab or line break as a space', () => {
        expect(cleanTerm('Acme\tLabz')).toBe('Acme Labz');
        expect(cleanTerm('Kora\r\nLin\u0000')).toBe('Kora Lin');
        expect(serializeRules([row('Acme\tLabz', 'Acme\u2028Labs')])).toBe('Acme Labz => Acme Labs');
    });

    it('gives back the same rows when read again', () => {
        const rows = [row('Acme Labz', 'Acme Labs'), row('C++', 'C plus plus'), row('李名', '李明'), row('a = b', '> c')];
        expect(parseRules(serializeRules(rows))).toEqual(rows);
    });
});

describe('the number of rules', () => {
    it('counts the rows that are not empty', () => {
        expect(countRules([])).toBe(0);
        expect(countRules([row('', ''), row('a', ''), row('', 'b'), row('c', 'd')])).toBe(3);
    });

    it('allows a new row below the limit', () => {
        const rows = Array.from({ length: MAX_RULES - 1 }, (_, i) => row(`a${i}`, 'b'));
        expect(canAddRule(rows)).toBe(true);
        expect(canAddRule([...rows, row('', '')])).toBe(false);
    });
});

describe('the problems of the rows', () => {
    it('finds none in complete rules and in empty rows', () => {
        expect(rowProblems([row('Acme Labz', 'Acme Labs'), row('', ''), row('  ', ' ')])).toEqual([null, null, null]);
    });

    it('names a row with one empty side', () => {
        expect(rowProblems([row('Kora', ''), row('', 'Cora'), row('Kora', '  ')]))
            .toEqual(['incomplete', 'incomplete', 'incomplete']);
    });

    it('names a row with the separator on either side', () => {
        expect(rowProblems([row('a => b', 'c'), row('a', 'b=>c'), row('a =', '> b')])).toEqual(['separator', 'separator', null]);
    });

    it('names a side over the limit, counted in characters', () => {
        const limit = 'x'.repeat(MAX_TERM);
        expect(rowProblems([row(limit, limit), row(`${limit}x`, 'b'), row('a', `${limit}x`)])).toEqual([null, 'tooLong', 'tooLong']);
        // An emoji is one character for the server, two UTF-16 units here.
        expect(rowProblems([row('😀'.repeat(MAX_TERM), 'b'), row('😀'.repeat(MAX_TERM + 1), 'b')])).toEqual([null, 'tooLong']);
    });

    it('names the later of two rows with the same original, compared exactly', () => {
        expect(rowProblems([row('Kora', 'Cora'), row('kora', 'Cora'), row(' Kora ', 'Korra'), row('Kora', 'Cora')]))
            .toEqual([null, null, 'duplicate', 'duplicate']);
    });

    it('reports an incomplete row before its other problems', () => {
        expect(rowProblems([row('a => b', '')])).toEqual(['incomplete']);
    });
});

describe('the fields a problem is about', () => {
    it('names the empty side of an incomplete row', () => {
        expect(problemSides(row('Kora', ' '), 'incomplete')).toEqual(['replacement']);
        expect(problemSides(row('', 'Cora'), 'incomplete')).toEqual(['original']);
    });

    it('names each side with the separator or over the limit', () => {
        expect(problemSides(row('a => b', 'c'), 'separator')).toEqual(['original']);
        expect(problemSides(row('a=>b', 'c=>d'), 'separator')).toEqual(['original', 'replacement']);
        expect(problemSides(row('a', 'x'.repeat(MAX_TERM + 1)), 'tooLong')).toEqual(['replacement']);
    });

    it('names the original of a duplicate, and nothing without a problem', () => {
        expect(problemSides(row('Kora', 'Cora'), 'duplicate')).toEqual(['original']);
        expect(problemSides(row('Kora', 'Cora'), null)).toEqual([]);
    });
});

describe('the problem of the whole list', () => {
    it('finds none within the limits', () => {
        expect(listProblem([])).toBe(null);
        expect(listProblem(Array.from({ length: MAX_RULES }, (_, i) => row(`a${i}`, 'b')))).toBe(null);
    });

    it('names more rules than the limit', () => {
        expect(listProblem(Array.from({ length: MAX_RULES + 1 }, (_, i) => row(`a${i}`, 'b')))).toBe('tooMany');
    });

    it('names a stored text over the limit', () => {
        // 67 rules of 120 + 4 + 120 characters and 66 line breaks: 16,414 characters.
        const long = (i) => String(i).padStart(3, '0') + 'x'.repeat(MAX_TERM - 3);
        const rows = Array.from({ length: 67 }, (_, i) => row(long(i), long(i)));
        expect(rowProblems(rows).every((problem) => problem === null)).toBe(true);
        expect(serializeRules(rows).length).toBeGreaterThan(MAX_CHARACTERS);
        expect(listProblem(rows)).toBe('tooMuch');
        expect(listProblem(rows.slice(0, 32))).toBe(null);
    });
});

describe('the row of a line in a server error', () => {
    const rows = [row('', ''), row('a', 'b'), row('', ''), row('c', ''), row('d', 'e')];

    it('counts the rows that are part of the stored text', () => {
        expect(rowOfLine(rows, 1)).toBe(1);
        expect(rowOfLine(rows, 2)).toBe(3);
        expect(rowOfLine(rows, '3')).toBe(4);
    });

    it('has no row for a line that is not there', () => {
        expect(rowOfLine(rows, 4)).toBe(-1);
        expect(rowOfLine(rows, 0)).toBe(-1);
        expect(rowOfLine(rows, null)).toBe(-1);
        expect(rowOfLine(rows, undefined)).toBe(-1);
        expect(rowOfLine(rows, 'x')).toBe(-1);
    });
});

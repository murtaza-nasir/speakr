/**
 * The main page's server-provided configuration, in one place.
 *
 * templates/index.html has the values in one JSON blob (#page-bootstrap),
 * typed: booleans, numbers, the list of output languages. A new value is
 * added to page_config in that template and read here.
 */

let cachedText = null;
let cachedConfig = {};

/**
 * The page configuration of `doc`, or {} for a page without one. The parsed
 * blob is kept while its text is unchanged, so a blob that is rewritten
 * after the page has loaded is used at the next read.
 */
export function getPageConfig(doc = document) {
    const text = doc?.getElementById?.('page-bootstrap')?.textContent;
    if (typeof text !== 'string' || !text.trim()) return {};
    if (text === cachedText) return cachedConfig;
    let config = {};
    try {
        const parsed = JSON.parse(text);
        if (parsed && typeof parsed === 'object') config = parsed;
    } catch (error) {
        console.error('The page configuration (#page-bootstrap) is not valid JSON:', error);
    }
    cachedText = text;
    cachedConfig = config;
    return config;
}

/** One config value by key (undefined when the page has none). */
export function pageConfigValue(key, doc = document) {
    return getPageConfig(doc)[key];
}

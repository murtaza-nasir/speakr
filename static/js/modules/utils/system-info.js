const SYSTEM_INFO_URL = '/api/system/info';

/** Fetch the public system-info payload for the signed-in user. */
export async function fetchSystemInfo(fetchImpl = fetch) {
    return await fetchImpl(SYSTEM_INFO_URL);
}

/** The footer version line shared by the account and admin pages. */
export function footerVersionText(version, year) {
    return `Speakr ${version} © ${year}`;
}

/**
 * Write the version line into #footer-text and the --footer-version-text CSS
 * variable read by .tab-footer::before.
 *
 * On the account page the CSS variable is only written while the footer
 * element exists; the admin page writes it either way.
 */
export function applyFooterVersion(version, year, { requireFooterText = false } = {}) {
    if (!version) return false;
    const footerText = document.getElementById('footer-text');
    if (requireFooterText && !footerText) return false;
    const value = footerVersionText(version, year);
    if (footerText) footerText.textContent = value;
    document.documentElement.style.setProperty(
        '--footer-version-text',
        `"${value.replace(/"/g, '\\"')}"`
    );
    return true;
}

/** Fetch /api/system/info and apply its version to the page footer. */
export async function updateFooterVersion(year, { requireFooterText = false, fetchImpl = fetch } = {}) {
    const response = await fetchSystemInfo(fetchImpl);
    if (!response.ok) return false;
    const data = await response.json();
    return applyFooterVersion(data.version, year, { requireFooterText });
}

/**
 * Closing the small popovers that open from a chip (the "More" list and the
 * hints of the metadata row, templates/themes/<theme>/detail-meta.html).
 *
 * An open popover closes on a press anywhere outside its chip and popover,
 * on Escape, and when closeAll() is called (another recording opened). The
 * press is caught on the document in the capture phase, before the page
 * handles it, so a press on the header, the sidebar or a menu closes the
 * popover as well as doing what it does. A full-screen backdrop under the
 * popover cannot do that: the header and the sidebar lie above it.
 */

export function createPopoverDismissal(doc = globalThis.document) {
    // key (the popover's open flag) -> { root, close }
    const open = new Map();

    const closeAll = () => {
        const entries = [...open.values()];
        open.clear();
        entries.forEach(({ close }) => close());
    };
    const onPointer = (event) => {
        for (const [key, { root, close }] of [...open]) {
            if (root && root.contains(event.target)) continue;
            open.delete(key);
            close();
        }
    };
    const onKey = (event) => {
        if (event.key === 'Escape' && open.size) closeAll();
    };
    if (doc) {
        doc.addEventListener('pointerdown', onPointer, true);
        doc.addEventListener('keydown', onKey);
    }

    return {
        /** Close `key`'s popover with `close` on a press outside `root`. */
        track(key, root, close) {
            open.set(key, { root, close });
        },
        /** The popover closed by other means (its own toggle). */
        release(key) {
            open.delete(key);
        },
        closeAll,
        get size() {
            return open.size;
        },
    };
}

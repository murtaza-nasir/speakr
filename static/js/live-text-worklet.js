/**
 * The sound of a running recording for live text, as mono blocks of samples
 * (modules/composables/live-text.js). Loaded with audioWorklet.addModule(), so
 * this file has no imports.
 */
class LiveTextTap extends AudioWorkletProcessor {
    process(inputs) {
        const channels = inputs[0];
        if (channels && channels.length && channels[0].length) {
            const mono = new Float32Array(channels[0].length);
            for (const channel of channels) {
                for (let i = 0; i < mono.length; i++) mono[i] += channel[i] / channels.length;
            }
            this.port.postMessage(mono, [mono.buffer]);
        }
        return true;
    }
}
registerProcessor('live-text-tap', LiveTextTap);

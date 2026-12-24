// Runs the original worklet on the scenes of render.cpp and compares the result
import { readFileSync } from "node:fs";

const [, , original, port] = process.argv;
const RATE = 48000, BLOCK = 128, BLOCKS = 1500;

const source = readFileSync(original, "utf8").match(/const workletSource = `([\s\S]*?)`;/)[1].replace("${VOICES}", "4");
let Turnstone;
new Function("AudioWorkletProcessor", "registerProcessor", "sampleRate", source)(
    class { port = { postMessage() {} }; }, (name, type) => { Turnstone = type; }, RATE);

const base = {
    shape: 0.5, pitch: 1, spread: 1.0013, sub: 0.45, noise: 0.0016, glide: 0.00864, cutoff: 518, reso: 0.5, amount: 0.48,
    attack: 0.0037, decay: 0.226, sustain: 0.3, release: 0.307, lfo: 0.23, depth: 0.3, echo: 0.35, space: 0.35,
    drive: 0.25, volume: 0.6, bpm: 110.4,
};
const scenes = [
    base,
    { ...base, shape: 0.1, pitch: 2, reso: 0.95, attack: 0.2, drive: 0.9, echo: 1, space: 1 },
    { ...base, shape: 0.9, noise: 0.5, glide: 0.4, cutoff: 6000, lfo: 12, depth: 1, bpm: 60 },
];

const bytes = readFileSync(port), actual = new Float32Array(bytes.buffer, bytes.byteOffset, bytes.length / 4);
let at = 0, ok = true;
scenes.forEach((set, i) => {
    const synth = new Turnstone();
    synth.set = set;
    let peak = 0, error = 0;
    for (let block = 0; block < BLOCKS; block++) {
        const note = 36 + Math.floor(block / 40) * 7 % 37;
        if (block < 1000 && block % 40 === 0) synth.noteOn(note);
        if (block < 1000 && block % 40 === 25) synth.noteOff(note);
        const out = [new Float32Array(BLOCK), new Float32Array(BLOCK)];
        synth.process([], [out]);
        for (const channel of out) for (const x of channel) {
            peak = Math.max(peak, Math.abs(x));
            error = Math.max(error, Math.abs(x - actual[at++]));
        }
    }
    const good = peak > 0.05 && error < 1e-4;
    ok &&= good;
    console.log(`scene ${i}: peak ${peak.toFixed(3)}, largest difference ${error.toExponential(1)} ${good ? "ok" : "FAILED"}`);
});
process.exit(ok ? 0 : 1);

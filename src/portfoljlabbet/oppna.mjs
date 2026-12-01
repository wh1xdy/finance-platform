// Öppnar tlock-krypterade order med samma bundle som webbläsaren använder.
// Användning: node oppna.mjs <tlock.min.js>  (stdin: JSON-lista med kryptotexter)
// Hämtar drand-rundorna från api.drand.sh och kontrollerar deras signaturer.
import fs from "node:fs";
import vm from "node:vm";

const kod = fs.readFileSync(process.argv[2], "utf8");
const ram = { console: { log() {}, warn() {}, error() {} }, fetch, TextEncoder, TextDecoder, Uint8Array,
  ArrayBuffer, DataView, crypto: globalThis.crypto, setTimeout, clearTimeout, URL, AbortController };
ram.globalThis = ram;
ram.window = ram;
vm.createContext(ram);
vm.runInContext(kod + "\n;globalThis.T = labbetTlock;", ram);

const chiffer = JSON.parse(fs.readFileSync(0, "utf8"));
// Nås inte drand ska ingenting registreras som misslyckat: avbryt i stället.
const svar = await fetch("https://api.drand.sh/52db9ba70e0cc0f6eaf7803dd07447a1f5477735fd3f661792ba94600c84e971/public/latest")
  .catch((e) => { console.error("drand kan inte nås: " + e); process.exit(2); });
if (!svar.ok) { console.error("drand svarade " + svar.status); process.exit(2); }
const ut = [];
for (const c of chiffer) {
  try {
    ut.push({ ok: true, text: await ram.T.oppna(c) });
  } catch (e) {
    ut.push({ ok: false, fel: String(e && e.message || e).slice(0, 200) });
  }
}
process.stdout.write(JSON.stringify(ut));

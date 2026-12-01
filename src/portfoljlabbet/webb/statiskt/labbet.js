// Filtrering av tabeller och förseglade order. Förseglingen sker här i webbläsaren:
// servern får bara kryptotexten, som kan öppnas först efter ordertiden (drand-rundan).
const LAGRING = "labbet-forseglade";

function lasLokalt() {
  try { return JSON.parse(localStorage.getItem(LAGRING) || "{}"); } catch { return {}; }
}

function sparaLokalt(id, order) {
  try {
    const alla = lasLokalt();
    alla[id] = order;
    localStorage.setItem(LAGRING, JSON.stringify(alla));
  } catch { /* privat läge: ordern fungerar ändå, den visas bara som förseglad */ }
}

function nyttOrderId() {
  const b = new Uint8Array(8);
  crypto.getRandomValues(b);
  return "f_" + [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
}

document.addEventListener("DOMContentLoaded", () => {
  for (const falt of document.querySelectorAll("input[data-filter]")) {
    const tabell = document.querySelector(falt.dataset.filter);
    if (!tabell) continue;
    const rader = [...tabell.tBodies[0].rows];
    falt.addEventListener("input", () => {
      const q = falt.value.trim().toLowerCase();
      for (const r of rader) r.hidden = q && !r.textContent.toLowerCase().includes(q);
    });
  }

  const lokala = lasLokalt();
  for (const el of document.querySelectorAll("[data-forseglad]")) {
    const o = lokala[el.dataset.forseglad];
    if (o) el.textContent = `${o.sida === "kop" ? "Köp" : "Sälj"} ${o.antal} ${o.ticker} (förseglad)`;
  }

  const form = document.getElementById("orderformular");
  if (!form) return;
  const status = document.getElementById("orderstatus");
  const tillatna = new Set([...document.querySelectorAll("#tickers option")].map((o) => o.value));
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const ticker = form.querySelector("#ticker").value.trim().toUpperCase();
    const antal = Number(form.querySelector("#antal").value);
    const sida = form.querySelector("input[name=sida_lokal]:checked").value;
    if (!tillatna.has(ticker)) { status.textContent = `${ticker || "Aktien"} finns inte i ligans urval. Välj ur listan.`; return; }
    if (!Number.isInteger(antal) || antal < 1) { status.textContent = "Antal ska vara ett heltal, minst 1."; return; }
    if (!window.labbetTlock) { status.textContent = "Krypteringen har inte laddats. Ladda om sidan."; return; }
    const orderId = nyttOrderId();
    const runda = Number(form.dataset.runda);
    const klartext = JSON.stringify({ liga_id: form.dataset.liga, anvandare_id: form.dataset.anvandare,
                                      order_id: orderId, ticker, sida, antal });
    status.textContent = "Förseglar …";
    try {
      const chiffer = await window.labbetTlock.forsegla(runda, klartext);
      form.elements.order_id.value = orderId;
      form.elements.runda.value = String(runda);
      form.elements.chiffer.value = chiffer;
      sparaLokalt(orderId, { ticker, sida, antal });
      for (const el of form.querySelectorAll("#ticker, #antal, input[name=sida_lokal]")) el.disabled = true;
      form.submit();
    } catch (err) {
      status.textContent = "Kunde inte försegla ordern: " + err;
    }
  });
});

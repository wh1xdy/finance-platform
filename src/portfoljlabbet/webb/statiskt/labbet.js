// Sharpe: grafer, nedräkning, sökfilter och orderpanel. Allt fungerar att läsa utan
// JavaScript; order kräver det eftersom de förseglas här i webbläsaren och servern
// bara får kryptotexten (tlock mot drand, se forsegling.py).
"use strict";

const LAGRING = "labbet-forseglade";
const tal = (v, d = 2) => v.toLocaleString("sv-SE", { minimumFractionDigits: d, maximumFractionDigits: d }).replace("-", "−");
const kr = (v, d = 2) => `${tal(v, d)} kr`;
const MANADER = ["jan", "feb", "mars", "apr", "maj", "juni", "juli", "aug", "sep", "okt", "nov", "dec"];
const DAGAR = ["sön", "mån", "tis", "ons", "tors", "fre", "lör"];

function datum(iso) {
  if (!/^\d{4}-\d\d-\d\d/.test(iso)) return iso;
  const d = new Date(iso + "T12:00:00");
  const ar = d.getFullYear() === new Date().getFullYear() ? "" : ` ${d.getFullYear()}`;
  return `${DAGAR[d.getDay()]} ${d.getDate()} ${MANADER[d.getMonth()]}${ar}`;
}

function lasLokalt() {
  try { return JSON.parse(localStorage.getItem(LAGRING) || "{}"); } catch { return {}; }
}
function sparaLokalt(id, order) {
  try { const a = lasLokalt(); a[id] = order; localStorage.setItem(LAGRING, JSON.stringify(a)); } catch { /* privat läge */ }
}
function nyttOrderId() {
  const b = new Uint8Array(8);
  crypto.getRandomValues(b);
  return "f_" + [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
}

// ---------- sökfilter ----------
function filter() {
  for (const falt of document.querySelectorAll("input[data-filter]")) {
    const lista = document.querySelector(falt.dataset.filter);
    if (!lista) continue;
    const rader = [...lista.querySelectorAll("[data-sok], tbody tr")];
    const tomt = document.querySelector("[data-inga-traffar]");
    // "take two" hittar "Take-Two", "volvo b" hittar "VOLV B": skiljetecken räknas som mellanslag.
    const norm = (s) => s.toLowerCase().replace(/[^0-9a-zåäöæøéü]+/g, " ").trim();
    const kor = () => {
      const q = norm(falt.value);
      let synliga = 0;
      for (const r of rader) {
        const text = norm(r.dataset.sok || r.textContent);
        const traff = !q || text.includes(q) || text.replace(/ /g, "").includes(q.replace(/ /g, ""));
        r.hidden = !traff;
        if (traff) synliga++;
      }
      if (tomt) tomt.hidden = synliga > 0;
    };
    falt.addEventListener("input", kor);
    falt.addEventListener("keydown", (e) => {
      if (e.key !== "Enter") return;
      const forsta = rader.find((r) => !r.hidden)?.querySelector("a");
      if (forsta) { e.preventDefault(); forsta.click(); }
    });
    kor();
  }
}

// ---------- nedräkning till ordertiden ----------
function nedrakning() {
  for (const el of document.querySelectorAll("[data-ordertid]")) {
    const mal = new Date(el.dataset.ordertid).getTime();
    const ut = el.querySelector("[data-nedrakning]");
    const uppdatera = () => {
      const kvar = mal - Date.now();
      if (kvar <= 0) { ut.textContent = "stängd"; el.classList.remove("snart"); return; }
      const min = Math.floor(kvar / 60000);
      const h = Math.floor(min / 60);
      ut.textContent = h >= 24 ? `om ${Math.floor(h / 24)} d` : h > 0 ? `om ${h} h${min % 60 ? ` ${min % 60} min` : ""}` : `om ${min} min`;
      el.classList.toggle("snart", kvar < 30 * 60000);
    };
    uppdatera();
    setInterval(uppdatera, 20000);
  }
}

// ---------- förseglade order visas för den som lade dem ----------
function forseglade() {
  const lokala = lasLokalt();
  for (const el of document.querySelectorAll("[data-forseglad]")) {
    const o = lokala[el.dataset.forseglad];
    if (o) el.textContent = `${o.sida === "kop" ? "Köp" : "Sälj"} ${o.antal} st ${o.ticker} (förseglad)`;
  }
}

// ---------- grafer: värdet under fingret ----------
function grafer() {
  for (const fig of document.querySelectorAll("figure[data-graf]")) {
    const d = JSON.parse(fig.dataset.graf);
    const yta = fig.querySelector(".g-yta-wrap");
    const markor = fig.querySelector(".g-markor");
    const sektion = fig.closest("section") || document;
    const vardeEl = sektion.querySelector("[data-graf-varde]");
    const datumEl = sektion.querySelector("[data-graf-datum]");
    const original = [vardeEl?.innerHTML, datumEl?.textContent];
    const n = d.datum.length;
    const punkter = d.serier.map((s) => {
      const p = document.createElement("span");
      p.className = "g-punkt";
      p.hidden = true;
      if (d.serier.length > 1) p.style.borderColor = `var(--${s.klass})`;
      yta.appendChild(p);
      return p;
    });
    const fmt = (v) => d.format === "kr" ? kr(v, 0) : d.format === "index" ? tal(v, 1) : tal(v, 2);
    const visa = (e) => {
      const r = yta.getBoundingClientRect();
      const andel = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
      const i = n === 1 ? 0 : Math.round(andel * (n - 1));
      const x = n === 1 ? 0.5 : i / (n - 1);
      markor.setAttribute("x1", x * 1000);
      markor.setAttribute("x2", x * 1000);
      fig.classList.add("aktiv");
      d.serier.forEach((s, k) => {
        const y = (d.hi - s.y[i]) / (d.hi - d.lo);
        punkter[k].hidden = false;
        punkter[k].style.left = `${x * 100}%`;
        punkter[k].style.top = `${y * 100}%`;
      });
      if (vardeEl) {
        vardeEl.textContent = d.serier.length === 1 ? fmt(d.serier[0].y[i])
          : d.serier.map((s) => `${s.namn} ${fmt(s.y[i])}`).join(" · ");
      }
      if (datumEl) datumEl.textContent = datum(d.datum[i]);
    };
    const gom = () => {
      fig.classList.remove("aktiv");
      punkter.forEach((p) => { p.hidden = true; });
      if (vardeEl) vardeEl.innerHTML = original[0];
      if (datumEl) datumEl.textContent = original[1];
    };
    yta.addEventListener("pointermove", visa);
    yta.addEventListener("pointerdown", visa);
    yta.addEventListener("pointerleave", gom);
    yta.addEventListener("pointercancel", gom);
  }
}

// ---------- orderpanelen ----------
function orderpanel() {
  const form = document.getElementById("orderformular");
  if (!form) return;
  const ds = form.dataset;
  const kurs = Number(ds.kurs), slip = Number(ds.slippage) / 10000, court = Number(ds.courtage) / 10000;
  const fx = ds.valuta === "SEK" ? 1 : Number(ds.fx), vx = Number(ds.vaxling || 0) / 10000;
  const kassa = Number(ds.kassa), innehav = Number(ds.innehav || 0);
  const mangd = form.querySelector("#mangd");
  const status = document.getElementById("orderstatus");
  const knapp = form.querySelector("[data-skicka]");
  const ut = (k) => form.querySelector(`[data-u="${k}"]`);
  const sida = () => form.querySelector("input[name=sida_lokal]:checked").value;
  const enhet = () => form.querySelector("input[name=enhet]:checked").value;
  const standardStatus = status.textContent;
  let bekraftad = false;

  const antal = () => {
    const v = Number(String(mangd.value).replace(",", "."));
    if (!Number.isFinite(v) || v <= 0 || !kurs || !fx) return 0;
    if (enhet() === "antal") return Math.floor(v);
    const per = sida() === "kop" ? kurs * fx * (1 + slip) * (1 + court + vx) : kurs * fx * (1 - slip);
    return Math.floor(v / per);
  };

  const rakna = () => {
    bekraftad = false;
    form.classList.remove("bekrafta");
    form.classList.toggle("salj", sida() === "salj");
    form.classList.toggle("kop", sida() === "kop");
    form.querySelector("[data-mangd-etikett]").textContent = enhet() === "antal" ? "Antal aktier" : "Belopp i kronor";
    mangd.step = enhet() === "antal" ? "1" : "any";
    const allt = form.querySelector("[data-allt]");
    if (allt) allt.hidden = sida() !== "salj";
    for (const b of form.querySelectorAll("[data-andel]")) b.hidden = sida() !== "kop";
    const q = antal();
    const pris = sida() === "kop" ? kurs * (1 + slip) : kurs * (1 - slip);
    const brutto = q * pris * fx;
    const c = brutto * court;
    const v = brutto * vx;
    const total = sida() === "kop" ? brutto + c + v : brutto - c - v;
    ut("antal").textContent = q ? `${q} st` : "–";
    ut("slippage").textContent = q ? kr(q * kurs * slip * fx) : "–";
    ut("courtage").textContent = q ? kr(c) : "–";
    if (ut("vaxling")) ut("vaxling").textContent = q ? kr(v) : "–";
    ut("summa-etikett").textContent = sida() === "kop" ? "Att betala, ungefär" : "Du får, ungefär";
    ut("summa").textContent = q ? kr(total) : "–";
    ut("kassa").textContent = kr(sida() === "kop" ? kassa - total : kassa + total);
    const varning = ut("varning");
    let text = "";
    if (sida() === "kop" && total > kassa) text = "Kassan räcker inte. Ordern fylls bara så långt kassan räcker vid stängningen.";
    if (sida() === "salj" && q > innehav) text = `Du äger ${innehav} st. Ordern fylls bara med det du äger.`;
    if (enhet() === "belopp" && mangd.value && !q) text = "Beloppet räcker inte till en hel aktie.";
    varning.textContent = text;
    varning.hidden = !text;
    knapp.textContent = sida() === "kop" ? "Förhandsgranska köp" : "Förhandsgranska sälj";
    knapp.disabled = !q;
    status.textContent = standardStatus;
  };

  form.addEventListener("input", rakna);
  form.addEventListener("change", rakna);
  for (const b of form.querySelectorAll("[data-andel]")) {
    b.addEventListener("click", () => {
      form.querySelector("input[name=enhet][value=belopp]").checked = true;
      mangd.value = Math.floor(kassa * Number(b.dataset.andel));
      rakna();
    });
  }
  form.querySelector("[data-allt]")?.addEventListener("click", () => {
    form.querySelector("input[name=enhet][value=antal]").checked = true;
    mangd.value = innehav;
    rakna();
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = antal();
    if (!q) return;
    const s = sida();
    if (!bekraftad) {
      bekraftad = true;
      form.classList.add("bekrafta");
      if (ds.lopande) {
        knapp.textContent = `${s === "kop" ? "Köp" : "Sälj"} ${q} st ${ds.ticker}`;
        status.textContent = "Kontrollera ordern. Den fylls efter ungefär en minut och kan inte ångras.";
      } else {
        knapp.textContent = `Försegla och ${s === "kop" ? "köp" : "sälj"} ${q} st ${ds.ticker}`;
        status.textContent = "Kontrollera ordern. Den går att makulera fram till ordertiden.";
      }
      knapp.focus();
      return;
    }
    if (ds.lopande) {
      knapp.disabled = true;
      form.elements.sida.value = s;
      form.elements.antal.value = String(q);
      for (const el of form.querySelectorAll("#mangd, input[name=sida_lokal], input[name=enhet]")) el.disabled = true;
      form.submit();
      return;
    }
    if (!window.labbetTlock) { status.textContent = "Krypteringen har inte laddats. Ladda om sidan."; return; }
    knapp.disabled = true;
    status.textContent = "Förseglar …";
    const orderId = nyttOrderId();
    const runda = Number(ds.runda);
    const klartext = JSON.stringify({ liga_id: ds.liga, anvandare_id: ds.anvandare, order_id: orderId,
                                      ticker: ds.ticker, sida: s, antal: q });
    try {
      const chiffer = await window.labbetTlock.forsegla(runda, klartext);
      form.elements.order_id.value = orderId;
      form.elements.runda.value = String(runda);
      form.elements.chiffer.value = chiffer;
      sparaLokalt(orderId, { ticker: ds.ticker, sida: s, antal: q });
      for (const el of form.querySelectorAll("#mangd, input[name=sida_lokal], input[name=enhet]")) el.disabled = true;
      form.submit();
    } catch (err) {
      knapp.disabled = false;
      status.textContent = "Kunde inte försegla ordern: " + err;
    }
  });
  rakna();
}

// ---------- live-ställning ----------
function live() {
  const sektion = document.querySelector("[data-live]");
  if (!sektion) return;
  const lista = sektion.querySelector("[data-live-lista]");
  const status = sektion.querySelector("[data-live-status]");
  const procent = (v, d) => `${v > 0 ? "+" : ""}${tal(v * 100, d)} %`;
  const riktning = (v) => (v > 1e-12 ? "upp" : v < -1e-12 ? "ned" : "oforandrad");
  const cell = (klass, text) => { const s = document.createElement("span"); s.className = klass; s.textContent = text; return s; };
  let senast = 0;
  const hamta = async () => {
    if (document.hidden || Date.now() - senast < 50000) return;
    senast = Date.now();
    try {
      const r = await fetch(sektion.dataset.live, { credentials: "same-origin" });
      if (!r.ok) throw new Error(r.status);
      const d = await r.json();
      lista.replaceChildren(...d.rader.map((rad) => {
        const li = document.createElement("li");
        if (rad.egen) li.className = "egen";
        const namn = cell("namn", rad.namn);
        if (rad.egen) { const du = cell("dampad", " (du)"); namn.append(du); }
        li.append(namn, cell("varde tal", kr(rad.varde, 0)),
                  cell(`idag tal ${riktning(rad.idag)}`, procent(rad.idag, 2)),
                  cell(`start tal ${riktning(rad.sedan_start)}`, procent(rad.sedan_start, 1)));
        return li;
      }));
      const kl = d.kurstid ? new Date(d.kurstid).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" }) : null;
      sektion.classList.toggle("oppet", d.oppet.length > 0);
      status.textContent = d.fel ? "kunde inte hämta kurser" : `${d.oppet.length ? "live" : "stängt"}${kl ? ` · ${kl}` : ""}`;
      status.title = d.oppet.length ? `${d.oppet.join(" och ")} har öppet` : "Börserna är stängda";
    } catch {
      status.textContent = "kunde inte uppdatera just nu";
    }
  };
  hamta();
  setInterval(hamta, 60000);
  document.addEventListener("visibilitychange", hamta);
}

// ---------- aktielistan minns sitt urval ----------
// Fliken Aktier (och tillbaka-länken) öppnar samma sortering och screening som sist.
function urval() {
  const nyckel = (vag) => `labbet-urval:${vag}`;
  if (/\/aktier$/.test(location.pathname)) {
    try { localStorage.setItem(nyckel(location.pathname), location.search); } catch { /* privat läge */ }
  }
  for (const a of document.querySelectorAll('a[href$="/aktier"]')) {
    let sparad = "";
    try { sparad = localStorage.getItem(nyckel(a.getAttribute("href"))) || ""; } catch { /* privat läge */ }
    if (sparad) a.setAttribute("href", a.getAttribute("href") + sparad);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  urval();
  filter();
  nedrakning();
  forseglade();
  grafer();
  orderpanel();
  live();
});

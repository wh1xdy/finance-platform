// Filtrering av tabeller. Allt annat fungerar utan JavaScript.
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
});

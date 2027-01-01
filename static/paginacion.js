/* Client-side pagination preserves DOM nodes, form state and full financial totals. */
(() => {
  const pageSizes = [10, 15, 25, 50];
  function setup(container) {
    const ctl = document.createElement("nav");
    ctl.className = "paginacion";
    ctl.setAttribute("aria-label", "Paginación de " + (container.dataset.paginate || "movimientos"));
    const status = document.createElement("span");
    status.className = "pagina-rango";
    status.setAttribute("role", "status");
    const pageGroup = document.createElement("div");
    pageGroup.className = "pagina-controls";
    const sizeLabel = document.createElement("label");
    sizeLabel.textContent = "Por página";
    const size = document.createElement("select");
    pageSizes.forEach(n => { const opt = document.createElement("option"); opt.value = String(n); opt.textContent = String(n); size.append(opt); });
    size.value = "15";
    sizeLabel.append(size);
    const previous = document.createElement("button");
    previous.type = "button";
    previous.textContent = "‹ Anterior";
    const pageText = document.createElement("span");
    pageText.className = "pagina-numero";
    const next = document.createElement("button");
    next.type = "button";
    next.textContent = "Siguiente ›";
    pageGroup.append(sizeLabel, previous, pageText, next);
    ctl.append(status, pageGroup);
    const anchor = container.tagName === "TBODY" ? (container.closest(".table-wrap") || container.closest("table")) : container;
    anchor.after(ctl);
    let page = 1;
    function render(reset = false) {
      if (reset) page = 1;
      const items = Array.from(container.children).filter(el => el.hasAttribute("data-page-item"));
      const matching = items.filter(el => el.dataset.filterHidden !== "true");
      const perPage = Number(size.value) || 15;
      const pages = Math.max(1, Math.ceil(matching.length / perPage));
      page = Math.max(1, Math.min(page, pages));
      const offset = (page - 1) * perPage;
      const visible = new Set(matching.slice(offset, offset + perPage));
      items.forEach(el => { el.hidden = !visible.has(el); });
      status.textContent = matching.length ? (offset + 1) + "–" + Math.min(offset + perPage, matching.length) + " de " + matching.length : "0 movimientos";
      pageText.textContent = page + " / " + pages;
      previous.disabled = page === 1;
      next.disabled = page === pages;
      // No controls when an unfiltered, short list cannot be paginated.
      ctl.hidden = items.length <= 15 && matching.length === items.length && size.value === "15";
    }
    previous.addEventListener("click", () => { page--; render(); });
    next.addEventListener("click", () => { page++; render(); });
    size.addEventListener("change", () => render(true));
    container.addEventListener("finanzas:filter", () => render(true));
    // Quick-add in Resumen replaces the body when date changes; paginate the fresh rows.
    new MutationObserver(() => render(true)).observe(container, {childList:true});
    render();
  }
  function init() { document.querySelectorAll("[data-paginate]").forEach(setup); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, {once:true});
  else init();
})();

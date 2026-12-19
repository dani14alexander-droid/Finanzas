const chileDateParts = new Intl.DateTimeFormat("en-CA", {
  day: "2-digit",
  month: "2-digit",
  timeZone: "America/Santiago",
  year: "numeric",
}).formatToParts(new Date());
const chileDate = Object.fromEntries(
  chileDateParts.filter((part) => part.type !== "literal").map((part) => [part.type, part.value])
);
const todayInChile = `${chileDate.year}-${chileDate.month}-${chileDate.day}`;

const currentPath = window.location.pathname.replace(/\/+$/, "") || "/";
const currentSection = currentPath.startsWith("/automatizacion") || currentPath.startsWith("/gastos-fijos")
  ? "/automatizacion"
  : currentPath.startsWith("/deudas")
    ? "/deudas"
    : currentPath.startsWith("/resumen")
      ? "/resumen"
      : currentPath.startsWith("/planificacion")
        ? "/planificacion"
        : currentPath.startsWith("/macrocategorias")
          ? "/macrocategorias"
          : currentPath.startsWith("/historico")
            ? "/historico"
            : currentPath === "/" || currentPath.startsWith("/agregar") || currentPath.startsWith("/editar/")
              ? "/"
              : "";

document.querySelectorAll(".topbar nav a").forEach((link) => {
  const linkPath = new URL(link.href, window.location.origin).pathname.replace(/\/+$/, "") || "/";
  if (currentSection && linkPath === currentSection) {
    link.setAttribute("aria-current", "page");
  }
});

const displayDate = (value) => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || "");
  return match ? `${match[3]}-${match[2]}-${match[1]}` : "";
};

const initializeDateFields = (root = document) => {
  root.querySelectorAll('input[type="date"]:not([data-date-initialized])').forEach((dateInput) => {
    dateInput.dataset.dateInitialized = "true";
    if (!dateInput.value && !dateInput.hasAttribute("data-allow-empty")) {
      dateInput.value = todayInChile;
    }
    const wrapper = document.createElement("span");
    wrapper.className = "date-control";
    const textInput = document.createElement("input");
    textInput.type = "text";
    textInput.className = "date-text";
    textInput.inputMode = "numeric";
    textInput.placeholder = "dd-mm-aaaa";
    textInput.maxLength = 10;
    textInput.autocomplete = "off";
    textInput.required = dateInput.required;
    textInput.disabled = dateInput.disabled;
    if (dateInput.hasAttribute("form")) textInput.setAttribute("form", dateInput.getAttribute("form"));
    if (dateInput.hasAttribute("aria-label")) textInput.setAttribute("aria-label", dateInput.getAttribute("aria-label"));
    textInput.value = displayDate(dateInput.value);
    dateInput.required = false;
    dateInput.classList.add("date-native");
    dateInput.setAttribute("aria-label", "Seleccionar fecha en el calendario");
    const icon = document.createElement("span");
    icon.className = "date-calendar-icon";
    icon.setAttribute("aria-hidden", "true");
    icon.textContent = "📅";
    dateInput.before(wrapper);
    wrapper.append(textInput, icon, dateInput);

    textInput.addEventListener("input", () => {
      const digits = textInput.value.replace(/\D/g, "").slice(0, 8);
      textInput.value = [digits.slice(0, 2), digits.slice(2, 4), digits.slice(4)].filter(Boolean).join("-");
      dateInput.value = digits.length === 8 ? `${digits.slice(4)}-${digits.slice(2, 4)}-${digits.slice(0, 2)}` : "";
      textInput.setCustomValidity(digits && (digits.length !== 8 || !dateInput.value) ? "Ingresa una fecha válida en formato dd-mm-aaaa." : "");
    });
    const syncFromCalendar = () => {
      textInput.value = displayDate(dateInput.value);
      textInput.setCustomValidity("");
    };
    dateInput.addEventListener("input", syncFromCalendar);
    dateInput.addEventListener("change", syncFromCalendar);
    textInput.addEventListener("change", () => {
      if (textInput.validity.valid) dateInput.dispatchEvent(new Event("change", { bubbles: true }));
    });
    dateInput.addEventListener("click", () => {
      if (typeof dateInput.showPicker === "function") {
        try { dateInput.showPicker(); } catch { /* El navegador puede abrirlo por sí mismo. */ }
      }
    });
  });
};
initializeDateFields();

document.addEventListener("input", (event) => {
  const input = event.target;
  if (!input.matches?.('input[type="number"][name="monto"], input[type="number"][name="monto_pago"], input[type="number"][name="sub_monto"], input[type="number"][name="parte_monto"], input[type="number"][name="parte_monto_fijo"]')) return;
  const value = input.value;
  input.setCustomValidity(value && !Number.isInteger(Number(value)) ? "Ingresa un monto en pesos enteros, sin decimales." : "");
});

document.querySelectorAll("[data-fixed-split-form]").forEach((form) => {
  const list = form.querySelector("[data-fixed-split-list]");
  const template = form.querySelector("[data-fixed-part-template]");
  const feedback = form.querySelector("[data-split-feedback]");
  const refreshTotal = () => {
    if (!feedback || !list) return;
    const total = Array.from(list.querySelectorAll("[data-split-amount]"))
      .reduce((sum, input) => sum + Math.round((Number(input.value) || 0) * 100), 0);
    const original = Math.round(Number(feedback.dataset.original) * 100);
    const money = new Intl.NumberFormat("es-CL", { style: "currency", currency: "CLP", maximumFractionDigits: 2 });
    feedback.textContent = `Suma de las partes: ${money.format(total / 100)} · Monto original: ${money.format(original / 100)}${total === original ? " · Los montos coinciden" : " · Ajusta la diferencia antes de guardar"}`;
  };
  const refreshRemoveButtons = () => {
    const parts = list.querySelectorAll(".split-part");
    parts.forEach((part) => {
      const button = part.querySelector("[data-remove-fixed-part]");
      if (button) button.disabled = parts.length <= 2;
    });
  };
  form.querySelector("[data-add-fixed-part]")?.addEventListener("click", () => {
    if (list.querySelectorAll(".split-part").length >= 10) return;
    const part = template.content.firstElementChild.cloneNode(true);
    list.append(part);
    refreshRemoveButtons();
    refreshTotal();
    part.querySelector('input[name="parte_descripcion"]')?.focus();
  });
  list?.addEventListener("click", (event) => {
    const button = event.target.closest("[data-remove-fixed-part]");
    if (button && list.querySelectorAll(".split-part").length > 2) {
      button.closest(".split-part").remove();
      refreshRemoveButtons();
      refreshTotal();
    }
  });
  list?.addEventListener("input", (event) => {
    const part = event.target.closest(".split-part");
    const monthly = part?.querySelector("[data-split-monthly]");
    if (event.target.matches("[data-split-monthly]")) event.target.dataset.edited = "true";
    if (event.target.matches("[data-split-amount]") && monthly && !monthly.dataset.edited) monthly.value = event.target.value;
    if (event.target.matches("[data-split-amount]")) refreshTotal();
  });
  if (list) { refreshRemoveButtons(); refreshTotal(); }
});

const categoryListsByType = {
  Ahorro: "categorias-ahorro",
  Debo: "categorias-debo",
  Gasto: "categorias-gasto",
  Ingreso: "categorias-ingreso",
  "Me deben": "categorias-me-deben",
};

document.querySelectorAll("[data-category-list]").forEach((categoryInput) => {
  const form = categoryInput.form || categoryInput.closest("form");
  const typeSelect = form?.elements?.namedItem("tipo");
  const categoryPicker = document.createElement("select");
  categoryPicker.className = "category-picker";
  categoryPicker.setAttribute("aria-label", "Categorias sugeridas");

  const refreshCategoryPicker = (filterText = "") => {
    const listId = typeSelect
      ? categoryListsByType[typeSelect.value] || "categorias-todas"
      : categoryInput.getAttribute("list") || "categorias-todas";
    const dataList = document.getElementById(listId);
    const normalizedFilter = filterText.trim().toLocaleLowerCase("es");
    const categories = Array.from(dataList?.options || [])
      .map((option) => option.value)
      .filter((category) => category.toLocaleLowerCase("es").startsWith(normalizedFilter));

    categoryPicker.replaceChildren();
    const prompt = document.createElement("option");
    prompt.value = "";
    prompt.textContent = "Selecciona una categoria";
    categoryPicker.append(prompt);
    categories.forEach((category) => {
      const option = document.createElement("option");
      option.value = category;
      option.textContent = category;
      option.selected = categoryInput.value === category;
      categoryPicker.append(option);
    });

    const exactCategory = categories.find(
      (category) => category.toLocaleLowerCase("es") === normalizedFilter
    );
    if (exactCategory) {
      categoryPicker.value = exactCategory;
    } else if (normalizedFilter && categories.length) {
      categoryPicker.value = categories[0];
    }

    categoryInput.setAttribute("list", listId);
  };

  const updateCategoryList = () => {
    refreshCategoryPicker(categoryInput.value);
  };

  categoryInput.before(categoryPicker);
  categoryInput.placeholder = "O escribe otra categoria";
  refreshCategoryPicker();

  categoryPicker.addEventListener("change", () => {
    if (categoryPicker.value) {
      categoryInput.value = categoryPicker.value;
    }
  });
  categoryInput.addEventListener("input", () => {
    refreshCategoryPicker(categoryInput.value);
  });
  categoryInput.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && categoryPicker.value) {
      event.preventDefault();
      categoryInput.value = categoryPicker.value;
      refreshCategoryPicker(categoryInput.value);
    }
  });
  typeSelect?.addEventListener("change", updateCategoryList);
});

document.querySelectorAll(".auto-filter").forEach((form) => {
  const search = form.querySelector('input[type="search"]');
  const select = form.querySelector("select");

  if (search) {
    search.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        form.requestSubmit();
      }
    });
  }

  if (select) {
    select.addEventListener("change", () => form.requestSubmit());
  }
});

document.querySelectorAll(".add-row-button").forEach((button) => {
  const wrap = button.closest(".movement-table-wrap");
  const row = wrap?.querySelector(".inline-add-row");
  const rows = wrap?.querySelector("[data-movement-rows]");
  const dateInput = row?.querySelector('input[type="date"][name="fecha"]');
  const status = wrap?.closest("#movimientos")?.querySelector(".date-movements-status");
  let originalRows = row?.hidden ? rows?.innerHTML : null;
  let sequence = 0;

  const loadRows = async (fecha) => {
    if (!wrap || !rows) return;
    const requestId = ++sequence;
    const url = new URL(wrap.dataset.dateMovementsUrl, window.location.origin);
    url.searchParams.set("ciclo", wrap.dataset.ciclo || "");
    url.searchParams.set("q", wrap.dataset.busqueda || "");
    url.searchParams.set("tipo", wrap.dataset.tipo || "Todos");
    if (fecha) url.searchParams.set("fecha", fecha);
    rows.setAttribute("aria-busy", "true");
    if (status && fecha) {
      status.hidden = false;
      status.textContent = `Buscando movimientos del ${displayDate(fecha)}…`;
    }
    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error("No se pudieron cargar los movimientos");
      const html = await response.text();
      if (requestId !== sequence) return;
      rows.innerHTML = html;
      if (status && fecha) status.textContent = `Mostrando todos los movimientos del ${displayDate(fecha)}, sin aplicar búsqueda ni tipo.`;
      if (status && !fecha) status.hidden = true;
    } catch (error) {
      if (requestId === sequence && status) {
        status.hidden = false;
        status.textContent = "No se pudieron actualizar los movimientos. Inténtalo de nuevo.";
      }
    } finally {
      if (requestId === sequence) rows.removeAttribute("aria-busy");
    }
  };

  const saveDateInUrl = (fecha) => {
    const url = new URL(window.location.href);
    if (fecha) {
      url.searchParams.set("agregar", "1");
      url.searchParams.set("agregar_fecha", fecha);
    } else {
      url.searchParams.delete("agregar");
      url.searchParams.delete("agregar_fecha");
    }
    url.hash = "movimientos";
    window.history.replaceState(null, "", url);
  };

  button.addEventListener("click", () => {
    if (!row || !rows) return;
    row.hidden = !row.hidden;
    button.textContent = row.hidden ? "+" : "−";
    button.setAttribute("aria-expanded", String(!row.hidden));
    button.setAttribute("aria-label", row.hidden ? "Agregar movimiento" : "Cerrar agregar movimiento");
    if (!row.hidden) {
      if (originalRows === null) originalRows = rows.innerHTML;
      if (dateInput?.value) {
        saveDateInUrl(dateInput.value);
        loadRows(dateInput.value);
      }
      row.querySelector("input, select")?.focus();
    } else {
      sequence++;
      rows.removeAttribute("aria-busy");
      saveDateInUrl("");
      if (status) status.hidden = true;
      if (originalRows !== null) rows.innerHTML = originalRows;
      else loadRows("");
    }
  });
  dateInput?.addEventListener("change", () => {
    if (!row?.hidden && dateInput.value) {
      saveDateInUrl(dateInput.value);
      loadRows(dateInput.value);
    }
  });
  if (row && !row.hidden) {
    row.querySelector('[name="categoria"]')?.focus();
  }
});

document.querySelectorAll("[data-open-dialog]").forEach((button) => {
  button.addEventListener("click", () => {
    const dialog = document.getElementById(button.dataset.openDialog);
    if (!dialog) {
      return;
    }

    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "");
    }
    dialog.querySelector("input")?.focus();
  });
});

document.querySelectorAll("[data-close-dialog]").forEach((button) => {
  button.addEventListener("click", () => {
    button.closest("dialog")?.close();
  });
});

document.querySelectorAll("[data-confirm-delete]").forEach((form) => {
  form.addEventListener("submit", (event) => {
    if (!window.confirm("¿Eliminar esta deuda definitivamente?")) {
      event.preventDefault();
    }
  });
});

document.querySelectorAll("[data-debt-form]").forEach((form) => {
  const type = form.elements.namedItem("tipo");
  const mode = form.elements.namedItem("modalidad");
  const modeField = form.querySelector("[data-debt-mode]");
  const installmentsField = form.querySelector("[data-installments]");
  const existingExpense = form.elements.namedItem("gasto_ya_registrado");
  const existingExpenseField = form.querySelector("[data-existing-expense]");
  const sharedExpenseField = form.querySelector("[data-shared-expense]");
  const sharedExpenseSelect = form.elements.namedItem("gasto_asociado_id");
  const savingsFunding = form.elements.namedItem("origen_ahorro");
  const savingsFundingField = form.querySelector("[data-loan-savings]");

  const updateDebtFields = () => {
    const isPayable = type.value === "Debo";
    const hasInstallments = isPayable && mode.value === "Cuotas";
    modeField.hidden = !isPayable;
    installmentsField.hidden = !hasInstallments;
    const canLink = !isPayable && !form.hasAttribute("data-funded-by-savings");
    if (existingExpenseField) existingExpenseField.hidden = !canLink;
    if (existingExpense) existingExpense.disabled = !canLink;
    const isSharedExpense = canLink && Boolean(existingExpense?.checked);
    if (savingsFundingField) savingsFundingField.hidden = isPayable || isSharedExpense;
    if (savingsFunding) savingsFunding.disabled = isPayable || isSharedExpense;
    if (sharedExpenseField) {
      sharedExpenseField.hidden = !isSharedExpense;
    }
    if (sharedExpenseSelect) {
      sharedExpenseSelect.disabled = !isSharedExpense;
      sharedExpenseSelect.required = isSharedExpense;
    }
  };

  type.addEventListener("change", updateDebtFields);
  mode.addEventListener("change", updateDebtFields);
  existingExpense?.addEventListener("change", updateDebtFields);
  updateDebtFields();
});

document.querySelectorAll(".chart-canvas-wrap canvas, .pie-chart canvas").forEach((canvas) => {
  const wrap = canvas.closest(".chart-canvas-wrap, .pie-chart");
  if (!wrap) return;
  const debtDetail = canvas.id === "deudasPersonaChart" ? document.getElementById("deudas-chart-detail") : null;
  wrap.classList.add("chart-expandable");
  const button = document.createElement("button");
  button.type = "button";
  button.className = "chart-expand-button";
  button.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5"/></svg>';
  button.setAttribute("aria-label", "Ampliar gráfico");
  button.title = "Ampliar gráfico";
  button.setAttribute("aria-pressed", "false");
  const toggleChart = (expanded) => {
    wrap.classList.toggle("chart-expanded", expanded);
    if (debtDetail) {
      if (expanded) wrap.append(debtDetail);
      else wrap.after(debtDetail);
    }
    const label = expanded ? "Cerrar gráfico ampliado" : "Ampliar gráfico";
    button.setAttribute("aria-label", label);
    button.title = label;
    button.setAttribute("aria-pressed", String(expanded));
    button.querySelector("path").setAttribute("d", expanded ? "M6 6l12 12M18 6L6 18" : "M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5");
    requestAnimationFrame(() => {
      const chart = window.Chart?.getChart(canvas);
      if (!chart) return;
      if (wrap.classList.contains("pie-chart")) {
        const size = expanded ? Math.min(window.innerWidth - 64, 360) : window.innerWidth <= 380 ? 210 : window.innerWidth <= 720 ? 230 : 280;
        chart.resize(size, size);
      } else {
        chart.resize();
      }
    });
  };
  button.addEventListener("click", () => toggleChart(!wrap.classList.contains("chart-expanded")));
  button.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && wrap.classList.contains("chart-expanded")) toggleChart(false);
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth > 720 && wrap.classList.contains("chart-expanded")) toggleChart(false);
  });
  wrap.append(button);
});

const todayForDateLimit = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Santiago" }).format(new Date());
document.querySelectorAll('input[type="date"][name="fecha"], input[type="date"][name="fecha_pago"]').forEach((input) => {
  input.max = todayForDateLimit;
});

document.querySelectorAll(".cash-breakdown").forEach((breakdown) => {
  const form = breakdown.closest("form");
  const list = breakdown.querySelector("[data-cash-breakdown-list]");
  const template = breakdown.querySelector("[data-cash-breakdown-template]");
  const addButton = breakdown.querySelector("[data-add-cash]");
  const mainDate = form?.elements?.namedItem("fecha");
  const type = form?.elements?.namedItem("tipo");
  const category = form?.elements?.namedItem("categoria");
  const categoryPicker = form?.querySelector(".category-picker");
  const detailTitle = breakdown.querySelector("[data-detail-title]");
  const detailHelp = breakdown.querySelector("[data-detail-help]");

  const updateCashVisibility = () => {
    const normalizedCategory = category?.value.trim().toLocaleLowerCase("es");
    const isCashExpense =
      type?.value === "Gasto" &&
      normalizedCategory === "efectivo";
    const isFlexibleSaving =
      type?.value === "Ahorro" && normalizedCategory === "ahorro flexible";
    const isDetailedMovement = isCashExpense || isFlexibleSaving;
    breakdown.hidden = !isDetailedMovement;
    breakdown.querySelectorAll("input, button").forEach((control) => {
      control.disabled = !isDetailedMovement;
    });
    if (detailTitle) {
      detailTitle.textContent = isFlexibleSaving
        ? "Retiros del ahorro flexible"
        : "Desglose de gasto en efectivo";
    }
    if (detailHelp) {
      detailHelp.textContent = isFlexibleSaving
        ? "Registra aquí cada retiro y su destino. La suma no puede superar el ahorro."
        : "La suma del detalle no puede superar el monto total.";
    }
  };

  const setDefaultDate = (row) => {
    const dateInput = row.querySelector('input[name="sub_fecha"]');
    if (dateInput && !dateInput.value) {
      dateInput.value = mainDate?.value || "";
    }
  };

  addButton?.addEventListener("click", () => {
    const row = template.content.firstElementChild.cloneNode(true);
    setDefaultDate(row);
    list.append(row);
    initializeDateFields(row);
    row.querySelector('input[name="sub_categoria"]')?.focus();
  });

  list?.addEventListener("click", (event) => {
    const removeButton = event.target.closest("[data-remove-cash]");
    if (!removeButton) {
      return;
    }
    const rows = list.querySelectorAll(".cash-breakdown-row");
    const row = removeButton.closest(".cash-breakdown-row");
    if (rows.length > 1) {
      row.remove();
      return;
    }
    row.querySelectorAll("input[name]").forEach((input) => {
      input.value = input.name === "sub_fecha" ? mainDate?.value || "" : "";
    });
    row.querySelectorAll('input[type="date"]').forEach((input) => input.dispatchEvent(new Event("change")));
  });

  type?.addEventListener("change", updateCashVisibility);
  category?.addEventListener("input", updateCashVisibility);
  categoryPicker?.addEventListener("change", updateCashVisibility);
  updateCashVisibility();
});

document.querySelectorAll(".reason-dialog").forEach((dialog) => {
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) {
      dialog.close();
    }
  });
});

document.querySelectorAll(".history-chart .bar").forEach((bar) => {
  const showDetail = () => {
    const panel = bar.closest(".panel");
    const detail = panel?.querySelector(".bar-detail");
    if (!detail || !bar.dataset.detail) {
      return;
    }

    panel.querySelectorAll(".bar.active").forEach((item) => item.classList.remove("active"));
    bar.classList.add("active");

    const data = JSON.parse(bar.dataset.detail);
    const rows = data.items.length
      ? data.items
          .map(
            (item) => `
              <li>
                <span>${item.fecha}</span>
                <strong>${item.nombre}</strong>
                <b>${item.monto}</b>
              </li>
            `
          )
          .join("")
      : "<li><span>-</span><strong>Sin operaciones</strong><b>$0</b></li>";

    detail.innerHTML = `
      <h2>${data.titulo}</h2>
      <p class="detail-total">Total: ${data.total}</p>
      <ul>${rows}</ul>
    `;
    detail.hidden = false;
  };

  bar.addEventListener("click", showDetail);
  bar.addEventListener("keydown", (event) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      showDetail();
    }
  });
});

const moneyFormatter = new Intl.NumberFormat("es-CL", {
  currency: "CLP",
  maximumFractionDigits: 0,
  style: "currency",
});

const readChartData = (id) => {
  const node = document.getElementById(id);
  if (!node) {
    return null;
  }
  return JSON.parse(node.textContent);
};

const buildDoughnut = (canvasId, dataId) => {
  const canvas = document.getElementById(canvasId);
  const data = readChartData(dataId);
  if (!canvas || !data || !window.Chart || !window.ChartDataLabels) {
    return;
  }

  const total = data.values.reduce((sum, value) => sum + Number(value || 0), 0);
  Chart.register(ChartDataLabels);

  new Chart(canvas, {
    data: {
      datasets: [
        {
          backgroundColor: data.colors,
          borderColor: "#f8fafc",
          borderWidth: 2,
          data: data.values,
          hoverOffset: 6,
        },
      ],
      labels: data.labels,
    },
    options: {
      cutout: "58%",
      plugins: {
        datalabels: {
          color: "#ffffff",
          display: (context) => {
            const value = Number(context.dataset.data[context.dataIndex] || 0);
            return total > 0 && value / total >= 0.07;
          },
          font: {
            size: 13,
            weight: "800",
          },
          formatter: (value) => `${Math.round((Number(value || 0) / total) * 100)}%`,
          textStrokeColor: "rgba(0, 0, 0, 0.45)",
          textStrokeWidth: 3,
        },
        legend: {
          display: false,
        },
        tooltip: {
          callbacks: {
            label: (context) => {
              const value = Number(context.raw || 0);
              const pct = total ? Math.round((value / total) * 100) : 0;
              return `${context.label}: ${moneyFormatter.format(value)} (${pct}%)`;
            },
          },
        },
      },
      responsive: false,
    },
    type: "doughnut",
  });
};

buildDoughnut("gastosChart", "gastos-chart-data");
buildDoughnut("ingresosChart", "ingresos-chart-data");

const otherBreakdown = readChartData("gastos-chart-data")?.others || [];
document.querySelectorAll("[data-other-breakdown-trigger]").forEach((trigger) => {
  const panel = document.getElementById(trigger.getAttribute("aria-controls"));
  const list = panel?.querySelector("[data-other-breakdown-list]");
  const total = panel?.querySelector("[data-other-breakdown-total]");
  if (!panel || !list || !total) {
    return;
  }

  otherBreakdown.forEach((item) => {
    const row = document.createElement("li");
    const category = document.createElement("span");
    const amount = document.createElement("strong");
    category.textContent = item.categoria || "Sin categoría";
    amount.textContent = moneyFormatter.format(Number(item.monto || 0));
    row.append(category, amount);
    list.append(row);
  });
  total.textContent = moneyFormatter.format(
    otherBreakdown.reduce((sum, item) => sum + Number(item.monto || 0), 0),
  );

  trigger.addEventListener("click", () => {
    const isOpen = trigger.getAttribute("aria-expanded") === "true";
    trigger.setAttribute("aria-expanded", String(!isOpen));
    panel.hidden = isOpen;
    panel.closest(".charts-grid")?.classList.toggle("has-category-breakdown", !isOpen);
  });

  panel.querySelector("[data-other-breakdown-close]")?.addEventListener("click", () => {
    panel.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    panel.closest(".charts-grid")?.classList.remove("has-category-breakdown");
    trigger.focus();
  });
});

const renderDetailPanel = (panel, data) => {
  const rows = data.items.length
    ? data.items
        .map(
          (item) => `
            <li>
              <span>${item.fecha}</span>
              <strong>${item.nombre}</strong>
              <b>${item.monto}</b>
            </li>
          `
        )
        .join("")
    : "<li><span>-</span><strong>Sin operaciones</strong><b>$0</b></li>";

  panel.innerHTML = `
    <h2>${data.titulo}</h2>
    <p class="detail-total">Total: ${data.total}</p>
    <ul>${rows}</ul>
  `;
  panel.hidden = false;
};

const buildHistoryBar = (canvasId, dataId) => {
  const canvas = document.getElementById(canvasId);
  const data = readChartData(dataId);
  if (!canvas || !data || !window.Chart) {
    return;
  }

  new Chart(canvas, {
    data: {
      datasets: data.datasets.map((dataset) => ({
        backgroundColor: dataset.color,
        borderRadius: 4,
        data: dataset.values,
        label: dataset.label,
      })),
      labels: data.labels,
    },
    options: {
      maintainAspectRatio: false,
      onClick: (event, elements, chart) => {
        if (!elements.length) {
          return;
        }
        const point = elements[0];
        const raw = data.datasets[point.datasetIndex].details[point.index];
        const detail = typeof raw === "string" ? JSON.parse(raw) : raw;
        const panel = canvas.closest(".panel")?.querySelector(".bar-detail");
        if (panel) {
          renderDetailPanel(panel, detail);
        }
      },
      plugins: {
        datalabels: {
          display: false,
        },
        legend: {
          labels: {
            boxHeight: 10,
            boxWidth: 10,
            color: "#667085",
            font: {
              weight: "700",
            },
            usePointStyle: true,
          },
          position: "bottom",
        },
        tooltip: {
          callbacks: {
            label: (context) => {
              const value = Number(context.raw || 0);
              return `${context.dataset.label}: ${moneyFormatter.format(value)}`;
            },
          },
        },
      },
      responsive: true,
      scales: {
        x: {
          grid: {
            display: false,
          },
          ticks: {
            color: "#667085",
            maxRotation: 0,
          },
        },
        y: {
          beginAtZero: true,
          grid: {
            color: "#d9e0ea",
          },
          ticks: {
            callback: (value) => moneyFormatter.format(value),
            color: "#667085",
            maxTicksLimit: 5,
          },
        },
      },
    },
    plugins: window.ChartDataLabels ? [ChartDataLabels] : [],
    type: "bar",
  });
};

buildHistoryBar("movimientosHistoricoChart", "movimientos-history-data");
buildHistoryBar("deudasHistoricoChart", "deudas-history-data");

const buildAvailableHistory = () => {
  const canvas = document.getElementById("disponibleHistoricoChart");
  const data = readChartData("disponible-history-data");
  if (!canvas || !data || !window.Chart) {
    return;
  }

  new Chart(canvas, {
    type: "line",
    data: {
      labels: data.labels,
      datasets: [{
        label: "Dinero disponible",
        data: data.values,
        borderColor: "#1f6feb",
        backgroundColor: "rgba(31, 111, 235, 0.12)",
        fill: true,
        pointBackgroundColor: "#1f6feb",
        pointRadius: 3,
        tension: 0.25,
      }],
    },
    options: {
      maintainAspectRatio: false,
      responsive: true,
      plugins: {
        datalabels: { display: false },
        legend: { position: "bottom" },
        tooltip: {
          callbacks: {
            label: (context) => `Disponible: ${moneyFormatter.format(Number(context.raw || 0))}`,
          },
        },
      },
      scales: {
        x: { grid: { display: false }, ticks: { color: "#667085", maxRotation: 0 } },
        y: {
          grid: { color: "#d9e0ea" },
          ticks: {
            callback: (value) => moneyFormatter.format(value),
            color: "#667085",
            maxTicksLimit: 5,
          },
        },
      },
    },
    plugins: window.ChartDataLabels ? [ChartDataLabels] : [],
  });
};

buildAvailableHistory();

const buildDebtsByPerson = () => {
  const canvas = document.getElementById("deudasPersonaChart");
  const data = readChartData("deudas-persona-data");
  if (!canvas || !data || !window.Chart) return;
  const detailPanel = document.getElementById("deudas-chart-detail");
  const escapeHtml = (value) => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
  const showDetail = (datasetIndex, index) => {
    if (!detailPanel) return;
    const side = datasetIndex === 0 ? "me_deben" : "debo";
    const items = data[`detalles_${side}`]?.[index] || [];
    if (!items.length) return;
    const type = datasetIndex === 0 ? "Me deben" : "Debo";
    const amountLabel = data.modo === "historico" ? "Monto original" : "Saldo pendiente";
    detailPanel.innerHTML = `
      <div class="debt-chart-detail-head">
        <div><span>${type} · ${escapeHtml(data.labels[index])}</span><h3>${amountLabel}: ${moneyFormatter.format(Number(data[side][index] || 0))}</h3></div>
        <button type="button" class="debt-chart-detail-close" aria-label="Cerrar detalle">×</button>
      </div>
      <ul>${items.map((item) => `
        <li>
          <div><strong>${escapeHtml(item.descripcion)}</strong><span>${escapeHtml(item.fecha)} · ${escapeHtml(item.categoria)} · ${escapeHtml(item.estado)}</span></div>
          <div class="debt-chart-detail-amount"><b>${moneyFormatter.format(Number(item.monto || 0))}</b><small>Original ${moneyFormatter.format(Number(item.monto_original || 0))} · Abonado ${moneyFormatter.format(Number(item.abonado || 0))} · Saldo ${moneyFormatter.format(Number(item.saldo || 0))}</small></div>
        </li>`).join("")}</ul>
    `;
    detailPanel.hidden = false;
    detailPanel.querySelector("button").addEventListener("click", () => { detailPanel.hidden = true; });
    if (!canvas.closest(".chart-expanded")) detailPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };
  new Chart(canvas, {
    type: "bar",
    data: {
      labels: data.labels,
      datasets: [
        { label: "Me deben", data: data.me_deben, backgroundColor: "#1758c8", borderRadius: 5 },
        { label: "Debo", data: data.debo, backgroundColor: "#d93750", borderRadius: 5 },
      ],
    },
    options: {
      maintainAspectRatio: false,
      onClick: (_event, elements) => {
        if (elements.length) showDetail(elements[0].datasetIndex, elements[0].index);
      },
      responsive: true,
      plugins: {
        tooltip: { callbacks: { label: (context) => `${context.dataset.label}: ${moneyFormatter.format(Number(context.raw || 0))}` } },
        legend: { position: "bottom" },
      },
      scales: {
        x: { grid: { display: false } },
        y: { beginAtZero: true, ticks: { callback: (value) => moneyFormatter.format(value) } },
      },
    },
  });
};
buildDebtsByPerson();

const buildVariableExpensesChart = () => {
  const canvas = document.getElementById("gastosVariablesChart");
  const data = readChartData("variable-expenses-data");
  if (!canvas || !data || !window.Chart) {
    return;
  }

  const goal = Number(data.goal || 0);
  const values = data.values.map((value) => Number(value || 0));
  const detailPanel = document.getElementById("variable-expenses-detail");
  const escapeHtml = (value) => String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
  const renderVariableDetail = (index) => {
    if (!detailPanel || !data.details?.[index]) {
      return;
    }
    const detail = data.details[index];
    const categories = detail.categorias.length
      ? detail.categorias.map((item) => `
          <li><span>${escapeHtml(item.categoria)}</span><strong>${moneyFormatter.format(item.monto)}</strong></li>
        `).join("")
      : "<li><span>Sin gastos</span><strong>$0</strong></li>";
    const purchases = detail.detalles.length
      ? detail.detalles.map((item) => `
          <tr>
            <td>${escapeHtml(item.fecha)}</td>
            <td>${escapeHtml(item.descripcion)}</td>
            <td>${escapeHtml(item.categoria)}</td>
            <td>${moneyFormatter.format(item.monto)}</td>
          </tr>
        `).join("")
      : '<tr><td colspan="4">No hubo gastos variables en este periodo.</td></tr>';
    detailPanel.innerHTML = `
      <div class="variable-detail-header">
        <div><span>Desglose</span><h3>${escapeHtml(detail.etiqueta)}</h3></div>
        <strong>${moneyFormatter.format(detail.monto)}</strong>
      </div>
      <div class="variable-category-summary">
        <h4>Resumen por categoría</h4>
        <ul>${categories}</ul>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>Fecha</th><th>Compra</th><th>Categoría</th><th>Valor</th></tr></thead>
          <tbody>${purchases}</tbody>
        </table>
      </div>
    `;
    detailPanel.hidden = false;
    detailPanel.scrollIntoView({ behavior: "smooth", block: "nearest" });
  };
  new Chart(canvas, {
    type: "bar",
    data: {
      labels: data.labels,
      datasets: [
        {
          label: "Gasto variable",
          data: values,
          backgroundColor: values.map((value) => value > goal ? "#1758c8" : "#b7a3f5"),
          borderColor: values.map((value) => value > goal ? "#1758c8" : "#b7a3f5"),
          borderRadius: 5,
          borderWidth: 1,
          order: 2,
        },
        {
          type: "line",
          label: "Meta",
          data: data.labels.map(() => goal),
          borderColor: "#dc2626",
          borderDash: [8, 6],
          borderWidth: 2,
          pointRadius: 0,
          tension: 0,
          order: 1,
        },
      ],
    },
    options: {
      maintainAspectRatio: false,
      responsive: true,
      interaction: { intersect: false, mode: "index" },
      onClick: (_event, elements) => {
        const bar = elements.find((element) => element.datasetIndex === 0);
        if (bar) {
          renderVariableDetail(bar.index);
        }
      },
      onHover: (event, elements) => {
        if (event.native?.target) {
          event.native.target.style.cursor = elements.some((element) => element.datasetIndex === 0)
            ? "pointer"
            : "default";
        }
      },
      plugins: {
        datalabels: { display: false },
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (context) => {
              const value = Number(context.raw || 0);
              if (context.dataset.type === "line") {
                return `Meta: ${moneyFormatter.format(value)}`;
              }
              const difference = value - goal;
              const comparison = difference > 0
                ? `Sobre la meta por ${moneyFormatter.format(difference)}`
                : difference < 0
                  ? `Bajo la meta por ${moneyFormatter.format(Math.abs(difference))}`
                  : "Exactamente en la meta";
              return [`Gasto: ${moneyFormatter.format(value)}`, comparison];
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: { color: "#667085", maxRotation: data.view === "diaria" ? 45 : 0 },
        },
        y: {
          beginAtZero: true,
          grid: { color: "#d9e0ea" },
          ticks: {
            callback: (value) => moneyFormatter.format(value),
            color: "#667085",
            maxTicksLimit: 6,
          },
        },
      },
    },
  });
};

buildVariableExpensesChart();

document.querySelectorAll(".fixed-more[popovertarget]").forEach((button) => {
  const menu = document.getElementById(button.getAttribute("popovertarget"));
  menu.addEventListener("beforetoggle", (event) => {
    if (event.newState !== "open") return;
    const anchor = button.getBoundingClientRect();
    menu.style.top = Math.min(anchor.bottom + 4, window.innerHeight - 58) + "px";
    menu.style.right = Math.max(window.innerWidth - anchor.right, 6) + "px";
  });
});

const formatoDesglose = new Intl.NumberFormat("es-CL", { maximumFractionDigits: 12 });

for (const section of document.querySelectorAll("[data-desglose]")) {
  const form = section.closest("form");
  const tipo = form.querySelector('[name="tipo"]');
  const categoria = form.querySelector('[name="categoria"]');
  const toggle = section.querySelector("[data-desglose-toggle]");
  const campos = section.querySelector("[data-desglose-campos]");
  const lista = section.querySelector("[data-desglose-lista]");
  const total = form.querySelector('[name="monto"]');
  const modo = section.querySelector('[name="desglose_modo"]');
  const estado = section.querySelector("[data-desglose-estado]");
  const filaVacia = lista.firstElementChild.cloneNode(true);
  for (const input of filaVacia.querySelectorAll("input")) input.value = "";

  function actualizarEstado() {
    const porcentajes = modo.value === "porcentaje";
    const objetivo = porcentajes ? 100 : total.valueAsNumber;
    const valores = [...lista.querySelectorAll('[name="desglose_valor"]')];
    const suma = valores.reduce((acumulado, campo) => acumulado + (campo.valueAsNumber || 0), 0);
    const formatear = (numero) => porcentajes
      ? `${formatoDesglose.format(numero)} %`
      : `$${formatoDesglose.format(numero)}`;
    let mensaje;
    let estilo = "";
    if (!Number.isFinite(objetivo) || objetivo <= 0) {
      mensaje = "Ingresa el monto total para comprobar el reparto.";
    } else {
      const diferencia = objetivo - suma;
      const cuadra = Math.abs(diferencia) <= Number.EPSILON * Math.max(objetivo, suma) * valores.length;
      const reparto = `Asignado: ${formatear(suma)} de ${formatear(objetivo)}.`;
      if (cuadra && valores.every((campo) => campo.valueAsNumber > 0)) {
        estilo = "positive";
        mensaje = `${reparto} La suma cuadra.`;
      } else if (cuadra) {
        estilo = "negative";
        mensaje = `${reparto} Ingresa un valor positivo en cada categoría.`;
      } else {
        estilo = "negative";
        const detalle = diferencia > 0 ? "Falta por repartir" : "Exceso";
        mensaje = `${reparto} ${detalle}: ${formatear(Math.abs(diferencia))}.`;
      }
    }
    estado.classList.toggle("positive", estilo === "positive");
    estado.classList.toggle("negative", estilo === "negative");
    if (estado.textContent !== mensaje) estado.textContent = mensaje;
  }

  function actualizarDesglose() {
    const esGasto = !tipo || tipo.value === "Gasto";
    const usaDesglose = esGasto && toggle.checked;
    section.hidden = !esGasto;
    campos.hidden = !usaDesglose;
    campos.disabled = !usaDesglose;
    categoria.closest("label").hidden = usaDesglose;
    categoria.required = !usaDesglose;
    if (usaDesglose) actualizarEstado();
  }

  toggle.addEventListener("change", actualizarDesglose);
  tipo?.addEventListener("change", actualizarDesglose);
  total.addEventListener("input", actualizarDesglose);
  modo.addEventListener("change", actualizarEstado);
  lista.addEventListener("input", actualizarEstado);
  section.querySelector("[data-desglose-agregar]").addEventListener("click", () => {
    const fila = filaVacia.cloneNode(true);
    lista.append(fila);
    actualizarEstado();
    fila.querySelector("input").focus();
  });
  lista.addEventListener("click", (event) => {
    const quitar = event.target.closest("[data-desglose-quitar]");
    if (quitar && lista.children.length > 2) {
      quitar.closest("[data-desglose-fila]").remove();
      actualizarEstado();
    }
  });
  actualizarDesglose();
}

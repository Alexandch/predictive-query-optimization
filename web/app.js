"use strict";

const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const indexSql = "CREATE INDEX ON retail.incoming (sku);";
const explanation = {
  original: [
    "Транзакция корректирует остатки, отменяет повторную правку через SAVEPOINT и сверяет один артикул. Полная материализация CTE требует собрать данные по всем артикулам.",
    "This transaction adjusts inventory, rolls back a duplicate change to a savepoint and reconciles one SKU. Materializing the CTE aggregates every SKU."
  ],
  indexes: [
    "Индекс ускоряет поиск по артикулу, но исходный CTE по-прежнему агрегирует поступления по всем складам и артикулам.",
    "The index speeds up SKU lookups, but the original CTE still aggregates all receipts across SKUs and warehouses."
  ],
  rewrite: [
    "NOT MATERIALIZED позволяет применить фильтр до группировки. Без индекса поиск нужных строк всё ещё требует чтения большой части таблицы.",
    "NOT MATERIALIZED allows filtering before grouping. Without an index, finding the rows still requires reading much of the table."
  ],
  combined: [
    "Фильтр по артикулу можно применить до группировки, а индекс ускоряет поиск строк. Порядок записи и отката сохранён. Итоговые данные совпали.",
    "Filtering can happen before grouping, and the index speeds up row lookups. The write and rollback order stayed the same. Final data matched."
  ]
};
let lang = new URLSearchParams(location.search).get("lang") === "en" ? 1 : 0;
let selected = "combined";
let sql = "";
const tr = (ru, en) => lang ? en : ru;
const number = (n, digits = 2) => n.toFixed(digits).replace(".", tr(",", "."));
const ms = n => number(n) + tr(" мс", " ms");

function variantSQL(key) {
  const index = key === "indexes" || key === "combined";
  const rewrite = key === "rewrite" || key === "combined";
  const warning = "-- Synthetic inventory example. Run only on an isolated test copy.\n";
  return warning + (index ? indexSql + "\n\n" : "") +
    (rewrite ? sql.replace("stock AS MATERIALIZED", "stock AS NOT MATERIALIZED") : sql);
}

function show(key) {
  selected = key;
  const item = benchmark[key];
  const rewritten = key === "combined" || key === "rewrite";
  for (const button of $$("#variants button")) {
    const active = button.dataset.k === key;
    button.setAttribute("aria-pressed", String(active));
    if (active) $("#picked").textContent = button.textContent;
  }
  $("#elapsed").textContent = number(item.time);
  $("#gain").textContent = key === "original" ? "" :
    "−" + number(100 * (1 - item.time / item.control), 1) + "%";
  $("#control").textContent = ms(item.control);
  $("#tested").textContent = ms(item.time);
  $("#fill").style.width = 100 * item.time / item.control + "%";
  $("#reason").textContent = explanation[key][lang];
  $("#diff").textContent = (item.bytes ? indexSql + "\n\n" : "") +
    "WITH stock AS " + (rewritten ? "NOT " : "") + "MATERIALIZED ( … )";
  $("#selectMs").textContent = ms(item.read);
  $("#writeMs").textContent = ms(item.write);
  $("#size").textContent = item.bytes ? number(item.bytes / 1048576) + tr(" МиБ", " MiB") : "—";
  $("#build").textContent = item.bytes ? ms(item.build) : "—";
  const file = $("#variantFile");
  file.hidden = !sql || key === "original";
  if (file.href) URL.revokeObjectURL(file.href);
  if (!file.hidden) {
    file.href = URL.createObjectURL(new Blob([variantSQL(key)], {type:"text/plain;charset=utf-8"}));
    file.download = "retail-" + key + ".sql";
  }
  const series = $("#series");
  series.replaceChildren();
  if (item.series.length) {
    const table = document.createElement("table");
    const head = table.createTHead().insertRow();
    const unit = tr("мс","ms");
    for (const label of [tr("Серия","Series"), "A1, "+unit, "B, "+unit, "A2, "+unit]) {
      const col = document.createElement("th");
      col.scope = "col";
      col.textContent = label;
      head.append(col);
    }
    const body = table.createTBody();
    item.series.forEach((values, i) => {
      const row = body.insertRow();
      row.insertCell().textContent = i + 1;
      for (const value of values) row.insertCell().textContent = number(value);
    });
    series.append(table);
  } else {
    series.textContent = tr("Общий контроль — медиана 40 исходных прогонов.", "Overall control is the median of 40 original runs.");
  }
}

function translate() {
  document.documentElement.lang = tr("ru", "en");
  document.title = tr("PQO — Оптимизация SQL для PostgreSQL", "PQO — SQL tuning for PostgreSQL");
  for (const node of $$("[data-en]")) {
    if (!node.dataset.ru) node.dataset.ru = node.textContent;
    node.textContent = tr(node.dataset.ru, node.dataset.en);
  }
  for (const link of $$(".shots a[data-en-src]")) {
    if (!link.dataset.ruSrc) link.dataset.ruSrc = link.getAttribute("href");
    const src = tr(link.dataset.ruSrc, link.dataset.enSrc);
    link.setAttribute("href", src);
    link.querySelector("img").setAttribute("src", src);
  }
  $("#lang").textContent = tr("EN", "RU");
  $("#lang").ariaLabel = tr("Switch to English", "Переключить на русский");
  $("#variants").ariaLabel = tr("Варианты транзакции","Transaction variants");
  $("#viewer button").ariaLabel = tr("Закрыть","Close");
  $("#copy").title = $("#copy").ariaLabel = tr("Копировать оптимизированную транзакцию","Copy optimized transaction");
  show(selected);
}

$("#lang").onclick = () => {
  lang = 1 - lang;
  const url = new URL(location.href);
  if (lang) url.searchParams.set("lang", "en");
  else url.searchParams.delete("lang");
  history.replaceState(null, "", url);
  translate();
};
for (const button of $$("#variants button")) button.onclick = () => show(button.dataset.k);
for (const link of $$(".shots a")) link.onclick = event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  $("#viewer img").src = link.href;
  $("#viewer img").alt = link.textContent;
  $("#viewer").showModal();
};
$("#viewer").onclick = event => { if (event.target === $("#viewer")) $("#viewer").close(); };
const platform = navigator.userAgentData?.platform || navigator.platform;
const os = /Win/.test(platform) ? "win" : /Mac/.test(platform) ? "mac" : /Linux/.test(platform) ? "linux" : "";
if (os && !/Android|iPhone|iPad/.test(navigator.userAgent) && !(os === "mac" && navigator.maxTouchPoints > 1)) {
  $('[data-os="'+os+'"]').classList.add("detected");
}

translate();
$("#copy").disabled = true;
fetch("retail.sql").then(response => {
  if (!response.ok) throw Error();
  return response.text();
}).then(text => {
  if (!text.includes("stock AS MATERIALIZED")) throw Error();
  sql = text;
  show(selected);
  $("#copy").disabled = false;
}).catch(() => { $("#copy").hidden = true; });
$("#copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText(variantSQL("combined"));
    $("#copy use").setAttribute("href","#tick");
    setTimeout(() => $("#copy use").setAttribute("href","#copy"),1800);
  } catch {
    show("combined");
    $("#variantFile").click();
  }
};

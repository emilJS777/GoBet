const byId = (id) => document.getElementById(id);
const state = {
  opportunities: [], health: null, events: [], bookmakers: [], liveQuotes: [],
  requestVersion: 0, stream: null, streamConnected: false, streamRetry: 0,
  liveTimer: null, catalogVersion: 0,
};
let toastTimer;

const marketLabels = {
  moneyline_2way: "Победитель · 2 исхода", moneyline_3way: "Исход матча · 1X2",
  totals: "Тотал", btts: "Обе забьют", asian_handicap: "Азиатская фора",
  asian_handicap_rest_of_match: "Азиатская фора · остаток матча",
  european_handicap: "Европейская фора", draw_no_bet: "Ничья — возврат",
  double_chance: "Двойной шанс", odd_even: "Чёт / нечёт",
  first_team_to_score: "Первая забьёт", last_team_to_score: "Последняя забьёт",
  corners_race: "Гонка по угловым", corners_3way: "Угловые · 3 исхода",
  ht_ft: "Тайм / матч", team_total_home: "Тотал хозяев", team_total_away: "Тотал гостей",
};
const periodLabels = {
  full_time: "Основное время", first_half: "1-й тайм", second_half: "2-й тайм",
  period_1: "1-й период", period_2: "2-й период", period_3: "3-й период",
  regulation: "Регламент", first_5_innings: "Первые 5 иннингов",
};
const outcomeNames = {
  home_draw: "1X", home_away: "12", draw_away: "X2", none: "Никто", neither: "Никто",
  odd: "Нечёт", even: "Чёт", exactly: "Ровно",
};
const htFtNames = {
  home_home: "1 / 1", home_draw: "1 / X", home_away: "1 / 2",
  draw_home: "X / 1", draw_draw: "X / X", draw_away: "X / 2",
  away_home: "2 / 1", away_draw: "2 / X", away_away: "2 / 2",
};

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
  })[character]);
}
function sportLabel(sport) {
  if (sport.startsWith("soccer") || sport.startsWith("football")) return "Футбол";
  if (sport.startsWith("basketball")) return "Баскетбол";
  if (sport.startsWith("tennis")) return "Теннис";
  if (sport.startsWith("hockey") || sport.startsWith("ice")) return "Хоккей";
  return sport.replaceAll("_", " ");
}
function money(value) {
  return new Intl.NumberFormat("ru-RU", { style: "currency", currency: byId("currencySelect").value, minimumFractionDigits: 2, maximumFractionDigits: 2 }).format(value);
}
function odds(value) { return Number(value).toFixed(3).replace(/0+$/, "").replace(/\.$/, ""); }
function formatStart(value) {
  return new Intl.DateTimeFormat("ru-RU", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" }).format(new Date(value));
}
function formatAge(seconds) {
  if (seconds < 60) return `${seconds} сек. назад`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} мин. назад`;
  return `${Math.floor(seconds / 3600)} ч. назад`;
}
function marketLabel(item) {
  const base = marketLabels[item.market] || item.market.replaceAll("_", " ");
  return `${base}${item.line === null ? "" : ` ${item.line}`} · ${periodLabels[item.period] || item.period}`;
}
function outcomeLabel(leg, item) {
  if (item.market === "ht_ft") return htFtNames[leg.outcome] || leg.outcome;
  if (item.market === "double_chance") return outcomeNames[leg.outcome] || leg.outcome;
  switch (leg.outcome) {
    case "home": return item.market.includes("handicap") ? `Фора 1 ${item.line}` : `П1 · ${item.event.home_team}`;
    case "draw": return "X · Ничья";
    case "away": return item.market.includes("handicap") ? `Фора 2 ${item.line}` : `П2 · ${item.event.away_team}`;
    case "over": return `ТБ ${item.line}`;
    case "under": return `ТМ ${item.line}`;
    case "yes": return "Да";
    case "no": return "Нет";
    default: return outcomeNames[leg.outcome] || leg.outcome;
  }
}
function scenarioLabel(name) {
  if (["home", "draw", "away"].includes(name)) return { home: "П1", draw: "X", away: "П2" }[name];
  return htFtNames[name] || outcomeNames[name] || name.replace("total=", "Тотал ").replace("goal_difference=", "Разница ");
}
function safeUrl(value) {
  if (!value) return null;
  try { const url = new URL(value); return ["https:", "http:"].includes(url.protocol) ? url.href : null; } catch { return null; }
}
function showToast(message) {
  clearTimeout(toastTimer);
  byId("toast").textContent = message;
  byId("toast").hidden = false;
  toastTimer = setTimeout(() => { byId("toast").hidden = true; }, 5000);
}
async function fetchJson(url, options) {
  const response = await fetch(url, options);
  let payload = null;
  try { payload = await response.json(); } catch { /* status handles empty responses */ }
  if (!response.ok) throw new Error(typeof payload?.detail === "string" ? payload.detail : `HTTP ${response.status}`);
  return payload;
}
function opportunityParams() {
  const params = new URLSearchParams({
    bank: byId("bankInput").value || "1000", min_roi: byId("roiInput").value || "0",
    max_age_seconds: byId("ageSelect").value, include_stale: String(byId("staleInput").checked),
  });
  for (const [id, key] of [["sportSelect", "sport"], ["bookmakerSelect", "bookmaker"], ["marketSelect", "market"]]) {
    if (byId(id).value) params.set(key, byId(id).value);
  }
  return params;
}
function updateStatus() {
  const hasLive = state.health?.live_sources_enabled;
  const hasDemo = state.health?.demo_enabled;
  const mode = hasLive ? (hasDemo ? "Live + демо" : "Live") : (hasDemo ? "Демо" : "Нет данных");
  byId("systemStatus").innerHTML = `<span class="status-dot"></span>${state.streamConnected ? "Realtime" : "Polling"} · ${mode}`;
}
function updateHealth(health) {
  state.health = health;
  byId("quoteCount").textContent = String(health.quote_count);
  byId("demoBanner").hidden = !health.demo_enabled;
  const processing = health.realtime?.last_processing_ms ?? 0;
  byId("updatedAt").textContent = `${health.event_count} событий · ${processing} мс · v${health.stream_version}`;
  byId("collectionStatus").textContent = health.collection?.enabled
    ? `AUTO ${health.collection.active_workers}/${health.collection.max_parallel} workers`
    : "manual collectors";
  updateStatus();
}
function renderOpportunities() {
  const items = state.opportunities;
  byId("opportunitiesCount").textContent = String(items.length);
  byId("bestRoi").textContent = items.length ? `+${Math.max(...items.map((item) => item.roi_percent)).toFixed(2)}%` : "—";
  byId("tableWrap").hidden = items.length === 0;
  byId("emptyState").hidden = items.length !== 0;
  if (!items.length && state.health?.quote_count > 0) {
    byId("emptyState").querySelector("h3").textContent = "Вилки сейчас не найдены";
    byId("emptyState").querySelector("p").textContent = "Источники передают настоящие текущие котировки. Они отображаются ниже, а сканер продолжает искать арбитраж.";
  }
  byId("opportunitiesBody").innerHTML = items.map((item) => {
    const oldestQuote = Math.max(...item.legs.map((leg) => leg.age_seconds));
    const profitClass = item.risk_free_after_rounding ? "" : " negative";
    const legs = item.legs.map((leg) => {
      const url = safeUrl(leg.url);
      const book = escapeHtml(leg.bookmaker);
      const eventTitle = escapeHtml(`Открыть ${item.event.home_team} — ${item.event.away_team} на сайте ${leg.bookmaker}`);
      return `<div class="leg">
        <span class="leg-book">${url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer nofollow" title="${eventTitle}">${book} ↗</a>` : book}</span>
        <span class="leg-outcome" title="${escapeHtml(outcomeLabel(leg, item))}">${escapeHtml(outcomeLabel(leg, item))}</span>
        <span class="leg-odds">${odds(leg.odds)}</span>
        <span class="leg-stake" title="Сумма ставки">${money(leg.stake)}</span>
        <span class="leg-payout" title="Максимальный возврат по этому плечу">${money(leg.payout)}</span>
      </div>`;
    }).join("");
    const scenarios = item.scenario_returns.map((scenario) => `<div class="scenario-item ${scenario.return_amount < item.bank ? "negative" : ""}"><span>${escapeHtml(scenarioLabel(scenario.name))}</span><br><strong>${money(scenario.return_amount)}</strong></div>`).join("");
    let riskTag = "";
    if (!item.risk_free_after_rounding) riskTag = '<span class="tag stale">риск после округления</span>';
    else if (item.settlement === "refund") riskTag = '<span class="tag refund">сценарий с возвратом</span>';
    else if (!item.guaranteed_after_rounding) riskTag = '<span class="tag stale">нулевой минимум</span>';
    return `<tr>
      <td>
        <div class="event-name">${escapeHtml(item.event.home_team)} <span class="micro">—</span> ${escapeHtml(item.event.away_team)}</div>
        <div class="league">${escapeHtml(sportLabel(item.event.sport))} · ${escapeHtml(item.event.league)}</div>
        <div class="market-name">${escapeHtml(marketLabel(item))}</div>
        ${item.is_demo ? '<span class="tag demo">demo</span>' : '<span class="tag">live feed</span>'}
        ${item.is_stale ? '<span class="tag stale">устарело</span>' : ""}${riskTag}
      </td>
      <td><div class="legs">${legs}</div><div class="micro">Букмекер · исход · коэффициент · ставка · макс. возврат</div>
        <details class="scenario-details"><summary>Все сценарии выплат</summary><div class="scenario-grid">${scenarios}</div></details>
      </td>
      <td><span class="roi-value">+${item.roi_percent.toFixed(2)}%</span><div class="micro">минимальный ROI</div><div class="micro">показатель: ${item.overround_percent.toFixed(2)}%</div></td>
      <td><span class="profit-value${profitClass}">${money(item.profit_after_rounding)}</span><div class="micro">мин. возврат ${money(item.minimum_return)}</div><div class="micro">макс. возврат ${money(item.maximum_return)}</div><div class="micro">макс. теор. прибыль ${money(item.max_theoretical_profit)}</div></td>
      <td><time class="start-value" datetime="${escapeHtml(item.event.starts_at)}">${escapeHtml(formatStart(item.event.starts_at))}</time><div class="freshness">Старшая цена: ${formatAge(oldestQuote)}</div><div class="micro">Найдено: ${escapeHtml(formatStart(item.found_at))}</div></td>
    </tr>`;
  }).join("");
}
function renderSelect(id, values, allLabel, labeler = (value) => value) {
  const select = byId(id);
  const selected = select.value;
  select.innerHTML = `<option value="">${allLabel}</option>` + values.map((value) => `<option value="${escapeHtml(value)}">${escapeHtml(labeler(value))}</option>`).join("");
  select.value = values.includes(selected) ? selected : "";
}
function renderFilters() {
  renderSelect("sportSelect", [...new Set(state.events.map((event) => event.sport))].sort(), "Все виды спорта", sportLabel);
  renderSelect("bookmakerSelect", state.bookmakers.map((book) => book.name).sort(), "Все букмекеры");
  renderSelect("marketSelect", [...new Set(state.events.flatMap((event) => event.markets))].sort(), "Все рынки", (market) => marketLabels[market] || market.replaceAll("_", " "));
}
function renderSources(sources) {
  byId("sourcesList").innerHTML = sources.map((source) => `<div class="source-row">
    <div><span class="source-name">${escapeHtml(source.name)}</span> <span class="tag ${source.kind === "demo" ? "demo" : ""}">${escapeHtml(source.kind)}</span>${source.streaming ? '<span class="tag realtime">stream</span>' : ""}</div>
    <span class="source-meta">${source.quote_count} котировок${source.finished_at ? ` · ${escapeHtml(formatStart(source.finished_at))}` : ""}</span>
    <span class="source-status ${source.status === "error" ? "error" : ""}" title="${escapeHtml(source.error || source.worker?.error || "")}">${escapeHtml(source.worker?.state || source.status)}</span>
  </div>`).join("");
}
function renderLiveQuotes() {
  byId("liveQuotesStatus").textContent = `${state.liveQuotes.length} котировок · live`;
  byId("liveQuotesBody").innerHTML = state.liveQuotes.map((quote) => {
    const event = { home_team: quote.home_team, away_team: quote.away_team };
    const item = { ...quote, event };
    const age = Math.max(0, Math.floor((Date.now() - new Date(quote.collected_at).getTime()) / 1000));
    const url = safeUrl(quote.url);
    const book = escapeHtml(quote.bookmaker);
    const eventTitle = escapeHtml(`Открыть ${quote.home_team} — ${quote.away_team} на сайте ${quote.bookmaker}`);
    const bookLink = url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer nofollow" title="${eventTitle}">${book} ↗</a>` : book;
    return `<tr>
      <td><div class="event-name">${escapeHtml(quote.home_team)} <span class="micro">—</span> ${escapeHtml(quote.away_team)}</div><div class="league">${escapeHtml(sportLabel(quote.sport))} · ${escapeHtml(quote.league)}</div></td>
      <td><div class="market-name">${escapeHtml(marketLabel(quote))}</div><div>${escapeHtml(outcomeLabel({ outcome: quote.outcome }, item))}</div></td>
      <td><span class="quote-odd">${odds(quote.odds)}</span></td>
      <td>${bookLink}${quote.is_demo ? '<span class="tag demo">demo</span>' : '<span class="tag">live</span>'}</td>
      <td><time class="start-value" datetime="${escapeHtml(quote.starts_at)}">${escapeHtml(formatStart(quote.starts_at))}</time><div class="freshness">${formatAge(age)}</div></td>
    </tr>`;
  }).join("");
}

async function loadAll() {
  const version = ++state.requestVersion;
  byId("loadingLabel").textContent = "Загрузка…";
  byId("errorBanner").hidden = true;
  try {
    const [health, opportunities, bookmakers, sources, events, liveQuotes] = await Promise.all([
      fetchJson("/api/v1/health"), fetchJson(`/api/v1/opportunities?${opportunityParams()}`),
      fetchJson("/api/v1/bookmakers"), fetchJson("/api/v1/sources"), fetchJson("/api/v1/events"),
      fetchJson("/api/v1/quotes?market=moneyline_3way&limit=50"),
    ]);
    if (version !== state.requestVersion) return;
    state.opportunities = opportunities.items;
    state.events = events.items;
    state.bookmakers = bookmakers.items;
    state.liveQuotes = liveQuotes.items;
    updateHealth(health);
    byId("bookmakerCount").textContent = String(bookmakers.count);
    byId("loadingLabel").textContent = `${opportunities.count} результатов · ${state.streamConnected ? "live" : "poll"}`;
    renderFilters(); renderOpportunities(); renderSources(sources); renderLiveQuotes();
  } catch (error) {
    if (version !== state.requestVersion) return;
    byId("loadingLabel").textContent = "Ошибка";
    byId("errorBanner").textContent = `Не удалось получить данные: ${error.message}`;
    byId("errorBanner").hidden = false;
  }
}
async function loadLiveOpportunities() {
  const version = ++state.requestVersion;
  try {
    const [health, opportunities, bookmakers, events, liveQuotes] = await Promise.all([
      fetchJson("/api/v1/health"), fetchJson(`/api/v1/opportunities?${opportunityParams()}`),
      fetchJson("/api/v1/bookmakers"), fetchJson("/api/v1/events"),
      fetchJson("/api/v1/quotes?market=moneyline_3way&limit=50"),
    ]);
    if (version !== state.requestVersion) return;
    state.opportunities = opportunities.items;
    state.bookmakers = bookmakers.items;
    state.events = events.items;
    state.liveQuotes = liveQuotes.items;
    updateHealth(health);
    byId("bookmakerCount").textContent = String(bookmakers.count);
    byId("loadingLabel").textContent = `${opportunities.count} результатов · live`;
    renderFilters();
    renderOpportunities();
    renderLiveQuotes();
  } catch { /* periodic full reload will surface a persistent error */ }
}
function scheduleLiveReload() {
  clearTimeout(state.liveTimer);
  state.liveTimer = setTimeout(loadLiveOpportunities, 80);
}
function connectStream() {
  const protocol = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${protocol}://${location.host}/api/v1/stream`);
  state.stream = socket;
  socket.onopen = () => { state.streamConnected = true; state.streamRetry = 0; updateStatus(); };
  socket.onmessage = (event) => {
    const message = JSON.parse(event.data);
    if (["opportunities_changed", "resync_required"].includes(message.type)) scheduleLiveReload();
  };
  socket.onclose = () => {
    state.streamConnected = false; updateStatus();
    const delay = Math.min(30000, 1000 * 2 ** state.streamRetry++);
    setTimeout(connectStream, delay);
  };
  socket.onerror = () => socket.close();
}
async function loadCatalog() {
  const version = ++state.catalogVersion;
  const params = new URLSearchParams({ limit: "100", armenia_only: String(byId("armeniaOnly").checked) });
  if (byId("catalogSearch").value.trim()) params.set("search", byId("catalogSearch").value.trim());
  byId("catalogSummary").textContent = "Загрузка…";
  try {
    const payload = await fetchJson(`/api/v1/bookmakers/catalog?${params}`);
    if (version !== state.catalogVersion) return;
    byId("catalogSummary").textContent = `${payload.total} записей · показано ${payload.count}`;
    byId("bookmakerCatalog").innerHTML = payload.items.map((book) => `<div class="catalog-book"><strong>${escapeHtml(book.name)}</strong><span class="source-status ${book.status === "down" ? "error" : ""}">${escapeHtml(book.status)}</span><span class="catalog-meta">${escapeHtml(book.provider)}${book.reason ? ` · ${escapeHtml(book.reason)}` : ""}</span><span class="armenia-state ${book.armenia_availability === "unverified" ? "" : "verified"}">${book.armenia_availability === "unverified" ? "Армения: не подтверждено" : "Армения: подтверждено конфигурацией"}</span></div>`).join("") || '<div class="empty-state">Нет записей по этому фильтру.</div>';
  } catch (error) {
    if (version !== state.catalogVersion) return;
    byId("catalogSummary").textContent = "Каталог недоступен";
    byId("bookmakerCatalog").innerHTML = `<div class="error-notice notice">${escapeHtml(error.message)}</div>`;
  }
}

byId("refreshButton").addEventListener("click", async () => {
  const button = byId("refreshButton");
  button.disabled = true; button.textContent = "Обновление источников…";
  try {
    const results = await fetchJson("/api/v1/refresh", { method: "POST" });
    await loadAll();
    const failed = results.filter((result) => result.status === "error");
    showToast(failed.length ? `Обновлено с ошибками: ${failed.map((item) => item.source).join(", ")}` : `Данные обновлены: ${results.map((item) => `${item.source} (${item.quote_count})`).join(", ")}`);
  } catch (error) { showToast(`Ошибка обновления: ${error.message}`); }
  finally { button.disabled = false; button.innerHTML = '<span class="refresh-symbol">↻</span> Обновить данные'; }
});
let filterTimer;
for (const id of ["bankInput", "roiInput"]) byId(id).addEventListener("input", () => { clearTimeout(filterTimer); filterTimer = setTimeout(loadAll, 400); });
for (const id of ["ageSelect", "staleInput", "sportSelect", "bookmakerSelect", "marketSelect"]) byId(id).addEventListener("change", loadAll);
byId("currencySelect").addEventListener("change", () => { byId("bankSuffix").textContent = byId("currencySelect").value; renderOpportunities(); });
let catalogTimer;
byId("catalogSearch").addEventListener("input", () => { clearTimeout(catalogTimer); catalogTimer = setTimeout(loadCatalog, 300); });
byId("armeniaOnly").addEventListener("change", loadCatalog);

loadAll(); loadCatalog(); connectStream();
setInterval(loadAll, 60000);

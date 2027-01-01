"use strict";
/* The price chart. The app sends one-minute and one-day candles, and every other interval is
   built from them here. Drawing, zooming and most indicators come from KLineChart. */
{
  const $ = (id) => document.getElementById(id);
  const MINUTE = 60_000, DAY = 86_400_000, IST = 19_800_000;
  const OPEN = 9 * 60 + 15; // candles are counted from 9:15 am
  const INTERVALS = {
    "1m": 1, "2m": 2, "3m": 3, "4m": 4, "5m": 5, "10m": 10, "15m": 15, "30m": 30,
    "1h": 60, "2h": 120, "3h": 180, "4h": 240, "1D": "day", "1W": "week", "1M": "month",
  };
  const COMMON = ["1m", "3m", "5m", "15m", "30m", "1h", "1D"];
  const TYPES = { candles: "Candles", hollow: "Hollow candles", bars: "Bars", line: "Line", area: "Area", heikin: "Heikin Ashi" };
  const LOOKS = { candles: "candle_solid", hollow: "candle_up_stroke", bars: "ohlc", line: "area", area: "area", heikin: "candle_solid" };
  const SCALES = { normal: "Normal scale", logarithm: "Log scale", percentage: "Percent scale" };
  // Name in the library, name here, usual settings, whether it is drawn over the price.
  const INDICATORS = [
    ["MA", "Moving average", [20, 50], true], ["EMA", "Exponential average", [9, 21], true],
    ["BOLL", "Bollinger Bands", [20, 2], true], ["SUPERTREND", "Supertrend", [10, 3], true],
    ["VWAP", "VWAP", [], true, "volume"], ["SAR", "Parabolic SAR", [0.02, 0.02, 0.2], true],
    ["PIVOTS", "Day pivots", [], true, "intraday"],
    ["VOL", "Volume", [20], false, "volume"], ["RSI", "RSI", [14], false], ["MACD", "MACD", [12, 26, 9], false],
    ["STOCH", "Stochastic", [14, 3, 3], false], ["ADX", "ADX and DI", [14], false], ["ATR", "ATR", [14], false],
    ["CCI", "CCI", [20], false], ["OBV", "On-balance volume", [30], false, "volume"],
  ];
  const LINE = ["Click where the line starts", "Now click where it ends"];
  // Name in the library, name here, icon, what to click.
  const TOOLS = [
    ["segment", "Trend line", "M4 16 16 4M4 16h.01M16 4h.01", LINE],
    ["rayLine", "Ray", "M4 16 18 2M4 16h.01M10 10h.01", ["Click where the ray starts", "Now click a second point on it"]],
    ["horizontalStraightLine", "Horizontal line", "M2 10h16M10 10h.01", ["Click at the price you want"]],
    ["verticalStraightLine", "Vertical line", "M10 2v16M10 10h.01", ["Click at the time you want"]],
    ["parallelStraightLine", "Channel", "M2 13 13 2M7 18 18 7", [...LINE, "Now click to set the width"]],
    ["fibonacciLine", "Fibonacci", "M2 3h16M2 8h16M2 12h16M2 17h16", ["Click where the move starts", "Now click where the move ends"]],
    ["box", "Rectangle", "M3 5h14v10H3z", ["Click one corner", "Now click the opposite corner"]],
    ["measure", "Measure", "M10 2v16M7 5l3-3 3 3M7 15l3 3 3-3M3 10h4M13 10h4", ["Click where to measure from", "Now click where to measure to"]],
  ];

  const framed = window.parent !== window;
  // One of the three charts on the scalping page, which has the buttons for trading.
  const scalp = framed && location.pathname === "/scalp-chart";
  const memory = {
    get(name, usual) { try { return JSON.parse(localStorage.getItem(name)) ?? usual; } catch { return usual; } },
    set(name, value) { try { localStorage.setItem(name, JSON.stringify(value)); } catch { /* private mode */ } },
  };
  const SETTINGS = scalp ? "chart-scalp" : framed ? "chart-small" : "chart";
  const settings = { interval: scalp ? "1m" : "5m", type: "candles", scale: "normal", magnet: false, indicators: scalp ? {} : { VOL: [20] }, ...memory.get(SETTINGS, {}) };
  if (!(settings.interval in INTERVALS)) settings.interval = "5m";
  if (!(settings.type in TYPES)) settings.type = "candles";
  const keep = () => memory.set(SETTINGS, settings);

  let symbol = "";
  let state = null; // the newest message
  let base = {}; // candles as they came, by "minute" and "day"
  let more = {};
  let version = 0; // answers to an older question are dropped
  let push = null; // gives the library one new or changed candle
  let shown = []; // candles as drawn
  let reloaded = 0;
  let link;

  const number = (value, digits = 2) => value.toLocaleString("en-IN", { minimumFractionDigits: digits, maximumFractionDigits: digits });
  const make = (tag, props = {}, ...children) => { const node = Object.assign(document.createElement(tag), props); node.append(...children); return node; };
  const put = (node, text) => { if (node.textContent !== text) node.textContent = text; };

  /* ---------- Candles ---------- */

  const unit = () => (typeof INTERVALS[settings.interval] === "number" ? "minute" : "day");
  function bucket(time) {
    const size = INTERVALS[settings.interval], day = Math.floor((time + IST) / DAY), midnight = day * DAY - IST;
    if (size === "day") return midnight;
    if (size === "week") return midnight - ((day + 3) % 7) * DAY;
    if (size === "month") return midnight - (new Date(day * DAY).getUTCDate() - 1) * DAY;
    const open = midnight + OPEN * MINUTE, width = size * MINUTE;
    return open + Math.floor((time - open) / width) * width;
  }
  function group(bars) {
    const out = [];
    for (const [time, open, high, low, close, volume] of bars) {
      const timestamp = bucket(time), last = out.at(-1);
      if (last?.timestamp === timestamp) {
        last.high = Math.max(last.high, high);
        last.low = Math.min(last.low, low);
        last.close = close;
        last.volume += volume;
      } else out.push({ timestamp, open, high, low, close, volume });
    }
    return out;
  }
  function heikin(bars) {
    let open, close;
    return bars.map((bar) => {
      const middle = (bar.open + bar.high + bar.low + bar.close) / 4;
      open = open === undefined ? (bar.open + bar.close) / 2 : (open + close) / 2;
      close = middle;
      return { ...bar, open, close, high: Math.max(bar.high, open, close), low: Math.min(bar.low, open, close) };
    });
  }
  function build() {
    const bars = group(base[unit()] || []);
    return settings.type === "heikin" ? heikin(bars) : bars;
  }

  async function ask(before) {
    const query = new URLSearchParams({ symbol, unit: unit(), ...(before && { before }) });
    const reply = await fetch(`/chart/bars?${query}`);
    if (!reply.ok) throw new Error(reply.status);
    return reply.json();
  }
  const dateOf = (time) => new Date(time + IST).toISOString().slice(0, 10);

  const loader = {
    async getBars({ type, callback }) {
      const kind = unit();
      if (type === "init") {
        const mine = ++version;
        push = null;
        if (!base[kind]) {
          let page;
          try { page = await ask(); } catch { page = { bars: [], more: false, problem: "The prices could not be read from the app." }; }
          if (mine !== version) return;
          base[kind] = page.bars;
          more[kind] = page.more;
          say(page.problem);
        }
        shown = build();
        callback(shown.slice(), { forward: more[kind], backward: false });
        after();
        return;
      }
      if (type !== "forward" || !more[kind] || !base[kind].length) { callback([], false); return; }
      const mine = version;
      let page;
      try { page = await ask(dateOf(base[kind][0][0])); } catch { page = { bars: [], more: false }; }
      if (mine !== version) return;
      if (page.problem) say(page.problem);
      base[kind] = page.bars.concat(base[kind]);
      more[kind] = page.more;
      const count = shown.length;
      shown = build();
      callback(shown.slice(0, shown.length - count), { forward: more[kind], backward: false });
    },
    subscribeBar({ callback }) { push = callback; },
    unsubscribeBar() { push = null; },
  };

  /* Put new candles into the list, replacing the ones that were still running. */
  function merge(list, bars) {
    for (const bar of bars) {
      let at = list.length;
      while (at && list[at - 1][0] > bar[0]) at -= 1;
      if (at && list[at - 1][0] === bar[0]) list[at - 1] = bar;
      else list.splice(at, 0, bar);
    }
  }
  function follow() {
    const kind = unit(), list = base[kind], fresh = kind === "minute" ? state.minutes : state.day ? [state.day] : [];
    if (!list || !push || !fresh.length) return;
    const last = list.at(-1)?.[0];
    const missed = kind === "minute" && last && fresh[0][0] - last > MINUTE;
    merge(list, fresh);
    if (missed && Date.now() - reloaded > 60_000) { reloaded = Date.now(); reload(); return; }
    // Only the end can have changed. Heikin Ashi depends on everything before it.
    const tail = settings.type === "heikin" ? build() : group(list.slice(-800));
    for (const bar of tail.slice(-2)) {
      if (shown.length && bar.timestamp < shown.at(-1).timestamp) continue;
      if (shown.at(-1)?.timestamp === bar.timestamp) shown[shown.length - 1] = bar;
      else shown.push(bar);
      push(bar);
    }
  }

  /* Read everything again, and stay where the person was looking. */
  function reload() {
    base = {};
    more = {};
    redraw();
  }
  let place = null;
  function redraw() {
    const range = chart.getVisibleRange(), list = chart.getDataList();
    place = list.length && range.realTo < list.length ? list[Math.max(0, range.realTo - 1)]?.timestamp : null;
    chart.resetData();
  }
  function after() {
    if (place != null) chart.scrollToTimestamp(place);
    else chart.scrollToRealTime();
    place = null;
    drawTrades(true);
  }

  /* ---------- Look ---------- */

  const probe = document.body.appendChild(make("i", { hidden: true }));
  function colour(name) {
    probe.style.color = `var(--${name})`;
    return getComputedStyle(probe).color;
  }
  const faint = (rgb, share) => `color-mix(in srgb, ${rgb} ${share}%, transparent)`;
  function look() {
    const [ink, soft, bg, grid, rule, rise, fall, line] = ["ink", "soft", "bg", "grid", "rule", "rise", "fall", "line"].map(colour);
    const family = getComputedStyle(document.body).fontFamily;
    const two = { upColor: rise, downColor: fall, noChangeColor: soft };
    const label = { color: bg, backgroundColor: ink, borderColor: ink, family, size: 12 };
    const plain = { color: soft, family, size: 12 };
    const stroke = (color, size = 1.5) => ({ style: "solid", smooth: false, size, dashedValue: [2, 2], color });
    const area = settings.type === "area" ? [{ offset: 0, color: faint(line, 4) }, { offset: 1, color: faint(line, 28) }] : "transparent";
    chart.setStyles({
      grid: { horizontal: { color: grid, style: "solid" }, vertical: { color: grid, style: "solid" } },
      candle: {
        type: LOOKS[settings.type],
        bar: { ...two, upBorderColor: rise, downBorderColor: fall, noChangeBorderColor: soft, upWickColor: rise, downWickColor: fall, noChangeWickColor: soft },
        area: { lineColor: line, lineSize: 2, smooth: false, value: "close", backgroundColor: area, point: { show: false } },
        priceMark: { high: { color: soft, textFamily: family }, low: { color: soft, textFamily: family }, last: { ...two, text: { family, color: "#fff" } } },
        tooltip: { offsetTop: 6, title: { show: false }, legend: { ...plain, template: legend } },
      },
      indicator: {
        ohlc: two,
        bars: [{ style: "fill", borderStyle: "solid", borderSize: 1, borderDashedValue: [2, 2], upColor: faint(rise, 60), downColor: faint(fall, 60), noChangeColor: soft }],
        circles: [{ style: "fill", borderStyle: "solid", borderSize: 1, borderDashedValue: [2, 2], upColor: line, downColor: line, noChangeColor: line }],
        lines: ["#e08a00", "#2f7ee6", "#b455d6", "#12a08f", "#d6457a"].map((color) => stroke(color)),
        tooltip: { title: plain, legend: plain },
      },
      xAxis: { axisLine: { color: rule }, tickLine: { color: rule }, tickText: plain },
      yAxis: { axisLine: { color: rule }, tickLine: { color: rule }, tickText: plain },
      separator: { color: rule, activeBackgroundColor: faint(line, 15) },
      crosshair: { horizontal: { line: { color: soft }, text: label }, vertical: { line: { color: soft }, text: label } },
      overlay: {
        point: { color: line, borderColor: faint(line, 35), activeColor: line, activeBorderColor: faint(line, 35) },
        line: stroke(line), rect: { color: faint(line, 15), borderColor: line },
        text: { family, color: "#fff", backgroundColor: line, borderColor: line },
      },
    });
    // The trend line of Supertrend says up or down by its colour.
    chart.overrideIndicator({ name: "SUPERTREND", styles: { lines: [stroke(rise, 2), stroke(fall, 2)] } });
  }
  function legend({ current: bar }) {
    if (!bar) return [];
    const at = chart.getDataList().findLastIndex((b) => b.timestamp <= bar.timestamp);
    const before = chart.getDataList()[at - 1]?.close ?? bar.open;
    const change = bar.close - before, color = colour(change < 0 ? "fall" : "rise");
    const rows = [["O ", bar.open], ["H ", bar.high], ["L ", bar.low], ["C ", bar.close]].map(([title, v]) => ({ title, value: { text: number(v), color } }));
    rows.push({ title: "", value: { text: `${change < 0 ? "−" : "+"}${number(Math.abs(change))} (${change < 0 ? "−" : "+"}${number(Math.abs((100 * change) / before))}%)`, color } });
    if (state?.volume) rows.push({ title: "Vol ", value: number(bar.volume, 0) });
    // Your trades in this candle, because their names do not always fit beside the marks.
    const trades = new Map();
    for (const mark of state?.marks || []) if (bucket(mark.ms) === bar.timestamp) trades.set(mark.text, { kind: mark.kind, count: (trades.get(mark.text)?.count || 0) + 1 });
    for (const [text, { kind, count }] of trades) rows.push({ title: "", value: { text: count > 1 ? `${text} × ${count}` : text, color: colour(kind === "buy" ? "line" : "warn") } });
    return rows;
  }
  const words = Object.fromEntries(["weekday", "month"].map((part) => [part, new Intl.DateTimeFormat("en-GB", { [part]: "short", timeZone: "UTC" })]));
  function formatDate({ timestamp, template, type }) {
    const t = new Date(timestamp + IST), two = (n) => String(n).padStart(2, "0");
    const clock = `${two(t.getUTCHours())}:${two(t.getUTCMinutes())}`;
    const date = `${t.getUTCDate()} ${words.month.format(t)}`, year = t.getUTCFullYear();
    if (type !== "xAxis") return unit() === "day" ? `${words.weekday.format(t)} ${date} ${year}` : `${words.weekday.format(t)} ${date} ${clock}`;
    if (template === "YYYY") return String(year);
    if (template === "YYYY-MM") return `${words.month.format(t)} ${year}`;
    return template.includes("HH") && !template.includes("DD") ? clock : date;
  }

  /* ---------- Lines the person draws ---------- */

  const levelStyle = (color, dashed) => ({ style: dashed ? "dashed" : "solid", dashedValue: [5, 4], color, size: 1 });
  klinecharts.registerOverlay({
    name: "box", totalStep: 3, needDefaultPointFigure: true, needDefaultXAxisFigure: true, needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates: [a, b] }) => (b ? [{ type: "rect", attrs: { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) }, styles: { style: "stroke_fill" } }] : []),
  });
  klinecharts.registerOverlay({
    name: "measure", totalStep: 3, needDefaultPointFigure: true, needDefaultXAxisFigure: true, needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates: [a, b], overlay }) => {
      if (!b) return [];
      const [from, to] = overlay.points, gap = to.value - from.value, color = colour(gap < 0 ? "fall" : "rise");
      const list = chart.getDataList(), at = (time) => list.findLastIndex((bar) => bar.timestamp <= time);
      const bars = Math.abs(at(to.timestamp ?? Infinity) - at(from.timestamp ?? Infinity));
      const sign = gap < 0 ? "−" : "+";
      const text = `${sign}${number(Math.abs(gap))} (${sign}${number(Math.abs((100 * gap) / from.value))}%), ${bars} ${bars === 1 ? "candle" : "candles"}`;
      return [
        { type: "rect", attrs: { x: Math.min(a.x, b.x), y: Math.min(a.y, b.y), width: Math.abs(a.x - b.x), height: Math.abs(a.y - b.y) }, styles: { style: "fill", color: faint(color, 16) } },
        { type: "text", ignoreEvent: true, attrs: { x: (a.x + b.x) / 2, y: b.y + (gap < 0 ? 6 : -6), text, align: "center", baseline: gap < 0 ? "top" : "bottom" }, styles: { backgroundColor: color, borderColor: color } },
      ];
    },
  });
  klinecharts.registerOverlay({
    name: "trades", totalStep: 2,
    createPointFigures: ({ coordinates, overlay }) => {
      const marks = overlay.extendData.map((mark, n) => {
        const at = coordinates[n], way = mark.kind === "buy" ? 1 : -1;
        return at && { ...mark, x: at.x, way, tip: at.y + 4 * way, end: at.y + 14 * way, color: colour(mark.kind === "buy" ? "line" : "warn") };
      }).filter(Boolean);
      const taken = marks.map(({ x, tip, end }) => [x - 6, x + 6, Math.min(tip, end), Math.max(tip, end)]);
      const figures = marks.map(({ x, tip, end, color }) => ({ type: "polygon", ignoreEvent: true, attrs: { coordinates: [{ x, y: tip }, { x: x - 6, y: end }, { x: x + 6, y: end }] }, styles: { style: "fill", color } }));
      // The newest trades get their names first. A name that would cover something is left out.
      for (const { x, way, end, color, text } of marks.reverse()) {
        const half = klinecharts.utils.calcTextWidth(text, 12) / 2 + 4, y = end + 2 * way;
        const room = [x - half, x + half, way > 0 ? y : y - 16, way > 0 ? y + 16 : y];
        if (taken.some(([left, right, top, bottom]) => room[0] < right && room[1] > left && room[2] < bottom && room[3] > top)) continue;
        taken.push(room);
        figures.push({ type: "text", ignoreEvent: true, attrs: { x, y, text, align: "center", baseline: way > 0 ? "top" : "bottom" }, styles: { color, backgroundColor: faint(colour("bg"), 80), borderSize: 0 } });
      }
      return figures;
    },
  });
  klinecharts.registerOverlay({
    name: "level", totalStep: 2,
    createPointFigures: ({ coordinates: [at], bounding, overlay }) => {
      if (!at) return [];
      const { text, color } = overlay.extendData;
      return [
        { type: "line", ignoreEvent: true, attrs: { coordinates: [{ x: 0, y: at.y }, { x: bounding.width, y: at.y }] }, styles: levelStyle(colour(color), true) },
        { type: "text", ignoreEvent: true, attrs: { x: bounding.width - 4, y: at.y, text, align: "right", baseline: "bottom" }, styles: { color: colour(color), backgroundColor: "transparent", borderSize: 0 } },
      ];
    },
    createYAxisFigures: ({ coordinates: [at], bounding, overlay }) => (at ? { type: "text", ignoreEvent: true, attrs: { x: 0, y: at.y, text: number(overlay.points[0].value), align: "left", baseline: "middle", width: bounding.width }, styles: { backgroundColor: colour(overlay.extendData.color), color: colour("bg"), borderSize: 0 } } : []),
  });

  let drawing = null; // the drawing that is not finished
  let selected = null;
  const finished = new Set();
  const drawings = () => chart.getOverlays({ groupId: "drawings" }).filter((o) => finished.has(o.id));
  // Drawings on invented prices must not turn up on real ones.
  const shelf = () => `drawings ${state?.source} ${symbol} ${state?.expiry || ""}`.trim();
  const plainDrawings = () => drawings().map(({ name, points }) => ({ name, points: points.map(({ timestamp, value }) => ({ timestamp, value })) }));
  const saveDrawings = () => memory.set(shelf(), plainDrawings());
  function addDrawing(name, points) {
    const id = chart.createOverlay({
      name, groupId: "drawings", ...(points && { points }), mode: settings.magnet ? "weak_magnet" : "normal",
      onDrawing: ({ overlay }) => guide(name, overlay.currentStep),
      onDrawEnd: ({ overlay }) => {
        drawing = null;
        pressTool(null);
        // A click on the price or time scale has only half of a point, which could not be kept.
        const half = overlay.points.some(({ timestamp, value }) => (timestamp == null && name !== "horizontalStraightLine") || (value == null && name !== "verticalStraightLine"));
        if (half) {
          setTimeout(() => chart.removeOverlay({ id: overlay.id }));
          note("Not drawn. Click on the chart itself, not on the scale beside it.");
          return;
        }
        finished.add(overlay.id);
        saveDrawings();
      },
      onPressedMoveEnd: () => saveDrawings(),
      onSelected: ({ overlay }) => { selected = overlay.id; },
      onDeselected: () => { selected = null; },
      onRightClick: ({ overlay, preventDefault }) => { preventDefault?.(); remove([overlay.id]); },
    });
    if (points && id) finished.add(id);
    return id;
  }
  function loadDrawings() {
    stopDrawing();
    chart.removeOverlay({ groupId: "drawings" });
    finished.clear();
    selected = null;
    for (const { name, points } of memory.get(shelf(), [])) addDrawing(name, points);
  }
  function stopDrawing() {
    if (drawing) chart.removeOverlay({ id: drawing });
    drawing = null;
    pressTool(null);
  }
  function pressTool(name) {
    guide(name, 1);
    for (const button of $("tools").querySelectorAll("[data-tool]")) button.setAttribute("aria-pressed", button.dataset.tool === name);
  }
  function remove(ids) {
    const before = plainDrawings();
    for (const id of ids) { chart.removeOverlay({ id }); finished.delete(id); }
    selected = null;
    saveDrawings();
    if (!ids.length) { note("There are no drawings to remove."); return; }
    const from = shelf();
    note(`Removed ${ids.length} ${ids.length === 1 ? "drawing" : "drawings"}.`, "Undo", () => {
      if (from !== shelf()) return;
      memory.set(from, before);
      loadDrawings();
    });
  }
  /* Say what to click next, for as long as a drawing is not finished. */
  let guiding = false;
  function guide(name, step) {
    const clicks = TOOLS.find(([tool]) => tool === name)?.[3];
    if (!clicks && !guiding) return;
    guiding = Boolean(clicks);
    clearTimeout(noteTimer);
    put($("note"), clicks ? `${clicks[Math.min(step, clicks.length) - 1]}. Esc cancels.` : "");
  }
  let noteTimer;
  function note(text, action, run) {
    guiding = false;
    $("note").replaceChildren(text, ...(action ? [" ", make("button", { type: "button", textContent: action, onclick: () => { $("note").replaceChildren(); run(); } })] : []));
    clearTimeout(noteTimer);
    noteTimer = setTimeout(() => $("note").replaceChildren(), 8000);
  }

  let drawnTrades = "", ordered = null; // an order that waits for its price, on the scalping page
  function drawTrades(again) {
    if (!state?.marks || !shown.length) return;
    const levels = { ...state.levels, ...(ordered && { order: ordered.price }) };
    const text = JSON.stringify([state.marks, levels, ordered]);
    if (!again && text === drawnTrades) return;
    drawnTrades = text;
    chart.removeOverlay({ groupId: "trades" });
    const fixed = { groupId: "trades", lock: true };
    const first = shown[0].timestamp;
    const marks = state.marks.filter((mark) => bucket(mark.ms) >= first);
    if (marks.length) chart.createOverlay({ ...fixed, name: "trades", points: marks.map((mark) => ({ timestamp: bucket(mark.ms), value: mark.price })), extendData: marks });
    const names = { target: ["Target", "gain"], entry: ["You paid", "line"], stop: ["Stop", "loss"], order: [ordered?.text, "warn"] };
    for (const [name, value] of Object.entries(levels)) {
      const [label, color] = names[name];
      chart.createOverlay({ ...fixed, name: "level", points: [{ timestamp: shown.at(-1).timestamp, value }], extendData: { text: label, color } });
    }
  }

  /* ---------- Indicators ---------- */

  function fits(need) {
    if (need === "volume") return Boolean(state?.volume);
    return need !== "intraday" || unit() === "minute";
  }
  function drawIndicators() {
    for (const [name, , , over, need] of INDICATORS) {
      const wanted = settings.indicators[name] && fits(need) ? settings.indicators[name] : null;
      const [there] = chart.getIndicators({ name });
      if (there && !wanted) chart.removeIndicator({ name });
      else if (there) {
        if (String(there.calcParams) !== String(wanted)) chart.overrideIndicator({ name, calcParams: wanted });
      } else if (wanted) {
        chart.createIndicator({ name, ...(wanted.length && { calcParams: wanted }), ...(over && { paneId: "candle_pane" }) }, over);
        if (!over) chart.setPaneOptions({ id: chart.getIndicators({ name })[0].paneId, height: document.body.classList.contains("small") ? 70 : 110 });
      }
    }
    look();
  }
  function listIndicators() {
    const rows = (over) => INDICATORS.filter((i) => i[3] === over).map(([name, title, usual, , need]) => {
      const on = settings.indicators[name];
      const box = make("input", { type: "checkbox", checked: Boolean(on) });
      const fields = usual.map((value, n) => make("input", { type: "number", value: on?.[n] ?? value, min: 0, step: "any", ariaLabel: `${title}, setting ${n + 1}` }));
      const change = () => {
        const values = fields.map((field, n) => (Number(field.value) > 0 ? Number(field.value) : usual[n]));
        if (box.checked) settings.indicators[name] = values.map((v, n) => (usual[n] >= 1 && !(name === "SUPERTREND" || name === "BOLL") ? Math.max(1, Math.round(v)) : v));
        else delete settings.indicators[name];
        keep();
        drawIndicators();
      };
      box.onchange = change;
      for (const field of fields) field.onchange = () => { box.checked = true; change(); };
      const why = fits(need) ? "" : need === "volume" ? "no volume here" : "intraday only";
      return make("div", { className: `indicator${why ? " off" : ""}` }, make("label", {}, box, title, ...(why ? [make("small", { textContent: why })] : [])), ...fields);
    });
    $("list").replaceChildren(make("h2", { textContent: "On the price" }), ...rows(true), make("h2", { textContent: "Below the price" }), ...rows(false));
  }

  /* ---------- Buttons ---------- */

  const fill = (box, choices, chosen) => box.replaceChildren(...Object.entries(choices).map(([value, textContent]) => make("option", { value, textContent, selected: value === chosen })));
  function drawIntervals() {
    if (!$("intervals").children.length) {
      $("intervals").append(...COMMON.map((name) => make("button", { type: "button", textContent: name, onclick: () => setInterval_(name) })));
      fill($("moreIntervals"), { "": "More", ...Object.fromEntries(Object.keys(INTERVALS).filter((n) => !COMMON.includes(n)).map((n) => [n, n])) });
    }
    for (const button of $("intervals").children) button.setAttribute("aria-pressed", button.textContent === settings.interval);
    const other = !COMMON.includes(settings.interval);
    $("moreIntervals").value = other ? settings.interval : "";
    $("moreIntervals").classList.toggle("on", other);
  }
  function setInterval_(name) {
    if (!(name in INTERVALS)) { drawIntervals(); return; }
    settings.interval = name;
    keep();
    drawIntervals();
    stopDrawing();
    const size = INTERVALS[name];
    chart.setPeriod(typeof size === "number" ? { type: "minute", span: size } : { type: size, span: 1 });
    drawIndicators();
    title();
  }
  $("moreIntervals").onchange = (event) => setInterval_(event.target.value);
  fill($("type"), TYPES, settings.type);
  $("type").onchange = (event) => {
    const other = (settings.type === "heikin") !== (event.target.value === "heikin");
    settings.type = event.target.value;
    keep();
    look();
    if (other) redraw();
  };
  fill($("scale"), SCALES, settings.scale);
  const setScale = () => chart.overrideYAxis({ paneId: "candle_pane", name: settings.scale, gap: { top: 0.16, bottom: 0.08 } });
  $("scale").onchange = (event) => { settings.scale = event.target.value; keep(); setScale(); };
  $("in").onclick = () => chart.zoomAtCoordinate(1.3, undefined, 150);
  $("out").onclick = () => chart.zoomAtCoordinate(1 / 1.3, undefined, 150);
  $("latest").onclick = () => chart.scrollToRealTime(200);
  $("picture").onclick = () => make("a", { download: `${state?.name || "chart"} ${settings.interval}.png`, href: chart.getConvertPictureUrl(true, "png", colour("bg")) }).click();
  // "noopener" gives the tab a process of its own, so if it crashes the signal screen stays up.
  $("tab").onclick = () => window.open(`/chart#${symbol}`, "_blank", "noopener");
  const full = () => (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen());
  $("full").onclick = full;
  function resize() {
    const small = framed && !document.fullscreenElement;
    document.body.classList.toggle("small", small);
    document.body.classList.toggle("scalp", scalp && small);
    document.body.classList.toggle("row", small || innerWidth < 760);
    stepBack();
    put($("full"), document.fullscreenElement ? "Shrink" : "Expand");
  }
  /* The small chart blurs while a big one is open. The app counts the open ones, so it also
     notices a tab that was closed or crashed. */
  let away = false, wanted = false, backTimer;
  function stepBack() {
    const hide = away && !wanted && document.body.classList.contains("small");
    document.body.classList.toggle("away", hide);
    $("away").hidden = !hide;
    $("bar").inert = $("stage").inert = hide;
  }
  function watchBig(open) {
    if (!framed || scalp) return;
    if (open) { clearTimeout(backTimer); backTimer = null; away = true; }
    // A big chart that reloads or changes its option is gone for a moment.
    else if (away) backTimer ??= setTimeout(() => { backTimer = null; away = wanted = false; stepBack(); }, 1200);
    stepBack();
  }
  $("here").onclick = () => { wanted = true; stepBack(); };
  document.addEventListener("fullscreenchange", resize);
  window.addEventListener("resize", resize);
  resize();
  $("indicators").addEventListener("toggle", () => $("indicators").open && listIndicators());
  document.addEventListener("pointerdown", (event) => { if (!$("indicators").contains(event.target)) $("indicators").open = false; });

  const icon = (path) => { const holder = make("span"); holder.innerHTML = `<svg viewBox="0 0 20 20" aria-hidden="true"><path d="${path}"/></svg>`; return holder.firstChild; };
  const tool = (label, path, onclick, name, help = label) => { const b = make("button", { type: "button", title: help, onclick }, icon(path), make("span", { textContent: label })); b.setAttribute("aria-label", help); if (name) { b.dataset.tool = name; b.setAttribute("aria-pressed", false); } return b; };
  $("tools").append(make("b", { textContent: "Draw" }), ...TOOLS.map(([name, label, path]) => tool(label, path, () => {
    const again = drawing && chart.getOverlays({ id: drawing })[0]?.name === name;
    stopDrawing();
    if (again) return;
    drawing = addDrawing(name);
    pressTool(name);
  }, name)), make("hr"));
  $("tools").querySelector("button").className = "first";
  const magnet = tool("Snap to prices", "M5 3v7a5 5 0 0 0 10 0V3h-3v7a2 2 0 0 1-4 0V3zM5 6h3M12 6h3", () => {
    settings.magnet = !settings.magnet;
    keep();
    magnet.setAttribute("aria-pressed", settings.magnet);
    for (const { id } of chart.getOverlays({ groupId: "drawings" })) chart.overrideOverlay({ id, mode: settings.magnet ? "weak_magnet" : "normal" });
  }, undefined, "Snap drawings to candle prices");
  magnet.setAttribute("aria-pressed", settings.magnet);
  $("tools").append(magnet, tool("Remove", "M4 5h12M8 5V3h4v2M6 5l1 12h6l1-12M9 8v6M11 8v6", () => { stopDrawing(); remove(selected ? [selected] : drawings().map((o) => o.id)); }, undefined, "Remove the selected drawing, or all of them"));

  document.addEventListener("keydown", (event) => {
    if (event.target.closest?.("input, select") || event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key === "Escape") { stopDrawing(); $("indicators").open = false; }
    else if ((event.key === "Delete" || event.key === "Backspace") && selected) remove([selected]);
    else if (event.key.toLowerCase() === "f") full();
  });

  /* ---------- Which chart ---------- */

  function title() {
    const text = `${state?.name || "Chart"}, ${settings.interval}${state?.source === "Replay" ? " (replay)" : ""}`;
    if (document.title !== text) document.title = text;
  }
  let choices = "";
  function drawChoices() {
    const [name, side, strike] = symbol.split("-");
    const text = JSON.stringify([state.indexes, symbol]);
    if (text === choices || [$("index"), $("option")].includes(document.activeElement)) return;
    choices = text;
    fill($("index"), Object.fromEntries([...state.indexes.map((i) => [i.id, i.name]), ["INDIAVIX", "India VIX"]]), name);
    const index = state.indexes.find((i) => i.id === name);
    $("option").hidden = !index;
    $("rule").hidden = name !== "NIFTY";
    if (!index) return;
    const option = (kind, value) => make("option", { value: `${name}-${kind}-${value}`, textContent: `${number(value, 0)} ${kind}` });
    const part = (label, ...options) => Object.assign(make("optgroup"), { label }).appendChild(options[0] || make("option")).parentNode;
    const add = (label, options) => { if (options.length) { const box = part(label, options[0]); box.append(...options.slice(1)); $("option").append(box); } };
    $("option").replaceChildren(make("option", { value: name, textContent: "Index" }));
    add("On the signal screen", ["call", "put"].filter((kind) => index.chosen[kind] != null).map((kind) => option(kind, index.chosen[kind])));
    for (const kind of ["call", "put"]) {
      const strikes = new Set(index.strikes);
      if (side === kind) strikes.add(Number(strike));
      add(kind === "call" ? "Calls" : "Puts", [...strikes].sort((a, b) => a - b).map((value) => option(kind, value)));
    }
    $("option").value = side ? `${name}-${side}-${Number(strike)}` : name;
  }
  // The rules page starts from the indicators that are switched on here. It knows Nifty 50 only.
  $("rule").onclick = () => {
    const size = INTERVALS[settings.interval];
    const chart = { minutes: typeof size === "number" ? size : 375, heikin: settings.type === "heikin", indicators: Object.fromEntries(Object.entries(settings.indicators).filter(([name]) => fits(INDICATORS.find((i) => i[0] === name)?.[4]))) };
    window.open(`/rules#chart=${encodeURIComponent(JSON.stringify(chart))}`, "_blank");
  };
  for (const id of ["index", "option"]) $(id).onchange = (event) => { event.target.blur(); choices = ""; location.hash = event.target.value; };

  function say(text) { $("problem").hidden = !text; put($("problem"), text || ""); loadProblem = text || ""; }
  let loadProblem = "";

  function render(message) {
    const first = !state || state.symbol !== message.symbol, restarted = state && state.id !== message.id;
    const traded = state?.volume !== message.volume;
    state = message;
    watchBig(message.big);
    const problem = message.problem || loadProblem;
    $("problem").hidden = !problem;
    put($("problem"), problem);
    put($("source"), message.source);
    put($("clock"), message.time);
    drawChoices();
    if (!message.minutes) return;
    const price = message.minutes.at(-1)?.[4], before = message.previous_close;
    put($("price"), price == null ? "–" : number(price));
    const change = price != null && before ? price - before : null;
    put($("change"), change == null ? "" : `${change < 0 ? "▼" : "▲"} ${number(Math.abs(change))} (${change < 0 ? "−" : "+"}${number(Math.abs((100 * change) / before))}%)`);
    $("change").className = change == null ? "" : change < 0 ? "loss" : "gain";
    title();
    if (traded && !first) drawIndicators();
    if (first) { drawIndicators(); loadDrawings(); if ($("indicators").open) listIndicators(); }
    if (restarted) reload();
    else follow();
    drawTrades(first);
  }

  // The scalping page sets the interval of all its charts, and hears which price was clicked.
  if (scalp) {
    const tell = (message) => window.parent.postMessage({ ...message, symbol }, location.origin);
    window.addEventListener("message", ({ source, origin, data }) => {
      if (source !== window.parent || origin !== location.origin) return;
      if (data.interval && data.interval !== settings.interval) setInterval_(data.interval);
      if ("order" in data) { ordered = data.order; drawTrades(false); }
      if ("pick" in data) document.body.classList.toggle("picking", data.pick);
    });
    let from = null;
    $("chart").addEventListener("pointerdown", (event) => { from = [event.clientX, event.clientY]; }, true);
    $("chart").addEventListener("pointerup", (event) => {
      const moved = !from || Math.hypot(event.clientX - from[0], event.clientY - from[1]) > 4;
      if (moved || event.button || drawing || !document.body.classList.contains("picking")) return;
      const box = $("chart").getBoundingClientRect(), pane = chart.getSize("candle_pane", "main");
      const [x, y] = [event.clientX - box.left, event.clientY - box.top];
      if (pane && (x > pane.width || y > pane.height)) return;
      const price = chart.convertFromPixel([{ x, y }], { paneId: "candle_pane" })[0]?.value;
      if (price > 0) tell({ price });
    }, true);
    document.addEventListener("keydown", (event) => {
      if (!event.target.closest?.("input, select") && !event.repeat && !event.ctrlKey && !event.metaKey && !event.altKey) tell({ key: event.key });
    });
    tell({ ready: true });
  }

  function connect() {
    link?.close();
    link = Link(`/chart/live?symbol=${encodeURIComponent(symbol)}${framed ? "" : "&big=1"}`, {
      message: render,
      back: () => { say(""); reload(); },
      stopped: () => say("The app has stopped, so this chart is frozen. Start the app again."),
      silent: () => say("The app is not answering, so what you see may be old. Trying again."),
    });
  }
  function choose() {
    const next = decodeURIComponent(location.hash.slice(1)) || "NIFTY";
    if (next === symbol) return;
    symbol = next;
    base = {};
    more = {};
    shown = [];
    place = null;
    drawnTrades = "";
    say("");
    stopDrawing();
    chart.removeOverlay();
    connect();
    chart.setSymbol({ ticker: symbol, pricePrecision: 2, volumePrecision: 0 });
  }

  const chart = klinecharts.init($("chart"), {
    timezone: "Asia/Kolkata", formatter: { formatDate }, zoomAnchor: "cursor",
    thousandsSeparator: { format: (value) => { const n = Number(value); return Number.isFinite(n) && value !== "" ? number(n, (String(value).split(".")[1] || "").length) : String(value); } },
  });
  look();
  drawIntervals();
  setScale();
  chart.setDataLoader(loader);
  setInterval_(settings.interval);
  new ResizeObserver(() => {
    const newest = chart.getVisibleRange().realTo >= chart.getDataList().length;
    chart.resize();
    if (newest) chart.scrollToRealTime();
  }).observe($("chart"));
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", look);
  window.addEventListener("hashchange", choose);
  // Another tab changed the drawings.
  window.addEventListener("storage", (event) => { if (state && event.key === shelf()) loadDrawings(); });
  choose();
}

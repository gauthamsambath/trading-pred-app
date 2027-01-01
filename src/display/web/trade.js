"use strict";
/* One trade of a test, drawn on that day's minutes of Nifty and of the option. */
const TradeChart = (() => {
  const MINUTE = 60_000, OPEN = 9 * 60 + 15;
  const colour = (name) => {
    const probe = document.body.appendChild(document.createElement("i"));
    probe.style.color = `var(--${name})`;
    const found = getComputedStyle(probe).color;
    probe.remove();
    return found;
  };
  const number = (v) => Number(v).toLocaleString("en-IN", { maximumFractionDigits: 2 });
  const boxes = ["lookIndex", "lookOption"];

  // An arrow under the buy and one over the sale, with its name.
  klinecharts.registerOverlay({
    name: "oneTrade", totalStep: 2,
    createPointFigures: ({ coordinates, overlay }) => coordinates.flatMap(({ x, y }, n) => {
      const way = n ? -1 : 1, tip = y + 4 * way, end = y + 15 * way, color = overlay.extendData.colours[n];
      return [
        { type: "polygon", ignoreEvent: true, attrs: { coordinates: [{ x, y: tip }, { x: x - 7, y: end }, { x: x + 7, y: end }] }, styles: { style: "fill", color } },
        { type: "text", ignoreEvent: true, attrs: { x, y: end + 2 * way, text: n ? "Sold" : "Bought", align: "center", baseline: n ? "bottom" : "top" }, styles: { color, backgroundColor: "transparent", borderSize: 0, size: 13, weight: 600 } },
      ];
    }),
  });

  function one(id, rows, trade) {
    const midnight = Date.parse(`${trade.day}T00:00+05:30`);
    const time = (minute) => midnight + (OPEN + minute) * MINUTE;
    const bars = rows.map(([t, open, high, low, close]) => ({ timestamp: time(t), open, high, low, close }));
    const chart = klinecharts.init(id, {
      timezone: "Asia/Kolkata", thousandsSeparator: { format: (v) => (Number.isFinite(Number(v)) && v !== "" ? number(v) : String(v)) },
    });
    const [soft, grid, rule, rise, fall, line, warn] = ["soft", "grid", "rule", "rise", "fall", "line", "warn"].map(colour);
    const family = getComputedStyle(document.body).fontFamily, text = { color: soft, family, size: 12 };
    const two = { upColor: rise, downColor: fall, noChangeColor: soft };
    chart.setStyles({
      grid: { horizontal: { color: grid || rule }, vertical: { show: false } },
      candle: {
        bar: { ...two, upBorderColor: rise, downBorderColor: fall, noChangeBorderColor: soft, upWickColor: rise, downWickColor: fall, noChangeWickColor: soft },
        priceMark: { show: false }, tooltip: {
          title: { show: false },
          legend: { ...text, template: [["", "{time}"], ["O ", "{open}"], ["H ", "{high}"], ["L ", "{low}"], ["C ", "{close}"]].map(([title, value]) => ({ title, value })) },
        },
      },
      xAxis: { axisLine: { color: rule }, tickLine: { color: rule }, tickText: text },
      yAxis: { axisLine: { color: rule }, tickLine: { color: rule }, tickText: text },
    });
    chart.overrideYAxis?.({ paneId: "candle_pane", gap: { top: 0.3, bottom: 0.25 } });
    chart.setSymbol({ ticker: id, pricePrecision: 2, volumePrecision: 0 });
    chart.setPeriod({ type: "minute", span: 1 });
    chart.setDataLoader({ getBars: ({ type, callback }) => callback(type === "init" ? bars : [], false) });
    // The whole trade and some minutes around it, at a width where the candles can be seen.
    const at = (minute) => Math.max(rows.findLastIndex((row) => row[0] <= minute), 0);
    const from = at(trade.bought), to = at(trade.sold), room = document.getElementById(id).clientWidth - 70;
    const shown = Math.max((to - from) * 1.3, 60);
    chart.setBarSpace(Math.min(Math.max(room / shown, 1.5), 14));
    chart.setOffsetRightDistance?.(10);
    chart.scrollToDataIndex(Math.min(to + Math.round(shown * 0.12), rows.length - 1));
    chart.createOverlay({
      name: "oneTrade", lock: true, extendData: { colours: [line || rise, warn || fall] },
      points: [{ timestamp: bars[from].timestamp, value: bars[from].low }, { timestamp: bars[to].timestamp, value: bars[to].high }],
    });
  }

  function clear() { for (const id of boxes) klinecharts.dispose(id); }
  return {
    clear,
    draw(prices, trade) {
      clear();
      [prices.index, prices.option].forEach((rows, n) => { if (rows.length) one(boxes[n], rows, trade); });
    },
  };
})();

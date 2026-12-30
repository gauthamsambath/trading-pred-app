"use strict";
/* Indicators for the price chart, by the usual formulas, so that they read the same as in other
   trading apps. The chart library has its own versions of some, but they follow other customs:
   its RSI, MACD bars and parabolic SAR would not match what people see at their broker. */
const Formulas = (() => {
  const DAY = 86_400_000, IST = 19_800_000;
  const dayOf = (time) => Math.floor((time + IST) / DAY);

  /* Each takes a list with gaps (null) only at the start, and returns one as long. */
  function smooth(values, length, next) {
    const out = [];
    let sum = 0, count = 0, last = null;
    for (const value of values) {
      if (value == null) { out.push(null); continue; }
      count += 1;
      if (count <= length) { sum += value; last = count === length ? sum / length : null; }
      else last = next(last, value);
      out.push(last);
    }
    return out;
  }
  const ema = (values, n) => smooth(values, n, (last, value) => last + (2 / (n + 1)) * (value - last));
  const wilder = (values, n) => smooth(values, n, (last, value) => last + (value - last) / n);
  const average = (values, n) => values.map((value, i) => {
    if (value == null || i < n - 1 || values[i - n + 1] == null) return null;
    let sum = 0;
    for (let k = i - n + 1; k <= i; k++) sum += values[k];
    return sum / n;
  });
  const minus = (a, b) => a.map((value, i) => (value == null || b[i] == null ? null : value - b[i]));

  function trueRange(bars) {
    return bars.map((bar, i) => {
      if (!i) return bar.high - bar.low;
      const before = bars[i - 1].close;
      return Math.max(bar.high, before) - Math.min(bar.low, before);
    });
  }
  const atr = (bars, n) => wilder(trueRange(bars), n);

  function rsi(bars, n) {
    const change = bars.map((bar, i) => (i ? bar.close - bars[i - 1].close : null));
    const up = wilder(change.map((c) => (c == null ? null : Math.max(c, 0))), n);
    const down = wilder(change.map((c) => (c == null ? null : Math.max(-c, 0))), n);
    return up.map((u, i) => (u == null ? null : u + down[i] === 0 ? 50 : (100 * u) / (u + down[i])));
  }

  function macd(bars, fast, slow, signal) {
    const closes = bars.map((bar) => bar.close);
    const line = minus(ema(closes, fast), ema(closes, slow));
    const smoothed = ema(line, signal);
    return { line, signal: smoothed, gap: minus(line, smoothed) };
  }

  function stochastic(bars, n, slow, n2) {
    const raw = bars.map((bar, i) => {
      if (i < n - 1) return null;
      const part = bars.slice(i - n + 1, i + 1);
      const low = Math.min(...part.map((b) => b.low)), high = Math.max(...part.map((b) => b.high));
      return high === low ? 50 : (100 * (bar.close - low)) / (high - low);
    });
    const k = average(raw, slow);
    return { k, d: average(k, n2) };
  }

  function adx(bars, n) {
    const plus = [], less = [];
    bars.forEach((bar, i) => {
      if (!i) { plus.push(null); less.push(null); return; }
      const up = bar.high - bars[i - 1].high, down = bars[i - 1].low - bar.low;
      plus.push(up > down && up > 0 ? up : 0);
      less.push(down > up && down > 0 ? down : 0);
    });
    const range = wilder(trueRange(bars).map((v, i) => (i ? v : null)), n);
    const share = (moves) => wilder(moves, n).map((v, i) => (v == null ? null : range[i] ? (100 * v) / range[i] : 0));
    const up = share(plus), down = share(less);
    const strength = up.map((u, i) => (u == null ? null : u + down[i] ? (100 * Math.abs(u - down[i])) / (u + down[i]) : 0));
    return { adx: wilder(strength, n), up, down };
  }

  function supertrend(bars, n, times) {
    const range = atr(bars, n), out = [];
    let top, bottom, rising = true;
    bars.forEach((bar, i) => {
      if (range[i] == null) { out.push({}); return; }
      const middle = (bar.high + bar.low) / 2, before = bars[i - 1]?.close;
      const high = middle + times * range[i], low = middle - times * range[i];
      const first = top === undefined;
      top = first || high < top || before > top ? high : top;
      bottom = first || low > bottom || before < bottom ? low : bottom;
      if (first) rising = bar.close >= middle;
      else if (rising ? bar.close < bottom : bar.close > top) rising = !rising;
      out.push(rising ? { up: bottom } : { down: top });
    });
    return out;
  }

  function sar(bars, start, step, most) {
    const out = [];
    let rising = true, stop, peak, speed = start;
    bars.forEach((bar, i) => {
      if (!i) { out.push(null); return; }
      const a = bars[i - 1], b = bars[i - 2] ?? a;
      if (i === 1) {
        rising = bar.close >= a.close;
        stop = rising ? a.low : a.high;
        peak = rising ? Math.max(a.high, bar.high) : Math.min(a.low, bar.low);
        out.push(stop);
        return;
      }
      stop += speed * (peak - stop);
      stop = rising ? Math.min(stop, a.low, b.low) : Math.max(stop, a.high, b.high);
      if (rising ? bar.low < stop : bar.high > stop) {
        rising = !rising;
        stop = rising ? Math.min(peak, bar.low) : Math.max(peak, bar.high);
        peak = rising ? bar.high : bar.low;
        speed = start;
      } else if (rising ? bar.high > peak : bar.low < peak) {
        peak = rising ? bar.high : bar.low;
        speed = Math.min(speed + step, most);
      }
      out.push(stop);
    });
    return out;
  }

  /* Starts again every day. */
  function vwap(bars) {
    let day, money = 0, units = 0;
    return bars.map((bar) => {
      if (dayOf(bar.timestamp) !== day) { day = dayOf(bar.timestamp); money = units = 0; }
      money += ((bar.high + bar.low + bar.close) / 3) * (bar.volume || 0);
      units += bar.volume || 0;
      return units ? money / units : null;
    });
  }

  /* Classic pivot levels from the day before. */
  function pivots(bars) {
    let day, high, low, close, levels = {};
    return bars.map((bar) => {
      const starts = dayOf(bar.timestamp) !== day;
      if (starts) {
        if (day !== undefined) {
          const p = (high + low + close) / 3;
          levels = { p, r1: 2 * p - low, s1: 2 * p - high, r2: p + high - low, s2: p - high + low };
        }
        day = dayOf(bar.timestamp);
        [high, low] = [bar.high, bar.low];
      }
      high = Math.max(high, bar.high);
      low = Math.min(low, bar.low);
      close = bar.close;
      return starts ? {} : levels; // the gap keeps one day's line from running into the next
    });
  }

  return { ema, wilder, average, atr, rsi, macd, stochastic, adx, supertrend, sar, vwap, pivots };
})();

if (typeof klinecharts !== "undefined") {
  const F = Formulas;
  const line = (key, title) => ({ key, title: `${title}: `, type: "line" });
  const rows = (columns, count) => Array.from({ length: count }, (_, i) =>
    Object.fromEntries(Object.entries(columns).map(([key, values]) => [key, values[i]])));
  const add = (name, shortName, calcParams, figures, calc, more = {}) =>
    klinecharts.registerIndicator({ name, shortName, calcParams, figures, calc: (bars, { calcParams: p }) => calc(bars, ...p), precision: 2, ...more });
  const onPrice = { series: "price", shouldOhlc: false };

  add("RSI", "RSI", [14], [line("rsi", "RSI")], (bars, n) => rows({ rsi: F.rsi(bars, n) }, bars.length));
  add("MACD", "MACD", [12, 26, 9], [
    { key: "gap", title: "Histogram: ", type: "bar", baseValue: 0, styles: ({ data, indicator, defaultStyles }) => {
      const bar = (indicator.styles || defaultStyles).bars[0];
      return { style: "fill", color: (data.current?.gap ?? 0) >= 0 ? bar.upColor : bar.downColor };
    } },
    line("line", "MACD"), line("signal", "Signal"),
  ], (bars, ...p) => rows(F.macd(bars, ...p), bars.length));
  add("STOCH", "Stochastic", [14, 3, 3], [line("k", "%K"), line("d", "%D")], (bars, ...p) => rows(F.stochastic(bars, ...p), bars.length));
  add("ADX", "ADX", [14], [line("adx", "ADX"), line("up", "+DI"), line("down", "−DI")], (bars, n) => rows(F.adx(bars, n), bars.length));
  add("ATR", "ATR", [14], [line("atr", "ATR")], (bars, n) => rows({ atr: F.atr(bars, n) }, bars.length));
  add("SUPERTREND", "Supertrend", [10, 3], [line("up", "Up"), line("down", "Down")], (bars, ...p) => F.supertrend(bars, ...p), onPrice);
  add("SAR", "SAR", [0.02, 0.02, 0.2], [{ key: "sar", title: "SAR: ", type: "circle" }], (bars, ...p) => rows({ sar: F.sar(bars, ...p) }, bars.length), onPrice);
  add("VWAP", "VWAP", [], [line("vwap", "VWAP")], (bars) => rows({ vwap: F.vwap(bars) }, bars.length), onPrice);
  add("PIVOTS", "Pivots", [], [line("p", "P"), line("r1", "R1"), line("s1", "S1"), line("r2", "R2"), line("s2", "S2")], (bars) => F.pivots(bars), onPrice);
}
if (typeof module !== "undefined") module.exports = Formulas;

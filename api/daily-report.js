// Resumen técnico del Reporte de Mercado (futuros, VIX, SPY y QQQ con Bollinger y SMA 20/40/100/200).
const { getJson, smaSeries, send } = require("./_lib");
const { guard } = require("./_auth");

async function fetchChart(symbol, range, interval, includePrePost = false) {
  let last;
  for (const host of ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]) {
    try {
      const url = `https://${host}/v8/finance/chart/${encodeURIComponent(symbol)}?range=${range}&interval=${interval}&includePrePost=${includePrePost}`;
      const j = await getJson(url);
      const res = j.chart && j.chart.result && j.chart.result[0];
      if (!res) throw new Error("sin datos");
      const q = ((res.indicators || {}).quote || [{}])[0] || {};
      const closes = (q.close || []).filter(v => v != null).map(Number);
      return { meta: res.meta || {}, closes };
    } catch (e) { last = e; }
  }
  throw last;
}

function bollingerLast(closes, window = 20, k = 2) {
  if (closes.length < window) return null;
  const sma20 = smaSeries(closes, window);
  const mid = sma20[sma20.length - 1];
  const slice = closes.slice(-window);
  const variance = slice.reduce((acc, x) => acc + (x - mid) ** 2, 0) / window;
  const std = Math.sqrt(variance);
  const upper = mid + k * std;
  const lower = mid - k * std;
  const last = closes[closes.length - 1];
  const pctB = upper > lower ? (last - lower) / (upper - lower) : 0.5;
  return { lower, mid, upper, pct_b: pctB };
}

function summarizeSeries(closes) {
  const s40 = smaSeries(closes, 40);
  const s100 = smaSeries(closes, 100);
  const s200 = smaSeries(closes, 200);
  const bb = bollingerLast(closes, 20, 2);
  return {
    close: closes[closes.length - 1] ?? null,
    bb,
    sma20: bb ? bb.mid : null,
    sma40: s40[s40.length - 1] ?? null,
    sma100: s100[s100.length - 1] ?? null,
    sma200: s200[s200.length - 1] ?? null,
  };
}

async function quoteSnapshot(symbol) {
  const { meta, closes } = await fetchChart(symbol, "5d", "1m", true);
  const price = meta.preMarketPrice ?? meta.regularMarketPrice ?? closes[closes.length - 1] ?? null;
  const prev = meta.chartPreviousClose ?? meta.previousClose ?? null;
  const changePct = price != null && prev ? ((price / prev) - 1) * 100 : null;
  return { symbol, price, prev_close: prev, change_pct: changePct };
}

module.exports = guard(async (_req, res) => {
  try {
    const [es, nq, vix, spySnap, qqqSnap, spy1h, spy1d, qqq1h, qqq1d] = await Promise.all([
      quoteSnapshot("ES=F"),
      quoteSnapshot("NQ=F"),
      quoteSnapshot("^VIX"),
      quoteSnapshot("SPY"),
      quoteSnapshot("QQQ"),
      fetchChart("SPY", "1mo", "1h"),
      fetchChart("SPY", "2y", "1d"),
      fetchChart("QQQ", "1mo", "1h"),
      fetchChart("QQQ", "2y", "1d"),
    ]);

    send(res, 200, {
      generated_at: new Date().toISOString(),
      futures: { sp500: es, nasdaq100: nq, vix },
      spy: { quote: spySnap, h1: summarizeSeries(spy1h.closes), d1: summarizeSeries(spy1d.closes) },
      qqq: { quote: qqqSnap, h1: summarizeSeries(qqq1h.closes), d1: summarizeSeries(qqq1d.closes) },
    }, 60);
  } catch (e) {
    send(res, 500, { error: e.message }, 0);
  }
});

#!/usr/bin/env python3
"""
Generador y enviador del Reporte de Mercado diario para Bolsa APP.
Descarga datos de Yahoo Finance, calcula Bandas de Bollinger (20,2), %B y SMA 20/40/100/200,
genera gráficos de velas de 1h (1 mes) y diarios (6 meses) para SPY y QQQ,
y envía el correo HTML por Gmail SMTP.
"""

import argparse
import datetime as dt
import json
import math
import os
import smtplib
import ssl
import sys
import tempfile
import urllib.parse
import urllib.request
from email.mime.image import MIMEImage
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
TZ_NY = ZoneInfo("America/New_York")
TZ_VE = ZoneInfo("America/Caracas")


def fetch_yahoo_chart(symbol: str, range_str: str, interval: str, include_prepost: bool = False) -> dict:
    """Consulta la API pública de gráficos de Yahoo Finance con respaldo entre query1 y query2."""
    params = urllib.parse.urlencode(
        {
            "range": range_str,
            "interval": interval,
            "includePrePost": "true" if include_prepost else "false",
        }
    )
    encoded_sym = urllib.parse.quote(symbol, safe="")
    last_err = None
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{encoded_sym}?{params}"
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            result = (payload.get("chart") or {}).get("result")
            if not result:
                raise RuntimeError(f"Sin datos para {symbol}")
            return result[0]
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Error consultando {symbol}: {last_err}")


def extract_candles(chart_res: dict) -> list[dict]:
    """Extrae velas OHLC válidas a partir de la respuesta de Yahoo Finance."""
    timestamps = chart_res.get("timestamp") or []
    quote = (((chart_res.get("indicators") or {}).get("quote") or [{}])[0]) or {}
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []

    candles = []
    for i, ts in enumerate(timestamps):
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        c = closes[i] if i < len(closes) else None
        if None in (o, h, l, c):
            continue
        candles.append(
            {
                "ts": ts,
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
            }
        )
    return candles


def sma_series(values: list[float], window: int) -> list[float | None]:
    """Calcula la media móvil simple (SMA) para cada punto de la serie."""
    out: list[float | None] = [None] * len(values)
    if len(values) < window:
        return out
    running = sum(values[:window])
    out[window - 1] = running / window
    for i in range(window, len(values)):
        running += values[i] - values[i - window]
        out[i] = running / window
    return out


def bollinger_series(values: list[float], window: int = 20, num_std: float = 2.0):
    """Calcula Bandas de Bollinger (inferior, media SMA20, superior) y %B."""
    mid = sma_series(values, window)
    upper: list[float | None] = [None] * len(values)
    lower: list[float | None] = [None] * len(values)
    pct_b: list[float | None] = [None] * len(values)

    for i in range(window - 1, len(values)):
        m = mid[i]
        if m is None:
            continue
        slice_vals = values[i - window + 1 : i + 1]
        var = sum((x - m) ** 2 for x in slice_vals) / window
        std = math.sqrt(var)
        u = m + num_std * std
        l = m - num_std * std
        upper[i] = u
        lower[i] = l
        span = u - l
        pct_b[i] = (values[i] - l) / span if span > 0 else 0.5
    return lower, mid, upper, pct_b


def compute_indicators(candles: list[dict]) -> dict:
    """Calcula SMA 20/40/100/200 y Bollinger (20,2) sobre la serie de cierres."""
    closes = [c["close"] for c in candles]
    bb_low, bb_mid, bb_up, pct_b = bollinger_series(closes, 20, 2.0)
    return {
        "candles": candles,
        "bb_low": bb_low,
        "bb_mid": bb_mid,
        "bb_up": bb_up,
        "pct_b": pct_b,
        "sma20": bb_mid,
        "sma40": sma_series(closes, 40),
        "sma100": sma_series(closes, 100),
        "sma200": sma_series(closes, 200),
    }


def fetch_quote_snapshot(symbol: str) -> dict:
    """Obtiene precio actual (incluyendo pre-mercado si aplica) y cambio porcentual."""
    res = fetch_yahoo_chart(symbol, "5d", "1m", include_prepost=True)
    meta = res.get("meta") or {}
    candles = extract_candles(res)

    # Prioriza precio de pre-mercado cuando existe y es reciente; si no, regularMarketPrice o último cierre.
    pre_price = meta.get("preMarketPrice")
    reg_price = meta.get("regularMarketPrice")
    last_candle_price = candles[-1]["close"] if candles else None
    price = pre_price if pre_price is not None else (reg_price if reg_price is not None else last_candle_price)

    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose")
    change_pct = ((price / prev_close) - 1.0) * 100.0 if (price is not None and prev_close) else None

    return {
        "symbol": symbol,
        "price": float(price) if price is not None else None,
        "pre_price": float(pre_price) if pre_price is not None else None,
        "reg_price": float(reg_price) if reg_price is not None else None,
        "prev_close": float(prev_close) if prev_close is not None else None,
        "change_pct": float(change_pct) if change_pct is not None else None,
    }


def render_chart(
    symbol: str,
    timeframe_label: str,
    ind: dict,
    visible_bars: int,
    output_path: str,
) -> dict:
    """Dibuja el gráfico de velas con Bollinger (20,2) y SMA 20/40/100/200 y lo guarda en PNG."""
    candles = ind["candles"]
    n_total = len(candles)
    start = max(0, n_total - visible_bars)

    vis_candles = candles[start:]
    x = list(range(len(vis_candles)))
    bb_low = ind["bb_low"][start:]
    bb_mid = ind["bb_mid"][start:]
    bb_up = ind["bb_up"][start:]
    sma40 = ind["sma40"][start:]
    sma100 = ind["sma100"][start:]
    sma200 = ind["sma200"][start:]

    last_low = bb_low[-1]
    last_mid = bb_mid[-1]
    last_up = bb_up[-1]
    last_pct_b = ind["pct_b"][-1]

    fig, ax = plt.subplots(figsize=(10.5, 4.1), dpi=130)
    fig.patch.set_facecolor("#ffffff")
    ax.set_facecolor("#ffffff")

    # Banda de Bollinger sombreada en azul suave.
    valid_bb_x = [i for i in x if bb_low[i] is not None and bb_up[i] is not None]
    if valid_bb_x:
        ax.fill_between(
            valid_bb_x,
            [bb_low[i] for i in valid_bb_x],
            [bb_up[i] for i in valid_bb_x],
            color="#93c5fd",
            alpha=0.25,
            label="Bollinger (20, 2)",
            zorder=1,
        )
        ax.plot(valid_bb_x, [bb_up[i] for i in valid_bb_x], color="#2563eb", linewidth=0.9, zorder=2)
        ax.plot(valid_bb_x, [bb_low[i] for i in valid_bb_x], color="#2563eb", linewidth=0.9, zorder=2)

    # Velas japonesas (verde alza, rojo baja).
    candle_w = 0.58
    for i, c in enumerate(vis_candles):
        is_up = c["close"] >= c["open"]
        color = "#16a34a" if is_up else "#dc2626"
        ax.plot([i, i], [c["low"], c["high"]], color=color, linewidth=0.9, zorder=3)
        body_low = min(c["open"], c["close"])
        body_h = max(abs(c["close"] - c["open"]), 0.01)
        ax.add_patch(
            Rectangle(
                (i - candle_w / 2, body_low),
                candle_w,
                body_h,
                facecolor=color,
                edgecolor=color,
                linewidth=0.6,
                zorder=4,
            )
        )

    # Medias móviles con los colores exactos de la leyenda.
    def plot_ma(series_slice: list[float | None], color: str, label: str, linestyle: str = "-", lw: float = 1.4):
        pts_x = [i for i in x if series_slice[i] is not None]
        if pts_x:
            ax.plot(
                pts_x,
                [series_slice[i] for i in pts_x],
                color=color,
                linestyle=linestyle,
                linewidth=lw,
                label=label,
                zorder=5,
            )

    plot_ma(bb_mid, "#1d4ed8", "SMA 20", linestyle="--", lw=1.2)
    plot_ma(sma40, "#f59e0b", "SMA 40", lw=1.5)
    plot_ma(sma100, "#0f766e", "SMA 100", lw=1.5)
    plot_ma(sma200, "#9333ea", "SMA 200", lw=1.6)

    # Eje X con fechas legibles.
    step = max(1, len(vis_candles) // 7)
    ticks = list(range(0, len(vis_candles), step))
    labels = [
        dt.datetime.fromtimestamp(vis_candles[i]["ts"], tz=TZ_NY).strftime("%d/%m")
        for i in ticks
    ]
    ax.set_xticks(ticks)
    ax.set_xticklabels(labels, fontsize=8.5, color="#4b5563")
    ax.tick_params(axis="y", labelsize=8.5, colors="#4b5563")
    ax.grid(True, linestyle="-", linewidth=0.5, color="#e5e7eb", alpha=0.8)
    ax.spines["top"].set_color("#d1d5db")
    ax.spines["right"].set_color("#d1d5db")
    ax.spines["left"].set_color("#d1d5db")
    ax.spines["bottom"].set_color("#d1d5db")
    ax.set_xlim(-1, len(vis_candles))

    bb_txt = (
        f"BB {last_low:.2f} / {last_mid:.2f} / {last_up:.2f}"
        if None not in (last_low, last_mid, last_up)
        else "BB N/D"
    )
    pb_txt = f"%B {last_pct_b:.2f}" if last_pct_b is not None else "%B N/D"
    ax.set_title(f"{symbol} {timeframe_label} | {bb_txt} | {pb_txt}", fontsize=10.5, fontweight="bold", color="#111827", pad=8)
    ax.legend(loc="upper left", ncol=3, fontsize=8, frameon=True, facecolor="#ffffff", edgecolor="#e5e7eb")

    plt.tight_layout()
    fig.savefig(output_path, dpi=130)
    plt.close(fig)

    return {
        "close": vis_candles[-1]["close"],
        "bb_low": last_low,
        "bb_mid": last_mid,
        "bb_up": last_up,
        "pct_b": last_pct_b,
        "sma20": bb_mid[-1],
        "sma40": sma40[-1],
        "sma100": sma100[-1],
        "sma200": sma200[-1],
    }


def fmt_num(val: float | None, decimals: int = 2) -> str:
    """Formatea números con coma decimal al estilo español."""
    if val is None:
        return "N/D"
    return f"{val:.{decimals}f}".replace(".", ",")


def fmt_pct(val: float | None) -> str:
    """Formatea porcentajes con signo y coma decimal."""
    if val is None:
        return "N/D"
    sign = "+" if val > 0 else ""
    return f"{sign}{val:.1f}%".replace(".", ",")


def describe_band_position(price: float | None, bb_low: float | None, bb_mid: float | None, bb_up: float | None) -> str:
    """Describe la ubicación del precio respecto a las Bandas de Bollinger diarias."""
    if None in (price, bb_low, bb_mid, bb_up):
        return "sin referencia de bandas"
    if price < bb_low:
        return f"abriría <strong>bajo su banda inferior diaria ({fmt_num(bb_low)})</strong>"
    if abs(price - bb_low) / bb_low <= 0.004:
        return f"llega <strong>pegado a la banda inferior diaria ({fmt_num(bb_low)})</strong>"
    if price > bb_up:
        return f"abriría <strong>sobre su banda superior diaria ({fmt_num(bb_up)})</strong>"
    if abs(price - bb_up) / bb_up <= 0.004:
        return f"llega <strong>pegado a la banda superior diaria ({fmt_num(bb_up)})</strong>"
    if price >= bb_mid:
        return f"en la mitad superior del canal (media diaria en {fmt_num(bb_mid)})"
    return f"en la mitad inferior del canal (media diaria en {fmt_num(bb_mid)})"


def describe_market_tone(es_pct: float | None, nq_pct: float | None, vix_price: float | None, vix_pct: float | None) -> tuple[str, str]:
    """Genera el titular y color según el tono de los futuros y el VIX."""
    avg = None
    if es_pct is not None and nq_pct is not None:
        avg = (es_pct + nq_pct) / 2.0
    elif es_pct is not None:
        avg = es_pct
    elif nq_pct is not None:
        avg = nq_pct

    if avg is None:
        return "Apertura con datos parciales.", "#374151"
    if avg <= -1.2:
        lead = "liderada por tecnología" if (nq_pct is not None and es_pct is not None and nq_pct < es_pct) else "generalizada"
        return f"Apertura con fuerte caída, {lead}.", "#dc2626"
    if avg <= -0.35:
        return "Apertura bajista moderada.", "#dc2626"
    if avg >= 1.2:
        return "Apertura con fuerte impulso alcista.", "#16a34a"
    if avg >= 0.35:
        return "Apertura alcista moderada.", "#16a34a"
    return "Apertura plana / mixta.", "#111827"


def build_trading_plan(spy_price: float | None, spy_d: dict, qqq_price: float | None, qqq_d: dict) -> str:
    """Redacta el plan técnico operativo en función de Bandas de Bollinger diarias."""
    spy_low, spy_up = spy_d.get("bb_low"), spy_d.get("bb_up")
    qqq_low, qqq_up = qqq_d.get("bb_low"), qqq_d.get("bb_up")

    near_or_below_low = (
        (spy_price is not None and spy_low is not None and spy_price <= spy_low * 1.004)
        or (qqq_price is not None and qqq_low is not None and qqq_price <= qqq_low * 1.004)
    )
    near_or_above_up = (
        (spy_price is not None and spy_up is not None and spy_price >= spy_up * 0.996)
        or (qqq_price is not None and qqq_up is not None and qqq_price >= qqq_up * 0.996)
    )

    if near_or_below_low:
        return (
            "Plan: no vender pegado a la banda inferior. "
            "Solo CALL si hay reversión Bollinger con vela de confirmación en 15 min; si no, no se opera."
        )
    if near_or_above_up:
        return (
            "Plan: no perseguir compras pegado a la banda superior. "
            "Solo PUT si hay rechazo en banda superior con vela de confirmación en 15 min; si no, esperar retroceso a SMA 20."
        )
    trend_up = (spy_d.get("sma20") or 0) > (spy_d.get("sma40") or 0)
    if trend_up:
        return (
            "Plan: estructura diaria alcista (SMA20 &gt; SMA40). "
            "Buscar entradas a favor de tendencia en retrocesos hacia SMA 20 / 1h con confirmación en 15 min."
        )
    return (
        "Plan: estructura diaria bajista/lateral (SMA20 &lt; SMA40). "
        "Esperar ruptura clara de niveles o rechazo en SMA 20 con confirmación en 15 min."
    )


def build_ticker_summary(symbol: str, pre_price: float | None, daily: dict, hourly: dict) -> str:
    """Construye el párrafo resumen diario + 1h para SPY o QQQ."""
    sma20_d, sma40_d = daily.get("sma20"), daily.get("sma40")
    trend = "alcista (SMA20 &gt; SMA40)" if (sma20_d and sma40_d and sma20_d >= sma40_d) else "bajista (SMA20 &lt; SMA40)"
    pos_d = describe_band_position(pre_price, daily.get("bb_low"), daily.get("bb_mid"), daily.get("bb_up"))
    pb_h = hourly.get("pct_b")
    zone_h = "en sobrecompra" if (pb_h is not None and pb_h > 0.85) else ("en sobreventa" if (pb_h is not None and pb_h < 0.15) else "en medio del canal")

    return (
        f"<strong>{symbol}:</strong> diario {trend}, %B {fmt_num(daily.get('pct_b'))}; "
        f"el pre-mercado lo deja {pos_d}. "
        f"<strong>1 h:</strong> {zone_h} (%B {fmt_num(pb_h)}), media 20 en {fmt_num(hourly.get('sma20'))}."
    )


def generate_report(output_dir: str) -> tuple[str, str, dict[str, str]]:
    """Descarga datos, genera los 4 PNG y retorna (asunto, html, {cid: ruta_png})."""
    now_ve = dt.datetime.now(TZ_VE)
    now_ny = now_ve.astimezone(TZ_NY)
    date_str = now_ve.strftime("%d/%m/%Y")
    subject = f"Reporte de Mercado – {date_str}"

    # 1. Futuros y VIX.
    es = fetch_quote_snapshot("ES=F")
    nq = fetch_quote_snapshot("NQ=F")
    vix = fetch_quote_snapshot("^VIX")

    # 2. Datos de SPY y QQQ (1h 1 mes y diario 2 años para SMA200, graficando últimos 6 meses).
    assets = {}
    cids = {}
    for sym in ("SPY", "QQQ"):
        snap = fetch_quote_snapshot(sym)
        res_1h = fetch_yahoo_chart(sym, "1mo", "1h", include_prepost=False)
        res_1d = fetch_yahoo_chart(sym, "2y", "1d", include_prepost=False)
        ind_1h = compute_indicators(extract_candles(res_1h))
        ind_1d = compute_indicators(extract_candles(res_1d))

        p_1h = os.path.join(output_dir, f"{sym.lower()}_1h.png")
        p_1d = os.path.join(output_dir, f"{sym.lower()}_1d.png")
        stats_1h = render_chart(sym, "1 HORA (1 mes)", ind_1h, visible_bars=150, output_path=p_1h)
        stats_1d = render_chart(sym, "DIARIO (6 meses)", ind_1d, visible_bars=126, output_path=p_1d)

        cids[f"{sym.lower()}_1h"] = p_1h
        cids[f"{sym.lower()}_1d"] = p_1d
        assets[sym] = {"snap": snap, "1h": stats_1h, "1d": stats_1d}

    tone_title, tone_color = describe_market_tone(es["change_pct"], nq["change_pct"], vix["price"], vix["change_pct"])
    spy_pre = assets["SPY"]["snap"]["price"]
    qqq_pre = assets["QQQ"]["snap"]["price"]
    spy_pos = describe_band_position(spy_pre, assets["SPY"]["1d"]["bb_low"], assets["SPY"]["1d"]["bb_mid"], assets["SPY"]["1d"]["bb_up"])
    qqq_pos = describe_band_position(qqq_pre, assets["QQQ"]["1d"]["bb_low"], assets["QQQ"]["1d"]["bb_mid"], assets["QQQ"]["1d"]["bb_up"])
    plan_text = build_trading_plan(spy_pre, assets["SPY"]["1d"], qqq_pre, assets["QQQ"]["1d"])

    time_ve = now_ve.strftime("%I:%M %p").lstrip("0").lower().replace("am", "a.m.").replace("pm", "p.m.")
    time_ny = now_ny.strftime("%I:%M %p").lstrip("0").lower().replace("am", "a.m.").replace("pm", "p.m.")

    html = f"""<!doctype html>
<html lang="es">
<head><meta charset="utf-8"></head>
<body style="font-family:Arial,Helvetica,sans-serif;color:#111827;background:#ffffff;margin:0;padding:18px;line-height:1.5;">
  <div style="max-width:760px;margin:0 auto;">
    <h2 style="margin:0 0 4px 0;font-size:20px;color:#111827;">{subject}</h2>
    <p style="margin:0 0 18px 0;font-size:13px;color:#4b5563;">
      {time_ve} Venezuela / {time_ny} ET &middot; enviado antes de la apertura
    </p>

    <h3 style="margin:0 0 8px 0;font-size:15px;color:#111827;">Cómo viene el mercado</h3>
    <p style="margin:0 0 6px 0;font-size:13.5px;">
      <strong style="color:{tone_color};">{tone_title}</strong>
      Futuros S&amp;P 500 {fmt_pct(es['change_pct'])}, Nasdaq 100 {fmt_pct(nq['change_pct'])};
      VIX en {fmt_num(vix['price'], 1)} ({fmt_pct(vix['change_pct'])}).
    </p>
    <p style="margin:0 0 6px 0;font-size:13.5px;">
      SPY en pre-mercado ({fmt_num(spy_pre)}) {spy_pos}; QQQ ({fmt_num(qqq_pre)}) {qqq_pos}.
    </p>
    <p style="margin:0 0 18px 0;font-size:13.5px;">
      {plan_text}
    </p>

    <h3 style="margin:0 0 8px 0;font-size:15px;color:#111827;">Gráficos</h3>
    <p style="margin:0 0 12px 0;font-size:12.5px;color:#374151;">
      Arriba: velas de 1 hora (1 mes). Abajo: velas diarias (6 meses).
      Azul sombreado = Bandas de Bollinger (20,2); azul punteado = SMA 20 (media de las bandas);
      naranja = SMA 40; verde azulado = SMA 100; morado = SMA 200.
    </p>

    <p style="margin:0 0 8px 0;font-size:13.5px;">
      {build_ticker_summary("SPY", spy_pre, assets["SPY"]["1d"], assets["SPY"]["1h"])}
    </p>
    <div style="margin-bottom:10px;"><img src="cid:spy_1h" alt="SPY 1H" style="max-width:100%;height:auto;border:1px solid #e5e7eb;" /></div>
    <div style="margin-bottom:18px;"><img src="cid:spy_1d" alt="SPY 1D" style="max-width:100%;height:auto;border:1px solid #e5e7eb;" /></div>

    <p style="margin:0 0 8px 0;font-size:13.5px;">
      {build_ticker_summary("QQQ", qqq_pre, assets["QQQ"]["1d"], assets["QQQ"]["1h"])}
    </p>
    <div style="margin-bottom:10px;"><img src="cid:qqq_1h" alt="QQQ 1H" style="max-width:100%;height:auto;border:1px solid #e5e7eb;" /></div>
    <div style="margin-bottom:12px;"><img src="cid:qqq_1d" alt="QQQ 1D" style="max-width:100%;height:auto;border:1px solid #e5e7eb;" /></div>
  </div>
</body>
</html>"""

    return subject, html, cids


def send_gmail(subject: str, html: str, cids: dict[str, str], sender: str, app_password: str, recipient: str) -> None:
    """Envía el correo HTML con imágenes embebidas mediante Gmail SMTP SSL."""
    msg = MIMEMultipart("related")
    msg["Subject"] = subject
    msg["From"] = f"Jose Angel Montilla <{sender}>"
    msg["To"] = recipient

    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText("Reporte de Mercado diario. Abre este correo en un cliente compatible con HTML.", "plain", "utf-8"))
    alt.attach(MIMEText(html, "html", "utf-8"))
    msg.attach(alt)

    for cid, img_path in cids.items():
        with open(img_path, "rb") as f:
            img = MIMEImage(f.read(), _subtype="png")
        img.add_header("Content-ID", f"<{cid}>")
        img.add_header("Content-Disposition", "inline", filename=os.path.basename(img_path))
        msg.attach(img)

    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=ctx) as server:
        server.login(sender, app_password)
        server.sendmail(sender, [recipient], msg.as_string())


def in_market_preopen_window() -> bool:
    """Valida que en Nueva York sea día hábil y falten ~15-45 min para la apertura (08:45 - 09:28 ET)."""
    now_ny = dt.datetime.now(TZ_NY)
    if now_ny.weekday() >= 5:
        return False
    hhmm = now_ny.hour * 60 + now_ny.minute
    return (8 * 60 + 45) <= hhmm <= (9 * 60 + 28)


def main() -> int:
    parser = argparse.ArgumentParser(description="Envía el Reporte de Mercado diario.")
    parser.add_argument("--dry-run", action="store_true", help="Genera HTML y PNGs localmente sin enviar correo.")
    parser.add_argument("--out-dir", default="", help="Carpeta de salida para --dry-run.")
    parser.add_argument(
        "--only-market-window",
        action="store_true",
        help="Sale sin error si no está dentro de la ventana 08:45-09:28 ET (para crons EST/EDT).",
    )
    args = parser.parse_args()

    if args.only_market_window and not in_market_preopen_window():
        now_ny = dt.datetime.now(TZ_NY)
        print(f"Fuera de ventana pre-apertura ({now_ny.strftime('%Y-%m-%d %H:%M %Z')}). Se omite ejecución.")
        return 0

    if args.dry_run:
        out_dir = args.out_dir or tempfile.mkdtemp(prefix="market_report_")
        os.makedirs(out_dir, exist_ok=True)
        subject, html, cids = generate_report(out_dir)
        html_path = os.path.join(out_dir, "report.html")
        # Para vista local sin servidor de correo, reemplaza cid: por rutas relativas.
        preview_html = html
        for cid, p in cids.items():
            preview_html = preview_html.replace(f"cid:{cid}", os.path.basename(p))
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(preview_html)
        print(f"Dry-run completado: {subject}")
        print(f"HTML: {html_path}")
        return 0

    sender = os.environ.get("GMAIL_USER", "").strip()
    app_password = os.environ.get("GMAIL_APP_PASSWORD", "").strip()
    recipient = os.environ.get("REPORT_TO", "").strip() or sender or "angelcordoni@gmail.com"

    if not sender or not app_password:
        print("Faltan variables GMAIL_USER o GMAIL_APP_PASSWORD para enviar el correo.", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="market_report_") as tmp_dir:
        subject, html, cids = generate_report(tmp_dir)
        send_gmail(subject, html, cids, sender, app_password, recipient)
        print(f"Reporte enviado correctamente a {recipient}: {subject}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

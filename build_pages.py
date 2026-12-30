#!/usr/bin/env python3
"""將 output/ 的分析圖表、互動地圖與摘要 CSV 打包為 GitHub Pages 靜態儀表板（docs/）。"""

from __future__ import annotations

import html
import shutil
from datetime import datetime
from pathlib import Path

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
DOCS_DIR = BASE_DIR / "docs"

COPY_FILES = [
    "speed_by_route_class.png",
    "speed_distribution.png",
    "speed_hourly_trend.png",
    "stopped_ratio.png",
    "route_stability_quadrant.png",
    "peak_penalty.png",
    "tidal_azimuth.png",
    "bus_bunching.png",
    "stop_spacing_vs_speed.png",
    "weather_vs_speed.png",
    "speed_map.html",
    "speed_report.md",
    "summary_by_city.csv",
    "summary_by_city_and_class.csv",
    "route_class_map.csv",
    "summary_by_hour.csv",
    "top_routes.csv",
    "route_quadrant.csv",
    "peak_penalty_routes.csv",
    "tidal_azimuth.csv",
    "bottleneck_grids.csv",
    "bus_bunching.csv",
    "stop_spacing_vs_speed.csv",
    "weather_vs_speed.csv",
]

CHART_CARDS = [
    ("speed_by_route_class.png", "一般平面 vs 快速／通勤／高速傾向 速度對照", "依路線名稱、高速紀錄（≥60 km/h）與站距（≥900m）自動拆層，避免高速路線拉高平面公車指標。"),
    ("speed_distribution.png", "三縣市移動速度分布（P50 / P90 / P95）", "比較臺北市、新竹市、新竹縣有效移動樣本（3–110 km/h）的速度分布與分位數。"),
    ("speed_hourly_trend.png", "24 小時尖離峰速度趨勢", "觀察全天 00–23 時均速與 P90 變化，黃色底色標示早晚尖峰時段（07–09、17–19）。"),
    ("stopped_ratio.png", "紅燈停等體質（走停比）", "區分「真的在塞車龜速」與「停等紅燈／進站時間比例過高（< 3 km/h）」。"),
    ("route_stability_quadrant.png", "路線「速度 × 穩定度」四象限", "橫軸為移動均速，縱軸為 P90−P50 離散度，拆解又快又穩、快但浮動、慢但穩定、又慢又塞。"),
    ("peak_penalty.png", "尖峰受傷指數排行", "計算 (離峰均速 − 尖峰均速) ÷ 離峰均速，找出最怕上下班與最抗塞的路線。"),
    ("tidal_azimuth.png", "方位角潮汐塞車比較", "利用車機方位角拆解北、東、南、西四向在早晚尖峰與離峰的速度落差。"),
    ("bus_bunching.png", "公車連發／脫班風險", "偵測同一輪、同路線、同方向相距 ≤ 400 公尺的車對比率。"),
    ("stop_spacing_vs_speed.png", "站距密度 vs 車速／停等占比", "結合 TDX StopOfRoute 501 條路線靜態站距，檢驗站距是否拖慢公車速度。"),
    ("weather_vs_speed.png", "降雨量 vs 公車速度（Open-Meteo）", "對照無雨、小雨與中大雨時段的三地公車移動均速差異。"),
]


def _render_city_table(summary_csv: Path) -> str:
    if not summary_csv.is_file():
        return "<p>尚無統計資料。</p>"
    df = pd.read_csv(summary_csv, encoding="utf-8-sig")
    rows = []
    for r in df.itertuples(index=False):
        rows.append(
            "<tr>"
            f"<td><strong>{html.escape(str(r.city_name))}</strong></td>"
            f"<td>{int(r.total_duty_records):,}</td>"
            f"<td>{int(r.moving_records):,}</td>"
            f"<td>{float(r.stopped_ratio_pct):.1f}%</td>"
            f"<td>{r.mean_speed} km/h</td>"
            f"<td>{r.p50}</td>"
            f"<td>{r.p90}</td>"
            f"<td>{r.p95}</td>"
            f"<td>{r.spread_p90_p50}</td>"
            f"<td>{r.max_speed}</td>"
            "</tr>"
        )
    return "\n".join(rows)


def _render_kpi_cards(summary_csv: Path) -> str:
    if not summary_csv.is_file():
        return ""
    df = pd.read_csv(summary_csv, encoding="utf-8-sig")
    total_duty = int(df["total_duty_records"].sum())
    total_moving = int(df["moving_records"].sum())
    cards = [
        ("累計去重營運筆數", f"{total_duty:,}", "僅納入 duty_status == 1"),
        ("有效移動樣本數", f"{total_moving:,}", "3–110 km/h"),
    ]
    for r in df.itertuples(index=False):
        cards.append((
            f"{r.city_name} 均速",
            f"{r.mean_speed} <span class='unit'>km/h</span>",
            f"P90 {r.p90} · 停等 {float(r.stopped_ratio_pct):.1f}%",
        ))
    out = []
    for title, value, sub in cards:
        out.append(
            "<div class='kpi-card'>"
            f"<div class='kpi-label'>{html.escape(title)}</div>"
            f"<div class='kpi-value'>{value}</div>"
            f"<div class='kpi-sub'>{html.escape(sub)}</div>"
            "</div>"
        )
    return "\n".join(out)


def build_pages() -> None:
    if not OUTPUT_DIR.is_dir():
        raise FileNotFoundError(f"找不到 output 目錄：{OUTPUT_DIR}")

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    # 避免 GitHub Pages 啟用 Jekyll 濾掉檔案
    (DOCS_DIR / ".nojekyll").write_text("", encoding="utf-8")

    for name in COPY_FILES:
        src = OUTPUT_DIR / name
        if src.is_file():
            shutil.copy2(src, DOCS_DIR / name)

    updated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    kpi_html = _render_kpi_cards(OUTPUT_DIR / "summary_by_city.csv")
    city_table_html = _render_city_table(OUTPUT_DIR / "summary_by_city.csv")

    chart_cards_html = []
    for img, title, desc in CHART_CARDS:
        if not (DOCS_DIR / img).is_file():
            continue
        chart_cards_html.append(
            "<article class='card'>"
            f"<h3>{html.escape(title)}</h3>"
            f"<p class='desc'>{html.escape(desc)}</p>"
            f"<a href='{img}' target='_blank' rel='noopener'>"
            f"<img src='{img}' alt='{html.escape(title)}' loading='lazy'></a>"
            "</article>"
        )

    csv_links = [
        ("summary_by_city.csv", "三縣市總表"),
        ("summary_by_city_and_class.csv", "平面 vs 快速分層"),
        ("route_class_map.csv", "路線自動分類清單"),
        ("summary_by_hour.csv", "24 小時趨勢"),
        ("top_routes.csv", "最速路線 Top 10"),
        ("route_quadrant.csv", "四象限穩定度"),
        ("peak_penalty_routes.csv", "尖峰受傷指數"),
        ("tidal_azimuth.csv", "方位角潮汐"),
        ("bottleneck_grids.csv", "卡關熱區網格"),
        ("bus_bunching.csv", "連發／脫班"),
        ("stop_spacing_vs_speed.csv", "站距 vs 車速"),
        ("weather_vs_speed.csv", "降雨量 vs 車速"),
        ("speed_report.md", "Markdown 總報告"),
    ]
    links_html = "\n".join(
        f"<a class='pill' href='{fn}' target='_blank' rel='noopener'>{html.escape(label)}</a>"
        for fn, label in csv_links
        if (DOCS_DIR / fn).is_file()
    )

    page = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>TDX 公車車速比較儀表板｜臺北市・新竹市・新竹縣</title>
  <style>
    :root {{
      --bg: #f8fafc;
      --card: #ffffff;
      --text: #0f172a;
      --muted: #475569;
      --border: #e2e8f0;
      --accent: #2563eb;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: -apple-system, BlinkMacSystemFont, "Noto Sans TC", "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.55;
    }}
    header {{
      background: linear-gradient(135deg, #1e3a8a, #2563eb);
      color: #fff;
      padding: 28px 20px;
    }}
    .container {{
      max-width: 1220px;
      margin: 0 auto;
      padding: 0 18px;
    }}
    header h1 {{ margin: 0 0 6px; font-size: 1.75rem; }}
    header p {{ margin: 0; opacity: 0.92; font-size: 0.95rem; }}
    main {{ padding: 24px 0 48px; }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
      gap: 14px;
      margin-bottom: 24px;
    }}
    .kpi-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }}
    .kpi-label {{ font-size: 0.85rem; color: var(--muted); }}
    .kpi-value {{ font-size: 1.55rem; font-weight: 700; margin: 4px 0; }}
    .kpi-value .unit {{ font-size: 0.9rem; font-weight: 500; color: var(--muted); }}
    .kpi-sub {{ font-size: 0.8rem; color: var(--muted); }}
    section {{ margin-bottom: 28px; }}
    h2 {{
      font-size: 1.25rem;
      margin: 0 0 12px;
      border-left: 4px solid var(--accent);
      padding-left: 10px;
    }}
    .table-wrap {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      overflow-x: auto;
    }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; }}
    th, td {{
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
      text-align: right;
      white-space: nowrap;
    }}
    th:first-child, td:first-child {{ text-align: left; }}
    th {{ background: #f1f5f9; font-weight: 600; color: #334155; }}
    tr:last-child td {{ border-bottom: none; }}
    .map-frame {{
      width: 100%;
      height: 540px;
      border: 1px solid var(--border);
      border-radius: 12px;
      background: #fff;
    }}
    .map-actions {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 10px;
      margin-bottom: 10px;
      font-size: 0.9rem;
      color: var(--muted);
    }}
    .btn {{
      display: inline-block;
      background: var(--accent);
      color: #fff;
      text-decoration: none;
      padding: 7px 14px;
      border-radius: 8px;
      font-size: 0.88rem;
      font-weight: 600;
    }}
    .btn:hover {{ background: #1d4ed8; }}
    .charts-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(460px, 1fr));
      gap: 16px;
    }}
    .card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
    }}
    .card h3 {{ margin: 0 0 4px; font-size: 1.05rem; }}
    .card .desc {{ margin: 0 0 10px; font-size: 0.86rem; color: var(--muted); }}
    .card img {{
      width: 100%;
      height: auto;
      border-radius: 8px;
      border: 1px solid #f1f5f9;
      display: block;
    }}
    .pills {{ display: flex; flex-wrap: wrap; gap: 8px; }}
    .pill {{
      background: var(--card);
      border: 1px solid var(--border);
      color: var(--text);
      text-decoration: none;
      padding: 6px 12px;
      border-radius: 999px;
      font-size: 0.86rem;
    }}
    .pill:hover {{ border-color: var(--accent); color: var(--accent); }}
    footer {{
      text-align: center;
      color: var(--muted);
      font-size: 0.84rem;
      padding: 20px;
      border-top: 1px solid var(--border);
      background: #fff;
    }}
    @media (max-width: 600px) {{
      .charts-grid {{ grid-template-columns: 1fr; }}
      .map-frame {{ height: 420px; }}
    }}
  </style>
</head>
<body>
  <header>
    <div class="container">
      <h1>TDX 公車車速比較儀表板</h1>
      <p>臺北市・新竹市・新竹縣｜不對稱排程取樣 + 站距 / 降雨 / 連發 / 熱區綜合分析｜更新時間：{html.escape(updated_at)} (UTC+8)</p>
      <p style="margin-top:10px;"><a class="btn" href="story.html" style="background:rgba(255,255,255,0.18);border:1px solid rgba(255,255,255,0.35);">閱讀故事化專題報告 →</a></p>
    </div>
  </header>

  <main class="container">
    <section class="kpi-grid">
      {kpi_html}
    </section>

    <section>
      <h2>三地整體車速總覽</h2>
      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>縣市</th>
              <th>去重營運筆數</th>
              <th>有效移動筆數</th>
              <th>停等占比</th>
              <th>移動均速</th>
              <th>P50</th>
              <th>P90</th>
              <th>P95</th>
              <th>離散度</th>
              <th>極速</th>
            </tr>
          </thead>
          <tbody>
            {city_table_html}
          </tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>互動式車速地圖與卡關熱區（~400m 網格）</h2>
      <div class="map-actions">
        <span>可於右上角圖層選單切換各縣市即時速度點位與 ~400m 卡關熱區網格，滑鼠懸停查看詳情。</span>
        <a class="btn" href="speed_map.html" target="_blank" rel="noopener">開啟全螢幕地圖</a>
      </div>
      <iframe class="map-frame" src="speed_map.html" title="TDX 公車即時車速互動地圖" loading="lazy"></iframe>
    </section>

    <section>
      <h2>視覺化分析圖表（點擊圖片可放大檢視）</h2>
      <div class="charts-grid">
        {"".join(chart_cards_html)}
      </div>
    </section>

    <section>
      <h2>下載摘要資料與報告</h2>
      <div class="pills">
        {links_html}
      </div>
    </section>
  </main>

  <footer>
    資料來源：TDX 運輸資料流通服務平台（公車 A1 即時動態、StopOfRoute 靜態站距）、Open-Meteo 小時降雨量。<br>
    本頁面僅發布聚合統計與匿名化視覺化結果，不含任何 API 金鑰或原始日誌。
  </footer>
</body>
</html>
"""
    (DOCS_DIR / "index.html").write_text(page, encoding="utf-8")
    print(f"已產出 GitHub Pages 靜態儀表板：{DOCS_DIR / 'index.html'}")


if __name__ == "__main__":
    build_pages()

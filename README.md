# TDX 公車車速比較專案（臺北市 / 新竹市 / 新竹縣）

透過 **TDX 基礎服務 API** 定期收集臺北市、新竹市、新竹縣的即時公車動態（A1），並結合 **TDX 靜態站距（StopOfRoute）** 與 **Open-Meteo 小時降雨量**，分析三地公車車速、停等體質、尖離峰掉速、潮汐效應、連發脫班與卡關熱區。

- **故事化專題報告（網頁版）**：<https://chihhsiangchien.github.io/tdx-bus-speed/story.html>（Markdown 原稿：[STORY_REPORT.md](./STORY_REPORT.md)）
- **線上視覺化儀表板（GitHub Pages）**：<https://chihhsiangchien.github.io/tdx-bus-speed/>
- **互動式地圖**：<https://chihhsiangchien.github.io/tdx-bus-speed/speed_map.html>
- **工作日誌**：[WORKLOG.md](./WORKLOG.md)

---

## 專案架構

```text
tdx-bus-speed/
├── collect_tdx_bus_speed.py   # A1 公車動態收集器（Token 快取、節流、重試、斷點續跑）
├── collect_extra_context.py   # 站距快取（StopOfRoute）與 Open-Meteo 降雨量收集
├── analyze_tdx_bus_speed.py   # 清洗、去重、基礎統計與 9 項進階創意視覺化
├── build_pages.py             # 將 output/ 打包為 docs/index.html（GitHub Pages）
├── docs/                      # GitHub Pages 發布目錄（含儀表板、圖表、地圖、摘要 CSV）
├── .env.example               # 環境變數範本（不含真實金鑰）
├── .gitignore                 # 嚴格排除 .env、data/、logs/、output/
├── README.md
└── WORKLOG.md
```

---

## 排程策略（實測後優化）

實測發現臺北市單輪即達 **2,009 筆（679.7 KB，佔總流量 94%）**，而新竹市僅 **63 筆（25.2 KB）**、新竹縣僅 **52 筆（21.0 KB）**。因此採用**不對稱排程**，在相同額度下大幅提升新竹樣本密度：

| 任務 | 排程（crontab） | 說明 |
| :--- | :--- | :--- |
| 新竹市 / 新竹縣 A1 | `*/5 * * * *` | 每 5 分鐘 1 次（低流量高取樣） |
| 臺北市 A1 | `2,22,42 * * * *` | 每 20 分鐘 1 次（錯開時段、省 ~75% 流量） |
| Open-Meteo 降雨量 | `3 */3 * * *` | 每 3 小時 1 次（免金鑰、不耗 TDX 額度） |
| 統計、出圖與 Pages | `5 * * * *` | 每小時更新 `output/` 與 `docs/` |

- 同輪縣市間強制 `--city-delay 13`，確保滑動 60 秒內 API 呼叫低於 TDX 免費上限（`5 次 / 分鐘`）。
- 使用 `flock` 避免排程重疊寫入衝突。

---

## 分析與視覺化內容

1. **三地整體車速分布**：均速、`P50`、`P90`、`P95`、極速（`speed_distribution.png`）
2. **24 小時尖離峰速度變化**：00–23 時折線對比（`speed_hourly_trend.png`）
3. **紅燈停等體質（走停比）**：停等（`< 3 km/h`）vs 移動占比（`stopped_ratio.png`）
4. **路線「速度 × 穩定度」四象限**：均速 vs `P90 − P50` 離散度（`route_stability_quadrant.png`）
5. **尖峰受傷指數**：`(離峰均速 − 尖峰均速) ÷ 離峰均速`（`peak_penalty.png`）
6. **方位角潮汐塞車**：北/東/南/西向於早晚尖峰與離峰速度差（`tidal_azimuth.png`）
7. **公車連發／脫班風險**：同輪、同路線、同向（方位角差 ≤ 60°）距 `≤ 400m` 車對比率（`bus_bunching.png`）
8. **站距密度 vs 車速／停等占比**：整合 501 條路線 `StopOfRoute` 靜態站距（`stop_spacing_vs_speed.png`）
9. **降雨量 vs 公車速度**：整合 Open-Meteo 小時降雨分級（`weather_vs_speed.png`）
10. **互動式速度與卡關熱區地圖**：即時點位 + ~400m 含停等均速網格（`speed_map.html`）

---

## 快速開始

```bash
cp .env.example .env
chmod 600 .env
# 編輯 .env 填入 TDX_CLIENT_ID 與 TDX_CLIENT_SECRET

# 1. 單輪測試收集
python3 collect_tdx_bus_speed.py --rounds 1 --city-delay 13

# 2. 抓取站距快取（僅一次）與降雨量
python3 collect_extra_context.py

# 3. 執行分析並更新 GitHub Pages 目錄
python3 analyze_tdx_bus_speed.py
python3 build_pages.py
```

---

## 資安規範

- `TDX_CLIENT_ID` 與 `TDX_CLIENT_SECRET` 僅存放於本機 `.env`（`chmod 600`），嚴禁硬編碼或提交至 Git。
- OIDC Access Token 快取於 `data/.tdx_token_cache.json`（`chmod 600`），已被 `.gitignore` 排除。
- 原始資料（`data/`）與執行紀錄（`logs/`）皆不納入版控，僅發布聚合後之統計結果與圖表於 `docs/`。

# 工作紀錄（WORKLOG）

## 2026-12-28

### 1. 環境檢查與規格評估
- 確認系統環境：Python `3.13.5`；`requests`、`pandas`、`matplotlib`、`folium`、`crontab`、`flock`、`Noto Sans CJK` 字型皆已就緒。
- 評估原始 Spec 後提出 3 項實務優化：
  1. 改以系統 `crontab` 每輪觸發 `--rounds 1`，取代單一 24 小時 `sleep(300)` 程序。
  2. OIDC Access Token 改為本機磁碟快取（`0600` 權限），讓短行程 cron 也能共用 Token。
  3. 於 log 與狀態檔追蹤累計 API 呼叫數與下載流量（MB / 估算點數），監控 TDX 免費額度（每月 3 點：`1,500 次/點` 且 `150 MB/點`）。

### 2. 建立核心收集器與單輪實測
- 完成 [collect_tdx_bus_speed.py](./collect_tdx_bus_speed.py) 與 [analyze_tdx_bus_speed.py](./analyze_tdx_bus_speed.py)。
- 金鑰寫入 `.env` 並鎖定 `chmod 600`（已加入 `.gitignore`）。
- 執行第 1 輪實測（`--rounds 1 --city-delay 13`，耗時 27.02s，無 `401`/`429` 錯誤）：
  - **臺北市**：`2,009` 筆（去重營運中 `1,871` 筆、有效移動 `990` 筆），`679.7 KB`
  - **新竹市**：`63` 筆（去重營運中 `11` 筆、有效移動 `7` 筆），`25.2 KB`
  - **新竹縣**：`52` 筆（去重營運中 `5` 筆、有效移動 `3` 筆），`21.0 KB`
  - 單輪合計 `2,124` 筆、`725.9 KB`（`0.71 MB`）。

### 3. 關鍵決策：改採不對稱取樣排程
- 依據實測數據，臺北市單輪佔了 **94% 流量** 且樣本充足，新竹兩縣市則需提高取樣頻率才能累積足夠的尖離峰與路線排行樣本。
- 為 `collect_tdx_bus_speed.py` 新增 `--cities` 參數，並啟用 `crontab`：
  - 新竹市／新竹縣：每 **5 分鐘** 抓 1 次（`*/5 * * * *`）
  - 臺北市：每 **20 分鐘** 抓 1 次，錯開於 `2,22,42 * * * *`
  - 均搭配 `flock` 防撞鎖，避免重疊執行。

### 4. 加入 5 項創意進階分析（零額外 API 額度）
- 紅燈停等體質（走停比）：`stopped_ratio.png`
- 路線「速度 × 穩定度」四象限圖：`route_stability_quadrant.png`、`route_quadrant.csv`
- 尖峰受傷指數排行：`peak_penalty.png`、`peak_penalty_routes.csv`
- 行駛方向（方位角）潮汐塞車分析：`tidal_azimuth.png`、`tidal_azimuth.csv`
- 網格化 ~400m 公車卡關熱區地圖層：`bottleneck_grids.csv`、整合進 `speed_map.html`

### 5. 加入額外背景資料分析
- 建立 [collect_extra_context.py](./collect_extra_context.py)：
  - 一次性抓取 TDX `StopOfRoute` 靜態站距並快取於 `data/bus_stop_spacing.csv`：
    - 臺北市 `416` 條路線（`12,378.2 KB`）
    - 新竹市 `29` 條路線（`550.5 KB`）
    - 新竹縣 `56` 條路線（`956.7 KB`）
    - 合計 **501 條路線**（之後重複執行預設略過，不再消耗 TDX 額度）。
  - 串接免 API Key 的 **Open-Meteo** 小時降雨量（`data/weather_hourly.csv`），並加入 `crontab` 每 3 小時自動更新（`3 */3 * * *`）。
- 整合 3 項進階分析至 [analyze_tdx_bus_speed.py](./analyze_tdx_bus_speed.py)：
  - 公車連發／脫班偵測（`bus_bunching.png`、`bus_bunching.csv`）
  - 站距密度 vs 均速／停等占比（`stop_spacing_vs_speed.png`、`stop_spacing_vs_speed.csv`）
  - 降雨量 vs 公車速度（`weather_vs_speed.png`、`weather_vs_speed.csv`）

### 6. 建置 GitHub Pages 視覺化儀表板與版控發布
- 建立 [build_pages.py](./build_pages.py)，自動將 `output/` 內圖表、互動地圖與摘要 CSV 打包為 `docs/index.html`（含 KPI 卡片、三地總表、內嵌互動地圖與全部 9 張圖表）。
- 讓 `analyze_tdx_bus_speed.py` 結束時自動呼叫 `build_pages()` 同步更新 `docs/`。
- 初始化 Git 倉庫、建立 GitHub Repo `ChihHsiangChien/tdx-bus-speed`、推送 `main` 分支，並啟用 GitHub Pages（來源：`main` / `/docs`）。

---

## 2027-01-01

### 7. 85 小時里程碑更新與故事報告改版
- 收集進度達 **1,273 輪**、原始 **`358,762` 筆**（去重營運中 `270,520` 筆、有效移動 `150,066` 筆），連續 85 小時 **0 `[ERROR]`、0 `[WARNING]`**。
- 累計 A1 呼叫 `2,292` 次（≈ `1.528 點`）、下載流量 `122.9 MB`（≈ `0.819 點`）。
- 路線拆層規則由單筆極值 `max >= 60 km/h` 微調為穩健的 **`P95 >= 55 km/h`**（避免單筆瞬間高速誤判新竹市一般市區公車）。
- 更新 `STORY_REPORT.md`、`docs/story.html` 與全部 `docs/` 圖表報告並推送上線。

---

## 後續待辦
- [ ] 累積滿 24 小時（建議涵蓋平日 + 假日）後停止 `crontab` 排程。
- [ ] 至 TDX 會員中心確認實際扣除點數用量。
- [ ] 依完整數據更新 `docs/` 並推送最終版分析結論。

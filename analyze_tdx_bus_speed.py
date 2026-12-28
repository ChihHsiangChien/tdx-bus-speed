#!/usr/bin/env python3
"""TDX 公車車速資料清洗、統計分析與創意視覺化產出腳本。

產出（位於 output/）：
基礎報告與圖表：
- summary_by_city.csv
- summary_by_hour.csv
- top_routes.csv
- speed_report.md
- speed_distribution.png
- speed_hourly_trend.png
- speed_map.html（含即時速度點位圖層 + 網格化卡關熱區圖層）

創意進階分析（零額外 API 額度）：
- stopped_ratio.png（1. 紅燈停等體質 / 走停比）
- route_quadrant.csv & route_stability_quadrant.png（2. 又快又穩 vs 看運氣四象限）
- peak_penalty_routes.csv & peak_penalty.png（3. 尖峰受傷指數）
- tidal_azimuth.csv & tidal_azimuth.png（4. 方位角潮汐塞車分析）
- bottleneck_grids.csv（5. 網格化常態卡關熱區清單，並繪入 speed_map.html）
"""

from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path

import folium
import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

matplotlib.use("Agg")

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUTPUT_DIR = BASE_DIR / "output"
RAW_CSV = DATA_DIR / "tdx_bus_speed_raw.csv"
STOP_SPACING_CSV = DATA_DIR / "bus_stop_spacing.csv"
WEATHER_CSV = DATA_DIR / "weather_hourly.csv"

CITY_ORDER = ["Taipei", "Hsinchu", "HsinchuCounty"]
CITY_LABELS = {
    "Taipei": "臺北市",
    "Hsinchu": "新竹市",
    "HsinchuCounty": "新竹縣",
}
CITY_COLORS = {
    "Taipei": "#2563eb",        # 藍
    "Hsinchu": "#ea580c",       # 橘
    "HsinchuCounty": "#16a34a", # 綠
}

PEAK_HOURS = {7, 8, 17, 18}
MORNING_PEAK = {7, 8}
EVENING_PEAK = {17, 18}
DIR_ORDER = ["北向", "東向", "南向", "西向"]

MAX_MAP_POINTS_PER_CITY = 1500
MIN_ROUTE_SAMPLES = 20
MIN_PEAK_OFFPEAK_SAMPLES = 5
GRID_DEG = 0.004  # 約 400m × 450m
MIN_GRID_SAMPLES = 5


def configure_cjk_font() -> str:
    """自動選擇系統已安裝的繁體中文/CJK 字型，避免 matplotlib 出現方框。"""
    from matplotlib import font_manager

    candidates = [
        "Noto Sans CJK TC",
        "Noto Sans CJK HK",
        "Noto Sans CJK JP",
        "WenQuanYi Zen Hei",
        "AR PL UMing TW",
        "Droid Sans Fallback",
    ]
    available = {f.name for f in font_manager.fontManager.ttflist}
    for name in candidates:
        if name in available:
            plt.rcParams["font.sans-serif"] = [name, "DejaVu Sans"]
            plt.rcParams["axes.unicode_minus"] = False
            return name
    plt.rcParams["axes.unicode_minus"] = False
    return "DejaVu Sans"


def haversine_km(lat1: np.ndarray, lon1: np.ndarray, lat2: np.ndarray, lon2: np.ndarray) -> np.ndarray:
    r = 6371.0
    p1 = np.radians(lat1)
    p2 = np.radians(lat2)
    dp = np.radians(lat2 - lat1)
    dl = np.radians(lon2 - lon1)
    a = np.sin(dp / 2.0) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2.0) ** 2
    return 2.0 * r * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def speed_metrics(all_duty_df: pd.DataFrame) -> dict[str, float | int]:
    total_n = len(all_duty_df)
    moving = all_duty_df[all_duty_df["is_moving"]]["speed"]
    moving_n = len(moving)
    if moving_n == 0:
        return {
            "total_duty_records": total_n,
            "moving_records": 0,
            "moving_ratio_pct": 0.0,
            "stopped_ratio_pct": round(100.0 if total_n else 0.0, 2),
            "mean_speed": np.nan,
            "p50": np.nan,
            "p90": np.nan,
            "p95": np.nan,
            "spread_p90_p50": np.nan,
            "max_speed": np.nan,
        }
    p50 = float(moving.quantile(0.50))
    p90 = float(moving.quantile(0.90))
    moving_ratio = moving_n / total_n * 100.0 if total_n else 0.0
    return {
        "total_duty_records": total_n,
        "moving_records": moving_n,
        "moving_ratio_pct": round(moving_ratio, 2),
        "stopped_ratio_pct": round(100.0 - moving_ratio, 2),
        "mean_speed": round(float(moving.mean()), 2),
        "p50": round(p50, 2),
        "p90": round(p90, 2),
        "p95": round(float(moving.quantile(0.95)), 2),
        "spread_p90_p50": round(p90 - p50, 2),
        "max_speed": round(float(moving.max()), 2),
    }


def azimuth_to_dir(az: float) -> str | None:
    if pd.isna(az):
        return None
    a = float(az) % 360.0
    if a >= 315 or a < 45:
        return "北向"
    if a < 135:
        return "東向"
    if a < 225:
        return "南向"
    return "西向"


def load_and_clean(raw_path: Path) -> tuple[pd.DataFrame, dict[str, int]]:
    df = pd.read_csv(raw_path, encoding="utf-8-sig")
    stats = {"raw_rows": len(df)}

    df["duty_status"] = pd.to_numeric(df["duty_status"], errors="coerce")
    df["speed"] = pd.to_numeric(df["speed"], errors="coerce")
    df["azimuth"] = pd.to_numeric(df["azimuth"], errors="coerce")
    df["lat"] = pd.to_numeric(df["lat"], errors="coerce")
    df["lon"] = pd.to_numeric(df["lon"], errors="coerce")

    # 1. 營運狀態過濾：僅保留 duty_status == 1
    df = df[df["duty_status"] == 1].copy()
    stats["duty_active_rows"] = len(df)

    # 2. 去重：(city_code, plate, gps_time)
    df = df.drop_duplicates(subset=["city_code", "plate", "gps_time"]).copy()
    stats["dedup_rows"] = len(df)

    # 3. 解析時間（以台灣時間 UTC+8 決定小時）
    df["gps_dt"] = pd.to_datetime(df["gps_time"], errors="coerce", utc=True)
    fetch_dt = pd.to_datetime(df["fetch_time"], errors="coerce")
    gps_tw = df["gps_dt"].dt.tz_convert("Asia/Taipei").dt.tz_localize(None)
    df["obs_dt"] = gps_tw.fillna(fetch_dt)
    df["hour"] = df["obs_dt"].dt.hour

    # 4. 速度異常值剔除：空值、負值、>110 km/h
    invalid_mask = df["speed"].isna() | (df["speed"] < 0) | (df["speed"] > 110)
    stats["invalid_speed_removed"] = int(invalid_mask.sum())
    df = df[~invalid_mask].copy()

    # 5. 分層標記與方位角方向
    df["is_moving"] = (df["speed"] >= 3.0) & (df["speed"] <= 110.0)
    df["direction"] = df["azimuth"].apply(azimuth_to_dir)
    stats["stopped_rows"] = int((~df["is_moving"]).sum())
    stats["moving_rows"] = int(df["is_moving"].sum())

    # 6. 時段標籤（早尖峰 / 晚尖峰 / 離峰）
    def _period(h: float) -> str:
        if pd.isna(h):
            return "離峰"
        hi = int(h)
        if hi in MORNING_PEAK:
            return "早尖峰 (07–09)"
        if hi in EVENING_PEAK:
            return "晚尖峰 (17–19)"
        return "離峰"

    df["period"] = df["hour"].apply(_period)

    # 7. Haversine 交叉驗證（標記差異 > 30 km/h）
    df = df.sort_values(["city_code", "plate", "obs_dt"]).reset_index(drop=True)
    prev_lat = df.groupby(["city_code", "plate"])["lat"].shift(1)
    prev_lon = df.groupby(["city_code", "plate"])["lon"].shift(1)
    prev_dt = df.groupby(["city_code", "plate"])["obs_dt"].shift(1)
    dt_hr = (df["obs_dt"] - prev_dt).dt.total_seconds() / 3600.0
    valid_pair = (
        prev_lat.notna()
        & prev_lon.notna()
        & df["lat"].notna()
        & df["lon"].notna()
        & (dt_hr > (10 / 3600.0))
        & (dt_hr < 0.5)
    )
    df["implied_speed"] = np.nan
    if valid_pair.any():
        dist_km = haversine_km(
            prev_lat[valid_pair].to_numpy(),
            prev_lon[valid_pair].to_numpy(),
            df.loc[valid_pair, "lat"].to_numpy(),
            df.loc[valid_pair, "lon"].to_numpy(),
        )
        df.loc[valid_pair, "implied_speed"] = dist_km / dt_hr[valid_pair].to_numpy()
    suspect_mask = (df["implied_speed"] - df["speed"]).abs() > 30.0
    df["haversine_suspect"] = suspect_mask.fillna(False)
    stats["haversine_suspect_rows"] = int(df["haversine_suspect"].sum())

    return df, stats


def build_summaries(
    df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    # 1. 分縣市整體
    city_rows = []
    for code in CITY_ORDER:
        sub = df[df["city_code"] == code]
        m = speed_metrics(sub)
        m["city_code"] = code
        m["city_name"] = CITY_LABELS[code]
        city_rows.append(m)
    city_df = pd.DataFrame(city_rows)[
        [
            "city_code",
            "city_name",
            "total_duty_records",
            "moving_records",
            "moving_ratio_pct",
            "stopped_ratio_pct",
            "mean_speed",
            "p50",
            "p90",
            "p95",
            "spread_p90_p50",
            "max_speed",
        ]
    ]

    # 2. 分小時 00-23
    hour_rows = []
    for code in CITY_ORDER:
        sub_city = df[df["city_code"] == code]
        for h in range(24):
            sub_h = sub_city[sub_city["hour"] == h]
            m = speed_metrics(sub_h)
            m["city_code"] = code
            m["city_name"] = CITY_LABELS[code]
            m["hour"] = h
            hour_rows.append(m)
    hour_df = pd.DataFrame(hour_rows)[
        [
            "city_code",
            "city_name",
            "hour",
            "total_duty_records",
            "moving_records",
            "moving_ratio_pct",
            "stopped_ratio_pct",
            "mean_speed",
            "p50",
            "p90",
            "p95",
            "max_speed",
        ]
    ]

    # 3. 路線四象限 & 最速路線 Top 10
    route_all_rows = []
    top_route_rows = []
    for code in CITY_ORDER:
        sub_city = df[df["city_code"] == code]
        candidates = []
        for route_zh, grp in sub_city.groupby("route_zh"):
            if not str(route_zh).strip():
                continue
            m = speed_metrics(grp)
            if m["moving_records"] < MIN_ROUTE_SAMPLES:
                continue
            m["city_code"] = code
            m["city_name"] = CITY_LABELS[code]
            m["route_zh"] = str(route_zh)
            candidates.append(m)
            route_all_rows.append(dict(m))
        candidates.sort(key=lambda x: (x["p90"], x["mean_speed"]), reverse=True)
        for rank, row in enumerate(candidates[:10], start=1):
            r_copy = dict(row)
            r_copy["rank"] = rank
            top_route_rows.append(r_copy)

    route_quad_df = pd.DataFrame(route_all_rows)
    if not route_quad_df.empty:
        med_speed = float(route_quad_df["mean_speed"].median())
        med_spread = float(route_quad_df["spread_p90_p50"].median())

        def _quad(r: pd.Series) -> str:
            fast = r["mean_speed"] >= med_speed
            stable = r["spread_p90_p50"] <= med_spread
            if fast and stable:
                return "又快又穩"
            if fast and not stable:
                return "快但浮動"
            if not fast and stable:
                return "慢但穩定"
            return "又慢又塞"

        route_quad_df["quadrant"] = route_quad_df.apply(_quad, axis=1)
        route_quad_df = route_quad_df[
            [
                "city_code",
                "city_name",
                "route_zh",
                "total_duty_records",
                "moving_records",
                "stopped_ratio_pct",
                "mean_speed",
                "p50",
                "p90",
                "spread_p90_p50",
                "quadrant",
            ]
        ].sort_values(["mean_speed", "spread_p90_p50"], ascending=[False, True])

    top_routes_df = pd.DataFrame(top_route_rows)
    if not top_routes_df.empty:
        top_routes_df = top_routes_df[
            [
                "city_code",
                "city_name",
                "rank",
                "route_zh",
                "total_duty_records",
                "moving_records",
                "moving_ratio_pct",
                "stopped_ratio_pct",
                "mean_speed",
                "p50",
                "p90",
                "p95",
                "max_speed",
            ]
        ]

    # 4. 尖峰受傷指數（route-level）
    penalty_rows = []
    for code in CITY_ORDER:
        sub_city = df[(df["city_code"] == code) & (df["is_moving"])]
        for route_zh, grp in sub_city.groupby("route_zh"):
            if not str(route_zh).strip():
                continue
            peak = grp[grp["hour"].isin(PEAK_HOURS)]["speed"]
            offpeak = grp[~grp["hour"].isin(PEAK_HOURS)]["speed"]
            if len(peak) < MIN_PEAK_OFFPEAK_SAMPLES or len(offpeak) < MIN_PEAK_OFFPEAK_SAMPLES:
                continue
            p_mean = float(peak.mean())
            o_mean = float(offpeak.mean())
            if o_mean <= 0:
                continue
            penalty_pct = (o_mean - p_mean) / o_mean * 100.0
            penalty_rows.append({
                "city_code": code,
                "city_name": CITY_LABELS[code],
                "route_zh": str(route_zh),
                "peak_samples": len(peak),
                "offpeak_samples": len(offpeak),
                "peak_mean": round(p_mean, 2),
                "offpeak_mean": round(o_mean, 2),
                "diff_kmh": round(p_mean - o_mean, 2),
                "peak_penalty_pct": round(penalty_pct, 2),
            })
    penalty_df = pd.DataFrame(penalty_rows)
    if not penalty_df.empty:
        penalty_df = penalty_df.sort_values("peak_penalty_pct", ascending=False).reset_index(drop=True)

    # 5. 方位角潮汐塞車分析
    tidal_rows = []
    for code in CITY_ORDER:
        sub_city = df[(df["city_code"] == code) & (df["is_moving"]) & (df["direction"].notna())]
        for period in ["早尖峰 (07–09)", "晚尖峰 (17–19)", "離峰"]:
            sub_p = sub_city[sub_city["period"] == period]
            if sub_p.empty:
                continue
            for d in DIR_ORDER:
                sub_d = sub_p[sub_p["direction"] == d]["speed"]
                if sub_d.empty:
                    continue
                tidal_rows.append({
                    "city_code": code,
                    "city_name": CITY_LABELS[code],
                    "period": period,
                    "direction": d,
                    "samples": len(sub_d),
                    "mean_speed": round(float(sub_d.mean()), 2),
                    "p50": round(float(sub_d.quantile(0.50)), 2),
                    "p90": round(float(sub_d.quantile(0.90)), 2),
                })
    tidal_df = pd.DataFrame(tidal_rows)

    # 6. 網格化公車卡關熱區（含停等車速，真實反映塞車與等紅燈瓶頸）
    valid_geo = df[
        df["lat"].between(21.5, 25.5)
        & df["lon"].between(119.5, 122.5)
    ].copy()
    grid_rows = []
    if not valid_geo.empty:
        valid_geo["grid_lat"] = (np.floor(valid_geo["lat"] / GRID_DEG) + 0.5) * GRID_DEG
        valid_geo["grid_lon"] = (np.floor(valid_geo["lon"] / GRID_DEG) + 0.5) * GRID_DEG
        for (code, glat, glon), grp in valid_geo.groupby(["city_code", "grid_lat", "grid_lon"]):
            if len(grp) < MIN_GRID_SAMPLES:
                continue
            moving_sub = grp[grp["is_moving"]]["speed"]
            top_route = grp["route_zh"].mode()
            grid_rows.append({
                "city_code": code,
                "city_name": CITY_LABELS.get(code, code),
                "center_lat": round(float(glat), 5),
                "center_lon": round(float(glon), 5),
                "total_samples": len(grp),
                "stopped_ratio_pct": round(float((~grp["is_moving"]).mean() * 100.0), 1),
                "all_mean_speed": round(float(grp["speed"].mean()), 2),
                "moving_mean_speed": round(float(moving_sub.mean()), 2) if not moving_sub.empty else 0.0,
                "top_route": str(top_route.iloc[0]) if not top_route.empty else "",
            })
    grid_df = pd.DataFrame(grid_rows)
    if not grid_df.empty:
        grid_df = grid_df.sort_values(["city_code", "all_mean_speed", "total_samples"], ascending=[True, True, False])

    return city_df, hour_df, top_routes_df, route_quad_df, penalty_df, tidal_df, grid_df


EXPRESS_KEYWORDS = ("快捷", "快速", "通勤", "專車", "跳蛙", "快線", "直達", "高鐵")


def classify_routes(df: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """依路線名稱、速度分布與平均站距，將市區公車自動拆分為：
    - 一般平面市區公車
    - 快速／通勤／高速傾向
    """
    spacing_map: dict[tuple[str, str], float] = {}
    if STOP_SPACING_CSV.is_file():
        try:
            sdf = pd.read_csv(STOP_SPACING_CSV, encoding="utf-8-sig")
            for r in sdf.itertuples(index=False):
                spacing_map[(str(r.city_code), str(r.route_zh))] = float(r.avg_stop_spacing_m)
        except Exception:
            pass

    route_rows = []
    for (code, route_zh), grp in df.groupby(["city_code", "route_zh"]):
        rname = str(route_zh).strip()
        if not rname:
            continue
        moving = grp[grp["is_moving"]]["speed"]
        max_spd = float(moving.max()) if not moving.empty else 0.0
        p95_spd = float(moving.quantile(0.95)) if len(moving) >= 10 else 0.0
        avg_gap = spacing_map.get((str(code), rname), math.nan)

        reasons = []
        if any(kw in rname for kw in EXPRESS_KEYWORDS):
            reasons.append("路線名稱")
        if max_spd >= 60.0 or p95_spd >= 55.0:
            reasons.append("高速紀錄≥60")
        if not math.isnan(avg_gap) and avg_gap >= 900.0:
            reasons.append("平均站距≥900m")

        route_class = "快速／通勤／高速傾向" if reasons else "一般平面市區公車"
        route_rows.append({
            "city_code": str(code),
            "city_name": CITY_LABELS.get(str(code), str(code)),
            "route_zh": rname,
            "route_class": route_class,
            "reason": "、".join(reasons) if reasons else "平面一般路線",
            "max_speed": round(max_spd, 1),
            "avg_stop_spacing_m": round(avg_gap, 1) if not math.isnan(avg_gap) else np.nan,
        })

    route_class_df = pd.DataFrame(route_rows)
    if route_class_df.empty:
        df = df.copy()
        df["route_class"] = "一般平面市區公車"
        return df, route_class_df

    df = df.merge(
        route_class_df[["city_code", "route_zh", "route_class"]],
        on=["city_code", "route_zh"],
        how="left",
    )
    df["route_class"] = df["route_class"].fillna("一般平面市區公車")
    route_class_df = route_class_df.sort_values(
        ["city_code", "route_class", "max_speed"], ascending=[True, False, False]
    ).reset_index(drop=True)
    return df, route_class_df


def build_city_class_summary(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for code in CITY_ORDER:
        sub_c = df[df["city_code"] == code]
        for rclass in ["一般平面市區公車", "快速／通勤／高速傾向"]:
            sub = sub_c[sub_c["route_class"] == rclass]
            if sub.empty:
                continue
            m = speed_metrics(sub)
            m["city_code"] = code
            m["city_name"] = CITY_LABELS[code]
            m["route_class"] = rclass
            rows.append(m)
    res = pd.DataFrame(rows)
    if not res.empty:
        res = res[
            [
                "city_code",
                "city_name",
                "route_class",
                "total_duty_records",
                "moving_records",
                "stopped_ratio_pct",
                "mean_speed",
                "p50",
                "p90",
                "p95",
                "max_speed",
            ]
        ]
    return res


def plot_speed_by_route_class(class_df: pd.DataFrame, out_path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(14.5, 5.2), sharey=False)
    classes = ["一般平面市區公車", "快速／通勤／高速傾向"]
    class_colors = {"一般平面市區公車": "#3b82f6", "快速／通勤／高速傾向": "#f97316"}
    x = np.arange(len(CITY_ORDER))
    width = 0.34

    for ax, (col, title) in zip(axes, [
        ("mean_speed", "移動平均時速 (km/h)"),
        ("p90", "移動 P90 時速 (km/h)"),
    ]):
        for i, rc in enumerate(classes):
            sub = class_df[class_df["route_class"] == rc].set_index("city_code") if not class_df.empty else pd.DataFrame()
            vals = [
                float(sub.loc[c, col]) if (not sub.empty and c in sub.index and pd.notna(sub.loc[c, col])) else 0.0
                for c in CITY_ORDER
            ]
            offset = (i - 0.5) * width
            bars = ax.bar(x + offset, vals, width=width * 0.92, color=class_colors[rc], alpha=0.86, label=rc)
            for bar, v in zip(bars, vals):
                if v > 0:
                    ax.text(bar.get_x() + bar.get_width() / 2, v + 0.5, f"{v:.1f}", ha="center", fontsize=9)
        ax.set_xticks(x)
        ax.set_xticklabels([CITY_LABELS[c] for c in CITY_ORDER], fontsize=11)
        ax.set_ylabel("時速 (km/h)")
        ax.set_title(title, fontsize=13, fontweight="bold")
        ax.grid(axis="y", alpha=0.25)
        ax.legend(frameon=True, fontsize=9)

    fig.suptitle("「一般平面市區公車」vs「快速／通勤／高速傾向」速度拆解比較", fontsize=15, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_speed_distribution(df: pd.DataFrame, out_path: Path) -> None:
    fig, axes = plt.subplots(1, 3, figsize=(16, 5.2), sharey=False)
    for ax, code in zip(axes, CITY_ORDER):
        sub = df[(df["city_code"] == code) & (df["is_moving"])]["speed"]
        color = CITY_COLORS[code]
        ax.set_title(f"{CITY_LABELS[code]} ({code})", fontsize=13, fontweight="bold")
        if sub.empty:
            ax.text(0.5, 0.5, "尚無有效移動資料", ha="center", va="center", transform=ax.transAxes)
            ax.set_xlabel("速度 (km/h)")
            continue

        bins = np.arange(0, 112, 4)
        ax.hist(sub, bins=bins, color=color, alpha=0.55, edgecolor="white", density=True)

        p50 = float(sub.quantile(0.50))
        p90 = float(sub.quantile(0.90))
        p95 = float(sub.quantile(0.95))
        for val, label, ls, lc in [
            (p50, f"P50 {p50:.1f}", "-", "#111827"),
            (p90, f"P90 {p90:.1f}", "--", "#dc2626"),
            (p95, f"P95 {p95:.1f}", ":", "#7c3aed"),
        ]:
            ax.axvline(val, linestyle=ls, color=lc, linewidth=1.8, label=label)

        ax.set_xlim(0, min(110, max(65, p95 + 20)))
        ax.set_xlabel("移動速度 (km/h)")
        ax.set_ylabel("機率密度")
        ax.grid(axis="y", alpha=0.25)
        ax.legend(frameon=True, fontsize=9)

    fig.suptitle("三縣市公車有效移動速度分布（3–110 km/h）", fontsize=15, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_hourly_trend(hour_df: pd.DataFrame, out_path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(15, 5.2), sharex=True)
    metric_specs = [
        ("mean_speed", "移動中平均時速 (km/h)"),
        ("p90", "移動中 P90 時速 (km/h)"),
    ]

    for ax, (col, title) in zip(axes, metric_specs):
        for code in CITY_ORDER:
            sub = hour_df[hour_df["city_code"] == code].sort_values("hour")
            ax.plot(
                sub["hour"],
                sub[col],
                marker="o",
                markersize=4.5,
                linewidth=2.2,
                color=CITY_COLORS[code],
                label=CITY_LABELS[code],
            )
        ax.axvspan(7, 9, color="#fef3c7", alpha=0.55, label="尖峰時段")
        ax.axvspan(17, 19, color="#fef3c7", alpha=0.55)
        ax.set_title(title, fontsize=13, fontweight="bold")
        ax.set_xlabel("小時 (00–23，台灣時間)")
        ax.set_ylabel("時速 (km/h)")
        ax.set_xticks(range(0, 24, 2))
        ax.grid(True, alpha=0.28)
        ax.legend(frameon=True, fontsize=9)

    fig.suptitle("三縣市公車 24 小時尖離峰速度變化", fontsize=15, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_stopped_ratio(city_df: pd.DataFrame, out_path: Path) -> None:
    """創意分析 1：紅燈停等體質（走停比）。"""
    fig, ax = plt.subplots(figsize=(9, 4.8))
    labels = [f"{r.city_name}\n(n={r.total_duty_records:,})" for r in city_df.itertuples(index=False)]
    stopped = city_df["stopped_ratio_pct"].to_numpy()
    moving = city_df["moving_ratio_pct"].to_numpy()
    y = np.arange(len(labels))

    bars_stop = ax.barh(y, stopped, color="#ef4444", alpha=0.82, label="停等／進站 (<3 km/h)")
    bars_move = ax.barh(y, moving, left=stopped, color="#22c55e", alpha=0.78, label="有效移動 (≥3 km/h)")

    for bar, val in zip(bars_stop, stopped):
        if val >= 8:
            ax.text(val / 2, bar.get_y() + bar.get_height() / 2, f"{val:.1f}%",
                    ha="center", va="center", color="white", fontweight="bold", fontsize=11)
    for bar, s_val, m_val in zip(bars_move, stopped, moving):
        if m_val >= 8:
            ax.text(s_val + m_val / 2, bar.get_y() + bar.get_height() / 2, f"{m_val:.1f}%",
                    ha="center", va="center", color="white", fontweight="bold", fontsize=11)

    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=11)
    ax.invert_yaxis()
    ax.set_xlim(0, 100)
    ax.set_xlabel("佔比 (%)")
    ax.set_title("三縣市公車「紅燈停等體質」走停比對照", fontsize=14, fontweight="bold", pad=12)
    ax.legend(loc="lower center", bbox_to_anchor=(0.5, -0.25), ncol=2, frameon=True)
    ax.grid(axis="x", alpha=0.25)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_route_quadrant(route_quad_df: pd.DataFrame, out_path: Path) -> None:
    """創意分析 2：又快又穩 vs 看運氣 四象限穩定度散佈圖。"""
    fig, ax = plt.subplots(figsize=(10.5, 6.8))
    if route_quad_df.empty:
        ax.text(0.5, 0.5, "目前尚無達標路線（有效移動樣本 ≥ 20）",
                ha="center", va="center", transform=ax.transAxes, fontsize=13)
        ax.set_title("路線速度穩定度四象限圖", fontsize=14, fontweight="bold")
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return

    med_x = float(route_quad_df["mean_speed"].median())
    med_y = float(route_quad_df["spread_p90_p50"].median())

    ax.axvline(med_x, color="#6b7280", linestyle="--", linewidth=1.3, alpha=0.8)
    ax.axhline(med_y, color="#6b7280", linestyle="--", linewidth=1.3, alpha=0.8)

    for code in CITY_ORDER:
        sub = route_quad_df[route_quad_df["city_code"] == code]
        if sub.empty:
            continue
        sizes = np.clip(sub["moving_records"].to_numpy() * 1.6, 35, 280)
        ax.scatter(
            sub["mean_speed"],
            sub["spread_p90_p50"],
            s=sizes,
            color=CITY_COLORS[code],
            alpha=0.72,
            edgecolors="white",
            linewidth=0.8,
            label=f"{CITY_LABELS[code]} ({len(sub)} 路線)",
        )

    # 標註各象限代表或極端路線（避免標籤過度重疊）
    annotate_candidates = pd.concat([
        route_quad_df.nlargest(4, "mean_speed"),
        route_quad_df.nsmallest(3, "mean_speed"),
        route_quad_df.nlargest(3, "spread_p90_p50"),
    ]).drop_duplicates(subset=["city_code", "route_zh"])
    for r in annotate_candidates.itertuples(index=False):
        ax.annotate(
            f"{r.route_zh}",
            (r.mean_speed, r.spread_p90_p50),
            textcoords="offset points",
            xytext=(5, 4),
            fontsize=8.5,
            color="#1f2937",
        )

    xmin, xmax = ax.get_xlim()
    ymin, ymax = ax.get_ylim()
    pad_x = (xmax - xmin) * 0.03
    pad_y = (ymax - ymin) * 0.04
    ax.text(xmax - pad_x, ymin + pad_y, "又快又穩", ha="right", va="bottom",
            fontsize=11, fontweight="bold", color="#15803d",
            bbox=dict(boxstyle="round,pad=0.25", fc="#dcfce7", ec="none", alpha=0.85))
    ax.text(xmax - pad_x, ymax - pad_y, "快但浮動（看運氣）", ha="right", va="top",
            fontsize=11, fontweight="bold", color="#b45309",
            bbox=dict(boxstyle="round,pad=0.25", fc="#fef3c7", ec="none", alpha=0.85))
    ax.text(xmin + pad_x, ymin + pad_y, "慢但穩定", ha="left", va="bottom",
            fontsize=11, fontweight="bold", color="#1d4ed8",
            bbox=dict(boxstyle="round,pad=0.25", fc="#dbeafe", ec="none", alpha=0.85))
    ax.text(xmin + pad_x, ymax - pad_y, "又慢又塞", ha="left", va="top",
            fontsize=11, fontweight="bold", color="#b91c1c",
            bbox=dict(boxstyle="round,pad=0.25", fc="#fee2e2", ec="none", alpha=0.85))

    ax.set_xlabel("移動平均時速 (km/h) → 越右越快", fontsize=11)
    ax.set_ylabel("速度離散度 P90 − P50 (km/h) → 越下越穩", fontsize=11)
    ax.set_title("路線「速度 × 穩定度」四象限圖（圓點大小代表樣本數）", fontsize=14, fontweight="bold", pad=12)
    ax.grid(True, alpha=0.22)
    ax.legend(frameon=True, fontsize=9.5, loc="upper left")
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_peak_penalty(penalty_df: pd.DataFrame, out_path: Path) -> None:
    """創意分析 3：尖峰受傷指數排行（最怕塞車 vs 最抗塞路線）。"""
    fig, ax = plt.subplots(figsize=(10.5, 6.2))
    if penalty_df.empty:
        ax.text(0.5, 0.5, "尚無同時涵蓋尖峰與離峰的足夠樣本\n（收集滿一天後將自動繪製）",
                ha="center", va="center", transform=ax.transAxes, fontsize=13)
        ax.set_title("公車路線「尖峰受傷指數」排行", fontsize=14, fontweight="bold")
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return

    top_hurt = penalty_df.head(8)
    least_hurt = penalty_df.tail(8)
    shown = pd.concat([top_hurt, least_hurt]).drop_duplicates(subset=["city_code", "route_zh"])
    shown = shown.sort_values("peak_penalty_pct", ascending=True)

    labels = [f"{r.city_name}-{r.route_zh}" for r in shown.itertuples(index=False)]
    vals = shown["peak_penalty_pct"].to_numpy()
    colors = ["#ef4444" if v > 0 else "#10b981" for v in vals]

    bars = ax.barh(labels, vals, color=colors, alpha=0.84)
    ax.axvline(0, color="#111827", linewidth=1.0)
    for bar, v in zip(bars, vals):
        offset = 0.4 if v >= 0 else -0.4
        ha = "left" if v >= 0 else "right"
        ax.text(v + offset, bar.get_y() + bar.get_height() / 2, f"{v:+.1f}%",
                va="center", ha=ha, fontsize=9)

    ax.set_xlabel("尖峰受傷指數 = (離峰均速 − 尖峰均速) ÷ 離峰均速 (%)  → 越正代表尖峰掉速越嚴重")
    ax.set_title("最怕尖峰 vs 最抗塞路線（Top 8 / Bottom 8）", fontsize=14, fontweight="bold", pad=12)
    ax.grid(axis="x", alpha=0.25)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_tidal_azimuth(tidal_df: pd.DataFrame, out_path: Path) -> None:
    """創意分析 4：方位角潮汐塞車分析。"""
    fig, axes = plt.subplots(1, 3, figsize=(16, 5.2), sharey=True)
    period_colors = {
        "早尖峰 (07–09)": "#f59e0b",
        "晚尖峰 (17–19)": "#ef4444",
        "離峰": "#3b82f6",
    }
    periods = ["早尖峰 (07–09)", "晚尖峰 (17–19)", "離峰"]

    for ax, code in zip(axes, CITY_ORDER):
        sub_c = tidal_df[tidal_df["city_code"] == code] if not tidal_df.empty else pd.DataFrame()
        ax.set_title(f"{CITY_LABELS[code]} ({code})", fontsize=13, fontweight="bold")
        if sub_c.empty:
            ax.text(0.5, 0.5, "尚無足夠方向樣本", ha="center", va="center", transform=ax.transAxes)
            continue

        present_periods = [p for p in periods if p in sub_c["period"].unique()]
        x = np.arange(len(DIR_ORDER))
        width = 0.78 / max(1, len(present_periods))

        for i, p in enumerate(present_periods):
            sub_p = sub_c[sub_c["period"] == p].set_index("direction")
            heights = [float(sub_p.loc[d, "mean_speed"]) if d in sub_p.index else 0.0 for d in DIR_ORDER]
            offset = (i - (len(present_periods) - 1) / 2) * width
            ax.bar(x + offset, heights, width=width * 0.92, color=period_colors[p], alpha=0.84, label=p)

        ax.set_xticks(x)
        ax.set_xticklabels(DIR_ORDER, fontsize=10.5)
        ax.set_ylabel("移動平均時速 (km/h)")
        ax.grid(axis="y", alpha=0.25)
        ax.legend(frameon=True, fontsize=8.5)

    fig.suptitle("三縣市公車行駛方向（方位角）潮汐速度比較", fontsize=15, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def compute_bus_bunching(df: pd.DataFrame) -> pd.DataFrame:
    """額外分析 A：公車連發／脫班（Bus Bunching）偵測。
    同一輪（sample_idx）、同一縣市與路線、相近方向（azimuth 差 <= 60°），
    兩台營運中公車距離 <= 400 公尺視為發生連發。
    """
    valid = df[
        df["lat"].between(21.5, 25.5)
        & df["lon"].between(119.5, 122.5)
        & df["azimuth"].notna()
        & df["route_zh"].notna()
    ].copy()
    if valid.empty:
        return pd.DataFrame()

    stats_map: dict[tuple[str, str], list[int]] = {}  # (city_code, route_zh) -> [pairs, bunch_pairs]
    for (code, route_zh, _sidx), grp in valid.groupby(["city_code", "route_zh", "sample_idx"]):
        n = len(grp)
        if n < 2 or not str(route_zh).strip():
            continue
        lats = grp["lat"].to_numpy()
        lons = grp["lon"].to_numpy()
        azs = grp["azimuth"].to_numpy() % 360.0
        key = (code, str(route_zh))
        entry = stats_map.setdefault(key, [0, 0])
        for i in range(n):
            for j in range(i + 1, n):
                d_az = abs(azs[i] - azs[j])
                d_az = min(d_az, 360.0 - d_az)
                if d_az > 60.0:
                    continue
                dist_km = float(haversine_km(
                    np.array([lats[i]]), np.array([lons[i]]),
                    np.array([lats[j]]), np.array([lons[j]]),
                )[0])
                entry[0] += 1
                if dist_km <= 0.4:
                    entry[1] += 1

    rows = []
    for (code, route_zh), (pairs, b_pairs) in stats_map.items():
        if pairs < 3:
            continue
        rows.append({
            "city_code": code,
            "city_name": CITY_LABELS.get(code, code),
            "route_zh": route_zh,
            "same_dir_pairs": pairs,
            "bunching_pairs": b_pairs,
            "bunching_rate_pct": round(b_pairs / pairs * 100.0, 2),
        })
    res = pd.DataFrame(rows)
    if not res.empty:
        res = res.sort_values(["bunching_rate_pct", "bunching_pairs"], ascending=[False, False]).reset_index(drop=True)
    return res


def compute_stop_spacing_analysis(route_quad_df: pd.DataFrame) -> pd.DataFrame:
    """額外分析 B：站距 vs 移動均速 / 停等占比（串接 TDX StopOfRoute 快取）。"""
    if route_quad_df.empty or not STOP_SPACING_CSV.is_file():
        return pd.DataFrame()
    stops_df = pd.read_csv(STOP_SPACING_CSV, encoding="utf-8-sig")
    if stops_df.empty:
        return pd.DataFrame()
    merged = route_quad_df.merge(
        stops_df[["city_code", "route_zh", "avg_stop_count", "avg_route_length_km", "avg_stop_spacing_m"]],
        on=["city_code", "route_zh"],
        how="inner",
    )
    return merged.sort_values("avg_stop_spacing_m", ascending=True).reset_index(drop=True)


def compute_weather_analysis(df: pd.DataFrame) -> pd.DataFrame:
    """額外分析 C：降雨量 vs 車速影響（串接 Open-Meteo 小時降雨量）。"""
    if not WEATHER_CSV.is_file():
        return pd.DataFrame()
    w_df = pd.read_csv(WEATHER_CSV, encoding="utf-8-sig")
    if w_df.empty:
        return pd.DataFrame()
    tmp = df.copy()
    tmp["obs_hour"] = tmp["obs_dt"].dt.strftime("%Y-%m-%d %H:00:00")
    merged = tmp.merge(
        w_df[["city_code", "obs_hour", "precipitation_mm"]],
        on=["city_code", "obs_hour"],
        how="left",
    )
    merged = merged[merged["precipitation_mm"].notna()].copy()
    if merged.empty:
        return pd.DataFrame()

    def _rain_bucket(mm: float) -> str:
        if mm <= 0.1:
            return "無雨 (≤0.1mm)"
        if mm <= 2.5:
            return "小雨 (0.1–2.5mm)"
        return "中大雨 (>2.5mm)"

    merged["rain_level"] = merged["precipitation_mm"].apply(_rain_bucket)
    rows = []
    for code in CITY_ORDER:
        sub_c = merged[merged["city_code"] == code]
        for lvl in ["無雨 (≤0.1mm)", "小雨 (0.1–2.5mm)", "中大雨 (>2.5mm)"]:
            sub_l = sub_c[sub_c["rain_level"] == lvl]
            if sub_l.empty:
                continue
            m = speed_metrics(sub_l)
            m["city_code"] = code
            m["city_name"] = CITY_LABELS[code]
            m["rain_level"] = lvl
            rows.append(m)
    res = pd.DataFrame(rows)
    if not res.empty:
        res = res[
            ["city_code", "city_name", "rain_level", "total_duty_records",
             "moving_records", "stopped_ratio_pct", "mean_speed", "p50", "p90"]
        ]
    return res


def plot_bus_bunching(bunch_df: pd.DataFrame, out_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(10, 5.6))
    if bunch_df.empty or bunch_df["bunching_pairs"].sum() == 0:
        ax.text(0.5, 0.5, "目前尚未偵測到公車連發事件（距離 ≤ 400m）\n收集更多輪次後將自動更新排行",
                ha="center", va="center", transform=ax.transAxes, fontsize=12.5)
        ax.set_title("公車「連發 / 脫班」風險排行", fontsize=14, fontweight="bold")
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return

    top = bunch_df[bunch_df["bunching_pairs"] > 0].head(12).iloc[::-1]
    labels = [f"{r.city_name}-{r.route_zh}" for r in top.itertuples(index=False)]
    colors = [CITY_COLORS.get(r.city_code, "#6366f1") for r in top.itertuples(index=False)]
    bars = ax.barh(labels, top["bunching_rate_pct"], color=colors, alpha=0.84)
    for bar, r in zip(bars, top.itertuples(index=False)):
        ax.text(bar.get_width() + 0.4, bar.get_y() + bar.get_height() / 2,
                f"{r.bunching_rate_pct:.1f}% ({r.bunching_pairs}/{r.same_dir_pairs})",
                va="center", fontsize=8.8)
    ax.set_xlabel("同向連發比率（同路線相距 ≤ 400m 之車對占比 %）")
    ax.set_title("公車「連發 / 脫班」風險路線 Top 12", fontsize=14, fontweight="bold", pad=12)
    ax.grid(axis="x", alpha=0.25)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_stop_spacing_vs_speed(spacing_df: pd.DataFrame, out_path: Path) -> None:
    fig, axes = plt.subplots(1, 2, figsize=(14.5, 5.4))
    if spacing_df.empty:
        for ax in axes:
            ax.text(0.5, 0.5, "尚無足夠站距與車速對應資料",
                    ha="center", va="center", transform=ax.transAxes, fontsize=12)
        fig.suptitle("站距 vs 公車速度／停等占比", fontsize=14, fontweight="bold")
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return

    for ax, (col, ylabel, title) in zip(axes, [
        ("mean_speed", "移動平均時速 (km/h)", "平均站距 vs 移動均速"),
        ("stopped_ratio_pct", "停等占比 (%)", "平均站距 vs 停等／進站占比"),
    ]):
        for code in CITY_ORDER:
            sub = spacing_df[spacing_df["city_code"] == code]
            if sub.empty:
                continue
            ax.scatter(
                sub["avg_stop_spacing_m"], sub[col],
                s=np.clip(sub["moving_records"].to_numpy() * 1.4, 30, 220),
                color=CITY_COLORS[code], alpha=0.72, edgecolors="white", linewidth=0.7,
                label=CITY_LABELS[code],
            )
        if len(spacing_df) >= 3:
            x = spacing_df["avg_stop_spacing_m"].to_numpy()
            y = spacing_df[col].to_numpy()
            slope, intercept = np.polyfit(x, y, 1)
            xs = np.linspace(x.min(), x.max(), 50)
            r_val = float(np.corrcoef(x, y)[0, 1])
            ax.plot(xs, slope * xs + intercept, "--", color="#374151", linewidth=1.6,
                    label=f"趨勢線 (r={r_val:+.2f})")
        ax.set_xlabel("平均站距 (公尺)")
        ax.set_ylabel(ylabel)
        ax.set_title(title, fontsize=13, fontweight="bold")
        ax.grid(True, alpha=0.25)
        ax.legend(frameon=True, fontsize=9)

    fig.suptitle("站距密度是否拖慢公車？站距與車速／停等關係", fontsize=15, fontweight="bold", y=1.02)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def plot_weather_vs_speed(weather_df: pd.DataFrame, out_path: Path) -> None:
    fig, ax = plt.subplots(figsize=(9.5, 5.2))
    if weather_df.empty:
        ax.text(0.5, 0.5, "尚無足夠降雨對照資料", ha="center", va="center", transform=ax.transAxes, fontsize=12.5)
        ax.set_title("晴天 vs 降雨 公車移動均速比較", fontsize=14, fontweight="bold")
        fig.savefig(out_path, dpi=150, bbox_inches="tight")
        plt.close(fig)
        return

    levels = ["無雨 (≤0.1mm)", "小雨 (0.1–2.5mm)", "中大雨 (>2.5mm)"]
    present = [lv for lv in levels if lv in weather_df["rain_level"].unique()]
    x = np.arange(len(CITY_ORDER))
    width = 0.72 / max(1, len(present))
    colors = {"無雨 (≤0.1mm)": "#3b82f6", "小雨 (0.1–2.5mm)": "#f59e0b", "中大雨 (>2.5mm)": "#ef4444"}

    for i, lv in enumerate(present):
        sub = weather_df[weather_df["rain_level"] == lv].set_index("city_code")
        vals = [float(sub.loc[c, "mean_speed"]) if c in sub.index and pd.notna(sub.loc[c, "mean_speed"]) else 0.0 for c in CITY_ORDER]
        offset = (i - (len(present) - 1) / 2) * width
        bars = ax.bar(x + offset, vals, width=width * 0.9, color=colors[lv], alpha=0.85, label=lv)
        for bar, v in zip(bars, vals):
            if v > 0:
                ax.text(bar.get_x() + bar.get_width() / 2, v + 0.4, f"{v:.1f}", ha="center", fontsize=9)

    ax.set_xticks(x)
    ax.set_xticklabels([CITY_LABELS[c] for c in CITY_ORDER], fontsize=11)
    ax.set_ylabel("移動平均時速 (km/h)")
    ax.set_title("天氣（降雨量）對三地公車速度的影響", fontsize=14, fontweight="bold", pad=12)
    ax.grid(axis="y", alpha=0.25)
    ax.legend(frameon=True, fontsize=9.5)
    plt.tight_layout()
    fig.savefig(out_path, dpi=150, bbox_inches="tight")
    plt.close(fig)


def speed_color(speed: float) -> str:
    if speed < 15:
        return "#ef4444" # 紅
    if speed < 30:
        return "#f59e0b" # 黃橘
    if speed < 45:
        return "#22c55e" # 綠
    return "#3b82f6"     # 藍


def build_speed_map(df: pd.DataFrame, grid_df: pd.DataFrame, out_path: Path) -> None:
    moving = df[
        df["is_moving"]
        & df["lat"].between(21.5, 25.5)
        & df["lon"].between(119.5, 122.5)
    ].copy()

    if moving.empty:
        center = [24.95, 121.25]
    else:
        center = [float(moving["lat"].median()), float(moving["lon"].median())]

    fmap = folium.Map(location=center, zoom_start=10, tiles="CartoDB positron")

    # 圖層 1：即時有效移動點位（依縣市切換）
    for code in CITY_ORDER:
        sub = moving[moving["city_code"] == code]
        if sub.empty:
            continue
        if len(sub) > MAX_MAP_POINTS_PER_CITY:
            sub = sub.sample(n=MAX_MAP_POINTS_PER_CITY, random_state=42)

        fg = folium.FeatureGroup(name=f"即時點位：{CITY_LABELS[code]} ({len(sub)} 點)")
        for row in sub.itertuples(index=False):
            spd = float(row.speed)
            tooltip = (
                f"{CITY_LABELS[code]} | 路線：{row.route_zh} | "
                f"車牌：{row.plate} | 速度：{spd:.1f} km/h | {row.gps_time}"
            )
            folium.CircleMarker(
                location=[float(row.lat), float(row.lon)],
                radius=3.5,
                color=speed_color(spd),
                fill=True,
                fill_color=speed_color(spd),
                fill_opacity=0.72,
                weight=0.5,
                tooltip=tooltip,
            ).add_to(fg)
        fg.add_to(fmap)

    # 圖層 2：網格化「公車卡關熱區」（預設顯示前 40 個最慢網格 / 縣市）
    if not grid_df.empty:
        half = GRID_DEG / 2.0
        for code in CITY_ORDER:
            sub_g = grid_df[grid_df["city_code"] == code].head(40)
            if sub_g.empty:
                continue
            fg_grid = folium.FeatureGroup(name=f"卡關熱區網格：{CITY_LABELS[code]} (Top {len(sub_g)})")
            for g in sub_g.itertuples(index=False):
                bounds = [
                    [g.center_lat - half, g.center_lon - half],
                    [g.center_lat + half, g.center_lon + half],
                ]
                col = speed_color(float(g.all_mean_speed))
                tip = (
                    f"[卡關熱區] {g.city_name} | 含停等均速：{g.all_mean_speed} km/h | "
                    f"停等占比：{g.stopped_ratio_pct}% | 樣本：{g.total_samples} | "
                    f"常見路線：{g.top_route}"
                )
                folium.Rectangle(
                    bounds=bounds,
                    color=col,
                    fill=True,
                    fill_color=col,
                    fill_opacity=0.45,
                    weight=1.0,
                    tooltip=tip,
                ).add_to(fg_grid)
            fg_grid.add_to(fmap)

    legend_html = """
    <div style="
        position: fixed;
        bottom: 28px; left: 28px; z-index: 9999;
        background: rgba(255,255,255,0.93);
        border: 1px solid #d1d5db; border-radius: 8px;
        padding: 10px 14px; font-size: 13px; line-height: 1.6;
        box-shadow: 0 2px 6px rgba(0,0,0,0.12);
    ">
      <b>公車即時車速 / 熱區均速 (km/h)</b><br>
      <span style="color:#ef4444;">●</span> &lt; 15 km/h（嚴重龜速 / 停等）<br>
      <span style="color:#f59e0b;">●</span> 15 – 30 km/h<br>
      <span style="color:#22c55e;">●</span> 30 – 45 km/h<br>
      <span style="color:#3b82f6;">●</span> ≥ 45 km/h<br>
      <span style="font-size:11px; color:#6b7280;">方格為 ~400m 卡關熱區（含停等車速）</span>
    </div>
    """
    fmap.get_root().html.add_child(folium.Element(legend_html))
    folium.LayerControl(collapsed=False).add_to(fmap)
    fmap.save(str(out_path))


def compute_peak_offpeak_lines(df: pd.DataFrame) -> list[str]:
    lines = [
        "| 縣市 | 尖峰均速 (07–09, 17–19) | 離峰均速 | 尖峰掉速幅度 |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for code in CITY_ORDER:
        sub = df[(df["city_code"] == code) & (df["is_moving"])]
        peak = sub[sub["hour"].isin(PEAK_HOURS)]["speed"]
        offpeak = sub[~sub["hour"].isin(PEAK_HOURS)]["speed"]
        p_mean = float(peak.mean()) if not peak.empty else math.nan
        o_mean = float(offpeak.mean()) if not offpeak.empty else math.nan
        if math.isnan(p_mean) or math.isnan(o_mean) or o_mean == 0:
            diff_str = "樣本不足"
        else:
            diff = p_mean - o_mean
            pct = diff / o_mean * 100.0
            diff_str = f"{diff:+.2f} km/h ({pct:+.1f}%)"
        p_str = f"{p_mean:.2f} km/h" if not math.isnan(p_mean) else "—"
        o_str = f"{o_mean:.2f} km/h" if not math.isnan(o_mean) else "—"
        lines.append(f"| {CITY_LABELS[code]} | {p_str} | {o_str} | {diff_str} |")
    return lines


def write_markdown_report(
    df: pd.DataFrame,
    stats: dict[str, int],
    city_df: pd.DataFrame,
    top_routes_df: pd.DataFrame,
    route_quad_df: pd.DataFrame,
    penalty_df: pd.DataFrame,
    tidal_df: pd.DataFrame,
    grid_df: pd.DataFrame,
    bunch_df: pd.DataFrame,
    spacing_df: pd.DataFrame,
    weather_df: pd.DataFrame,
    class_summary_df: pd.DataFrame,
    route_class_df: pd.DataFrame,
    out_path: Path,
) -> None:
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    min_dt = df["obs_dt"].min()
    max_dt = df["obs_dt"].max()
    time_range = f"{min_dt} ~ {max_dt}" if pd.notna(min_dt) and pd.notna(max_dt) else "尚無時間範圍"

    lines = [
        "# TDX 公車車速比較分析報告",
        "",
        f"- **產出時間**：{generated_at}",
        f"- **資料涵蓋範圍**：{time_range}",
        f"- **原始筆數**：`{stats['raw_rows']:,}` 筆",
        f"- **營運中（`duty_status == 1`）**：`{stats['duty_active_rows']:,}` 筆",
        f"- **去重後筆數（`(city_code, plate, gps_time)`）**：`{stats['dedup_rows']:,}` 筆",
        f"- **剔除異常速度（空值 / <0 / >110 km/h）**：`{stats['invalid_speed_removed']:,}` 筆",
        f"- **停等樣本（`<3 km/h`）**：`{stats['stopped_rows']:,}` 筆",
        f"- **有效移動樣本（`3–110 km/h`）**：`{stats['moving_rows']:,}` 筆",
        f"- **Haversine 交叉驗證可疑點（差異 > 30 km/h）**：`{stats['haversine_suspect_rows']:,}` 筆",
        "",
        "## 1. 三地整體車速與「紅燈停等體質」",
        "",
        "| 縣市 | 去重營運筆數 | 有效移動筆數 | 停等占比 | 移動均速 | P50 | P90 | P95 | 離散度 (P90−P50) | 極速 |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in city_df.itertuples(index=False):
        lines.append(
            f"| {r.city_name} | {r.total_duty_records:,} | {r.moving_records:,} | "
            f"{r.stopped_ratio_pct:.1f}% | {r.mean_speed} | {r.p50} | {r.p90} | {r.p95} | {r.spread_p90_p50} | {r.max_speed} |"
        )

    lines.extend(["", "## 2. 尖峰 vs 離峰掉速分析", ""])
    lines.extend(compute_peak_offpeak_lines(df))

    lines.extend(["", "## 3. 各縣市最速路線 Top 10（依 P90 排序，有效移動樣本 ≥ 20）", ""])
    for code in CITY_ORDER:
        lines.append(f"### {CITY_LABELS[code]}")
        lines.append("")
        sub = top_routes_df[top_routes_df["city_code"] == code] if not top_routes_df.empty else pd.DataFrame()
        if sub.empty:
            lines.append("> 目前樣本數不足（無任何路線達到有效移動樣本 ≥ 20 筆）。")
            lines.append("")
            continue
        lines.extend([
            "| 排名 | 路線 | 有效移動筆數 | 停等占比 | 移動均速 | P50 | P90 | P95 | 極速 |",
            "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for r in sub.itertuples(index=False):
            lines.append(
                f"| {r.rank} | {r.route_zh} | {r.moving_records:,} | {r.stopped_ratio_pct:.1f}% | "
                f"{r.mean_speed} | {r.p50} | {r.p90} | {r.p95} | {r.max_speed} |"
            )
        lines.append("")

    # 創意分析 2：四象限統計
    lines.extend(["## 4. 創意分析：路線「速度 × 穩定度」四象限分布", ""])
    if route_quad_df.empty:
        lines.append("> 尚無達標路線（有效移動樣本 ≥ 20）。")
    else:
        q_counts = route_quad_df["quadrant"].value_counts()
        lines.append("| 象限 | 路線數 | 說明 |")
        lines.append("| :--- | ---: | :--- |")
        desc = {
            "又快又穩": "高均速、低離散，通勤體驗最佳",
            "快但浮動": "有時很快、有時拖延，看運氣",
            "慢但穩定": "平均較慢但時間可預測",
            "又慢又塞": "低均速且波動大，最容易誤點",
        }
        for q in ["又快又穩", "快但浮動", "慢但穩定", "又慢又塞"]:
            lines.append(f"| {q} | {int(q_counts.get(q, 0))} | {desc[q]} |")
    lines.append("")

    # 創意分析 3：尖峰受傷指數
    lines.extend(["## 5. 創意分析：尖峰受傷指數 Top 10（最怕上下班）", ""])
    if penalty_df.empty:
        lines.append("> 目前資料尚未同時涵蓋足夠的尖峰與離峰時段，收集滿一天後將自動產出排行。")
    else:
        lines.extend([
            "| 縣市 | 路線 | 尖峰均速 | 離峰均速 | 尖峰受傷指數 |",
            "| :--- | :--- | ---: | ---: | ---: |",
        ])
        for r in penalty_df.head(10).itertuples(index=False):
            lines.append(
                f"| {r.city_name} | {r.route_zh} | {r.peak_mean} | {r.offpeak_mean} | {r.peak_penalty_pct:+.1f}% |"
            )
    lines.append("")

    # 創意分析 4：方位角潮汐
    lines.extend(["## 6. 創意分析：行駛方向（方位角）潮汐速度摘要", ""])
    if tidal_df.empty:
        lines.append("> 尚無足夠方向樣本。")
    else:
        lines.extend([
            "| 縣市 | 時段 | 方向 | 樣本數 | 移動均速 | P90 |",
            "| :--- | :--- | :--- | ---: | ---: | ---: |",
        ])
        for r in tidal_df.head(24).itertuples(index=False):
            lines.append(
                f"| {r.city_name} | {r.period} | {r.direction} | {r.samples:,} | {r.mean_speed} | {r.p90} |"
            )
    lines.append("")

    # 創意分析 5：卡關熱區網格
    lines.extend(["## 7. 創意分析：網格化「公車卡關熱區」Top 5 / 縣市", ""])
    if grid_df.empty:
        lines.append("> 尚無達標網格（每格 ≥ 5 筆）。")
    else:
        for code in CITY_ORDER:
            sub_g = grid_df[grid_df["city_code"] == code].head(5)
            lines.append(f"### {CITY_LABELS[code]}")
            lines.append("")
            if sub_g.empty:
                lines.append("> 尚無達標網格（樣本累積中）。")
                lines.append("")
                continue
            lines.extend([
                "| 網格中心 (緯度, 經度) | 含停等均速 | 停等占比 | 樣本數 | 最常見路線 |",
                "| :--- | ---: | ---: | ---: | :--- |",
            ])
            for g in sub_g.itertuples(index=False):
                lines.append(
                    f"| `{g.center_lat}, {g.center_lon}` | {g.all_mean_speed} km/h | "
                    f"{g.stopped_ratio_pct}% | {g.total_samples:,} | {g.top_route} |"
                )
            lines.append("")

    lines.extend([
        "## 8. 進階分析：公車「連發 / 脫班」風險（同路線同向 ≤ 400m）",
        "",
    ])
    if bunch_df.empty or bunch_df["bunching_pairs"].sum() == 0:
        lines.append("> 目前尚未偵測到連發事件（樣本累積中）。")
    else:
        lines.extend([
            "| 縣市 | 路線 | 連發車對 | 總同向車對 | 連發比率 |",
            "| :--- | :--- | ---: | ---: | ---: |",
        ])
        for r in bunch_df[bunch_df["bunching_pairs"] > 0].head(10).itertuples(index=False):
            lines.append(
                f"| {r.city_name} | {r.route_zh} | {r.bunching_pairs:,} | {r.same_dir_pairs:,} | {r.bunching_rate_pct:.1f}% |"
            )
    lines.append("")

    lines.extend([
        "## 9. 進階分析：站距密度 vs 車速／停等占比（TDX `StopOfRoute`）",
        "",
    ])
    if spacing_df.empty:
        lines.append("> 尚無足夠站距與車速對應資料。")
    else:
        corr_spd = spacing_df["avg_stop_spacing_m"].corr(spacing_df["mean_speed"]) if len(spacing_df) >= 3 else math.nan
        corr_stp = spacing_df["avg_stop_spacing_m"].corr(spacing_df["stopped_ratio_pct"]) if len(spacing_df) >= 3 else math.nan
        lines.append(
            f"- 涵蓋路線數：`{len(spacing_df)}` 條"
            + (f"｜站距 vs 均速相關係數：`r = {corr_spd:+.2f}`" if not math.isnan(corr_spd) else "")
            + (f"｜站距 vs 停等占比相關係數：`r = {corr_stp:+.2f}`" if not math.isnan(corr_stp) else "")
        )
        lines.append("")
        lines.extend([
            "| 縣市 | 路線 | 平均站距 (m) | 站數 | 移動均速 | 停等占比 |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
        ])
        for r in spacing_df.head(10).itertuples(index=False):
            lines.append(
                f"| {r.city_name} | {r.route_zh} | {r.avg_stop_spacing_m:.0f} | {r.avg_stop_count:.0f} | "
                f"{r.mean_speed} | {r.stopped_ratio_pct:.1f}% |"
            )
    lines.append("")

    lines.extend([
        "## 10. 進階分析：降雨量 vs 公車速度（Open-Meteo）",
        "",
    ])
    if weather_df.empty:
        lines.append("> 尚無對應天氣資料。")
    else:
        lines.extend([
            "| 縣市 | 降雨等級 | 營運筆數 | 停等占比 | 移動均速 | P90 |",
            "| :--- | :--- | ---: | ---: | ---: | ---: |",
        ])
        for r in weather_df.itertuples(index=False):
            lines.append(
                f"| {r.city_name} | {r.rain_level} | {r.total_duty_records:,} | "
                f"{r.stopped_ratio_pct:.1f}% | {r.mean_speed} | {r.p90} |"
            )
    lines.append("")

    lines.extend([
        "## 11. 路線分層：一般平面市區公車 vs 快速／通勤／高速傾向",
        "",
        "> 依路線名稱關鍵字（快捷／快速／通勤／專車／跳蛙／快線／直達／高鐵）、高速紀錄（`max >= 60` 或 `P95 >= 55 km/h`）或平均站距（`>= 900m`）自動拆層，避免會上高架／國道的路線扭曲一般平面公車指標。",
        "",
    ])
    if class_summary_df.empty:
        lines.append("> 尚無足夠分層樣本。")
    else:
        lines.extend([
            "| 縣市 | 路線分層 | 營運筆數 | 有效移動 | 停等占比 | 移動均速 | P50 | P90 | P95 | 極速 |",
            "| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for r in class_summary_df.itertuples(index=False):
            lines.append(
                f"| {r.city_name} | {r.route_class} | {r.total_duty_records:,} | {r.moving_records:,} | "
                f"{r.stopped_ratio_pct:.1f}% | {r.mean_speed} | {r.p50} | {r.p90} | {r.p95} | {r.max_speed} |"
            )
    if not route_class_df.empty:
        n_exp = int((route_class_df["route_class"] == "快速／通勤／高速傾向").sum())
        n_std = int((route_class_df["route_class"] == "一般平面市區公車").sum())
        lines.append("")
        lines.append(f"- 路線自動分類結果：一般平面 `{n_std}` 條、快速／通勤／高速傾向 `{n_exp}` 條（完整清單見 `route_class_map.csv`）。")
    lines.append("")

    lines.extend([
        "## 12. 視覺化產出檔案清單",
        "",
        "- `speed_by_route_class.png`：一般平面市區公車 vs 快速／通勤／高速傾向 速度對照",
        "- `speed_distribution.png`：三縣市移動速度分布與 P50 / P90 / P95",
        "- `speed_hourly_trend.png`：24 小時尖離峰均速與 P90 趨勢",
        "- `stopped_ratio.png`：紅燈停等體質（走停比）",
        "- `route_stability_quadrant.png`：路線「速度 × 穩定度」四象限散佈圖",
        "- `peak_penalty.png`：最怕尖峰 vs 最抗塞路線排行",
        "- `tidal_azimuth.png`：行駛方向（方位角）潮汐速度比較",
        "- `bus_bunching.png`：公車連發／脫班風險排行",
        "- `stop_spacing_vs_speed.png`：站距密度 vs 均速與停等占比",
        "- `weather_vs_speed.png`：晴天 vs 降雨 公車移動均速比較",
        "- `speed_map.html`：互動式地圖（含即時速度點位圖層 + ~400m 卡關熱區網格圖層）",
        "",
    ])

    out_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    if not RAW_CSV.is_file() or RAW_CSV.stat().st_size == 0:
        print(f"找不到原始資料檔：{RAW_CSV}，請先執行 collect_tdx_bus_speed.py。")
        return 1

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    font_name = configure_cjk_font()
    print(f"使用字型：{font_name}")

    df, stats = load_and_clean(RAW_CSV)
    df, route_class_df = classify_routes(df)
    class_summary_df = build_city_class_summary(df)
    city_df, hour_df, top_routes_df, route_quad_df, penalty_df, tidal_df, grid_df = build_summaries(df)
    bunch_df = compute_bus_bunching(df)
    spacing_df = compute_stop_spacing_analysis(route_quad_df)
    weather_df = compute_weather_analysis(df)

    city_df.to_csv(OUTPUT_DIR / "summary_by_city.csv", index=False, encoding="utf-8-sig")
    class_summary_df.to_csv(OUTPUT_DIR / "summary_by_city_and_class.csv", index=False, encoding="utf-8-sig")
    route_class_df.to_csv(OUTPUT_DIR / "route_class_map.csv", index=False, encoding="utf-8-sig")
    hour_df.to_csv(OUTPUT_DIR / "summary_by_hour.csv", index=False, encoding="utf-8-sig")
    top_routes_df.to_csv(OUTPUT_DIR / "top_routes.csv", index=False, encoding="utf-8-sig")
    route_quad_df.to_csv(OUTPUT_DIR / "route_quadrant.csv", index=False, encoding="utf-8-sig")
    penalty_df.to_csv(OUTPUT_DIR / "peak_penalty_routes.csv", index=False, encoding="utf-8-sig")
    tidal_df.to_csv(OUTPUT_DIR / "tidal_azimuth.csv", index=False, encoding="utf-8-sig")
    grid_df.to_csv(OUTPUT_DIR / "bottleneck_grids.csv", index=False, encoding="utf-8-sig")
    bunch_df.to_csv(OUTPUT_DIR / "bus_bunching.csv", index=False, encoding="utf-8-sig")
    spacing_df.to_csv(OUTPUT_DIR / "stop_spacing_vs_speed.csv", index=False, encoding="utf-8-sig")
    weather_df.to_csv(OUTPUT_DIR / "weather_vs_speed.csv", index=False, encoding="utf-8-sig")

    plot_speed_by_route_class(class_summary_df, OUTPUT_DIR / "speed_by_route_class.png")
    plot_speed_distribution(df, OUTPUT_DIR / "speed_distribution.png")
    plot_hourly_trend(hour_df, OUTPUT_DIR / "speed_hourly_trend.png")
    plot_stopped_ratio(city_df, OUTPUT_DIR / "stopped_ratio.png")
    plot_route_quadrant(route_quad_df, OUTPUT_DIR / "route_stability_quadrant.png")
    plot_peak_penalty(penalty_df, OUTPUT_DIR / "peak_penalty.png")
    plot_tidal_azimuth(tidal_df, OUTPUT_DIR / "tidal_azimuth.png")
    plot_bus_bunching(bunch_df, OUTPUT_DIR / "bus_bunching.png")
    plot_stop_spacing_vs_speed(spacing_df, OUTPUT_DIR / "stop_spacing_vs_speed.png")
    plot_weather_vs_speed(weather_df, OUTPUT_DIR / "weather_vs_speed.png")
    build_speed_map(df, grid_df, OUTPUT_DIR / "speed_map.html")
    write_markdown_report(
        df, stats, city_df, top_routes_df, route_quad_df, penalty_df, tidal_df, grid_df,
        bunch_df, spacing_df, weather_df, class_summary_df, route_class_df,
        OUTPUT_DIR / "speed_report.md",
    )

    print("分析與視覺化產出完成：")
    for p in sorted(OUTPUT_DIR.iterdir()):
        print(f"  - {p.name} ({p.stat().st_size:,} bytes)")

    try:
        from build_pages import build_pages

        build_pages()
    except Exception as exc:
        print(f"更新 GitHub Pages 目錄失敗：{exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""收集額外背景資料供公車車速進階分析使用：

1. TDX 靜態路線站序與站距（StopOfRoute）—— 預設僅抓一次並快取於 data/bus_stop_spacing.csv
   （3 個縣市共 3 次 API 呼叫，之後重複執行不會消耗額度，除非指定 --refresh-stops）
2. Open-Meteo 小時降雨量（免 API Key、不耗 TDX 額度）—— 存於 data/weather_hourly.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import sys
import time
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
STOP_SPACING_CSV = DATA_DIR / "bus_stop_spacing.csv"
WEATHER_CSV = DATA_DIR / "weather_hourly.csv"

# 複用主收集器的金鑰與 Token 快取
sys.path.insert(0, str(BASE_DIR))
import collect_tdx_bus_speed as collector  # noqa: E402

STOP_URL_TEMPLATE = (
    "https://tdx.transportdata.tw/api/basic/v2/Bus/StopOfRoute/City/{city_code}"
)

CITY_COORDS = {
    "Taipei": ("臺北市", 25.0375, 121.5637),
    "Hsinchu": ("新竹市", 24.8017, 120.9715),
    "HsinchuCounty": ("新竹縣", 24.8270, 121.0128),
}


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = math.radians(lat2 - lat1), math.radians(lon2 - lon1)
    a = math.sin(dp / 2.0) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2
    return 2.0 * r * math.asin(math.sqrt(min(1.0, max(0.0, a))))


def fetch_stop_spacing(refresh: bool = False, city_delay: float = 13.0) -> None:
    if STOP_SPACING_CSV.is_file() and STOP_SPACING_CSV.stat().st_size > 0 and not refresh:
        print(f"已存在快取 {STOP_SPACING_CSV.name}，略過重抓（如需更新請加 --refresh-stops）。")
        return

    logger = collector.setup_logging()
    client_id, client_secret = collector.get_credentials()
    token_mgr = collector.TDXTokenManager(client_id, client_secret, logger)

    rows: list[dict[str, object]] = []
    with requests.Session() as session:
        for idx, (city_code, city_name) in enumerate(collector.CITIES):
            if idx > 0 and city_delay > 0:
                time.sleep(city_delay)
            url = STOP_URL_TEMPLATE.format(city_code=city_code)
            token = token_mgr.get_token()
            resp = session.get(
                url,
                params={"$format": "JSON"},
                headers={"authorization": f"Bearer {token}", "Accept-Encoding": "gzip"},
                timeout=35,
            )
            if resp.status_code == 401:
                token_mgr.clear()
                token = token_mgr.get_token(force_refresh=True)
                resp = session.get(
                    url,
                    params={"$format": "JSON"},
                    headers={"authorization": f"Bearer {token}", "Accept-Encoding": "gzip"},
                    timeout=35,
                )
            if resp.status_code != 200:
                logger.error("抓取 %s StopOfRoute 失敗 (HTTP %d)", city_code, resp.status_code)
                continue

            data = resp.json()
            # 依 (city_code, route_zh) 聚合不同方向/子路線的平均站距
            route_stats: dict[str, list[tuple[int, float, float]]] = {}
            for item in data:
                route_zh = (item.get("RouteName") or {}).get("Zh_tw", "").strip()
                stops = item.get("Stops") or []
                if not route_zh or len(stops) < 2:
                    continue
                stops_sorted = sorted(stops, key=lambda s: int(s.get("StopSequence", 0)))
                dists = []
                for s1, s2 in zip(stops_sorted, stops_sorted[1:]):
                    p1 = s1.get("StopPosition") or {}
                    p2 = s2.get("StopPosition") or {}
                    lat1, lon1 = p1.get("PositionLat"), p1.get("PositionLon")
                    lat2, lon2 = p2.get("PositionLat"), p2.get("PositionLon")
                    if None in (lat1, lon1, lat2, lon2):
                        continue
                    d = haversine_m(float(lat1), float(lon1), float(lat2), float(lon2))
                    if 20.0 <= d <= 15000.0:
                        dists.append(d)
                if not dists:
                    continue
                total_len_km = sum(dists) / 1000.0
                avg_gap_m = sum(dists) / len(dists)
                route_stats.setdefault(route_zh, []).append((len(stops_sorted), total_len_km, avg_gap_m))

            for route_zh, vals in route_stats.items():
                avg_stops = sum(v[0] for v in vals) / len(vals)
                avg_len = sum(v[1] for v in vals) / len(vals)
                avg_gap = sum(v[2] for v in vals) / len(vals)
                rows.append({
                    "city_code": city_code,
                    "city_name": city_name,
                    "route_zh": route_zh,
                    "avg_stop_count": round(avg_stops, 1),
                    "avg_route_length_km": round(avg_len, 2),
                    "avg_stop_spacing_m": round(avg_gap, 1),
                })
            print(f"[StopOfRoute] {city_name}({city_code})：解析 {len(route_stats)} 條路線，{len(resp.content)/1024:.1f} KB")

    if rows:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with STOP_SPACING_CSV.open("w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "city_code",
                    "city_name",
                    "route_zh",
                    "avg_stop_count",
                    "avg_route_length_km",
                    "avg_stop_spacing_m",
                ],
            )
            writer.writeheader()
            writer.writerows(rows)
        print(f"已寫入 {STOP_SPACING_CSV}（共 {len(rows)} 筆路線站距）")


def fetch_weather() -> None:
    """透過 Open-Meteo 抓取三縣市過去 2 天 + 未來 1 天小時降雨量（免 API Key）。"""
    merged: dict[tuple[str, str], dict[str, object]] = {}

    if WEATHER_CSV.is_file() and WEATHER_CSV.stat().st_size > 0:
        with WEATHER_CSV.open("r", encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                merged[(row["city_code"], row["obs_hour"])] = dict(row)

    with requests.Session() as session:
        for city_code, (city_name, lat, lon) in CITY_COORDS.items():
            resp = session.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": lat,
                    "longitude": lon,
                    "hourly": "precipitation,weathercode,temperature_2m",
                    "timezone": "Asia/Taipei",
                    "past_days": 2,
                    "forecast_days": 1,
                },
                timeout=20,
            )
            resp.raise_for_status()
            hourly = resp.json().get("hourly") or {}
            times = hourly.get("time") or []
            precs = hourly.get("precipitation") or []
            codes = hourly.get("weathercode") or []
            temps = hourly.get("temperature_2m") or []
            for t, p, c, temp in zip(times, precs, codes, temps):
                # 轉為 "YYYY-MM-DD HH:00:00"
                obs_hour = t.replace("T", " ") + ":00" if len(t) == 16 else t
                merged[(city_code, obs_hour)] = {
                    "city_code": city_code,
                    "city_name": city_name,
                    "obs_hour": obs_hour,
                    "precipitation_mm": 0.0 if p is None else round(float(p), 2),
                    "weather_code": "" if c is None else int(c),
                    "temperature_c": "" if temp is None else round(float(temp), 1),
                }
            print(f"[Open-Meteo] {city_name}({city_code})：更新 {len(times)} 小時降雨資料")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    sorted_rows = sorted(merged.values(), key=lambda r: (str(r["city_code"]), str(r["obs_hour"])))
    with WEATHER_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "city_code",
                "city_name",
                "obs_hour",
                "precipitation_mm",
                "weather_code",
                "temperature_c",
            ],
        )
        writer.writeheader()
        writer.writerows(sorted_rows)
    print(f"已寫入 {WEATHER_CSV}（共 {len(sorted_rows)} 筆）")


def main() -> int:
    parser = argparse.ArgumentParser(description="收集站距與降雨量背景資料")
    parser.add_argument("--refresh-stops", action="store_true", help="強制重抓 TDX StopOfRoute")
    parser.add_argument("--skip-stops", action="store_true", help="略過 StopOfRoute（只更新天氣）")
    parser.add_argument("--skip-weather", action="store_true", help="略過 Open-Meteo 天氣資料")
    args = parser.parse_args()

    if not args.skip_stops:
        fetch_stop_spacing(refresh=args.refresh_stops)
    if not args.skip_weather:
        fetch_weather()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

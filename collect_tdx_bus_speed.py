#!/usr/bin/env python3
"""TDX 公車即時動態（A1）資料收集器。

支援：
- 從環境變數或專案根目錄 .env 讀取 TDX_CLIENT_ID / TDX_CLIENT_SECRET
- OIDC Token 本機快取（0600 權限），避免每次啟動重複取 Token
- 單輪（適合 crontab 排程）與多輪連續收集模式
- 縣市間節流（預設 13 秒），避開 5 次/分鐘 限制
- 401 自動重取 Token；429 / 5xx / timeout 指數退避重試
- 每輪結束立即 append 至 data/tdx_bus_speed_raw.csv (utf-8-sig) 並 flush
- 記錄累計下載位元組數（便於估算 TDX 每月 150 MB / 點額度）
- 支援斷點續跑（自動接續 sample_idx）
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import signal
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import requests

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
ENV_FILE = BASE_DIR / ".env"
RAW_CSV = DATA_DIR / "tdx_bus_speed_raw.csv"
TOKEN_CACHE_FILE = DATA_DIR / ".tdx_token_cache.json"
STATE_FILE = DATA_DIR / ".collector_state.json"
LOG_FILE = LOG_DIR / "collector.log"

TOKEN_URL = (
    "https://tdx.transportdata.tw/auth/realms/TDXConnect/"
    "protocol/openid-connect/token"
)
BUS_A1_URL_TEMPLATE = (
    "https://tdx.transportdata.tw/api/basic/v2/Bus/"
    "RealTimeByFrequency/City/{city_code}"
)
SELECT_FIELDS = "PlateNumb,RouteName,DutyStatus,Speed,Azimuth,BusPosition,GPSTime"

CITIES: list[tuple[str, str]] = [
    ("Taipei", "臺北市"),
    ("Hsinchu", "新竹市"),
    ("HsinchuCounty", "新竹縣"),
]

CSV_COLUMNS = [
    "fetch_time",
    "sample_idx",
    "city_code",
    "city_name",
    "plate",
    "route_zh",
    "duty_status",
    "speed",
    "azimuth",
    "lat",
    "lon",
    "gps_time",
]

_STOP_REQUESTED = False


def _handle_stop_signal(signum: int, _frame: Any) -> None:
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    logging.getLogger("tdx_collector").info(
        "收到停止訊號 (%s)，將於本輪結束後安全停止。", signum
    )


def setup_logging() -> logging.Logger:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("tdx_collector")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
    )
    fh = logging.FileHandler(LOG_FILE, encoding="utf-8")
    fh.setFormatter(formatter)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(formatter)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


def load_env_file(path: Path) -> None:
    """輕量讀取 .env（不依賴 python-dotenv，已存在的環境變數優先）。"""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def get_credentials() -> tuple[str, str]:
    load_env_file(ENV_FILE)
    client_id = os.environ.get("TDX_CLIENT_ID", "").strip()
    client_secret = os.environ.get("TDX_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        raise RuntimeError(
            "找不到 TDX_CLIENT_ID 或 TDX_CLIENT_SECRET，請先設定環境變數或建立 .env 檔案。"
        )
    return client_id, client_secret


class TDXTokenManager:
    """管理 OIDC Access Token（含記憶體與本機 0600 磁碟快取）。"""

    def __init__(self, client_id: str, client_secret: str, logger: logging.Logger):
        self.client_id = client_id
        self.client_secret = client_secret
        self.logger = logger
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self._load_cache()

    def _load_cache(self) -> None:
        if not TOKEN_CACHE_FILE.is_file():
            return
        try:
            data = json.loads(TOKEN_CACHE_FILE.read_text(encoding="utf-8"))
            token = data.get("access_token")
            expires_at = float(data.get("expires_at", 0.0))
            if token and expires_at > time.time() + 300:
                self._access_token = token
                self._expires_at = expires_at
        except Exception as exc:
            self.logger.warning("讀取 Token 快取失敗，將重新取得：%s", exc)

    def _save_cache(self) -> None:
        if not self._access_token:
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "access_token": self._access_token,
            "expires_at": self._expires_at,
        }
        tmp_path = TOKEN_CACHE_FILE.with_suffix(".tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        os.chmod(tmp_path, 0o600)
        tmp_path.replace(TOKEN_CACHE_FILE)

    def clear(self) -> None:
        self._access_token = None
        self._expires_at = 0.0
        if TOKEN_CACHE_FILE.is_file():
            try:
                TOKEN_CACHE_FILE.unlink()
            except OSError:
                pass

    def get_token(self, force_refresh: bool = False) -> str:
        now = time.time()
        if (
            not force_refresh
            and self._access_token
            and now < self._expires_at - 300
        ):
            return self._access_token

        self.logger.info("向 TDX OIDC 端點取得新的 Access Token...")
        resp = requests.post(
            TOKEN_URL,
            headers={"content-type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
            timeout=20,
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"取得 TDX Token 失敗 (HTTP {resp.status_code})：{resp.text[:300]}"
            )
        body = resp.json()
        access_token = body.get("access_token")
        expires_in = int(body.get("expires_in", 86400))
        if not access_token:
            raise RuntimeError("TDX Token 回應缺少 access_token 欄位。")

        self._access_token = access_token
        self._expires_at = time.time() + expires_in
        self._save_cache()
        self.logger.info("已取得並快取 Access Token（有效期限 %d 秒）。", expires_in)
        return self._access_token


def load_state() -> dict[str, Any]:
    if STATE_FILE.is_file():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    # 若無 state 檔但已有 CSV，從 CSV 推斷最後的 sample_idx
    last_idx = 0
    if RAW_CSV.is_file() and RAW_CSV.stat().st_size > 0:
        try:
            with RAW_CSV.open("r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    try:
                        val = int(row.get("sample_idx", 0))
                        if val > last_idx:
                            last_idx = val
                    except (TypeError, ValueError):
                        continue
        except Exception:
            pass
    return {
        "last_sample_idx": last_idx,
        "total_api_calls": 0,
        "total_raw_bytes": 0,
    }


def save_state(state: dict[str, Any]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(STATE_FILE)


def fetch_city_buses(
    session: requests.Session,
    token_mgr: TDXTokenManager,
    city_code: str,
    logger: logging.Logger,
    max_retries: int = 3,
    timeout: int = 25,
) -> tuple[list[dict[str, Any]], int]:
    """抓取單一縣市 A1 資料，回傳 (records, uncompressed_bytes)。"""
    url = BUS_A1_URL_TEMPLATE.format(city_code=city_code)
    params = {
        "$select": SELECT_FIELDS,
        "$format": "JSON",
    }
    backoff_schedule = [15, 30, 60]
    refreshed_on_401 = False

    attempt = 0
    while True:
        token = token_mgr.get_token()
        headers = {
            "authorization": f"Bearer {token}",
            "Accept-Encoding": "gzip",
        }
        try:
            resp = session.get(url, params=params, headers=headers, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError) as exc:
            if attempt >= max_retries:
                raise RuntimeError(f"{city_code} 連線/逾時錯誤（已重試 {max_retries} 次）：{exc}")
            wait_s = backoff_schedule[min(attempt, len(backoff_schedule) - 1)]
            attempt += 1
            logger.warning(
                "%s 連線異常（%s），%d 秒後第 %d/%d 次重試...",
                city_code, exc, wait_s, attempt, max_retries,
            )
            time.sleep(wait_s)
            continue

        if resp.status_code == 200:
            raw_bytes = len(resp.content)
            data = resp.json()
            if not isinstance(data, list):
                raise RuntimeError(f"{city_code} 回傳格式非陣列：{type(data).__name__}")
            return data, raw_bytes

        if resp.status_code == 401 and not refreshed_on_401:
            logger.warning("%s 收到 HTTP 401，清除快取並重取 Token 後重試 1 次...", city_code)
            token_mgr.clear()
            token_mgr.get_token(force_refresh=True)
            refreshed_on_401 = True
            continue

        if resp.status_code == 429 or 500 <= resp.status_code < 600:
            if attempt >= max_retries:
                raise RuntimeError(
                    f"{city_code} HTTP {resp.status_code}（已重試 {max_retries} 次）：{resp.text[:200]}"
                )
            wait_s = backoff_schedule[min(attempt, len(backoff_schedule) - 1)]
            attempt += 1
            logger.warning(
                "%s 收到 HTTP %d，%d 秒後第 %d/%d 次重試...",
                city_code, resp.status_code, wait_s, attempt, max_retries,
            )
            time.sleep(wait_s)
            continue

        raise RuntimeError(
            f"{city_code} 無法復原的 HTTP 錯誤 {resp.status_code}：{resp.text[:300]}"
        )


def parse_record(
    item: dict[str, Any],
    fetch_time: str,
    sample_idx: int,
    city_code: str,
    city_name: str,
) -> dict[str, Any]:
    route_obj = item.get("RouteName") or {}
    pos_obj = item.get("BusPosition") or {}
    return {
        "fetch_time": fetch_time,
        "sample_idx": sample_idx,
        "city_code": city_code,
        "city_name": city_name,
        "plate": item.get("PlateNumb", ""),
        "route_zh": route_obj.get("Zh_tw", "") if isinstance(route_obj, dict) else "",
        "duty_status": item.get("DutyStatus", ""),
        "speed": item.get("Speed", ""),
        "azimuth": item.get("Azimuth", ""),
        "lat": pos_obj.get("PositionLat", "") if isinstance(pos_obj, dict) else "",
        "lon": pos_obj.get("PositionLon", "") if isinstance(pos_obj, dict) else "",
        "gps_time": item.get("GPSTime", ""),
    }


def append_rows(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    need_header = not RAW_CSV.is_file() or RAW_CSV.stat().st_size == 0
    with RAW_CSV.open("a", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        if need_header:
            writer.writeheader()
        writer.writerows(rows)
        f.flush()
        os.fsync(f.fileno())


def collect_one_round(
    session: requests.Session,
    token_mgr: TDXTokenManager,
    state: dict[str, Any],
    city_delay: float,
    cities: list[tuple[str, str]],
    logger: logging.Logger,
) -> tuple[int, int]:
    sample_idx = int(state.get("last_sample_idx", 0)) + 1
    round_start = time.monotonic()
    round_rows: list[dict[str, Any]] = []
    round_bytes = 0
    round_calls = 0

    for idx, (city_code, city_name) in enumerate(cities):
        if idx > 0 and city_delay > 0:
            time.sleep(city_delay)

        fetch_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        t0 = time.monotonic()
        try:
            records, n_bytes = fetch_city_buses(session, token_mgr, city_code, logger)
            round_calls += 1
            round_bytes += n_bytes
            for item in records:
                round_rows.append(
                    parse_record(item, fetch_time, sample_idx, city_code, city_name)
                )
            logger.info(
                "[輪次 #%d] %s(%s)：取得 %d 筆，%.1f KB，耗時 %.2fs",
                sample_idx, city_name, city_code, len(records), n_bytes / 1024, time.monotonic() - t0,
            )
        except Exception as exc:
            round_calls += 1
            logger.error("[輪次 #%d] %s(%s) 收集失敗：%s", sample_idx, city_name, city_code, exc)

    append_rows(round_rows)
    state["last_sample_idx"] = sample_idx
    state["total_api_calls"] = int(state.get("total_api_calls", 0)) + round_calls
    state["total_raw_bytes"] = int(state.get("total_raw_bytes", 0)) + round_bytes
    state["last_fetch_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    save_state(state)

    elapsed = time.monotonic() - round_start
    total_mb = state["total_raw_bytes"] / (1024 * 1024)
    est_call_pts = state["total_api_calls"] / 1500.0
    est_data_pts = total_mb / 150.0
    logger.info(
        "[輪次 #%d 完成] 寫入 %d 筆，耗時 %.2fs｜累計呼叫 %d 次 (≈%.3f 點)，累計流量 %.2f MB (≈%.3f 點)",
        sample_idx, len(round_rows), elapsed, state["total_api_calls"], est_call_pts, total_mb, est_data_pts,
    )
    return len(round_rows), round_calls


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TDX 公車即時動態（A1）資料收集器")
    parser.add_argument("--rounds", type=int, default=288, help="收集輪數（預設 288 = 24h）")
    parser.add_argument(
        "--round-interval",
        type=int,
        default=300,
        help="每輪起始間隔秒數（預設 300 = 5 分鐘）",
    )
    parser.add_argument(
        "--city-delay",
        type=float,
        default=13.0,
        help="同輪內各縣市間隔秒數（預設 13 秒，避開 5 次/分鐘上限）",
    )
    parser.add_argument(
        "--cities",
        type=str,
        default="",
        help="指定縣市代碼（逗號分隔，如 Hsinchu,HsinchuCounty）；留空代表全部縣市",
    )
    return parser.parse_args()


def main() -> int:
    logger = setup_logging()
    args = parse_args()

    signal.signal(signal.SIGINT, _handle_stop_signal)
    signal.signal(signal.SIGTERM, _handle_stop_signal)

    try:
        client_id, client_secret = get_credentials()
    except RuntimeError as exc:
        logger.error("%s", exc)
        return 1

    token_mgr = TDXTokenManager(client_id, client_secret, logger)
    state = load_state()

    city_map = dict(CITIES)
    if args.cities.strip():
        selected_codes = [c.strip() for c in args.cities.split(",") if c.strip()]
        invalid = [c for c in selected_codes if c not in city_map]
        if invalid:
            logger.error("不支援的縣市代碼：%s（可用：%s）", invalid, list(city_map.keys()))
            return 1
        target_cities = [(c, city_map[c]) for c in selected_codes]
    else:
        target_cities = list(CITIES)

    logger.info(
        "啟動收集：cities=%s, rounds=%d, round_interval=%ds, city_delay=%.1fs, 目前起始 sample_idx=%d",
        [c for c, _ in target_cities],
        args.rounds,
        args.round_interval,
        args.city_delay,
        int(state.get("last_sample_idx", 0)) + 1,
    )

    with requests.Session() as session:
        for r in range(args.rounds):
            if _STOP_REQUESTED:
                break
            round_t0 = time.monotonic()
            collect_one_round(session, token_mgr, state, args.city_delay, target_cities, logger)

            if r < args.rounds - 1 and not _STOP_REQUESTED:
                elapsed = time.monotonic() - round_t0
                sleep_s = max(0.0, args.round_interval - elapsed)
                logger.info("等待 %.1f 秒後進行下一輪...", sleep_s)
                deadline = time.monotonic() + sleep_s
                while time.monotonic() < deadline and not _STOP_REQUESTED:
                    time.sleep(min(1.0, deadline - time.monotonic()))

    logger.info("收集器已正常結束。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

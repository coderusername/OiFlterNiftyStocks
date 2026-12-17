"""Fetch NSE OI Spurts by Underlying data and export it to NSE-format CSV."""

from __future__ import annotations

import argparse
import csv
import gzip
import http.cookiejar
import json
import math
import sys
import time
import urllib.error
import urllib.request
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any

NSE_REFERER_URL = "https://www.nseindia.in/market-data/oi-spurts"
NSE_API_URL = "https://www.nseindia.in/api/live-analysis-oi-spurts-underlyings"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "gzip, deflate",
    "Connection": "keep-alive",
}


def _decode_response_body(raw_bytes: bytes, content_encoding: str | None) -> str:
    """Decompress HTTP response body if gzip/deflate encoded and decode as UTF-8."""
    encoding = (content_encoding or "").lower().strip()
    if encoding == "gzip":
        raw_bytes = gzip.decompress(raw_bytes)
    elif encoding == "deflate":
        try:
            raw_bytes = zlib.decompress(raw_bytes)
        except zlib.error:
            raw_bytes = zlib.decompress(raw_bytes, -zlib.MAX_WBITS)
    return raw_bytes.decode("utf-8")


def _build_nse_opener() -> urllib.request.OpenerDirector:
    """Create an HTTP opener with cookie storage and browser-like headers."""
    cookie_jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cookie_jar))
    opener.addheaders = list(DEFAULT_HEADERS.items())
    return opener


def fetch_oi_spurts_data(
    api_url: str = NSE_API_URL,
    referer_url: str = NSE_REFERER_URL,
    timeout: int = 20,
    retries: int = 3,
    retry_delay: float = 1.5,
) -> dict[str, Any]:
    """Fetch JSON payload from the NSE OI spurts underlyings endpoint."""
    last_error: Exception | None = None

    for attempt in range(1, retries + 1):
        opener = _build_nse_opener()
        try:
            # Visit the NSE page first to obtain session cookies required by the API.
            page_req = urllib.request.Request(
                referer_url,
                headers={
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                },
            )
            with opener.open(page_req, timeout=timeout) as page_resp:
                page_resp.read()

            api_req = urllib.request.Request(
                api_url,
                headers={"Referer": referer_url},
            )
            with opener.open(api_req, timeout=timeout) as api_resp:
                body = _decode_response_body(
                    api_resp.read(),
                    api_resp.headers.get("Content-Encoding"),
                )

            payload = json.loads(body)
            if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                raise ValueError("Unexpected NSE API response format: missing 'data' list.")
            return payload
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, json.JSONDecodeError) as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(retry_delay * attempt)

    raise RuntimeError(f"Failed to fetch NSE OI spurts data after {retries} attempts: {last_error}")


def _normalize_number(value: Any) -> int | float | str:
    """Keep integer formatting clean without trailing .0 when values are whole numbers."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def format_csv_filename(curr_trading_date: str | None) -> str:
    """Build NSE-style CSV filename such as Spurts-in-OI-By-Underlying-17122026.csv."""
    if curr_trading_date:
        try:
            parsed = datetime.strptime(curr_trading_date.strip(), "%d-%b-%Y")
            return f"Spurts-in-OI-By-Underlying-{parsed.strftime('%d%m%Y')}.csv"
        except ValueError:
            pass
    return f"Spurts-in-OI-By-Underlying-{datetime.now().strftime('%d%m%Y')}.csv"


def build_csv_rows(payload: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    """Convert NSE API JSON payload into CSV headers and data rows."""
    curr_date = str(payload.get("currTradingDate") or "Current").strip()
    prev_date = str(payload.get("prevTradingDate") or "Previous").strip()

    headers = [
        "Symbol",
        f"Open Interest ({curr_date})",
        f"Open Interest ({prev_date})",
        "chng in OI",
        "%chng in OI",
        "Volume",
        "Futures Value",
        "Options Value",
        "Total Value",
        "Underlying value",
    ]

    rows: list[list[Any]] = []
    for item in payload.get("data", []):
        rows.append(
            [
                str(item.get("symbol", "")),
                _normalize_number(item.get("latestOI")),
                _normalize_number(item.get("prevOI")),
                _normalize_number(item.get("changeInOI")),
                _normalize_number(item.get("avgInOI")),
                _normalize_number(item.get("volume")),
                _normalize_number(item.get("futValue")),
                _normalize_number(item.get("premValue")),
                _normalize_number(item.get("total")),
                _normalize_number(item.get("underlyingValue")),
            ]
        )
    return headers, rows


def write_oi_spurts_csv(payload: dict[str, Any], output_path: Path | None = None) -> Path:
    """Write the NSE OI spurts payload to CSV and return the saved file path."""
    default_filename = format_csv_filename(payload.get("currTradingDate"))

    if output_path is None:
        target_path = Path.cwd() / default_filename
    elif output_path.is_dir() or str(output_path).endswith(("/", "\\")):
        target_path = output_path / default_filename
    else:
        target_path = output_path

    target_path.parent.mkdir(parents=True, exist_ok=True)
    headers, rows = build_csv_rows(payload)

    with target_path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file, quoting=csv.QUOTE_NONNUMERIC, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)

    return target_path


def _parse_float(value: Any) -> float | None:
    """Safely parse a numeric value into a finite float."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        parsed = float(value)
    elif isinstance(value, str):
        cleaned = value.strip().replace(",", "")
        if not cleaned:
            return None
        try:
            parsed = float(cleaned)
        except ValueError:
            return None
    else:
        return None
    return parsed if math.isfinite(parsed) else None


def load_csv_entries(csv_path: Path) -> list[dict[str, Any]]:
    """Load underlying OI rows from an NSE-format CSV file."""
    with csv_path.open("r", encoding="utf-8", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        return [
            {
                "symbol": (row.get("Symbol") or "").strip(),
                "avgInOI": row.get("%chng in OI"),
            }
            for row in reader
        ]


def filter_oi_change_top_bottom(
    items: list[dict[str, Any]],
    count: int = 5,
) -> tuple[list[tuple[str, float]], list[tuple[str, float]]]:
    """Return top and bottom `count` (symbol, %chng in OI) pairs sorted by OI % change."""
    if count <= 0:
        return [], []

    entries: list[tuple[str, float]] = []
    for item in items:
        symbol = str(item.get("symbol") or "").strip()
        pct_change = _parse_float(item.get("avgInOI"))
        if symbol and pct_change is not None:
            entries.append((symbol, pct_change))

    if not entries:
        return [], []

    top = sorted(entries, key=lambda entry: entry[1], reverse=True)[:count]
    bottom = sorted(entries, key=lambda entry: entry[1])[:count]
    return top, bottom


def format_top_bottom_output(
    top: list[tuple[str, float]],
    bottom: list[tuple[str, float]],
    count: int,
) -> str:
    """Format top and bottom scrips by % change in OI for console output."""
    lines = [f"Top {count} by %chng in OI:"]
    if top:
        lines.extend(f"  {idx}. {symbol} ({pct:.2f}%)" for idx, (symbol, pct) in enumerate(top, 1))
    else:
        lines.append("  (none)")

    lines.append("")
    lines.append(f"Bottom {count} by %chng in OI:")
    if bottom:
        lines.extend(f"  {idx}. {symbol} ({pct:.2f}%)" for idx, (symbol, pct) in enumerate(bottom, 1))
    else:
        lines.append("  (none)")

    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments."""
    parser = argparse.ArgumentParser(
        description="Download daily NSE OI Spurts by Underlying data and export it to CSV."
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=None,
        help=(
            "Output CSV file path or directory. Defaults to "
            "'Spurts-in-OI-By-Underlying-<DDMMYYYY>.csv' in the current directory."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=20,
        help="HTTP request timeout in seconds (default: 20).",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=5,
        help="Number of top and bottom scrips to output by %%chng in OI (default: 5).",
    )
    parser.add_argument(
        "--input-csv",
        type=Path,
        default=None,
        help="Optional existing NSE-format CSV file to filter instead of fetching live data.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    args = parse_args(argv)
    if args.count <= 0:
        print("Error: --count must be a positive integer.", file=sys.stderr)
        return 1

    try:
        if args.input_csv is not None:
            items = load_csv_entries(args.input_csv)
        else:
            payload = fetch_oi_spurts_data(timeout=args.timeout)
            saved_path = write_oi_spurts_csv(payload, output_path=args.output)
            items = payload.get("data", [])
            row_count = len(items)
            timestamp = payload.get("timestamp", "unknown")
            print(f"Saved {row_count} rows (timestamp: {timestamp}) to: {saved_path}")
            print()
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    top, bottom = filter_oi_change_top_bottom(items, count=args.count)
    print(format_top_bottom_output(top, bottom, args.count))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

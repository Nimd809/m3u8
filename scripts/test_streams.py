#!/usr/bin/env python3
"""Check every stream URL in TV.m3u without downloading full streams."""
import csv
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parents[1]
PLAYLIST = ROOT / "TV.m3u"
OUT = ROOT / "reports"
OUT.mkdir(exist_ok=True)
TIMEOUT = (8, 12)
MAX_BYTES = 4096
WORKERS = 12
HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; IPTV-Stream-Checker/1.0)",
    "Range": f"bytes=0-{MAX_BYTES - 1}",
    "Accept": "*/*",
}

def parse_playlist(path):
    entries = []
    current = None
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF:"):
            current = {
                "name": line.split(",", 1)[1].strip() if "," in line else "Unknown",
                "metadata": line,
                "url": "",
            }
        elif line.startswith("#"):
            continue
        elif current is not None:
            current["url"] = line
            entries.append(current)
            current = None
    return entries

def check(entry):
    url = entry["url"]
    started = time.monotonic()
    result = {
        "name": entry["name"],
        "url": url,
        "status": "UNKNOWN",
        "http_status": "",
        "content_type": "",
        "final_url": "",
        "elapsed_seconds": "",
        "details": "",
    }
    try:
        with requests.get(
            url, headers=HEADERS, timeout=TIMEOUT, stream=True,
            allow_redirects=True
        ) as response:
            result["http_status"] = response.status_code
            result["content_type"] = response.headers.get("Content-Type", "").split(";")[0]
            result["final_url"] = response.url
            body = next(response.iter_content(chunk_size=MAX_BYTES), b"")[:MAX_BYTES]
            result["elapsed_seconds"] = round(time.monotonic() - started, 2)

            if response.status_code == 403:
                result["status"] = "BLOCKED"
                result["details"] = "HTTP 403؛ سرور درخواست تست را مسدود کرد"
                return result
            if response.status_code < 200 or response.status_code >= 300:
                result["status"] = "FAILED"
                result["details"] = f"HTTP {response.status_code}"
                return result
            if not body:
                result["status"] = "FAILED"
                result["details"] = "پاسخ خالی از سرور"
                return result

            sample = body.lstrip().lower()
            ctype = result["content_type"].lower()
            if sample.startswith((b"<!doctype html", b"<html", b"<head", b"<body")) or "text/html" in ctype:
                result["status"] = "FAILED"
                result["details"] = "به‌جای استریم، صفحه HTML دریافت شد"
                return result

            if b"#extm3u" in sample[:256] or "mpegurl" in ctype or urlparse(response.url).path.lower().endswith(".m3u8"):
                if b"#extm3u" in sample[:256]:
                    result["status"] = "WORKING"
                    result["details"] = "پلی‌لیست HLS دریافت شد"
                else:
                    result["status"] = "UNKNOWN"
                    result["details"] = "پاسخ HTTP موفق، اما محتوای HLS قابل تأیید نبود"
            elif ctype.startswith(("video/", "audio/")) or "octet-stream" in ctype:
                result["status"] = "WORKING"
                result["details"] = "دادهٔ صوتی/تصویری دریافت شد"
            else:
                result["status"] = "UNKNOWN"
                result["details"] = f"پاسخ دریافت شد؛ نوع محتوا قابل تشخیص نیست ({ctype or 'نامشخص'})"
    except requests.exceptions.Timeout:
        result["status"] = "FAILED"
        result["details"] = "Timeout"
    except requests.exceptions.SSLError as exc:
        result["status"] = "FAILED"
        result["details"] = f"خطای SSL: {str(exc)[:160]}"
    except requests.exceptions.RequestException as exc:
        result["status"] = "FAILED"
        result["details"] = str(exc)[:200]
    except Exception as exc:
        result["status"] = "FAILED"
        result["details"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    result["elapsed_seconds"] = round(time.monotonic() - started, 2)
    return result

def main():
    entries = parse_playlist(PLAYLIST)
    if not entries:
        raise SystemExit("No stream entries found in TV.m3u")

    results = [None] * len(entries)
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(check, entry): i for i, entry in enumerate(entries)}
        for future in as_completed(futures):
            results[futures[future]] = future.result()
            item = results[futures[future]]
            print(f"[{item['status']}] {item['name']} | HTTP {item['http_status']} | {item['details']}")

    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    summary = {
        "checked_at_utc": stamp,
        "total": len(results),
        "working": sum(x["status"] == "WORKING" for x in results),
        "failed": sum(x["status"] == "FAILED" for x in results),
        "unknown": sum(x["status"] == "UNKNOWN" for x in results),
        "blocked": sum(x["status"] == "BLOCKED" for x in results),
        "results": results,
    }
    (OUT / "stream-status.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    with (OUT / "stream-status.csv").open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(results[0].keys()))
        writer.writeheader()
        writer.writerows(results)

    labels = {"WORKING": "سالم", "FAILED": "خراب", "UNKNOWN": "نامشخص", "BLOCKED": "مسدود"}
    lines = [
        "# گزارش سلامت استریم‌ها",
        "",
        f"- زمان تست: {stamp}",
        f"- تعداد کل: **{len(results)}**",
        f"- سالم: **{summary['working']}**",
        f"- خراب: **{summary['failed']}**",
        f"- نامشخص: **{summary['unknown']}**",
        f"- مسدود/محدودشده: **{summary['blocked']}**",
        "",
        "| وضعیت | شبکه | HTTP | زمان (ثانیه) | توضیحات |",
        "|---|---|---:|---:|---|",
    ]
    for item in results:
        lines.append(
            f"| {labels[item['status']]} | {item['name'].replace('|', '/')} "
            f"| {item['http_status']} | {item['elapsed_seconds']} "
            f"| {item['details'].replace('|', '/')} |"
        )
    (OUT / "stream-status.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nTOTAL={summary['total']} WORKING={summary['working']} FAILED={summary['failed']} BLOCKED={summary['blocked']} UNKNOWN={summary['unknown']}")

if __name__ == "__main__":
    main()

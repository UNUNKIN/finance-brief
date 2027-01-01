import datetime as dt
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Taipei")

def main() -> None:
    now = dt.datetime.now(TZ)
    window_start = now - dt.timedelta(hours=24)

    html_path = Path("index.html")
    html = html_path.read_text(encoding="utf-8")

    stamp = f"{window_start:%Y-%m-%d %H:%M} ～ {now:%Y-%m-%d %H:%M}（Asia/Taipei）"
    html = re.sub(
        r"檢索範圍：[^<]+</div>",
        f"檢索範圍：{stamp}</div>",
        html,
        count=1,
    )

    html_path.write_text(html, encoding="utf-8")

if __name__ == "__main__":
    if not os.getenv("GEMINI_API_KEY"):
        print("Info: GEMINI_API_KEY not set; updated timestamp only.")
    main()

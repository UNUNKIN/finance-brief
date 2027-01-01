import datetime as dt
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo
import feedparser
import requests

TZ = ZoneInfo("Asia/Taipei")

RSS_FEEDS = [
    "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114",
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s=^GSPC,^IXIC,^DJI&region=US&lang=en-US",
    "https://feeds.marketwatch.com/marketwatch/topstories/",
    "https://www.cna.com.tw/rss/aie.aspx",
]

CANDIDATE_MODELS = [
    "gemini-3-5-flash",
    "gemini-2.5-flash",
    "gemini-2.0-flash",
]

INDEX_NAMES = [
    "標普 500（S&P 500）",
    "那斯達克綜合（Nasdaq）",
    "道瓊工業（Dow Jones）",
    "日經 225（Nikkei 225）",
    "台股加權指數（TAIEX）",
    "歐股主要指數",
]


def is_weekend_taipei(now: dt.datetime) -> bool:
    return now.weekday() >= 5


def fetch_news(hours: int = 24) -> list[dict]:
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
    items = []
    for url in RSS_FEEDS:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:15]:
                published = None
                if getattr(entry, "published_parsed", None):
                    published = dt.datetime(*entry.published_parsed[:6], tzinfo=dt.timezone.utc)
                if published and published < cutoff:
                    continue
                items.append({
                    "title": getattr(entry, "title", "").strip(),
                    "link": getattr(entry, "link", "").strip(),
                    "published": published.isoformat() if published else "",
                })
        except Exception as e:
            print(f"RSS error ({url}): {e}")
    return items[:40]


def fetch_market_data() -> dict:
    data: dict = {"indices": {}}

    try:
        r = requests.get("https://api.frankfurter.app/latest?from=USD&to=JPY,EUR", timeout=15)
        r.raise_for_status()
        rates = r.json().get("rates", {})
        data["USD/JPY"] = rates.get("JPY")
        data["EUR/USD"] = round(1 / rates["EUR"], 4) if rates.get("EUR") else None
    except Exception as e:
        print(f"FX error: {e}")

    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": "bitcoin", "vs_currencies": "usd", "include_24hr_change": "true"},
            timeout=15,
        )
        r.raise_for_status()
        btc = r.json().get("bitcoin", {})
        data["BTC_USD"] = btc.get("usd")
        data["BTC_24H"] = btc.get("usd_24h_change")
    except Exception as e:
        print(f"BTC error: {e}")

    # 預留指數更新槽位：若未接入即時報價或遇假日，保留最近一次收盤結果
    return data


def discover_gemini_models(api_key: str) -> list[str]:
    preferred = []
    env_model = os.getenv("GEMINI_MODEL", "").strip()
    if env_model:
        preferred.append(env_model.removeprefix("models/"))
    for m in CANDIDATE_MODELS:
        if m not in preferred:
            preferred.append(m)

    try:
        resp = requests.get(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}",
            timeout=20,
        )
        resp.raise_for_status()
        models = resp.json().get("models", [])
        available = []
        for m in models:
            name = str(m.get("name", "")).removeprefix("models/")
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" in methods and "flash" in name.lower():
                available.append(name)
        for name in available:
            if name not in preferred:
                preferred.append(name)
    except Exception as e:
        print(f"ListModels warning: {e}")

    return preferred


def summarize_news_with_gemini(news_items: list[dict], api_key: str) -> list[dict]:
    if not api_key or not news_items:
        return []

    prompt = (
        "你是專業財經編輯。請從以下過去 24 小時新聞中去重、排除純喊單/傳聞/內容農場，"
        "依權重排序（第一權重：總體經濟與央行政策、第二權重：跨市場價格與資金流向、第三權重：產業結構與龍頭基本面、第四權重：系統性風險與意外衝擊），"
        "最多挑 10 則，不足則少於 10 則不湊數。\n"
        "【語言要求】：若原始新聞標題或內容為英文，請務必將 title 與 summary 翻譯成自然、專業的繁體中文（台灣慣用財經術語，可保留必要專有名詞或公司縮寫，例如 Fed、CPI、NVDA）；"
        "weight 欄位也請用繁體中文標籤（例如「第一權重：總體經濟與央行政策」）。\n"
        "只輸出 JSON 陣列，每筆包含：weight, title, summary, source_name, url。\n"
        f"新聞資料：{json.dumps(news_items, ensure_ascii=False)}"
    )
    payload = {"contents": [{"parts": [{"text": prompt}]}]}

    for model in discover_gemini_models(api_key):
        endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{model}:generateContent?key={api_key}"
        )
        try:
            resp = requests.post(endpoint, json=payload, timeout=30)
            if resp.status_code == 404:
                print(f"Model {model} returned 404, trying next...")
                continue
            resp.raise_for_status()
            parts = resp.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts)
            match = re.search(r"\[[\s\S]*\]", text)
            if not match:
                return []
            print(f"Using Gemini model: {model}")
            return json.loads(match.group(0))
        except Exception as e:
            print(f"Gemini error on {model}: {e}")

    return []


def update_index_cards_for_holiday(html: str, now: dt.datetime, indices_data: dict) -> str:
    holiday_label = "週末休市・最近收盤" if is_weekend_taipei(now) else "休市／假日・最近收盤"

    for name in INDEX_NAMES:
        escaped_name = re.escape(name)
        card_pattern = re.compile(
            rf'(<article class="asset-card">\s*<div class="asset-name">{escaped_name}</div>)(.*?)(</article>)',
            re.DOTALL,
        )
        match = card_pattern.search(html)
        if not match:
            continue

        prefix, body, suffix = match.group(1), match.group(2), match.group(3)
        info = indices_data.get(name)

        if info and info.get("close") is not None:
            close_txt = str(info["close"])
            chg_txt = str(info.get("change", "—"))
            ref_txt = str(info.get("as_of", "最近交易日收盤"))
            note_txt = str(info.get("note", "最近一次收盤結果"))
            body = re.sub(r'(<div class="asset-ref">)[^<]*(</div>)', rf"\g<1>{ref_txt}\g<2>", body, count=1)
            body = re.sub(
                r'(<div class="asset-val)[^"]*(")[^>]*>[^<]*(</div>)',
                rf"\g<1>\g<2>>{close_txt}\g<3>",
                body,
                count=1,
            )
            body = re.sub(
                r'(<div class="asset-chg)[^"]*(")[^>]*>[^<]*(</div>)',
                rf"\g<1> muted\g<2>>{chg_txt}\g<3>",
                body,
                count=1,
            )
            body = re.sub(r'(<div class="asset-note">)[^<]*(</div>)', rf"\g<1>{note_txt}\g<2>", body, count=1)
        else:
            # 保留既有最近收盤值；若原本顯示「查無即時收盤」，改標註假日／最近收盤參考
            body = body.replace(">查無即時收盤<", f">{holiday_label}<")
            if "假日或休市期間" not in body:
                body = re.sub(
                    r'(<div class="asset-note">)([^<]*)(</div>)',
                    lambda m: (
                        f"{m.group(1)}{m.group(2)}（{holiday_label}，顯示最近一次收盤結果）{m.group(3)}"
                        if "最近" not in m.group(2)
                        else m.group(0)
                    ),
                    body,
                    count=1,
                )

        html = html[: match.start()] + prefix + body + suffix + html[match.end() :]

    return html


def update_timestamp_and_cards(html: str, now: dt.datetime, market: dict) -> str:
    window_start = now - dt.timedelta(hours=24)
    stamp = f"{window_start:%Y-%m-%d %H:%M} ～ {now:%Y-%m-%d %H:%M}（Asia/Taipei）"
    html = re.sub(r"檢索範圍：[^<]+</div>", f"檢索範圍：{stamp}</div>", html, count=1)

    html = update_index_cards_for_holiday(html, now, market.get("indices", {}))

    if market.get("BTC_USD") is not None:
        btc_val = f"${market['BTC_USD']:,.2f}"
        html = re.sub(
            r'(<div class="asset-name">比特幣（BTC / USD）</div>[\s\S]*?<div class="asset-val">)[^<]+(</div>)',
            rf"\g<1>{btc_val}\g<2>",
            html,
            count=1,
        )
    if market.get("BTC_24H") is not None:
        chg = market["BTC_24H"]
        chg_txt = f"{chg:+.2f}%（24h）"
        html = re.sub(
            r'(<div class="asset-name">比特幣（BTC / USD）</div>[\s\S]*?<div class="asset-chg [^"]+">)[^<]+(</div>)',
            rf"\g<1>{chg_txt}\g<2>",
            html,
            count=1,
        )
    return html


def render_news_html(news_list: list[dict]) -> str:
    if not news_list:
        return ""
    blocks = []
    for i, n in enumerate(news_list[:10], start=1):
        title = str(n.get("title", "")).replace("<", "&lt;")
        summary = str(n.get("summary", "")).replace("<", "&lt;")
        weight = str(n.get("weight", "重點")).replace("<", "&lt;")
        url = str(n.get("url", "#")).replace('"', "&quot;")
        source = str(n.get("source_name", "來源連結")).replace("<", "&lt;")
        blocks.append(f"""        <article class="news-item">
          <span class="badge">{weight}</span>
          <div class="news-title">{i}. {title}</div>
          <p class="muted" style="margin:0 0 8px;">{summary}</p>
          <div class="news-links">
            <a href="{url}" target="_blank" rel="noopener noreferrer">{source}</a>
          </div>
        </article>""")
    return "\n".join(blocks)


def main() -> None:
    now = dt.datetime.now(TZ)
    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    market = fetch_market_data()
    raw_news = fetch_news(hours=24)

    curated_news = []
    if api_key and raw_news:
        try:
            curated_news = summarize_news_with_gemini(raw_news, api_key)
        except Exception as e:
            print(f"Summarize fallback: {e}")
    elif not api_key:
        print("Info: GEMINI_API_KEY not set; skipping AI news curation.")

    html_path = Path("index.html")
    html = html_path.read_text(encoding="utf-8")
    html = update_timestamp_and_cards(html, now, market)

    if curated_news:
        new_list_html = render_news_html(curated_news)
        html = re.sub(
            r'(<div class="news-list">)[\s\S]*?(</div>\s*</section>)',
            rf"\g<1>\n{new_list_html}\n      \g<2>",
            html,
            count=1,
        )

    html_path.write_text(html, encoding="utf-8")


if __name__ == "__main__":
    main()

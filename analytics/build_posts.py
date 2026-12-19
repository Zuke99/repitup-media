"""One row per post we published, all platforms -> analytics/posts.csv (Google Sheet: =IMPORTDATA(...)).

Sources (all in this repo):
- analytics/tiktok.csv   TikTok stats (written by the daily run's Apify pull)
- meta/queue.json        what was published to Instagram / Facebook, with links and tags
- meta/metrics.json      IG + FB stats (pulled every 6h by meta/publish.py)
YouTube: added when that format starts.
Runs in the meta-publish GitHub Action, so the sheet stays fresh without any session.
"""
import csv, json, os
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ET = ZoneInfo("America/New_York")
COLS = ["posted_et", "platform", "account", "format", "sub_format", "hook_variant", "cta_style", "our_id", "url",
        "views", "reach", "likes", "comments", "shares", "saves", "engagement_%", "views_24h", "views_72h", "views_7d",
        "updated_utc", "caption"]

def load(p, d):
    p = os.path.join(ROOT, p)
    return json.load(open(p)) if os.path.exists(p) else d

def num(v):
    try: return int(float(v))
    except (TypeError, ValueError): return ""

def eng(r):
    v = r["views"] or r["reach"]
    if not v: return ""
    return round(100 * sum(r[k] or 0 for k in ("likes", "comments", "shares", "saves")) / v, 2)

def et(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(ET).strftime("%Y-%m-%d %H:%M")

def main():
    rows = []
    tt = os.path.join(ROOT, "analytics/tiktok.csv")
    if os.path.exists(tt):
        for r in csv.DictReader(open(tt)):
            rows.append({"posted_et": r["posted_at_et"], "platform": "tiktok", "account": r["account"], "format": r.get("format") or "slideshow",
                         "sub_format": r["sub_format"], "hook_variant": r["hook_variant"], "cta_style": r.get("cta_style", ""), "our_id": r["our_id"],
                         "url": r["url"], "views": num(r["views"]), "reach": "", "likes": num(r["likes"]), "comments": num(r["comments"]),
                         "shares": num(r["shares"]), "saves": num(r["saves"]), "views_24h": num(r["views_24h"]), "views_72h": num(r["views_72h"]),
                         "views_7d": num(r["views_7d"]), "updated_utc": r["scraped_at_utc"], "caption": r["caption"]})
    metrics = load("meta/metrics.json", {})
    for q in load("meta/queue.json", []):
        m = metrics.get(q["id"], {})
        tags = q.get("tags", {})
        for plat in q.get("platforms", []):
            st = q.get("status", {}).get(plat, {})
            if "id" not in st: continue
            s = m if plat == "instagram" else m.get("fb", {})
            rows.append({"posted_et": et(st["at"]), "platform": plat,
                         "account": (q.get("ig_handle") if plat == "instagram" else q.get("fb_page")) or q["account"],
                         "format": q.get("format", "slideshow"), "sub_format": tags.get("sub_format", ""), "hook_variant": tags.get("hook_variant", ""),
                         "cta_style": tags.get("cta_style", ""), "our_id": q["post"], "url": st.get("permalink", ""),
                         "views": num(s.get("views")), "reach": num(s.get("reach")), "likes": num(s.get("likes")), "comments": num(s.get("comments")),
                         "shares": num(s.get("shares")), "saves": num(s.get("saved")), "views_24h": "", "views_72h": "", "views_7d": "",
                         "updated_utc": m.get("pulled_at", ""), "caption": q.get("caption", "")})
    for r in rows: r["engagement_%"] = eng(r)
    rows.sort(key=lambda r: r["posted_et"], reverse=True)
    out = os.path.join(ROOT, "analytics/posts.csv")
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, COLS); w.writeheader(); w.writerows(rows)
    print(f"posts.csv: {len(rows)} rows")

if __name__ == "__main__":
    main()

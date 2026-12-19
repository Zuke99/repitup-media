"""Publish due posts from meta/queue.json to Instagram (carousel) and the Facebook Page (multi-photo post).

Runs in GitHub Actions (.github/workflows/meta-publish.yml). Each queue entry names its account's GitHub secret
(`token_secret`): a never-expiring system-user token from the business portfolio (swapped for its Page token
 at run time), or a long-lived Page token. The Page must be linked to that Instagram professional account.
The workflow passes each account's secret as an env var of the same name. Free: official Meta Graph API.
- A Meta "action blocked"/spam error pauses that account for 72h (meta/health.json); the daily run tells the user.
- Every 6h it pulls IG insights (reach, views, likes, comments, saves, shares) of the last 14 days' posts into
  meta/metrics.json: the warm-up ramp uses reach to decide when an account may post more.
- A post is due when its time has passed. Posts more than LATE_HOURS late are skipped, not dumped all at once.
- At most MAX_PER_RUN posts per run. Status (ids, permalinks, errors) is written back into queue.json.
- DRY_RUN=1 prints what would happen without calling Meta.
"""
import json, os, sys, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

GRAPH = os.environ.get("GRAPH_URL", "https://graph.facebook.com")
SECRETS = {**json.loads(os.environ.get("META_SECRETS") or "{}"), **{k: v for k, v in os.environ.items() if k.startswith("META_TOKEN_") and v}}
TOKEN = ""  # set per account before each call
HERE = os.path.dirname(os.path.abspath(__file__))
HEALTH, METRICS = os.path.join(HERE, "health.json"), os.path.join(HERE, "metrics.json")
BLOCK_WORDS = ("block", "spam", "restricted", "temporarily", "suspicious", "limit how often")
DRY = os.environ.get("DRY_RUN") == "1"
QUEUE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "queue.json")
LATE_HOURS, MAX_PER_RUN = 6, 1

def api(method, path, **params):
    params["access_token"] = TOKEN
    data = urllib.parse.urlencode(params).encode()
    url = f"{GRAPH}/{path}"
    req = urllib.request.Request(url + ("?" + data.decode() if method == "GET" else ""), None if method == "GET" else data, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=120))
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        try: msg = json.loads(body)["error"]["message"]
        except Exception: msg = body[:300]
        raise RuntimeError(f"{method} {path}: {e.code} {msg}") from None

def wait_ready(container, tries=30):
    for _ in range(tries):
        st = api("GET", container, fields="status_code").get("status_code")
        if st == "FINISHED": return
        if st in ("ERROR", "EXPIRED"): raise RuntimeError(f"container {container} {st}")
        time.sleep(5)
    raise RuntimeError(f"container {container} not ready")

def publish_ig(ig_id, post):
    imgs = post["images"]
    if len(imgs) == 1:
        c = api("POST", f"{ig_id}/media", image_url=imgs[0], caption=post["caption"])["id"]
    else:
        kids = []
        for u in imgs:
            k = api("POST", f"{ig_id}/media", image_url=u, is_carousel_item="true")["id"]; wait_ready(k); kids.append(k)
        c = api("POST", f"{ig_id}/media", media_type="CAROUSEL", children=",".join(kids), caption=post["caption"])["id"]
    wait_ready(c)
    mid = api("POST", f"{ig_id}/media_publish", creation_id=c)["id"]
    return {"id": mid, "permalink": api("GET", mid, fields="permalink").get("permalink", "")}

def publish_fb(page_id, post):
    ids = [api("POST", f"{page_id}/photos", url=u, published="false")["id"] for u in post["images"]]
    params = {"message": post["caption"]}
    for i, x in enumerate(ids): params[f"attached_media[{i}]"] = json.dumps({"media_fbid": x})
    pid = api("POST", f"{page_id}/feed", **params)["id"]
    return {"id": pid, "permalink": api("GET", pid, fields="permalink_url").get("permalink_url", "")}

def load(p, d): return json.load(open(p)) if os.path.exists(p) else d

_PAGE_TOKENS = {}

def set_token(name, page_id=""):
    """Use the account's secret. It may be a Page token, or a never-expiring system-user token from the business
    portfolio: then swap it for the token of its Page (the one linked to Instagram, or `page_id` if given)."""
    global TOKEN
    TOKEN = SECRETS.get(name, "")
    if not TOKEN or DRY: return bool(TOKEN)
    key = (name, page_id)
    if key not in _PAGE_TOKENS:
        _PAGE_TOKENS[key] = TOKEN
        try:
            pages = api("GET", "me/accounts", fields="id,name,access_token,instagram_business_account").get("data", [])
            pick = [p for p in pages if p["id"] == page_id] or [p for p in pages if p.get("instagram_business_account")] or pages
            if pick and pick[0].get("access_token"): _PAGE_TOKENS[key] = pick[0]["access_token"]
        except RuntimeError: pass  # already a Page token: me/accounts does not apply
    TOKEN = _PAGE_TOKENS[key]
    return True

def check_tokens():
    """CHECK_TOKENS=1: print what each META_TOKEN_* secret can reach (names and ids only, never tokens)."""
    for name in sorted(SECRETS):
        try:
            set_token(name); me = api("GET", "me", fields="id,name,instagram_business_account{id,username}")
            print(f"{name}: page '{me.get('name')}' ({me.get('id')}), instagram:", me.get("instagram_business_account") or "NOT LINKED")
        except Exception as e: print(f"{name}: ERROR {str(e)[:200]}")

def pull_metrics(queue, now):
    """Every 6h: per-post stats for the last 14 days. IG -> metrics[id] (reach used by the warm-up ramp); FB -> metrics[id]["fb"]."""
    metrics = load(METRICS, {})
    if metrics.get("_last_pull") and now - datetime.fromisoformat(metrics["_last_pull"]) < timedelta(hours=6): return
    for q in queue:
        ig, fb = q["status"].get("instagram", {}), q["status"].get("facebook", {})
        first = ig.get("at") or fb.get("at")
        if not ("id" in ig or "id" in fb) or now - datetime.fromisoformat(first) > timedelta(days=14): continue
        if not set_token(q["token_secret"], q.get("page_id", "")): continue
        row = metrics.get(q["id"], {})
        row.update({"account": q["account"], "post": q["post"], "posted_at": first, "permalink": ig.get("permalink", ""), "pulled_at": now.isoformat(timespec="seconds")})
        row.pop("errors", None)
        if "id" in ig:
            for m in ("reach", "views", "likes", "comments", "saved", "shares"):
                try: row[m] = api("GET", f"{ig['id']}/insights", metric=m)["data"][0]["values"][0]["value"]
                except Exception as e: row.setdefault("errors", []).append(f"ig {m}: {str(e)[:120]}")
        if "id" in fb:
            f = {"posted_at": fb["at"], "permalink": fb.get("permalink", "")}
            try:
                d = api("GET", fb["id"], fields="reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0),shares")
                f.update(likes=d.get("reactions", {}).get("summary", {}).get("total_count"),
                         comments=d.get("comments", {}).get("summary", {}).get("total_count"), shares=d.get("shares", {}).get("count", 0))
            except Exception as e: row.setdefault("errors", []).append(f"fb fields: {str(e)[:120]}")
            for m, key in (("post_media_view", "views"), ("post_impressions_unique", "reach")):
                try: f[key] = api("GET", f"{fb['id']}/insights", metric=m)["data"][0]["values"][0]["value"]
                except Exception as e: row.setdefault("errors", []).append(f"fb {m}: {str(e)[:120]}")
            row["fb"] = f
        metrics[q["id"]] = row
    metrics["_last_pull"] = now.isoformat(timespec="seconds")
    json.dump(metrics, open(METRICS, "w"), indent=1)

def main():
    if os.environ.get("CHECK_TOKENS") == "1": return check_tokens()
    queue = load(QUEUE, []); health = load(HEALTH, {})
    now = datetime.now(timezone.utc)
    if not DRY: pull_metrics(queue, now)
    due = [q for q in queue if datetime.fromisoformat(q["when"]) <= now and any(p not in q["status"] for p in q["platforms"])]
    done, pages = 0, {}
    for q in due:
        acc, late = q.get("account", "?"), now - datetime.fromisoformat(q["when"])
        stamp = now.isoformat(timespec="seconds")
        paused = health.get(acc, {}).get("paused_until")
        if paused and stamp < paused: print(f"{q['id']}: account {acc} paused until {paused}"); continue
        if not DRY and not set_token(q.get("token_secret", ""), q.get("page_id", "")):
            print(f"{q['id']}: GitHub secret {q.get('token_secret')} is not set yet. Nothing published."); continue
        for plat in q["platforms"]:
            if plat in q["status"]: continue
            if late > timedelta(hours=LATE_HOURS):
                q["status"][plat] = {"skipped": f"{late} late", "at": stamp}; continue
            if done >= MAX_PER_RUN: break
            try:
                if DRY: res = {"dry_run": True}
                else:
                    if acc not in pages: pages[acc] = api("GET", "me", fields="id,name,instagram_business_account")
                    page = pages[acc]; ig_id = (page.get("instagram_business_account") or {}).get("id")
                    if plat == "instagram":
                        if not ig_id: raise RuntimeError("the Page has no linked Instagram professional account")
                        res = publish_ig(ig_id, q)
                    else: res = publish_fb(page["id"], q)
                q["status"][plat] = dict(res, at=stamp); print("published", plat, q["id"], res.get("permalink", ""))
            except Exception as e:
                msg = str(e); errs = q.setdefault("errors", []); errs.append({"platform": plat, "at": stamp, "error": msg[:400]})
                print("FAILED", plat, q["id"], msg)
                if any(w in msg.lower() for w in BLOCK_WORDS):
                    health[acc] = {"paused_until": (now + timedelta(hours=72)).isoformat(timespec="seconds"), "reason": msg[:200], "at": stamp}
                    print(f"account {acc} paused 72h: Meta block/spam signal"); break
                if len([x for x in errs if x["platform"] == plat]) >= 3:
                    q["status"][plat] = {"failed": msg[:200], "at": stamp}
        if any("id" in q["status"].get(p, {}) for p in q["platforms"]): done += 1
    if not due: print("nothing due")
    if not DRY:
        json.dump(queue, open(QUEUE, "w"), indent=1, ensure_ascii=False)
        json.dump(health, open(HEALTH, "w"), indent=1)

if __name__ == "__main__":
    main()

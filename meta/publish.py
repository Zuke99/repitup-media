"""Publish due posts from meta/queue.json to Instagram (carousel) and the Facebook Page (multi-photo post).

Runs in GitHub Actions (.github/workflows/meta-publish.yml). Needs one secret: META_PAGE_TOKEN, a long-lived Facebook
Page access token whose Page is linked to the Instagram professional account. Free: official Meta Graph API.
- A post is due when its time has passed. Posts more than LATE_HOURS late are skipped, not dumped all at once.
- At most MAX_PER_RUN posts per run. Status (ids, permalinks, errors) is written back into queue.json.
- DRY_RUN=1 prints what would happen without calling Meta.
"""
import json, os, sys, time, urllib.parse, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

GRAPH = os.environ.get("GRAPH_URL", "https://graph.facebook.com")
TOKEN = os.environ.get("META_PAGE_TOKEN", "")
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

def main():
    queue = json.load(open(QUEUE)) if os.path.exists(QUEUE) else []
    now = datetime.now(timezone.utc)
    due = [q for q in queue if datetime.fromisoformat(q["when"]) <= now
           and any(p not in q["status"] for p in q["platforms"])]
    if not due: print("nothing due"); return
    if not TOKEN and not DRY:  # soft exit: no red failed runs (and no failure emails) before the token is set up
        print(f"{len(due)} post(s) due, but META_PAGE_TOKEN is not set yet (repo Settings -> Secrets -> Actions). Nothing published."); return
    page = {"id": "PAGE", "instagram_business_account": {"id": "IG"}} if DRY else api("GET", "me", fields="id,name,instagram_business_account")
    ig_id = (page.get("instagram_business_account") or {}).get("id")
    done = 0
    for q in due:
        late = now - datetime.fromisoformat(q["when"])
        for plat in q["platforms"]:
            if plat in q["status"]: continue
            stamp = now.isoformat(timespec="seconds")
            if late > timedelta(hours=LATE_HOURS):
                q["status"][plat] = {"skipped": f"{late} late", "at": stamp}; continue
            if done >= MAX_PER_RUN: break
            try:
                if DRY: res = {"dry_run": True}
                elif plat == "instagram":
                    if not ig_id: raise RuntimeError("the Page has no linked Instagram professional account")
                    res = publish_ig(ig_id, q)
                else: res = publish_fb(page["id"], q)
                q["status"][plat] = dict(res, at=stamp); print("published", plat, q["id"], res.get("permalink", ""))
            except Exception as e:
                errs = q.setdefault("errors", []); errs.append({"platform": plat, "at": stamp, "error": str(e)[:400]})
                print("FAILED", plat, q["id"], e)
                if len([x for x in errs if x["platform"] == plat]) >= 3:
                    q["status"][plat] = {"failed": str(e)[:200], "at": stamp}
        if any(p in q["status"] and "id" in q["status"][p] for p in q["platforms"]): done += 1
    if not DRY: json.dump(queue, open(QUEUE, "w"), indent=1, ensure_ascii=False)

if __name__ == "__main__":
    main()

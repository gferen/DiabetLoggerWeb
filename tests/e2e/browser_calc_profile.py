"""Profile calculator in the browser (meal.html): breakdown, grams, below-target, 0 U save path.
TEST INSTANCE ONLY, with DIABET_CALC_FROM_PROFILE=1. Creates two synthetic profiles and deletes them.
usage: browser_calc_profile.py http://HOST:8766 ENV_FILE"""
import json, sys, urllib.request
from playwright.sync_api import sync_playwright
BASE, ENVF = sys.argv[1], sys.argv[2]
assert BASE.endswith(":8766")
env = dict(l.strip().split("=", 1) for l in open(ENVF) if "=" in l)
def api(path, tok, method="GET", body=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body else None,
                               headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=30) as x: t = x.read().decode(); return json.loads(t) if t else None
ok = fail = 0
def check(n, c, info=""):
    global ok, fail
    ok += bool(c); fail += (not c); print(("✓ " if c else "✗ ") + n, "" if c else info)
with sync_playwright() as pw:
    br = pw.chromium.launch()
    for lang in ("bg", "en", "de"):
        ctx = br.new_context(); ctx.add_init_script(f"localStorage.setItem('diabet_lang','{lang}')")
        pg = ctx.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.goto(BASE + "/", wait_until="networkidle")
        pg.fill("#login-user", env["DIABET_USERNAME"]); pg.fill("#login-pass", env["DIABET_PASSWORD"])
        pg.click("button[onclick='doLogin()']"); pg.wait_for_timeout(1200)
        tok = pg.evaluate("localStorage.getItem('diabet_token')")
        if lang == "bg":
            pid = api("/api/profiles", tok, "POST", {"name": "QA Pattern A v3 copy", "active_from": "2020-01-02", "basal": [0.5]*24,
                "cr": [{"from": "00:00", "value": 12}], "isf": [{"from": "00:00", "value": 4}, {"from": "08:00", "value": 3},
                {"from": "11:00", "value": 3.5}, {"from": "21:00", "value": 3.5}], "notes": ""})["id"]
            act = api("/api/profiles/active", tok)["active"]["name"]
        pg.goto(BASE + "/static/meal.html", wait_until="networkidle"); pg.wait_for_timeout(600)
        pg.fill("#m-bg", "13"); pg.fill("#m-xe", "3"); pg.dispatch_event("#m-xe", "input"); pg.wait_for_timeout(1200)
        txt = pg.inner_text("#calc-result")
        d = pg.evaluate("calcData")
        check(f"[{lang}] профил в разбивката (CR 12, цел 7, IOB)", d["source"]["kind"] == "profile" and "CR 12" in txt and "13 − 7" in txt and "−0" in txt, txt)
        check(f"[{lang}] без незаменени {{...}}", "{" not in txt and "undefined" not in txt, txt)
        pg.fill("#m-carbs", "30"); pg.dispatch_event("#m-carbs", "input"); pg.wait_for_timeout(1200)
        d2 = pg.evaluate("calcData"); txt2 = pg.inner_text("#calc-result")
        check(f"[{lang}] грамове преизчисляват (30 g → 2.5 U храна)", d2["meal_units"] == 2.5 and "30 g" in txt2, txt2)
        check(f"[{lang}] доза = храна + корекция", abs(d2["recommended_units"] - (2.5 + d2["correction_units"])) < 0.051, d2)
        pg.fill("#m-xe", "0"); pg.dispatch_event("#m-xe", "input"); pg.wait_for_timeout(1000)
        d3 = pg.evaluate("calcData"); check(f"[{lang}] 0 XE → грамовете не се пращат", d3["meal_units"] == 0, d3)
        pg.fill("#m-bg", "5"); pg.fill("#m-xe", "2"); pg.fill("#m-carbs", ""); pg.dispatch_event("#m-xe", "input"); pg.wait_for_timeout(1000)
        d4 = pg.evaluate("calcData"); check(f"[{lang}] под целта: отрицателна корекция, доза < 2", d4["correction_units"] < 0 and d4["recommended_units"] < 2, d4)
        check(f"[{lang}] без JS грешки", not errs, errs)
        if lang == "bg": print("   пример:", txt)
        ctx.close()
    # 0 U proposed with XE > 0 (synthetic profile active today, ISF 1): Save without override → BG + meal, no bolus
    from datetime import date, datetime, timedelta, timezone
    ctx = br.new_context(); ctx.add_init_script("localStorage.setItem('diabet_lang','bg')"); pg = ctx.new_page()
    pg.goto(BASE + "/", wait_until="networkidle")
    pg.fill("#login-user", env["DIABET_USERNAME"]); pg.fill("#login-pass", env["DIABET_PASSWORD"])
    pg.click("button[onclick='doLogin()']"); pg.wait_for_timeout(1200)
    tok = pg.evaluate("localStorage.getItem('diabet_token')")
    pid2 = api("/api/profiles", tok, "POST", {"name": "QA zero-dose", "active_from": date.today().isoformat(), "basal": [0.5]*24,
               "cr": [{"from": "00:00", "value": 12}], "isf": [{"from": "00:00", "value": 1}], "notes": ""})["id"]
    since = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%S")
    before = {r["id"] for r in api(f"/api/entries?from={since}", tok)}
    pg.goto(BASE + "/static/meal.html", wait_until="networkidle"); pg.wait_for_timeout(600)
    pg.fill("#m-bg", "5"); pg.fill("#m-xe", "1"); pg.fill("#m-food", "e2e-zero-dose"); pg.dispatch_event("#m-xe", "input"); pg.wait_for_timeout(1200)
    d5 = pg.evaluate("calcData"); label = pg.inner_text("#m-save-btn")
    check("ISF 1, КЗ 5, 1 XE → предложено 0 U (активен: профилът от днес)", d5["recommended_units"] == 0 and d5["source"]["name"] == "QA zero-dose", d5)
    check("бутонът казва „без инсулин“", "без инсулин" in label, label)
    pg.click("#m-save-btn"); pg.wait_for_timeout(1800)
    new = [r for r in api(f"/api/entries?from={since}", tok) if r["id"] not in before]
    types = sorted(r["type"] for r in new)
    check("запис: само КЗ + хранене, без ред за бърз инсулин, без грешка", types == ["bg", "meal"], new)
    for r in new: api(f"/api/entries/{r['id']}", tok, "DELETE")
    api(f"/api/profiles/{pid2}", tok, "DELETE"); ctx.close()
    api(f"/api/profiles/{pid}", tok, "DELETE")
    left = [p for p in api("/api/profiles", tok) if p["name"].startswith("QA ")]
    left += [r for r in api(f"/api/entries?from={since}", tok) if "e2e-zero-dose" in (r["notes"] or "")]
    check("тестовият профил е изтрит", not left, left)
    print("   активен профил при теста:", act)
    br.close()
print(f"\nBROWSER CALC PROFILE: {ok} passed, {fail} failed")
sys.exit(1 if fail else 0)

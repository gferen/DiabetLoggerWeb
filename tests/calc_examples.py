"""Example doses for owner review: runs the real calc_dose against a given profile at fixed
local times, flag OFF (today) vs flag ON (profile). Isolated temp DB, writes nothing real.
usage (inside the app image): PROFILE_JSON='{...}' python calc_examples.py"""
import json, os, sys, tempfile
from datetime import datetime as _dt, timedelta, timezone
tmp = tempfile.mkdtemp(); os.environ["DIABET_DB"] = f"{tmp}/x.db"; os.environ["DIABET_SECRET_FILE"] = f"{tmp}/s"
os.environ.pop("DIABET_API_KEY", None); os.environ.pop("DIABET_USERNAME", None); os.environ.pop("DIABET_PASSWORD", None)
sys.path.insert(0, "/app")
import app
prof = json.loads(os.environ["PROFILE_JSON"])
with app.db() as c:
    c.execute("INSERT INTO basal_profiles (name, active_from, basal, isf, cr) VALUES (?,?,?,?,?)",
              (prof["name"], "2020-01-01", json.dumps([0.5] * 24), json.dumps(prof["isf"]), json.dumps(prof["cr"])))
tz = app.get_local_tz()
class FixedDT(_dt):
    at = None
    @classmethod
    def now(cls, tz_=None): return cls.at.astimezone(tz_) if tz_ else cls.at
def at(hhmm): return _dt.fromisoformat(f"2026-11-29T{hhmm}:00").replace(tzinfo=tz).astimezone(timezone.utc)
def fast(units, hhmm, minutes_before):
    with app.db() as c:
        c.execute("DELETE FROM entries")
        if units: c.execute("INSERT INTO entries (type, value, time) VALUES ('fast', ?, ?)",
                            (units, (at(hhmm) - timedelta(minutes=minutes_before)).isoformat()))
def run(bg, xe, hhmm, on, carbs_g=None):
    FixedDT.at = at(hhmm); app.datetime = FixedDT; app.CALC_FROM_PROFILE = on
    return app.calc_dose(app.DoseCalcPayload(bg=bg, xe=xe, carbs_g=carbs_g))
s = app.get_settings()
print(f"Профил: {prof['name']} · CR {prof['cr']} · ISF {prof['isf']} · цел за корекция {s['correction_target_bg']} · "
      f"1 XE = {s['xe_grams_carbs']} g · DIA {s['iob_dia_hours']} ч\n")
def row(label, bg, xe, hhmm, carbs_g=None):
    old = run(bg, xe, hhmm, False); new = run(bg, xe, hhmm, True, carbs_g)
    print(f"| {label} | {hhmm} | {bg} | {xe if carbs_g is None else f'{carbs_g} g'} | {old['recommended_units']} U | "
          f"{new['meal_units']} | {new['correction_raw_units']} | {new['iob_units']} | **{new['recommended_units']} U** |")
print("| Случай | Час | КЗ | Храна | Сега | Храна U | Корекция U | IOB U | От профила |\n|---|---|---|---|---|---|---|---|---|")
fast(0, "13:00", 0)
for xe in (1, 2, 3): row("храна", 7.0, xe, "13:00")
for bg in (10.0, 13.0, 16.0):
    for h in ("07:00", "09:00", "13:00"): row("корекция", bg, 0, h)
row("храна + корекция", 10.0, 3, "13:00")
row("под целта", 5.0, 2, "13:00"); row("под целта", 6.0, 2, "09:00"); row("под целта, без храна", 5.0, 0, "13:00")
row("грамове", 7.0, 3, "13:00", 36); row("грамове ≠ XE", 7.0, 3, "13:00", 30)
for (u, mins, bg, xe, h, lab) in ((1.0, 0, 13.0, 0, "13:00", "IOB 1.0 U (току-що)"),
                                  (1.0, 0, 13.0, 0, "09:00", "IOB 1.0 U (току-що)"),
                                  (2.0, 60, 13.0, 0, "13:00", "2 U преди 1 ч"),
                                  (2.0, 0, 10.0, 0, "13:00", "IOB 2 U > корекция"),
                                  (2.0, 0, 10.0, 2, "13:00", "IOB 2 U > корекция, 2 XE"),
                                  (2.0, 0, 5.0, 2, "13:00", "IOB 2 U, под целта")):
    fast(u, h, mins); row(lab, bg, xe, h)
fast(0, "13:00", 0)
print("\nIOB крива (дял от болуса, DIA 3.5 ч):", ", ".join(
    f"{m//60} ч {m%60:02d} мин → {app._iob_fraction(m, 210, s['iob_peak_minutes']):.2f}" for m in (30, 60, 90, 120, 150, 180)))

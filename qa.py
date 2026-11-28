"""
Пълен QA на Diabet Logger v3.
Проверява: калкулации, edge cases, auth варианти, миграция, data integrity.
"""
import os
import sys
import json
import sqlite3
import tempfile
import shutil
from datetime import datetime, timedelta, timezone

# Изолирана тестова среда
TEST_DIR = tempfile.mkdtemp(prefix="diabet_qa_")
os.environ['DIABET_DB'] = f'{TEST_DIR}/test.db'
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt_secret'

# app.py е до този файл — без hardcoded път, работи и локално, и в контейнера
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# ========== ТЕСТОВА ИНФРАСТРУКТУРА ==========
PASSED = 0
FAILED = 0
FAILURES = []

def check(name, cond, detail=""):
    global PASSED, FAILED
    if cond:
        PASSED += 1
        print(f"  ✓ {name}")
    else:
        FAILED += 1
        FAILURES.append(f"{name}: {detail}")
        print(f"  ✗ {name}  →  {detail}")

def section(title):
    print(f"\n{'='*60}\n{title}\n{'='*60}")


# ========== 1. КАЛКУЛАЦИИ ==========
section("1. КАЛКУЛАЦИИ (unit tests, независими от API)")

# 1.1 GMI формула
# GMI(%) = 3.31 + 0.02392 × mean_mg_dL
# mg/dL = mmol/L × 18.018
# Reference: Bergenstal et al. 2018, "Glucose Management Indicator (GMI)"
def calc_gmi(mean_mmol):
    return 3.31 + 0.02392 * (mean_mmol * 18.018)

# Известни двойки от Bergenstal 2018 Table 1:
# mean glucose 154 mg/dL → GMI 7.0% (approximately)
# 154 mg/dL = 8.55 mmol/L
gmi_test = calc_gmi(8.55)
check("GMI @ 8.55 mmol/L ≈ 7.0%", abs(gmi_test - 7.0) < 0.1, f"got {gmi_test:.2f}")

# mean 183 mg/dL = 10.16 mmol/L → GMI ~7.7%
gmi_test = calc_gmi(10.16)
check("GMI @ 10.16 mmol/L ≈ 7.7%", abs(gmi_test - 7.69) < 0.05, f"got {gmi_test:.2f}")

# mean 126 mg/dL = 6.99 mmol/L → GMI ~6.3%
gmi_test = calc_gmi(6.99)
check("GMI @ 6.99 mmol/L ≈ 6.3%", abs(gmi_test - 6.32) < 0.05, f"got {gmi_test:.2f}")

# Ниска граница: mean 5.0 mmol/L → GMI ~5.5%
gmi_test = calc_gmi(5.0)
check("GMI @ 5.0 mmol/L ≈ 5.46%", abs(gmi_test - 5.46) < 0.05, f"got {gmi_test:.2f}")


# 1.2 TIR bands boundaries
# Battelino et al. 2019: <3.0 / 3.0-3.8 / 3.9-10.0 / 10.1-13.9 / >13.9 mmol/L
# Провери гранични стойности
def classify_bg(v):
    if v < 3.0: return "very_low"
    if v < 3.9: return "low"
    if v <= 10.0: return "in_range"
    if v <= 13.9: return "high"
    return "very_high"

check("2.9 → very_low", classify_bg(2.9) == "very_low")
check("3.0 → low (граница)", classify_bg(3.0) == "low")
check("3.8 → low", classify_bg(3.8) == "low")
check("3.89 → low", classify_bg(3.89) == "low")
check("3.9 → in_range (граница)", classify_bg(3.9) == "in_range")
check("10.0 → in_range (граница)", classify_bg(10.0) == "in_range")
check("10.1 → high", classify_bg(10.1) == "high")
check("13.9 → high (граница)", classify_bg(13.9) == "high")
check("14.0 → very_high", classify_bg(14.0) == "very_high")
check("25.0 → very_high", classify_bg(25.0) == "very_high")


# 1.3 SD и CV изчисления (population SD, N в знаменателя, не N-1)
def calc_stats(values):
    n = len(values)
    if n == 0:
        return None, None, None
    mean = sum(values) / n
    var = sum((x - mean) ** 2 for x in values) / n
    sd = var ** 0.5
    cv = (sd / mean) * 100 if mean else 0
    return mean, sd, cv

# Известни: [4, 8, 6, 5, 3, 7] → mean=5.5, SD(pop)=1.708, CV=31.1%
mean, sd, cv = calc_stats([4, 8, 6, 5, 3, 7])
check("mean([4,8,6,5,3,7]) = 5.5", abs(mean - 5.5) < 0.001, f"got {mean}")
check("SD(pop) ≈ 1.708", abs(sd - 1.7078) < 0.01, f"got {sd:.4f}")
check("CV ≈ 31.05%", abs(cv - 31.05) < 0.1, f"got {cv:.2f}")

# Един елемент → SD=0
mean, sd, cv = calc_stats([7.0])
check("Single value SD = 0", sd == 0)
check("Single value CV = 0", cv == 0)


# ========== 2. API END-TO-END ==========
section("2. API END-TO-END (изолирана DB)")

# Fresh env
os.environ['DIABET_USERNAME'] = 'test'
os.environ['DIABET_PASSWORD'] = 'testpass123'
os.environ['DIABET_API_KEY'] = 'apikey-abc'

# Import fresh
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_mod
from fastapi.testclient import TestClient
client = TestClient(app_mod.app)

# 2.1 Health
r = client.get('/api/health')
check("GET /api/health → 200", r.status_code == 200)
check("Health: login enabled", r.json()['auth']['login'] is True)
check("Health: api_key enabled", r.json()['auth']['api_key'] is True)

# 2.2 Login
r = client.post('/api/login', json={'username': 'test', 'password': 'testpass123'})
check("Login с правилни credentials → 200", r.status_code == 200)
check("Login връща token", 'token' in r.json())
check("Login връща expires_at", 'expires_at' in r.json())
token = r.json()['token']

r = client.post('/api/login', json={'username': 'test', 'password': 'wrong'})
check("Login с грешна парола → 401", r.status_code == 401)

r = client.post('/api/login', json={'username': 'wrong', 'password': 'testpass123'})
check("Login с грешен потребител → 401", r.status_code == 401)

# 2.3 Auth варианти
r = client.get('/api/entries')
check("No auth → 401", r.status_code == 401)

r = client.get('/api/entries', headers={'X-API-Key': 'wrong'})
check("Wrong API key → 401", r.status_code == 401)

r = client.get('/api/entries', headers={'X-API-Key': 'apikey-abc'})
check("Correct API key → 200", r.status_code == 200)

r = client.get('/api/entries', headers={'Authorization': 'Bearer wrong'})
check("Wrong JWT → 401", r.status_code == 401)

r = client.get('/api/entries', headers={'Authorization': f'Bearer {token}'})
check("Correct JWT → 200", r.status_code == 200)

# Malformed Authorization header
r = client.get('/api/entries', headers={'Authorization': f'{token}'})  # no "Bearer"
check("Missing 'Bearer' prefix → 401", r.status_code == 401)

r = client.get('/api/entries', headers={'Authorization': 'Bearer '})  # empty token
check("Empty Bearer token → 401", r.status_code == 401)

H = {'X-API-Key': 'apikey-abc'}


# ========== 3. ВАЛИДАЦИЯ НА ВХОДА ==========
section("3. ВАЛИДАЦИЯ НА ВХОДА")

# Invalid type
r = client.post('/api/entries', json={'type': 'invalid', 'value': 5, 'time': '2026-07-01T10:00:00'}, headers=H)
check("Невалиден type → 422", r.status_code == 422)

# Missing fields
r = client.post('/api/entries', json={'type': 'bg', 'value': 5}, headers=H)
check("Липсва time → 422", r.status_code == 422)

r = client.post('/api/entries', json={'type': 'bg', 'time': '2026-07-01T10:00:00'}, headers=H)
check("Липсва value → 422", r.status_code == 422)

# Value bounds (VALUE_RANGES: bg 1–30 mmol/L)
r = client.post('/api/entries', json={'type': 'bg', 'value': 0, 'time': '2026-07-01T10:00:00'}, headers=H)
check("value=0 → 422", r.status_code == 422)

r = client.post('/api/entries', json={'type': 'bg', 'value': -5, 'time': '2026-07-01T10:00:00'}, headers=H)
check("Отрицателна value → 422", r.status_code == 422)

r = client.post('/api/entries', json={'type': 'bg', 'value': 100, 'time': '2026-07-01T10:00:00'}, headers=H)
check("value=100 → 422", r.status_code == 422)

r = client.post('/api/entries', json={'type': 'bg', 'value': 30.1, 'time': '2026-07-01T10:00:00'}, headers=H)
check("bg=30.1 → 422 (max 30 mmol/L)", r.status_code == 422)

r = client.post('/api/entries', json={'type': 'bg', 'value': 30, 'time': '2026-07-01T10:00:00'}, headers=H)
check("bg=30 → 200 (граница)", r.status_code == 200)
# Изтрий го веднага, за да не замърсява тестовете
client.delete(f"/api/entries/{r.json()['id']}", headers=H)

# Invalid time
r = client.post('/api/entries', json={'type': 'bg', 'value': 5, 'time': 'not-a-date'}, headers=H)
check("Невалидна дата → 400", r.status_code == 400)

r = client.post('/api/entries', json={'type': 'bg', 'value': 5, 'time': ''}, headers=H)
check("Празна дата → 400", r.status_code == 400)

# Валидни варианти на време
for ts in ['2026-07-01T10:00:00', '2026-07-01T10:00:00Z', '2026-07-01T10:00:00+02:00', '2026-07-01T10:00:00.123456']:
    r = client.post('/api/entries', json={'type': 'bg', 'value': 5.5, 'time': ts, 'notes': f'time-fmt {ts}'}, headers=H)
    check(f"ISO време '{ts}' → 200", r.status_code == 200)
    if r.status_code == 200:
        client.delete(f"/api/entries/{r.json()['id']}", headers=H)


# ========== 4. TIR/GMI/CV С РЕАЛНИ ДАННИ ==========
section("4. TIR/GMI/CV — верифицирани сценарии")

# Clean slate
client.delete('/api/entries', headers=H)

# Известен сценарий: 10 стойности, разпределени в bands
now = datetime.now(timezone.utc)
scenarios = [
    (2.5, "very_low"),
    (3.5, "low"),
    (3.7, "low"),
    (5.0, "in_range"),
    (6.5, "in_range"),
    (7.0, "in_range"),
    (8.5, "in_range"),
    (9.9, "in_range"),
    (11.5, "high"),
    (15.0, "very_high"),
]
# 10 стойности → 1 very_low (10%), 2 low (20%), 5 in_range (50%), 1 high (10%), 1 very_high (10%)
for i, (v, _) in enumerate(scenarios):
    t = (now - timedelta(hours=i)).isoformat()
    r = client.post('/api/entries', json={'type': 'bg', 'value': v, 'time': t}, headers=H)
    assert r.status_code == 200

r = client.get('/api/stats?days=1', headers=H)
s = r.json()

check("bg_count = 10", s['bg_count'] == 10, f"got {s['bg_count']}")
check("TIR very_low = 10%", s['tir_pct']['very_low'] == 10.0, f"got {s['tir_pct']['very_low']}")
check("TIR low = 20%", s['tir_pct']['low'] == 20.0, f"got {s['tir_pct']['low']}")
check("TIR in_range = 50%", s['tir_pct']['in_range'] == 50.0, f"got {s['tir_pct']['in_range']}")
check("TIR high = 10%", s['tir_pct']['high'] == 10.0, f"got {s['tir_pct']['high']}")
check("TIR very_high = 10%", s['tir_pct']['very_high'] == 10.0, f"got {s['tir_pct']['very_high']}")
check("TIR sum = 100%", abs(sum(s['tir_pct'].values()) - 100.0) < 0.01)

# Mean = (2.5+3.5+3.7+5+6.5+7+8.5+9.9+11.5+15)/10 = 73.1/10 = 7.31
expected_mean = sum(v for v, _ in scenarios) / len(scenarios)
check(f"mean_bg = {expected_mean:.2f}", abs(s['mean_bg'] - expected_mean) < 0.01, f"got {s['mean_bg']}")

# GMI: 3.31 + 0.02392 × 7.31 × 18.018
expected_gmi = 3.31 + 0.02392 * expected_mean * 18.018
check(f"GMI = {expected_gmi:.2f}%", abs(s['gmi_pct'] - round(expected_gmi, 2)) < 0.01, f"got {s['gmi_pct']}")


# ========== 5. EDGE CASES ==========
section("5. EDGE CASES")

# 5.1 Empty stats
client.delete('/api/entries', headers=H)
r = client.get('/api/stats?days=14', headers=H)
s = r.json()
check("Empty stats: bg_count = 0", s['bg_count'] == 0)
check("Empty stats: mean_bg = None", s['mean_bg'] is None)
check("Empty stats: gmi_pct = None", s['gmi_pct'] is None)
check("Empty stats: TIR all zero", all(v == 0 for v in s['tir_pct'].values()))
check("Empty stats: insulin all 0", s['insulin_total']['fast'] == 0)

# 5.2 Boundary values на самите TIR граници
now = datetime.now(timezone.utc)
boundaries = [3.0, 3.9, 10.0, 13.9]  # трябва да отиват съответно в low, in_range, in_range, high
expected_bands = ["low", "in_range", "in_range", "high"]
for i, v in enumerate(boundaries):
    client.post('/api/entries', json={'type': 'bg', 'value': v, 'time': (now - timedelta(minutes=i)).isoformat()}, headers=H)

r = client.get('/api/stats?days=1', headers=H)
s = r.json()
check("Boundary: low count = 1 (v=3.0)", s['tir_bands']['low'] == 1)
check("Boundary: in_range count = 2 (v=3.9,10.0)", s['tir_bands']['in_range'] == 2)
check("Boundary: high count = 1 (v=13.9)", s['tir_bands']['high'] == 1)

# 5.3 Stats с days=0 (защита срещу деление на нула)
r = client.get('/api/stats?days=0', headers=H)
check("days=0 → 200 (защитен)", r.status_code == 200)

# 5.4 Stats с отрицателни дни
r = client.get('/api/stats?days=-5', headers=H)
check("days=-5 → 200 (нормализира на 1)", r.status_code == 200)

# 5.5 Много стар запис - не трябва да е в stats period
client.delete('/api/entries', headers=H)
old = (datetime.now(timezone.utc) - timedelta(days=365)).isoformat()
client.post('/api/entries', json={'type': 'bg', 'value': 25.0, 'time': old}, headers=H)
r = client.get('/api/stats?days=7', headers=H)
check("Old record (365d) не се брои в days=7 stats", r.json()['bg_count'] == 0)
r = client.get('/api/stats?days=400', headers=H)
check("Old record се брои в days=400 stats", r.json()['bg_count'] == 1)

# 5.6 Delete на несъществуващ ID
r = client.delete('/api/entries/99999', headers=H)
check("DELETE несъществуващ ID → 404", r.status_code == 404)


# ========== 6. IMPORT/EXPORT ==========
section("6. IMPORT / EXPORT")

client.delete('/api/entries', headers=H)

# Import
payload = {
    "bg": [
        {"value": 7.5, "time": "2026-06-01T10:00:00", "notes": "test1"},
        {"value": 6.0, "time": "2026-06-01T14:00:00", "notes": "test2"},
    ],
    "fast": [{"units": 8, "time": "2026-06-01T10:05:00", "notes": ""}],
    "slow": [{"units": 20, "time": "2026-06-01T22:00:00", "notes": ""}],
    "ketones": [{"value": 0.3, "time": "2026-06-01T08:00:00", "notes": ""}],
    "replace": False
}
r = client.post('/api/import', json=payload, headers=H)
check("Import merge → 200", r.status_code == 200)
check("Import: imported=5", r.json()['imported'] == 5)

# Verify data
entries = client.get('/api/entries', headers=H).json()
check("После import: 5 записа", len(entries) == 5)
by_type = {}
for e in entries:
    by_type[e['type']] = by_type.get(e['type'], 0) + 1
check("Import: 2 bg", by_type.get('bg') == 2)
check("Import: 1 fast", by_type.get('fast') == 1)
check("Import: 1 slow", by_type.get('slow') == 1)
check("Import: 1 ketones", by_type.get('ketones') == 1)

# Import merge (не replace) — повторният import на същия файл е no-op.
# UNIQUE(type,time) прави merge-а идемпотентен: преди този fix същият файл,
# импортиран два пъти, дублираше всички записи и изкривяваше TIR/mean/GMI.
r = client.post('/api/import', json=payload, headers=H)
check("Повторен merge → 200", r.status_code == 200)
check("Повторен merge: imported=0", r.json()['imported'] == 0, f"got {r.json()}")
check("Повторен merge: skipped=5", r.json()['skipped'] == 5, f"got {r.json()}")
entries = client.get('/api/entries', headers=H).json()
check("Повторен merge → пак 5 записа (без дубликати)", len(entries) == 5, f"got {len(entries)}")

# Import replace
payload['replace'] = True
payload['bg'] = [{"value": 5.5, "time": "2026-06-02T10:00:00", "notes": "only"}]
payload['fast'] = payload['slow'] = payload['ketones'] = []
r = client.post('/api/import', json=payload, headers=H)
check("Import replace → 200", r.status_code == 200)
entries = client.get('/api/entries', headers=H).json()
check("След replace: 1 запис", len(entries) == 1)

# Import с невалидни записи (missing time / missing value) - пропускат се
payload_bad = {
    "bg": [
        {"value": 7.0, "time": "2026-06-03T10:00:00"},  # ok
        {"value": 7.0},  # no time - skip
        {"time": "2026-06-03T11:00:00"},  # no value - skip
        {"value": 7.0, "time": "bad-date"},  # bad time - skip
    ],
    "replace": True
}
r = client.post('/api/import', json=payload_bad, headers=H)
check("Import с mixed valid/invalid → 200", r.status_code == 200)
check("Import: само 1 валиден вкаран", r.json()['imported'] == 1)

# Export round-trip
r = client.get('/api/export', headers=H)
exp = r.json()
check("Export връща всичките 4 категории", set(exp.keys()) >= {'bg', 'fast', 'slow', 'ketones'})

# Empty export
client.delete('/api/entries', headers=H)
r = client.get('/api/export', headers=H)
check("Empty export: bg=[]", r.json()['bg'] == [])


# ========== 7. МИГРАЦИЯ v2 → v3 ==========
section("7. МИГРАЦИЯ v2 → v3")

# Създай v2 DB
v2_path = f'{TEST_DIR}/v2.db'
conn = sqlite3.connect(v2_path)
conn.execute("""
    CREATE TABLE entries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        type TEXT NOT NULL CHECK(type IN ('bg','fast','slow')),
        value REAL NOT NULL,
        time TEXT NOT NULL,
        notes TEXT DEFAULT '',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
""")
for i in range(50):
    conn.execute("INSERT INTO entries (type,value,time,notes) VALUES (?,?,?,?)",
                 ("bg", 7.0 + i*0.1, f"2026-06-{(i%28)+1:02d}T10:00:00", f"v2 #{i}"))
conn.commit()
conn.close()

# Провери оригиналната схема
conn = sqlite3.connect(v2_path)
row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'").fetchone()
check("Pre-migration: CHECK constraint съществува", "CHECK" in row[0])
check("Pre-migration: 'ketones' НЕ е в CHECK", "ketones" not in row[0])
count_before = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
conn.close()

# Изпълни миграция
os.environ['DIABET_DB'] = v2_path
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt_secret2'
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_v3
client2 = TestClient(app_v3.app)

# Провери резултата
conn = sqlite3.connect(v2_path)
row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'").fetchone()
check("Post-migration: CHECK constraint премахнат", "CHECK" not in (row[0] or ""))
count_after = conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
check(f"Post-migration: данните запазени ({count_before}→{count_after})", count_after == count_before)
old_ids = [r[0] for r in conn.execute("SELECT id FROM entries ORDER BY id").fetchall()]
check("Post-migration: ID-та запазени", old_ids == list(range(1, 51)))
idx = {r[1] for r in conn.execute("PRAGMA index_list(entries)")}
check("Post-migration: нов dedup индекс (type,time,value,meta)", 'idx_entries_dedup' in idx, idx)
check("Post-migration: старият UNIQUE(type,time) е махнат", 'idx_entries_type_time' not in idx, idx)
conn.close()

# Можем ли да добавим ketones?
r = client2.post('/api/entries',
                 json={'type': 'ketones', 'value': 0.5, 'time': '2026-07-01T08:00:00'},
                 headers=H)
check("Post-migration: ketones приема се", r.status_code == 200)

# Повторно стартиране върху вече мигрирана DB (idempotent?)
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_v3_second
client3 = TestClient(app_v3_second.app)
count_final = client3.get('/api/entries', headers=H).json()
check("Повторна миграция: идемпотентна", len(count_final) == count_before + 1)


# ========== 8. АВТОРИЗАЦИОННИ КОМБИНАЦИИ ==========
section("8. AUTH КОМБИНАЦИИ")

# 8.1 Само API key
os.environ['DIABET_USERNAME'] = ''
os.environ['DIABET_PASSWORD'] = ''
os.environ['DIABET_API_KEY'] = 'onlykey'
os.environ['DIABET_DB'] = f'{TEST_DIR}/auth1.db'
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt3'
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_a
c_a = TestClient(app_a.app)

h = c_a.get('/api/health').json()
check("Само API key: login=False, api_key=True", h['auth']['login'] is False and h['auth']['api_key'] is True)
check("Само API key: /login → 400", c_a.post('/api/login', json={'username':'x','password':'y'}).status_code == 400)
check("Само API key: без auth → 401", c_a.get('/api/entries').status_code == 401)
check("Само API key: с key → 200", c_a.get('/api/entries', headers={'X-API-Key':'onlykey'}).status_code == 200)

# 8.2 Само login
os.environ['DIABET_USERNAME'] = 'onlyuser'
os.environ['DIABET_PASSWORD'] = 'onlypass'
os.environ['DIABET_API_KEY'] = ''
os.environ['DIABET_DB'] = f'{TEST_DIR}/auth2.db'
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt4'
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_b
c_b = TestClient(app_b.app)

h = c_b.get('/api/health').json()
check("Само login: login=True, api_key=False", h['auth']['login'] is True and h['auth']['api_key'] is False)
r = c_b.post('/api/login', json={'username':'onlyuser','password':'onlypass'})
check("Само login: успешен login", r.status_code == 200)
tok_b = r.json()['token']
check("Само login: API key не работи", c_b.get('/api/entries', headers={'X-API-Key':'anything'}).status_code == 401)
check("Само login: с token → 200", c_b.get('/api/entries', headers={'Authorization':f'Bearer {tok_b}'}).status_code == 200)

# 8.3 Без auth (open mode)
os.environ['DIABET_USERNAME'] = ''
os.environ['DIABET_PASSWORD'] = ''
os.environ['DIABET_API_KEY'] = ''
os.environ['DIABET_DB'] = f'{TEST_DIR}/auth3.db'
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt5'
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_c
c_c = TestClient(app_c.app)

h = c_c.get('/api/health').json()
check("Open mode: и двете False", not h['auth']['login'] and not h['auth']['api_key'])
check("Open mode: без auth → 200", c_c.get('/api/entries').status_code == 200)

# 8.4 Timing attack защита (constant-time compare)
import hmac as _hmac
# Не можем директно да измерим timing, но проверяваме че се използва compare_digest
import app as app_check
import inspect
src = inspect.getsource(app_check)
check("Login: използва hmac.compare_digest", "hmac.compare_digest" in src)


# ========== 9. JWT TOKEN VALIDATION ==========
section("9. JWT TOKENS")

os.environ['DIABET_USERNAME'] = 'jwtuser'
os.environ['DIABET_PASSWORD'] = 'jwtpass'
os.environ['DIABET_API_KEY'] = ''
os.environ['DIABET_DB'] = f'{TEST_DIR}/jwt.db'
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt6'
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_j
c_j = TestClient(app_j.app)

r = c_j.post('/api/login', json={'username':'jwtuser','password':'jwtpass'})
tok = r.json()['token']

# Валиден token
check("Валиден JWT → 200", c_j.get('/api/entries', headers={'Authorization':f'Bearer {tok}'}).status_code == 200)

# Модифициран token (payload change)
import jwt as pyjwt
parts = tok.split('.')
# ВАЖНО: не пипай ПОСЛЕДНИЯ символ на подписа — при 32-байтов HMAC той носи само
# 4 значещи бита, така че ~1 от 4 замени декодира до същите байтове и подписът
# остава валиден (тестът беше flaky заради това). Първият символ носи 6 бита.
sig = parts[2]
tampered_sig = ('a' if sig[0] != 'a' else 'b') + sig[1:]
tampered = f"{parts[0]}.{parts[1]}.{tampered_sig}"
check("Tampered JWT → 401", c_j.get('/api/entries', headers={'Authorization':f'Bearer {tampered}'}).status_code == 401)

# Изтекъл token
expired = pyjwt.encode(
    {"sub": "jwtuser", "exp": datetime.now(timezone.utc) - timedelta(days=1)},
    app_j.JWT_SECRET,
    algorithm="HS256"
)
check("Expired JWT → 401", c_j.get('/api/entries', headers={'Authorization':f'Bearer {expired}'}).status_code == 401)

# Token с грешен secret
wrong_secret = pyjwt.encode(
    {"sub": "jwtuser", "exp": datetime.now(timezone.utc) + timedelta(days=1)},
    "wrong-secret-xyz",
    algorithm="HS256"
)
check("Wrong-secret JWT → 401", c_j.get('/api/entries', headers={'Authorization':f'Bearer {wrong_secret}'}).status_code == 401)


# ========== 10. DATA INTEGRITY ==========
section("10. DATA INTEGRITY")

os.environ['DIABET_API_KEY'] = 'intkey'
os.environ['DIABET_DB'] = f'{TEST_DIR}/int.db'
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt7'
os.environ['DIABET_USERNAME'] = ''
os.environ['DIABET_PASSWORD'] = ''
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_i
c_i = TestClient(app_i.app)
H2 = {'X-API-Key': 'intkey'}

# Add many, delete one, verify rest intact
ids = []
for i in range(20):
    r = c_i.post('/api/entries', json={'type':'bg','value':5+i*0.1,'time':f'2026-06-{(i%28)+1:02d}T10:00:00'}, headers=H2)
    ids.append(r.json()['id'])

# Delete middle
c_i.delete(f'/api/entries/{ids[10]}', headers=H2)
remaining = c_i.get('/api/entries', headers=H2).json()
check("След delete: 19 записа", len(remaining) == 19)
remaining_ids = {e['id'] for e in remaining}
check("Изтритият ID го няма", ids[10] not in remaining_ids)
check("Всички други ID-та ги има", set(ids) - {ids[10]} == remaining_ids)

# Notes с кирилица
r = c_i.post('/api/entries', json={'type':'bg','value':7.0,'time':'2026-07-01T10:00:00','notes':'преди закуска, чувствам се уморен 😴'}, headers=H2)
check("Кирилица + emoji в notes → 200", r.status_code == 200)
back = c_i.get('/api/entries?type=bg', headers=H2).json()
found = next((e for e in back if e['id'] == r.json()['id']), None)
check("Кирилица + emoji се възстановяват", found and 'преди закуска' in found['notes'] and '😴' in found['notes'])

# SQL injection опит
r = c_i.post('/api/entries', json={'type':'bg','value':5,'time':'2026-07-01T10:00:00','notes':"'; DROP TABLE entries; --"}, headers=H2)
check("SQL injection в notes → 200 (parameterized query)", r.status_code == 200)
# Ако беше уязвимо, следващият call щеше да е 500
r = c_i.get('/api/entries', headers=H2)
check("След SQL injection опит: таблицата стои", r.status_code == 200 and len(r.json()) > 0)

# Time с timezone → нормализира се
r = c_i.post('/api/entries', json={'type':'bg','value':5,'time':'2026-07-01T10:00:00+03:00'}, headers=H2)
back_time = next(e for e in c_i.get('/api/entries', headers=H2).json() if e['id'] == r.json()['id'])['time']
parsed = datetime.fromisoformat(back_time)
check(f"Timezone-aware време преживява round-trip", parsed is not None)


# ========== 11. ЛОКАЛЕН ДЕН + ДЕДУПЛИКАЦИЯ ==========
section("11. ЛОКАЛЕН ДЕН (UTC+3) + ДЕДУПЛИКАЦИЯ")

import app as app_module

# --- local_day() unit tests (Europe/Sofia = UTC+3 през лятото) ---
check("local_day: 01:30 местно (22:30 UTC пред. ден) → правилният ден",
      app_module.local_day("2026-07-15T22:30:00+00:00") == "2026-07-16",
      f"got {app_module.local_day('2026-07-15T22:30:00+00:00')}")
check("local_day: 23:00 местно (20:00 UTC) → същият ден",
      app_module.local_day("2026-07-15T20:00:00+00:00") == "2026-07-15")
check("local_day: naive timestamp се приема за UTC",
      app_module.local_day("2026-07-15T22:30:00") == "2026-07-16")
check("local_day: 'Z' суфикс се обработва",
      app_module.local_day("2026-07-15T22:30:00Z") == "2026-07-16")
check("local_day: невалиден вход не хвърля",
      app_module.local_day("боза") == "боза"[:10])
check("/api/health отдава активната timezone",
      "timezone" in c_i.get('/api/health').json())

# --- /api/report daily grouping: запис в 01:00 местно време ---
c_i.delete('/api/entries', headers=H2)
# 2026-07-15T22:30:00Z == 2026-07-16 01:30 местно време
c_i.post('/api/entries', json={'type':'bg','value':7.0,'time':'2026-07-15T22:30:00+00:00'}, headers=H2)
c_i.post('/api/entries', json={'type':'fast','value':6.0,'time':'2026-07-15T22:31:00+00:00'}, headers=H2)
rep = c_i.get('/api/report?from=2026-07-14&to=2026-07-17', headers=H2).json()
days = {d['date'] for d in rep['daily']}
check("report: нощният запис пада на 16-ти (локално), не на 15-ти",
      days == {'2026-07-16'}, f"got {days}")
check("report: fast_active_days = 1 (не се разцепва на два дни)",
      rep['insulin']['fast_active_days'] == 1, f"got {rep['insulin']['fast_active_days']}")

# --- дедупликация на (type, time) ---
c_i.delete('/api/entries', headers=H2)
r1 = c_i.post('/api/entries', json={'type':'bg','value':5.5,'time':'2026-07-20T08:00:00+00:00','notes':'[CGM]'}, headers=H2)
r2 = c_i.post('/api/entries', json={'type':'bg','value':5.5,'time':'2026-07-20T08:00:00+00:00','notes':'[CGM]'}, headers=H2)
check("CGM resend → 200, не 500", r2.status_code == 200, f"got {r2.status_code}")
check("CGM resend е маркиран duplicate", r2.json().get('duplicate') is True, f"got {r2.json()}")
check("CGM resend връща същия id", r2.json()['id'] == r1.json()['id'])
check("CGM resend не създава втори запис",
      len(c_i.get('/api/entries', headers=H2).json()) == 1)
# различен тип на същия timestamp е легитимен (доза + BG заедно)
r3 = c_i.post('/api/entries', json={'type':'fast','value':4,'time':'2026-07-20T08:00:00+00:00'}, headers=H2)
check("Различен тип на същия timestamp минава",
      r3.status_code == 200 and r3.json().get('duplicate') is None)
check("След това: 2 записа", len(c_i.get('/api/entries', headers=H2).json()) == 2)

# --- A1: различна стойност в същата минута = НОВ запис (не тихо изгубен) ---
c_i.delete('/api/entries', headers=H2)
T = '2026-07-21T08:00:00+00:00'
ra = c_i.post('/api/entries', json={'type':'bg','value':6.7,'time':T,'meta':{'source':'own'}}, headers=H2)
rb = c_i.post('/api/entries', json={'type':'bg','value':12.5,'time':T,'meta':{'source':'own'}}, headers=H2)
check("A1: същата минута, различна стойност → 200", rb.status_code == 200, rb.text[:150])
check("A1: различна стойност НЕ е duplicate", rb.json().get('duplicate') is None and rb.json()['id'] != ra.json()['id'], rb.json())
check("A1: 2 реда", len(c_i.get('/api/entries', headers=H2).json()) == 2)
rc = c_i.post('/api/entries', json={'type':'bg','value':12.5,'time':T,'meta':{'source':'own'}}, headers=H2)
check("A1: идентична стойност+meta → duplicate, същия id", rc.json().get('duplicate') is True and rc.json()['id'] == rb.json()['id'], rc.json())
check("A1: пак 2 реда", len(c_i.get('/api/entries', headers=H2).json()) == 2)
rd = c_i.post('/api/entries', json={'type':'bg','value':12.5,'time':T,'meta':{'source':'hospital'}}, headers=H2)
check("A1: същата стойност, друг източник → нов ред", rd.json().get('duplicate') is None, rd.json())
check("A1: 3 реда", len(c_i.get('/api/entries', headers=H2).json()) == 3)
# CGM (meta=NULL) re-push остава идемпотентен — NULL не бива да е 'винаги различен'
c_i.delete('/api/entries', headers=H2)
cgm = [{'type':'bg','value':round(5+i*0.1,1),'time':f'2026-07-22T08:{i:02d}:00+00:00','notes':'[CGM]'} for i in range(10)]
for e in cgm: c_i.post('/api/entries', json=e, headers=H2)
dups = [c_i.post('/api/entries', json=e, headers=H2).json().get('duplicate') for e in cgm]
check("A1: CGM re-sync идентичен batch → всички duplicate", all(d is True for d in dups), dups)
check("A1: CGM re-sync → без дубли (10 реда)", len(c_i.get('/api/entries', headers=H2).json()) == 10)
# batch: КЗ в заета минута с друга стойност се записва
c_i.delete('/api/entries', headers=H2)
c_i.post('/api/entries', json={'type':'bg','value':6.7,'time':T}, headers=H2)
r = c_i.post('/api/entries/batch', json={'entries':[{'type':'bg','value':12.5,'time':T},{'type':'fast','value':1,'time':T}]}, headers=H2)
check("A1: batch КЗ 12.5 в минута с 6.7 → записана (не duplicate)",
      r.status_code == 200 and r.json()['entries'][0].get('duplicate') is None and r.json()['entries'][0]['value'] == 12.5, r.text[:200])
vals = sorted(e['value'] for e in c_i.get('/api/entries?type=bg', headers=H2).json())
check("A1: и двете КЗ са в базата [6.7, 12.5]", vals == [6.7, 12.5], vals)


section("12. STRUCTURED ДАННИ — НОВИ ТИПОВЕ И ПОЛЕТА")

client.delete('/api/entries', headers=H)

# --- нови типове минават валидацията ---
r = client.post('/api/entries', json={'type':'activity','value':30,'time':'2026-08-01T09:00:00+00:00','meta':{'intensity':'moderate'}}, headers=H)
check("activity → 200", r.status_code == 200, f"got {r.status_code}")
check("activity: meta се връща обратно", r.json().get('meta') == {'intensity':'moderate'})

r = client.post('/api/entries', json={'type':'alcohol','value':2.0,'time':'2026-08-01T20:00:00+00:00'}, headers=H)
check("alcohol → 200", r.status_code == 200)

# --- device_change: единственият тип, при който value=0 е позволено ---
r = client.post('/api/entries', json={'type':'device_change','value':0,'time':'2026-08-02T08:00:00+00:00','meta':{'device_type':'sensor'}}, headers=H)
check("device_change value=0 → 200", r.status_code == 200, f"got {r.status_code}")
check("device_change: meta.device_type се връща обратно", r.json().get('meta') == {'device_type':'sensor'})

# --- останалите типове ПАЗЯТ старото поведение: value=0 → 422 ---
r = client.post('/api/entries', json={'type':'activity','value':0,'time':'2026-08-02T09:00:00+00:00'}, headers=H)
check("activity value=0 → 422 (не device_change)", r.status_code == 422, f"got {r.status_code}")

r = client.post('/api/entries', json={'type':'alcohol','value':0,'time':'2026-08-02T10:00:00+00:00'}, headers=H)
check("alcohol value=0 → 422 (не device_change)", r.status_code == 422, f"got {r.status_code}")

# --- meal_time и carbs_g на 'fast' запис (разделен dose/meal timestamp) ---
r = client.post('/api/entries', json={
    'type':'fast','value':8,'time':'2026-08-03T12:15:00+00:00',
    'meal_time':'2026-08-03T12:00:00+00:00','carbs_g':45.0
}, headers=H)
check("fast с meal_time+carbs_g → 200", r.status_code == 200)
body = r.json()
check("meal_time се връща коректно", body.get('meal_time') == '2026-08-03T12:00:00+00:00')
check("carbs_g се връща коректно", body.get('carbs_g') == 45.0)

# невалиден meal_time формат → 400
r = client.post('/api/entries', json={'type':'fast','value':8,'time':'2026-08-03T13:00:00+00:00','meal_time':'not-a-date'}, headers=H)
check("невалиден meal_time → 400", r.status_code == 400, f"got {r.status_code}")

# --- GET /api/entries връща новите полета ---
entries = client.get('/api/entries', headers=H).json()
fast_entry = next(e for e in entries if e['type'] == 'fast')
check("GET /entries включва meal_time", fast_entry.get('meal_time') == '2026-08-03T12:00:00+00:00')
check("GET /entries включва carbs_g", fast_entry.get('carbs_g') == 45.0)
activity_entry = next(e for e in entries if e['type'] == 'activity')
check("GET /entries включва meta (dict, не JSON string)", activity_entry.get('meta') == {'intensity':'moderate'})

# --- export/import round-trip за новите типове ---
exported = client.get('/api/export', headers=H).json()
check("export включва activity ключ", 'activity' in exported and len(exported['activity']) == 1)
check("export включва alcohol ключ", 'alcohol' in exported and len(exported['alcohol']) == 1)
check("export включва device_change ключ", 'device_change' in exported and len(exported['device_change']) == 1)
check("export на fast носи meal_time/carbs_g",
      exported['fast'][0].get('meal_time') == '2026-08-03T12:00:00+00:00' and exported['fast'][0].get('carbs_g') == 45.0)

client.delete('/api/entries', headers=H)
r = client.post('/api/import', json=exported, headers=H)
check("Import на export с нови типове → 200", r.status_code == 200, f"got {r.status_code}")
reimported = client.get('/api/entries', headers=H).json()
check("Round-trip: 4 записа обратно", len(reimported) == 4, f"got {len(reimported)}")
reimported_fast = next(e for e in reimported if e['type'] == 'fast')
check("Round-trip: meal_time/carbs_g оцеляват", reimported_fast.get('carbs_g') == 45.0)
reimported_activity = next(e for e in reimported if e['type'] == 'activity')
check("Round-trip: meta оцелява", reimported_activity.get('meta') == {'intensity':'moderate'})


# ========== PROFILES CRUD ==========
section("Profiles API")

# Clean any existing profiles
existing = client.get('/api/profiles', headers=H).json()
for p in existing:
    client.delete(f'/api/profiles/{p["id"]}', headers=H)

# Create
r = client.post('/api/profiles', json={
    'name': 'Test Standard', 'active_from': '2026-11-01',
    'basal': [0.5]*24, 'isf': [{'from':'00:00','value':3.0}],
    'cr': [{'from':'00:00','value':12}], 'notes': 'QA test'
}, headers=H)
check("profiles POST → 200", r.status_code == 200, f"got {r.status_code}")
pid1 = r.json()['id']

r = client.post('/api/profiles', json={
    'name': 'Test v2', 'active_from': '2026-11-10',
    'basal': [0.6]*24, 'isf': [{'from':'00:00','value':4.0},{'from':'08:00','value':3.0}],
    'cr': [{'from':'00:00','value':12}], 'notes': ''
}, headers=H)
check("profiles POST #2 → 200", r.status_code == 200)
pid2 = r.json()['id']

# Validation: basal must have 24 values
r = client.post('/api/profiles', json={
    'name': 'Bad', 'active_from': '2026-11-01',
    'basal': [0.5]*10, 'isf': [], 'cr': []
}, headers=H)
check("profiles: basal != 24 → 400", r.status_code == 400, f"got {r.status_code}")

# Validation: name required
r = client.post('/api/profiles', json={
    'name': '', 'active_from': '2026-11-01',
    'basal': [0.5]*24, 'isf': [], 'cr': []
}, headers=H)
check("profiles: empty name → 422", r.status_code == 422, f"got {r.status_code}")

# List
r = client.get('/api/profiles', headers=H)
check("profiles GET list → 200", r.status_code == 200)
profiles = r.json()
check("profiles: 2 записа", len(profiles) == 2, f"got {len(profiles)}")
check("profiles: сортирани по active_from desc", profiles[0]['active_from'] >= profiles[1]['active_from'])

# Active
r = client.get('/api/profiles/active', headers=H)
check("profiles/active → 200", r.status_code == 200)
active = r.json()['active']
check("profiles/active: последният по дата", active['name'] == 'Test v2')
check("profiles/active: basal е list с 24", len(active['basal']) == 24)
check("profiles/active: isf е list", isinstance(active['isf'], list) and len(active['isf']) == 2)

# Update
r = client.put(f'/api/profiles/{pid1}', json={
    'name': 'Test Standard (updated)', 'active_from': '2026-11-01',
    'basal': [0.55]*24, 'isf': [{'from':'00:00','value':3.1}],
    'cr': [{'from':'00:00','value':10}], 'notes': 'updated'
}, headers=H)
check("profiles PUT → 200", r.status_code == 200)
check("profiles PUT: name updated", r.json()['name'] == 'Test Standard (updated)')

# Verify update persisted
r = client.get('/api/profiles', headers=H)
updated = next(p for p in r.json() if p['id'] == pid1)
check("profiles: update persisted", updated['notes'] == 'updated')
check("profiles: basal updated", updated['basal'][0] == 0.55)

# Update non-existent
r = client.put('/api/profiles/99999', json={
    'name': 'Ghost', 'active_from': '2026-01-01',
    'basal': [0.5]*24, 'isf': [], 'cr': []
}, headers=H)
check("profiles PUT 404", r.status_code == 404, f"got {r.status_code}")

# Delete
r = client.delete(f'/api/profiles/{pid1}', headers=H)
check("profiles DELETE → 200", r.status_code == 200)
r = client.delete(f'/api/profiles/{pid1}', headers=H)
check("profiles DELETE 404 (вече изтрит)", r.status_code == 404, f"got {r.status_code}")

# Cleanup
client.delete(f'/api/profiles/{pid2}', headers=H)
r = client.get('/api/profiles', headers=H)
check("profiles: cleanup OK (0 записа)", len(r.json()) == 0, f"got {len(r.json())}")


# ========== 13. P0: ЧЕТИМИ 422 + ДИАПАЗОНИ + АТОМАРЕН BATCH ==========
section("13. P0 — четими 422, диапазони по тип, атомарен batch")
client.delete('/api/entries', headers=H)
T0 = '2027-01-01T08:00:00+00:00'

def n_entries():
    return len(client.get('/api/entries', headers=H).json())

# --- 422 пази detail (list) и добавя message ---
r = client.post('/api/entries', json={'type':'bg','value':120,'time':T0}, headers=H)
j = r.json()
check("422 bg=120: detail е list", r.status_code == 422 and isinstance(j.get('detail'), list), str(j)[:200])
check("422 bg=120: message е четим (без JSON)", isinstance(j.get('message'), str) and 'mmol/L' in j['message'] and '{' not in j['message'], j.get('message'))
check("422 bg=120: подсказка за mg/dL", 'mg/dL' in j.get('message', ''), j.get('message'))
r = client.post('/api/entries', json={'type':'bg','value':None,'time':T0}, headers=H)
check("422 value=null: message назовава полето", r.status_code == 422 and 'value' in r.json().get('message',''), r.text[:200])

# --- диапазони по тип: (тип, валидна, невалидна) ---
cases = [('bg',1,0.9),('bg',30,30.1),('fast',0.05,0.01),('fast',50,50.5),('slow',50,51),
         ('ketones',0,10.1),('meal',1e-9,0),('meal',99,100),('activity',600,601),('activity',1,0.5),
         ('alcohol',0.5,0.4),('alcohol',10,11),('device_change',0,100)]
for i,(typ, ok_v, bad_v) in enumerate(cases):
    t = f'2027-01-02T{i:02d}:00:00+00:00'
    r = client.post('/api/entries', json={'type':typ,'value':ok_v,'time':t}, headers=H)
    check(f"{typ}={ok_v:g} → 200", r.status_code == 200, f"got {r.status_code} {r.text[:150]}")
    r = client.post('/api/entries', json={'type':typ,'value':bad_v,'time':t.replace('2027-01-02','2027-01-03')}, headers=H)
    check(f"{typ}={bad_v:g} → 422", r.status_code == 422, f"got {r.status_code}")
r = client.post('/api/entries', json={'type':'fast','value':2,'carbs_g':0,'time':T0}, headers=H)
check("fast carbs_g=0 → 422", r.status_code == 422)

# --- batch: всички валидни → 200, всички записани ---
client.delete('/api/entries', headers=H)
batch = {'entries': [
    {'type':'bg','value':6.7,'time':T0,'notes':'преди хранене'},
    {'type':'meal','value':3,'time':T0},
    {'type':'fast','value':4.5,'time':T0},
]}
r = client.post('/api/entries/batch', json=batch, headers=H)
check("batch 3 валидни → 200", r.status_code == 200, r.text[:200])
check("batch: count=3", r.json().get('count') == 3)
check("batch: 3 реда в базата", n_entries() == 3, str(n_entries()))

# --- повторение на същия batch (retry) → 200, без дубли ---
r = client.post('/api/entries/batch', json=batch, headers=H)
check("batch retry → 200", r.status_code == 200, r.text[:200])
check("batch retry: всички duplicate=true", all(e.get('duplicate') for e in r.json().get('entries', [])))
check("batch retry: пак 3 реда", n_entries() == 3, str(n_entries()))

# --- корекция при 0 XE: КЗ + болус, БЕЗ meal ред (както го праща meal.html) ---
client.delete('/api/entries', headers=H)
r = client.post('/api/calc-dose', json={'bg': 12.5, 'xe': 0}, headers=H)
check("calc-dose 0 XE → 200 (корекция)", r.status_code == 200, f"got {r.status_code}")
T2 = '2027-01-05T08:00:00+00:00'
r = client.post('/api/entries/batch', json={'entries': [
    {'type':'bg','value':12.5,'time':T2,'notes':'корекция'},
    {'type':'fast','value':2,'time':T2,'notes':'за корекция (авто-калк)'}]}, headers=H)
check("0 XE: КЗ + корекционен болус → 200", r.status_code == 200, r.text[:200])
rows = client.get('/api/entries', headers=H).json()
check("0 XE: 2 реда (bg + fast)", sorted(e['type'] for e in rows) == ['bg', 'fast'], str([e['type'] for e in rows]))
check("0 XE: няма meal ред", not any(e['type'] == 'meal' for e in rows))

# --- невалиден 2-ри елемент → 422, НИЩО не е записано ---
client.delete('/api/entries', headers=H)
T1 = '2027-01-04T08:00:00+00:00'
r = client.post('/api/entries/batch', json={'entries': [
    {'type':'bg','value':6.7,'time':T1}, {'type':'meal','value':0,'time':T1}, {'type':'fast','value':3,'time':T1}]}, headers=H)
check("batch с невалиден meal → 422", r.status_code == 422, f"got {r.status_code}")
check("batch 422: message сочи елемента (entries.1)", 'entries.1' in r.json().get('message',''), r.json().get('message'))
check("batch 422: 0 реда (няма частичен запис)", n_entries() == 0, str(n_entries()))

# --- лошо време на 3-ти елемент → 400, НИЩО не е записано ---
r = client.post('/api/entries/batch', json={'entries': [
    {'type':'bg','value':6.7,'time':T1}, {'type':'meal','value':2,'time':T1}, {'type':'fast','value':3,'time':'not-a-date'}]}, headers=H)
check("batch с лошо време → 400", r.status_code == 400, f"got {r.status_code}")
check("batch 400: detail сочи entries.2", 'entries.2' in str(r.json().get('detail','')), r.text[:200])
check("batch 400: 0 реда (няма частичен запис)", n_entries() == 0, str(n_entries()))

# --- DB грешка по средата → rollback на вече вмъкнатите ---
import sqlite3 as _sq
_orig = app_mod._insert_entry
_calls = {'n': 0}
def _boom(c, e, t, mt):
    _calls['n'] += 1
    if _calls['n'] == 2:
        raise _sq.OperationalError("simulated failure mid-batch")
    return _orig(c, e, t, mt)
app_mod._insert_entry = _boom
try:
    c_raise = TestClient(app_mod.app, raise_server_exceptions=False)
    r = c_raise.post('/api/entries/batch', json={'entries': [
        {'type':'bg','value':6.7,'time':T1}, {'type':'meal','value':2,'time':T1}]}, headers=H)
finally:
    app_mod._insert_entry = _orig
check("batch: грешка по средата → 500", r.status_code == 500, f"got {r.status_code}")
check("batch: rollback — 0 реда", n_entries() == 0, str(n_entries()))

# --- празен / твърде голям batch ---
r = client.post('/api/entries/batch', json={'entries': []}, headers=H)
check("batch празен → 422", r.status_code == 422)
r = client.post('/api/entries/batch', json={'entries': [{'type':'bg','value':5,'time':f'2027-02-01T{i:02d}:00:00'} for i in range(11)]}, headers=H)
check("batch 11 елемента → 422 (max 10)", r.status_code == 422)
r = TestClient(app_mod.app).post('/api/entries/batch', json=batch)
check("batch без auth → 401", r.status_code == 401, f"got {r.status_code}")

# --- калкулатор: BG > 30 (вероятно mg/dL) не дава доза ---
r = client.post('/api/calc-dose', json={'bg': 95, 'xe': 3}, headers=H)
check("calc-dose bg=95 → 422 (не смята доза от mg/dL)", r.status_code == 422, f"got {r.status_code}")
r = client.post('/api/calc-dose', json={'bg': 7, 'xe': 3}, headers=H)
check("calc-dose bg=7 → 200", r.status_code == 200, f"got {r.status_code}")
r = client.post('/api/calc-evening?bg=95', headers=H)
check("calc-evening bg=95 → 422", r.status_code == 422, f"got {r.status_code}")
client.delete('/api/entries', headers=H)


# ========== 14. A1: МИГРАЦИЯ ОТ UNIQUE(type,time) ==========
section("14. A1 — миграция на dedup индекса върху реална P0 схема")
old_path = f'{TEST_DIR}/p0_schema.db'
conn = sqlite3.connect(old_path)
conn.execute("""CREATE TABLE entries (id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL,
    value REAL NOT NULL, time TEXT NOT NULL, notes TEXT DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, meal_time TEXT, carbs_g REAL, meta TEXT)""")
conn.execute("CREATE UNIQUE INDEX idx_entries_type_time ON entries(type, time)")
for i in range(30):
    conn.execute("INSERT INTO entries (type,value,time,notes,meta) VALUES (?,?,?,?,?)",
                 ("bg", 5 + i * 0.1, f"2026-05-01T{i // 60:02d}:{i % 60:02d}:00+00:00", "[CGM]", None))
conn.commit()
before = [tuple(r) for r in conn.execute("SELECT id,type,value,time,notes,meta FROM entries ORDER BY id")]
conn.close()
os.environ['DIABET_DB'] = old_path
os.environ['DIABET_SECRET_FILE'] = f'{TEST_DIR}/.jwt_secret_a1'
if 'app' in sys.modules:
    del sys.modules['app']
import app as app_a1
c_a1 = TestClient(app_a1.app)
conn = sqlite3.connect(old_path)
idx = {r[1] for r in conn.execute("PRAGMA index_list(entries)")}
after = [tuple(r) for r in conn.execute("SELECT id,type,value,time,notes,meta FROM entries ORDER BY id")]
conn.close()
check("A1 миграция: старият UNIQUE(type,time) е махнат", 'idx_entries_type_time' not in idx, idx)
check("A1 миграция: idx_entries_dedup е създаден", 'idx_entries_dedup' in idx, idx)
check("A1 миграция: нито един ред не е променен", before == after, f"{len(before)} vs {len(after)}")
HA1 = {'X-API-Key': os.environ.get('DIABET_API_KEY', '')}
r = c_a1.post('/api/entries', json={'type':'bg','value':9.9,'time':'2026-05-01T00:00:00+00:00'}, headers=HA1)
check("A1 миграция: нова стойност в заета минута → нов ред", r.status_code == 200 and r.json().get('duplicate') is None, r.text[:150])
r = c_a1.post('/api/entries', json={'type':'bg','value':5.0,'time':'2026-05-01T00:00:00+00:00','notes':'[CGM]'}, headers=HA1)
check("A1 миграция: CGM re-push на стар ред → duplicate", r.json().get('duplicate') is True, r.text[:150])


# ========== 15. A2: БЕЗ ТИХО ОРЯЗВАНЕ НА 20k ==========
section("15. A2 — /api/entries не реже тихо при голям обем")
conn = sqlite3.connect(old_path)
conn.execute("DELETE FROM entries")
base = datetime(2025, 1, 1, tzinfo=timezone.utc)
conn.executemany("INSERT INTO entries (type,value,time,notes) VALUES ('bg',?,?,'[CGM]')",
                 [(5 + (i % 50) / 10, (base + timedelta(minutes=5 * i)).isoformat()) for i in range(25000)])
conn.commit(); conn.close()
oldest = base.isoformat()
r = c_a1.get('/api/entries', headers=HA1)
rows = r.json()
check("A2: без limit → всички 25000 реда", len(rows) == 25000, len(rows))
check("A2: най-старият запис е включен", rows[-1]['time'] == oldest, rows[-1]['time'] if rows else None)
check("A2: без limit → няма X-Truncated", 'x-truncated' not in r.headers)
r = c_a1.get('/api/entries?limit=0', headers=HA1)
check("A2: limit=0 → всички", len(r.json()) == 25000, len(r.json()))
r = c_a1.get('/api/entries?limit=100', headers=HA1)
check("A2: limit=100 → 100 реда", len(r.json()) == 100)
check("A2: limit=100 → X-Truncated: true", r.headers.get('x-truncated') == 'true', dict(r.headers))
check("A2: limit=100 → X-Total-Count: 25000", r.headers.get('x-total-count') == '25000', dict(r.headers))
r = c_a1.get('/api/entries?limit=30000', headers=HA1)
check("A2: limit над общия брой → X-Truncated: false", r.headers.get('x-truncated') == 'false')
r = c_a1.get('/api/entries?from=2025-01-01&to=2025-01-02', headers=HA1)
check("A2: стар период (from/to) → най-старите редове", len(r.json()) == 576 and r.json()[-1]['time'] == oldest, len(r.json()))
r = c_a1.get('/api/entries?limit=-1', headers=HA1)
check("A2: limit=-1 → 422", r.status_code == 422)
r = c_a1.get('/api/export', headers=HA1)
check("A2: export съдържа всички 25000 bg", len(r.json().get('bg', [])) == 25000)


# ========== 16. P5: CACHE HEADERS ==========
section("16. P5 — статиката се ревалидира (no-cache), API не се пипа")
r = c_a1.get('/static/i18n.js')
check("/static/i18n.js → Cache-Control: no-cache", r.headers.get('cache-control') == 'no-cache', dict(r.headers))
r = c_a1.get('/')
check("/ (index.html) → Cache-Control: no-cache", r.headers.get('cache-control') == 'no-cache')
r = c_a1.get('/api/health')
check("/api/health → без no-cache", r.headers.get('cache-control') != 'no-cache')


# ========== 17. C1: CGM SYNC ГРЕШКИ ==========
section("17. C1 — CGM sync: ясно съобщение, без тих провал, без секрет")
for k in ('JUGGLUCO_HOST', 'JUGGLUCO_API_SECRET'):
    os.environ.pop(k, None)
r = c_a1.post('/api/cgm-sync', headers=HA1)
check("cgm-sync без конфиг → 502", r.status_code == 502, r.status_code)
check("cgm-sync без конфиг → 'not configured'", 'not configured' in r.json().get('detail', ''), r.text[:200])
os.environ['JUGGLUCO_HOST'] = '127.0.0.1'; os.environ['JUGGLUCO_PORT'] = '9'   # discard port: nothing listens
os.environ['JUGGLUCO_API_SECRET'] = 'secret-probe-xyz'; os.environ['DIABET_API_KEY'] = os.environ.get('DIABET_API_KEY') or 'k'
r = c_a1.post('/api/cgm-sync', headers=HA1)
d = r.json().get('detail', '')
check("cgm-sync недостъпен телефон → 502", r.status_code == 502, r.status_code)
check("cgm-sync недостъпен телефон → 'not reachable'", 'not reachable' in d, d)
check("cgm-sync грешка → без '[info] requesting'", '[info]' not in d, d)
check("cgm-sync грешка → секретът не изтича", 'secret-probe-xyz' not in r.text, d)
for k in ('JUGGLUCO_HOST', 'JUGGLUCO_PORT', 'JUGGLUCO_API_SECRET'):
    os.environ.pop(k, None)


# ========== 18. C1: CGM SYNC УСПЕХ — обобщение ==========
section("18. C1 — успешен sync показва и CGM, и MBG")
import subprocess as _sp
class _R:
    returncode = 0
    stdout = "[info] incremental pull\n[done] CGM: pushed 3/3 entries. watermark updated\n[info] mbg\n[done] MBG: no new meter readings\n"
    stderr = ""
_orig_run = _sp.run
_sp.run = lambda *a, **k: _R()
try:
    r = c_a1.post('/api/cgm-sync', headers=HA1)
finally:
    _sp.run = _orig_run
summ = r.json().get('summary', '')
check("успешен sync → 200", r.status_code == 200, r.status_code)
check("успешен sync → обобщението има CGM и MBG", 'CGM: pushed 3/3' in summ and 'MBG' in summ, summ)


# ========== 19. P4: ЕПИЗОДИ В ОТЧЕТА ==========
section("19. P4 — хипо/хипер епизоди (15 мин), глюкомер наблизо")
c_a1.delete('/api/entries', headers=HA1)
D = '2026-03-10'
def post(v, hm, notes='[CGM]', meta=None):
    body = {'type':'bg','value':v,'time':f'{D}T{hm}:00+00:00','notes':notes}
    if meta: body['meta'] = meta
    r = c_a1.post('/api/entries', json=body, headers=HA1); assert r.status_code == 200, r.text
post(3.5, '08:00'); post(3.2, '08:05'); post(2.8, '08:07'); post(3.6, '08:12')      # ep1 (gaps ≤ 15)
post(3.1, '08:10', notes='', meta={'source':'own'})                                  # meter inside ep1
post(3.0, '08:09', notes='', meta={'source':'cgm_manual'})                           # cgm_manual ≠ meter
post(6.0, '08:20')                                                                   # back in range
post(3.4, '08:40')                                                                   # ep2 (28 min gap)
post(15.0, '12:00'); post(16.2, '12:10'); post(14.5, '12:24')                        # hyper ep (gaps ≤ 15)
post(17.0, '18:00')                                                                  # hyper ep2
rep = c_a1.get(f'/api/report?from={D}&to={D}', headers=HA1).json()
hy = rep['hypo']; hp = rep['hyper']
check("P4: хипо епизоди = 2 (не 7 показания)", hy.get('episode_count') == 2, hy.get('episode_count'))
check("P4: старите полета са непроменени (count_total = показания)", hy['count_total'] == 7, hy['count_total'])
check("P4: тежки епизоди (<3.0) = 1", hy.get('episode_count_severe') == 1, hy.get('episode_count_severe'))
ep1 = next(e for e in hy['episodes'] if e['start'].startswith(f'{D}T08:00'))
check("P4: еп.1 начало 08:00, край 08:12, 12 мин", ep1['end'].startswith(f'{D}T08:12') and ep1['duration_min'] == 12, ep1)
check("P4: еп.1 най-ниска 2.8", ep1['worst_value'] == 2.8, ep1)
check("P4: еп.1 глюкомер = 3.1 (own), не cgm_manual 3.0", ep1['meter'] and ep1['meter']['value'] == 3.1, ep1['meter'])
check("P4: глюкомер +3 мин от най-ниската", ep1['meter'] and ep1['meter']['minutes_from_worst'] == 3, ep1['meter'])
ep2 = next(e for e in hy['episodes'] if e['start'].startswith(f'{D}T08:40'))
check("P4: еп.2 без глюкомер наблизо", ep2['meter'] is None, ep2)
check("P4: хипер епизоди = 2", hp.get('episode_count') == 2, hp.get('episode_count'))
hp1 = next(e for e in hp['episodes'] if e['start'].startswith(f'{D}T12:00'))
check("P4: хипер еп.1 връх 16.2, 3 показания", hp1['worst_value'] == 16.2 and hp1['readings'] == 3, hp1)
c_a1.delete('/api/entries', headers=HA1)
rep = c_a1.get(f'/api/report?from={D}&to={D}', headers=HA1).json()
check("P4: празен период → 0 епизода, без грешка", rep['hypo']['episode_count'] == 0 and rep['hypo']['episodes'] == [])
# смесени времена: без отместване (API го приема) + с отместване в същия период
c_a1.post('/api/entries', json={'type':'bg','value':3.3,'time':f'{D}T09:00:00'}, headers=HA1)          # naive
c_a1.post('/api/entries', json={'type':'bg','value':3.1,'time':f'{D}T09:05:00+00:00'}, headers=HA1)   # aware
c_a1.post('/api/entries', json={'type':'bg','value':3.0,'time':f'{D}T09:07:00Z','notes':'','meta':{'source':'own'}}, headers=HA1)
r = c_a1.get(f'/api/report?from={D}&to={D}', headers=HA1)
check("P4: смесени naive/aware времена → отчетът не гърми (200)", r.status_code == 200, r.status_code)
check("P4: смесени времена → 1 епизод", r.status_code == 200 and r.json()['hypo']['episode_count'] == 1, r.text[:200])
c_a1.delete('/api/entries', headers=HA1)


# ========== 20. D: КАЛКУЛАТОРИ — characterization (текущо поведение, НЕ се променя) ==========
section("20. Калкулатори спрямо DEFAULT_RULES (закрепва поведението)")
c_a1.delete('/api/entries', headers=HA1)          # без скорошен болус → без stacking warning
st = c_a1.get('/api/settings', headers=HA1).json()
check("settings: I:C 3.0 / 2.0 под 5.0, hypo 4.0, evening 15 U", (st['ic_ratio_normal'], st['ic_ratio_low_bg'], st['ic_low_bg_threshold'], st['hypo_threshold'], st['evening_slow_dose']) == (3.0, 2.0, 5.0, 4.0, 15.0), st)
def dose(bg, xe):
    return c_a1.post('/api/calc-dose', json={'bg': bg, 'xe': xe}, headers=HA1).json()
d = dose(7.0, 3);   check("7.0 / 3 XE → 9 U (3×3.0, без корекция)", d['recommended_units'] == 9 and d['correction_units'] == 0, d)
d = dose(4.5, 2);   check("4.5 / 2 XE → 4 U (I:C 2.0 под 5.0)", d['recommended_units'] == 4 and d['ic_ratio'] == 2.0, d)
d = dose(11.0, 2);  check("11.0 / 2 XE → 7 U (6 + 1 корекция 10–13)", d['recommended_units'] == 7 and d['correction_units'] == 1, d)
d = dose(14.0, 0);  check("14.0 / 0 XE → 2 U (корекция 13–16)", d['recommended_units'] == 2, d)
d = dose(10.0, 1);  check("10.0 граница → корекция 1 (min включен)", d['correction_units'] == 1, d)
d = dose(13.0, 0);  check("13.0 граница → корекция 2 (следващ диапазон)", d['correction_units'] == 2, d)
d = dose(3.9, 3);   check("3.9 < 4.0 → блокирано, 0 U", d['blocked'] is True and d['recommended_units'] == 0, d)
d = dose(4.0, 3);   check("4.0 = праг → не е блокирано", d['blocked'] is False, d)
d = dose(16.0, 6);  check("16.0 / 6 XE → 20 U, кетон warning (≥15)", d['recommended_units'] == 20 and any(w['level'] == 'danger' for w in d['warnings']), d)
d = dose(16.0, 7);  check("> 20 U → warning", any('20 U' in w['message'] for w in d['warnings']), d)
c_a1.post('/api/entries', json={'type':'fast','value':3,'time':datetime.now(timezone.utc).isoformat()}, headers=HA1)
d = dose(7.0, 1);   check("скорошен болус → stacking warning", any('stacking' in w['message'] for w in d['warnings']), d)
e = c_a1.post('/api/calc-evening?bg=5.5', headers=HA1).json()
check("вечер 5.5 → 15 U + снак (≤ 6.0)", e['slow_dose'] == 15 and e['snack_recommended'] is True, e)
e = c_a1.post('/api/calc-evening?bg=8.0', headers=HA1).json()
check("вечер 8.0 → 15 U без снак", e['slow_dose'] == 15 and e['snack_recommended'] is False, e)
e = c_a1.post('/api/calc-evening?bg=3.5', headers=HA1).json()
check("вечер 3.5 → блокирано, 0 U", e['blocked'] is True and e['slow_dose'] == 0, e)
# кодове за превод на клиничните съобщения (текстът на сървъра е непроменен)
d = dose(3.5, 3); check("код hypo_block + params, BG текстът е същият", d.get('code') == 'hypo_block' and d['params'] == {'bg': 3.5, 'thr': 4.0} and d['message'].startswith('Хипогликемия (BG 3.5 < 4.0)'), d)
d = dose(16.0, 7); codes = {w.get('code') for w in d['warnings']}
check("кодове ketones_check, dose_over_20, stacking", {'ketones_check', 'dose_over_20', 'stacking'} <= codes, codes)
check("breakdown_params = числата от breakdown", d['breakdown_params'] == {'xe': 7, 'ic': 3.0, 'corr': 2.0, 'total': 23.0}, d.get('breakdown_params'))
e = c_a1.post('/api/calc-evening?bg=3.5', headers=HA1).json()
check("код evening_hypo", e.get('code') == 'evening_hypo' and e['params'] == {'bg': 3.5}, e)
c_a1.delete('/api/entries', headers=HA1)


# ========== 21. E/F: настройки reset, timezone, дневни профили ==========
section("21. Настройки reset, timezone get/set/reset, дневни профили")
r = c_a1.put('/api/settings', json={'xe_grams_carbs': 10}, headers=HA1)
check("settings PUT xe 10 → 200", r.status_code == 200 and c_a1.get('/api/settings', headers=HA1).json()['xe_grams_carbs'] == 10)
r = c_a1.post('/api/settings/reset', headers=HA1)
check("settings reset → xe 12 (default)", r.status_code == 200 and c_a1.get('/api/settings', headers=HA1).json()['xe_grams_carbs'] == 12.0)
tz0 = c_a1.get('/api/timezone', headers=HA1).json()
r = c_a1.put('/api/timezone', json={'timezone': 'Europe/Berlin'}, headers=HA1)
check("timezone PUT Europe/Berlin → активна", r.status_code == 200 and r.json()['timezone'] == 'Europe/Berlin', r.text)
r = c_a1.put('/api/timezone', json={'timezone': 'Mars/Olympus'}, headers=HA1)
check("timezone невалидна → 400", r.status_code == 400)
r = c_a1.delete('/api/timezone', headers=HA1)
check("timezone reset → default", r.json()['timezone'] == tz0['default'], r.text)
r = c_a1.put('/api/day-profiles/2026-03-01', json={'profile': 'slow', 'notes': 'n'}, headers=HA1)
check("day-profile PUT → 200", r.status_code == 200, r.text[:150])
r = c_a1.get('/api/day-profiles', headers=HA1)
check("day-profile в списъка", r.status_code == 200 and any(d['date'] == '2026-03-01' for d in r.json()), r.text[:150])
r = c_a1.put('/api/day-profiles/2026-13-45', json={'profile': 'slow'}, headers=HA1)
check("day-profile невалиден ден → 400", r.status_code == 400, r.status_code)
r = c_a1.delete('/api/day-profiles/2026-03-01', headers=HA1)
check("day-profile DELETE → 200", r.status_code == 200)
r = c_a1.delete('/api/day-profiles/2026-03-01', headers=HA1)
check("day-profile DELETE втори път → 404", r.status_code == 404)


# ========== 22. carbs_g / meal_time в отчета ==========
section("22. carbs_g и meal_time стигат до отчета; стари редове без тях не гърмят")
c_a1.delete('/api/entries', headers=HA1)
D2 = '2026-04-02'
r = c_a1.post('/api/entries/batch', json={'entries': [
    {'type':'bg','value':7.2,'time':f'{D2}T12:15:00+00:00','notes':'преди: овес'},
    {'type':'meal','value':3,'time':f'{D2}T12:15:00+00:00','notes':'овес','carbs_g':36,'meal_time':f'{D2}T12:00:00+00:00'},
    {'type':'fast','value':3,'time':f'{D2}T12:15:00+00:00','notes':'за 3 XE','meal_time':f'{D2}T12:00:00+00:00'}]}, headers=HA1)
check("batch с carbs_g + meal_time → 200", r.status_code == 200, r.text[:200])
c_a1.post('/api/entries', json={'type':'meal','value':2,'time':f'{D2}T18:00:00+00:00','notes':'стар запис ~24g carbs'}, headers=HA1)  # old style
rep = c_a1.get(f'/api/report?from={D2}&to={D2}', headers=HA1).json()
m = {e['notes']: e for e in rep['meals']['entries']}
check("отчет: хранене с carbs_g 36 и meal_time", m['овес']['carbs_g'] == 36 and m['овес']['meal_time'].startswith(f'{D2}T12:00'), m.get('овес'))
check("отчет: стар запис → carbs_g/meal_time = None", m['стар запис ~24g carbs']['carbs_g'] is None and m['стар запис ~24g carbs']['meal_time'] is None)
check("отчет: carbs_total_g = 36 от 1 хранене", rep['meals']['carbs_total_g'] == 36 and rep['meals']['carbs_entries'] == 1, rep['meals'])
n_ = {e['notes']: e for e in rep['notes']}
check("отчет notes: fast носи meal_time", n_['за 3 XE']['meal_time'].startswith(f'{D2}T12:00'), n_.get('за 3 XE'))
c_a1.delete('/api/entries', headers=HA1)


# ========== 23. Калкулатор от активния профил (флаг, по подразбиране ИЗКЛ.) ==========
section("23. calc от профил: флаг изкл. = старо поведение; вкл. = CR/ISF от профила")
c_a1.delete('/api/entries', headers=HA1)
check("флагът е изключен по подразбиране", app_a1.CALC_FROM_PROFILE is False)
seg = app_a1._segment_value
S4 = [{'from':'00:00','value':4},{'from':'08:00','value':3},{'from':'11:00','value':3.5},{'from':'21:00','value':3.5}]
check("ISF 07:59 → 4, 08:00 → 3, 10:59 → 3, 11:00 → 3.5, 23:30 → 3.5",
      [seg(S4,'07:59'), seg(S4,'08:00'), seg(S4,'10:59'), seg(S4,'11:00'), seg(S4,'23:30')] == [4,3,3,3.5,3.5])
check("сегменти от 06:00 → 05:00 взима последния (през полунощ)", seg([{'from':'06:00','value':2},{'from':'20:00','value':5}], '05:00') == 5)
check("празни сегменти → None", seg([], '10:00') is None)
r = c_a1.post('/api/profiles', json={'name':'QA const', 'active_from':'2020-01-01', 'basal':[0.5]*24,
              'isf':[{'from':'00:00','value':3}], 'cr':[{'from':'00:00','value':12}], 'notes':''}, headers=HA1)
check("профил CR 12 g/U, ISF 3 → създаден", r.status_code == 200, r.text[:150])
d = dose(7.0, 3)
check("флаг ИЗКЛ. → старото: 7.0/3 XE = 9 U, източник settings", d['recommended_units'] == 9 and d['source']['kind'] == 'settings', d)
check("флаг ИЗКЛ. → няма breakdown_key/iob_units (отговорът е като преди)", 'breakdown_key' not in d and 'iob_units' not in d, d)
d2 = c_a1.post('/api/calc-dose', json={'bg': 7.0, 'xe': 3, 'carbs_g': 30}, headers=HA1).json()
check("флаг ИЗКЛ. + carbs_g → carbs_g се игнорира (9 U)", d2['recommended_units'] == 9 and d2['breakdown_params'] == d['breakdown_params'], d2)
check("настройки: цел за корекция 7.0, DIA 3.5 ч, 1 XE = 12 g", app_a1.DEFAULT_RULES['correction_target_bg'] == 7.0
      and app_a1.DEFAULT_RULES['iob_dia_hours'] == 3.5 and app_a1.DEFAULT_RULES['xe_grams_carbs'] == 12.0)
def dose_g(bg, xe, g):
    return c_a1.post('/api/calc-dose', json={'bg': bg, 'xe': xe, 'carbs_g': g}, headers=HA1).json()
def put_fast(u, minutes_ago, naive=False):
    t = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    ts = t.strftime('%Y-%m-%dT%H:%M:%S') if naive else t.isoformat()
    with app_a1.db() as c:
        c.execute("INSERT INTO entries (type, value, time) VALUES ('fast', ?, ?)", (u, ts))
def clear_entries():
    with app_a1.db() as c:
        c.execute("DELETE FROM entries")
fr = app_a1._iob_fraction
check("IOB крива: 1 при t=0, 0 при DIA и след DIA", fr(0, 210, 55) == 1.0 and fr(210, 210, 55) == 0 and fr(300, 210, 55) == 0)
vals = [fr(m, 210, 55) for m in range(0, 211, 15)]
check("IOB крива: монотонно намалява", all(x >= y for x, y in zip(vals, vals[1:])), vals)
check("IOB крива (DIA 3.5 ч, пик 55 мин): 1 ч ≈ 0.62, 2 ч ≈ 0.20, 3 ч ≈ 0.02", abs(fr(60, 210, 55) - 0.623) < 0.005 and abs(fr(120, 210, 55) - 0.199) < 0.005 and fr(180, 210, 55) < 0.05, (fr(60,210,55), fr(120,210,55)))
check("IOB крива: невалиден пик → линейна", abs(fr(105, 210, 150) - 0.5) < 1e-9)
check("линейна крива: 1 при 0, 0.5 при DIA/2, 0 при DIA", fr(0, 210, 55, 'linear') == 1 and abs(fr(105, 210, 55, 'linear') - 0.5) < 1e-9 and fr(210, 210, 55, 'linear') == 0)
check("по подразбиране кривата е линейна", app_a1.DEFAULT_RULES['iob_curve'] == 'linear')
app_a1.CALC_FROM_PROFILE = True
try:
    clear_entries()
    d = dose(7.0, 3)
    check("ВКЛ.: 3 XE при CR 12 → 3 U (1 U/XE), КЗ = цел 7.0 → корекция 0", d['ic_ratio'] == 1.0 and d['meal_units'] == 3.0 and d['correction_units'] == 0 and d['recommended_units'] == 3.0, d)
    check("ВКЛ.: източник = профил, цел 7.0", d['source']['kind'] == 'profile' and d['source']['cr_g_per_u'] == 12 and d['source']['isf'] == 3 and d['source']['target'] == 7.0, d['source'])
    check("ВКЛ.: breakdown_key + параметри", d.get('breakdown_key') == 'calc_breakdown_profile' and d['breakdown_params']['total'] == 3.0 and d['iob_units'] == 0, d)
    d = dose(10.0, 0); check("10 / 0 XE → (10−7)/3 = 1.0 U", d['recommended_units'] == 1.0 and d['correction_units'] == 1.0, d)
    d = dose(16.0, 0); check("16 / 0 XE → (16−7)/3 = 3.0 U", d['recommended_units'] == 3.0, d)
    d = dose(8.0, 0); check("8 / 0 XE → 0.35 U (стъпка 0.05)", d['recommended_units'] == 0.35, d)
    d = dose(5.5, 2); check("под целта: 5.5 / 2 XE → 2 − 0.5 = 1.5 U (обратна корекция)", d['correction_units'] == -0.5 and d['recommended_units'] == 1.5, d)
    d = dose(5.0, 1); check("5.0 / 1 XE → 1 − 0.65 = 0.35 U", d['correction_units'] == -0.65 and d['recommended_units'] == 0.35, d)
    d = dose(4.5, 0); check("под целта без храна: 4.5 / 0 XE → 0 U (никога отрицателна доза)", d['recommended_units'] == 0 and d['blocked'] is False, d)
    d = dose(3.5, 3); check("хипо блокът остава (< 4.0)", d['blocked'] is True and d['recommended_units'] == 0, d)
    d = dose(16.0, 2); check("кетонното предупреждение остава", any(w.get('code') == 'ketones_check' for w in d['warnings']), d)
    d = dose_g(7.0, 3, 36); check("грамове = XE: 36 g ≡ 3 XE → 3 U", d['recommended_units'] == 3.0 and d['source']['carbs_from'] == 'g', d)
    d = dose_g(7.0, 3, 30); check("грамове печелят: 3 XE + 30 g → 30/12 = 2.5 U", d['recommended_units'] == 2.5 and d['carbs_g_used'] == 30, d)
    d = dose_g(7.0, 2, 25); check("25 g → 2.08 → 2.1 U (стъпка 0.05)", d['recommended_units'] == 2.1, d)
    # IOB
    put_fast(1.0, 0.5)
    d = dose(13.0, 0); check("IOB 1.0 U: 13 / 0 XE → (13−7)/3 − 1.0 = 1.0 U", d['recommended_units'] == 1.0 and d['correction_raw_units'] == 2.0 and abs(d['iob_units'] - 1.0) < 0.02, d)
    check("IOB: предупреждението за скорошна доза остава", any(w.get('code') == 'stacking' for w in d['warnings']), d['warnings'])
    clear_entries(); put_fast(2.0, 0.5)
    d = dose(10.0, 0); check("IOB 2 U > корекция 1 U → корекция 0 (не отрицателна), показан използван IOB 1.0", d['correction_units'] == 0 and d['recommended_units'] == 0 and d['iob_used_units'] == 1.0 and d['breakdown_params']['iob'] == 1.0 and d['iob_units'] >= 1.98, d)
    d = dose(10.0, 2); check("IOB не намалява частта за храна: 10 / 2 XE с IOB 2 → 2 U", d['recommended_units'] == 2.0, d)
    d = dose(5.5, 2); check("IOB не задълбочава отрицателната корекция: 5.5 / 2 XE → 1.5 U, използван IOB 0", d['recommended_units'] == 1.5 and d['iob_used_units'] == 0 and d['breakdown_params']['iob'] == 0, d)
    clear_entries(); put_fast(3.0, 60)
    d = dose(16.0, 0)
    check("линейна IOB по подразбиране: 3 U преди 1 ч → 3 × (1 − 60/210) = 2.14", d['source']['iob_curve'] == 'linear' and abs(d['iob_units'] - 2.14) < 0.011, d)
    check("16 / 0 XE с IOB 2.14 → 3.0 − 2.14 = 0.85 U", d['recommended_units'] == 0.85, d)
    # settings edited through the API apply on the next calculation (no restart)
    r = c_a1.put('/api/settings', json={'iob_curve': 'exponential'}, headers=HA1)
    check("PUT iob_curve=exponential → 200", r.status_code == 200 and r.json()['iob_curve'] == 'exponential', r.text[:200])
    d = dose(16.0, 0)
    check("експоненциална от настройките: IOB = 3 × крива(60) ≈ 1.87", d['source']['iob_curve'] == 'exponential' and abs(d['iob_units'] - round(3 * fr(60, 210, 55), 2)) < 0.011, d)
    r = c_a1.put('/api/settings', json={'iob_curve': 'linear', 'iob_dia_hours': 2.0}, headers=HA1)
    d = dose(16.0, 0)
    check("DIA 2 ч от настройките: IOB 3 × (1 − 60/120) = 1.5", d['source']['dia_h'] == 2.0 and abs(d['iob_units'] - 1.5) < 0.011, d)
    clear_entries()
    r = c_a1.put('/api/settings', json={'correction_target_bg': 8.0}, headers=HA1)
    d = dose(14.0, 0); check("цел 8.0 от настройките: (14−8)/3 = 2.0 U", d['source']['target'] == 8.0 and d['recommended_units'] == 2.0, d)
    r = c_a1.put('/api/settings', json={'xe_grams_carbs': 10}, headers=HA1)
    d = dose(8.0, 3); check("1 XE = 10 g от настройките: 3 XE = 30 g ÷ 12 = 2.5 U", d['recommended_units'] == 2.5 and d['source']['g_per_xe'] == 10, d)
    for bad in ({'correction_target_bg': 20}, {'correction_target_bg': 2}, {'iob_dia_hours': 12}, {'iob_curve': 'foo'}):
        r = c_a1.put('/api/settings', json=bad, headers=HA1)
        check(f"невалидно {bad} → 422", r.status_code == 422, r.status_code)
    st = c_a1.get('/api/settings', headers=HA1).json()
    check("GET /api/settings връща новите полета", st['correction_target_bg'] == 8.0 and st['iob_dia_hours'] == 2.0 and st['iob_curve'] == 'linear', st)
    r = c_a1.post('/api/settings/reset', headers=HA1)
    st = r.json(); check("reset → цел 7.0, DIA 3.5, линейна, 12 g", st['correction_target_bg'] == 7.0 and st['iob_dia_hours'] == 3.5 and st['iob_curve'] == 'linear' and st['xe_grams_carbs'] == 12, st)
    clear_entries(); put_fast(3.0, 210); put_fast(3.0, 400)
    d = dose(13.0, 0); check("IOB на/след DIA (3.5 ч) → 0", d['iob_units'] == 0 and d['recommended_units'] == 2.0, d)
    clear_entries(); put_fast(5.0, -60)
    d = dose(13.0, 0); check("доза с бъдещо време → игнорира се", d['iob_units'] == 0, d)
    clear_entries(); put_fast(1.0, 30, naive=True)
    d = dose(13.0, 0); check("наивно време (без зона = UTC) → броено, без грешка", 0.8 < d['iob_units'] < 1.0, d)
    clear_entries()
    # profile without ISF → full old behaviour
    r = c_a1.post('/api/profiles', json={'name':'QA no-isf', 'active_from':'2021-01-01', 'basal':[0.5]*24,
                  'isf':[], 'cr':[{'from':'00:00','value':12}], 'notes':''}, headers=HA1)
    d = dose(7.0, 3); check("профил без ISF → изцяло старото поведение (9 U)", d['recommended_units'] == 9 and d['source']['kind'] == 'settings', d)
    # same-day tie → newest row; calculator and /api/profiles/active agree
    for nm in ('QA tie A', 'QA tie B'):
        c_a1.post('/api/profiles', json={'name':nm, 'active_from':'2022-01-01', 'basal':[0.5]*24,
                  'isf':[{'from':'00:00','value':3}], 'cr':[{'from':'00:00','value':12}], 'notes':''}, headers=HA1)
    act = c_a1.get('/api/profiles/active', headers=HA1).json()['active']
    d = dose(7.0, 1)
    check("един и същ ден → по-новият; калкулаторът = /api/profiles/active", act['name'] == 'QA tie B' and d['source']['name'] == 'QA tie B', (act['name'], d['source']))
finally:
    app_a1.CALC_FROM_PROFILE = False
for p_ in c_a1.get('/api/profiles', headers=HA1).json():
    c_a1.delete(f"/api/profiles/{p_['id']}", headers=HA1)
app_a1.CALC_FROM_PROFILE = True
try:
    d = dose(7.0, 3); check("флаг ВКЛ., но няма профил → fallback към settings (9 U)", d['recommended_units'] == 9 and d['source']['kind'] == 'settings', d)
finally:
    app_a1.CALC_FROM_PROFILE = False


# ========== FINAL REPORT ==========
print("\n" + "="*60)
print(f"РЕЗУЛТАТ: {PASSED} passed, {FAILED} failed")
print("="*60)
if FAILURES:
    print("\nПРОВАЛИ:")
    for f in FAILURES:
        print(f"  ✗ {f}")

# Cleanup
shutil.rmtree(TEST_DIR, ignore_errors=True)
sys.exit(0 if FAILED == 0 else 1)

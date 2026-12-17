"""Timetable engine for smartschedule (pure Python, no external solver needed).

Hard rules the engine guarantees for every schedule it returns:
1. A teacher is never in two classes in the same period.
2. A class is never in two lessons in the same period.
3. No gaps ("windows"): every class's day is filled from period 1 to its last lesson.
4. Every lesson is placed exactly `count` times per week.
5. An absent teacher is never scheduled on a day they are absent. Their lessons are
   moved to other days where possible, otherwise a free teacher covers them
   (same subject first, then any free teacher).

`validate_schedule` re-checks all of this independently of the solver.
"""
import random
from collections import defaultdict

DAY_ORDER = ["ორშაბათი", "სამშაბათი", "ოთხშაბათი", "ხუთშაბათი", "პარასკევი"]
PERIODS_PER_DAY = 7
NODE_LIMIT = 6000

_ROMAN = {
    "xii": 12, "xi": 11, "x": 10, "ix": 9, "viii": 8, "vii": 7,
    "vi": 6, "v": 5, "iv": 4, "iii": 3, "ii": 2, "i": 1,
}


class ScheduleError(Exception):
    pass


class _Fail(Exception):
    pass


def _norm(s):
    return (s or "").strip().lower()


def _class_sort_key(name):
    s = _norm(name)
    for r, val in sorted(_ROMAN.items(), key=lambda x: -len(x[0])):
        if s == r or (s.startswith(r) and not s[len(r)].isalnum()):
            return (0, val, s[len(r):].strip())
    i = 0
    while i < len(s) and s[i].isdigit():
        i += 1
    if i > 0:
        return (0, int(s[:i]), s[i:].strip())
    return (1, 999, s)


def parse_extra_text(text, teachers, days):
    """Very small rule-based reader for a free-text note such as
    'ნინო ბერიძე ოთხშაბათს არ მოდის' -> [{'teacher_id': ..., 'days': ['ოთხშაბათი']}].
    Georgian words are declined, so we match on word stems."""
    t = _norm(text)
    if not t:
        return []
    found_days = [d for d in days if d[:-1].lower() in t]
    found = []
    for tc in teachers:
        for tok in _norm(tc["name"]).split():
            if len(tok) >= 4 and tok[: max(3, len(tok) - 2)] in t:
                found.append(tc["id"])
                break
    return [{"teacher_id": tid, "days": found_days} for tid in found]


def normalize_absences(absences, teachers, days):
    out = {}
    for a in absences or []:
        tid = a.get("teacher_id")
        if tid not in teachers:
            continue
        ds = {d for d in (a.get("days") or []) if d in days} or set(days)
        out.setdefault(tid, set()).update(ds)
    return out


def build_schedule(school, absences=None, seed=7, attempts=600):
    days = [d for d in DAY_ORDER if d in (school.get("weekdays") or DAY_ORDER)]
    if not days:
        raise ScheduleError("აირჩიეთ მინიმუმ ერთი სამუშაო დღე.")
    teachers = {t["id"]: t for t in school.get("teachers", [])}
    lessons = list(school.get("lessons") or [])
    if not lessons and school.get("schedule"):
        grouped = {}
        for idx, r in enumerate(school["schedule"]):
            key = (r.get("gradeName"), r.get("subject"), r.get("teacherId"))
            if key not in grouped:
                grouped[key] = {
                    "id": r.get("lessonId") or f"auto_{idx}",
                    "gradeName": r.get("gradeName"),
                    "subject": r.get("subject"),
                    "teacherId": r.get("teacherId"),
                    "count": 0,
                    "preferredDays": [],
                }
            grouped[key]["count"] += 1
        lessons = list(grouped.values())

    if not lessons:
        raise ScheduleError("ჯერ დაამატეთ გაკვეთილები.")
    absent = normalize_absences(absences, teachers, days)
    P = PERIODS_PER_DAY

    units = []
    per_grade = defaultdict(int)
    for l in lessons:
        pref = {d for d in (l.get("preferredDays") or []) if d in days}
        for _ in range(int(l.get("count", 1))):
            units.append({
                "lid": l["id"], "grade": l["gradeName"], "subject": l["subject"],
                "orig": l["teacherId"], "pref": pref,
            })
        per_grade[l["gradeName"]] += int(l.get("count", 1))
    grades = sorted(per_grade, key=_class_sort_key)
    for g, n in per_grade.items():
        if n > len(days) * P:
            raise ScheduleError(
                f"{g} კლასს {n} გაკვეთილი აქვს, ხოლო {len(days)} დღეში მაქსიმუმ {len(days) * P} ეტევა."
            )
    by_grade = defaultdict(list)
    for u in units:
        by_grade[u["grade"]].append(u)

    def candidates(u, day, rng, relax):
        orig = u["orig"]
        orig_ok = orig in teachers and day not in absent.get(orig, ())
        if orig_ok and not relax:
            return [orig]
        pool = [t for t in teachers if t != orig and day not in absent.get(t, ())]
        same = [t for t in pool if _norm(teachers[t]["subject"]) == _norm(u["subject"])]
        other = [t for t in pool if t not in same]
        rng.shuffle(same)
        rng.shuffle(other)
        return ([orig] if orig_ok else []) + same + other

    def attempt(rng, relax):
        day_units = {g: {d: [] for d in days} for g in grades}
        t_day = defaultdict(int)
        for g in grades:
            us = by_grade[g][:]
            rng.shuffle(us)
            us.sort(key=lambda u: len(u["pref"]) or len(days))
            load = {d: 0 for d in days}
            seen = defaultdict(int)
            for u in us:
                allowed = u["pref"] or set(days)
                opts = [d for d in days if d in allowed and load[d] < P and candidates(u, d, rng, True)]
                if not opts:
                    return None

                def score(d):
                    orig_ok = u["orig"] in teachers and d not in absent.get(u["orig"], ())
                    return (seen[(u["lid"], d)] * 3 + load[d] + (0 if orig_ok else 2.5)
                            + 0.35 * t_day[(u["orig"], d)] + rng.random() * 0.9)

                d = min(opts, key=score)
                day_units[g][d].append(u)
                load[d] += 1
                seen[(u["lid"], d)] += 1
                if u["orig"] in teachers and d not in absent.get(u["orig"], ()):
                    t_day[(u["orig"], d)] += 1

        rows = []
        for d in days:
            glist = [g for g in grades if day_units[g][d]]
            if not glist:
                continue
            rng.shuffle(glist)
            K = {g: len(day_units[g][d]) for g in glist}
            maxk = max(K.values())
            remaining = {g: list(day_units[g][d]) for g in glist}
            cand_cache = {}
            placed = {}
            nodes = [0]

            def ucands(u):
                key = id(u)
                if key not in cand_cache:
                    cand_cache[key] = candidates(u, d, rng, relax)
                return cand_cache[key]

            def slot(p):
                if p > maxk:
                    return True
                active = [g for g in glist if K[g] >= p]
                return grade(p, active, 0, set())

            def grade(p, active, idx, busy):
                nodes[0] += 1
                if nodes[0] > NODE_LIMIT:
                    raise _Fail()
                if idx == len(active):
                    return slot(p + 1)
                g = active[idx]
                tried = set()
                for u in list(remaining[g]):
                    if u["lid"] in tried:
                        continue
                    tried.add(u["lid"])
                    for tid in ucands(u):
                        if tid in busy:
                            continue
                        remaining[g].remove(u)
                        placed[(g, p)] = (u, tid)
                        busy.add(tid)
                        if grade(p, active, idx + 1, busy):
                            return True
                        busy.discard(tid)
                        del placed[(g, p)]
                        remaining[g].append(u)
                return False

            try:
                ok = slot(1)
            except _Fail:
                ok = False
            if not ok:
                return None
            for (g, p), (u, tid) in placed.items():
                orig_t = teachers.get(u["orig"])
                sub = tid != u["orig"]
                rows.append({
                    "day": d, "period": p, "gradeName": g, "subject": u["subject"],
                    "lessonId": u["lid"], "teacherId": tid, "teacher": teachers[tid]["name"],
                    "isSubstitute": sub,
                    "note": f"ჩანაცვლება ({orig_t['name'] if orig_t else '—'})" if sub else "ძირითადი",
                })
        return rows

    rng = random.Random(seed)
    for i in range(attempts):
        rows = attempt(rng, relax=(i >= attempts // 3))
        if rows is not None:
            order = {d: k for k, d in enumerate(DAY_ORDER)}
            rows.sort(key=lambda r: (order.get(r["day"], 99), r["period"], _class_sort_key(r["gradeName"])))
            return rows
    raise ScheduleError(
        "ცხრილის შედგენა ვერ მოხერხდა: მასწავლებლების რაოდენობა ან დღეები არ ჰყოფნის გაკვეთილებს "
        "(სცადეთ მეტი მასწავლებელი, მეტი დღე ან ნაკლები არმყოფი)."
    )


def validate_schedule(school, rows, absences=None):
    """Independent re-check of every hard rule. Returns {'ok': bool, 'issues': [...]}"""
    issues = []
    days = [d for d in DAY_ORDER if d in (school.get("weekdays") or DAY_ORDER)]
    teachers = {t["id"]: t for t in school.get("teachers", [])}
    absent = normalize_absences(absences, teachers, days)

    t_seen, g_seen = {}, {}
    per_gd = defaultdict(list)
    count = defaultdict(int)
    for r in rows:
        tk = (r["day"], r["period"], r["teacherId"])
        gk = (r["day"], r["period"], r["gradeName"])
        if tk in t_seen:
            issues.append(f"{r['teacher']} ერთდროულად ორ კლასშია ({r['day']}, №{r['period']})")
        if gk in g_seen:
            issues.append(f"{r['gradeName']} კლასს ერთ დროს ორი გაკვეთილი აქვს ({r['day']}, №{r['period']})")
        t_seen[tk] = g_seen[gk] = True
        per_gd[(r["gradeName"], r["day"])].append(r["period"])
        count[r.get("lessonId")] += 1
        if r["day"] in absent.get(r["teacherId"], ()):
            issues.append(f"{r['teacher']} არმყოფია, მაგრამ ცხრილშია ({r['day']})")
        if r["period"] > PERIODS_PER_DAY:
            issues.append(f"{r['gradeName']}: გაკვეთილი №{r['period']} ზღვარს სცდება")
    for (g, d), ps in per_gd.items():
        if sorted(ps) != list(range(1, len(ps) + 1)):
            issues.append(f"{g} კლასს {d} დღეს აქვს ცარიელი გაკვეთილი (ფანჯარა)")
    for l in school.get("lessons", []):
        if count.get(l["id"], 0) != int(l.get("count", 1)):
            issues.append(f"{l['gradeName']} — {l['subject']}: განთავსებულია {count.get(l['id'], 0)} / {l['count']}")
    return {"ok": not issues, "issues": issues}
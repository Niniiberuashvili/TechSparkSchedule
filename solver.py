"""Smart-Schedule solver (OR-Tools CP-SAT).

Hard rules (always satisfied):
  * a teacher is in at most one class per slot
  * a class has at most one lesson per slot
  * no holes: if a class has lesson №p on a day, it also has №1..p-1
  * a teacher marked absent on a day is never scheduled that day
  * a lesson is at most ceil(count/days)+1 times per day
    (the +1 is penalised, so it is used only when needed, e.g. after an absence)

Soft rules (minimised, weights below):
  * substitute teacher instead of the original one
  * lesson placed on a non-preferred day
  * lesson moved away from its slot in the base schedule
  * a class with an empty day

Lessons that cannot be placed are reported in "unplaced" (status "partial")
instead of silently disappearing or making the whole problem infeasible.

Input format (data):
  {
    "days": ["ორშაბათი", ...],
    "periods_per_day": 5,
    "classes": ["Iა", ...],
    "teachers": [{"id", "name", "subject", "can_substitute": []}],
    "lessons":  [{"id", "class", "subject", "count", "teacher_id", "preferred_days": []}],
  }
disruption:
  {"absences": [{"teacher_id": "T1", "days": ["ორშაბათი"]}],   # empty days = all days
   "allow_substitutes": True}
base_schedule: rows from a previous result (keys: lessonId, day, period, teacherId)

Output: {"status": "ok" | "partial" | "empty" | "error", "rows": [...],
         "unplaced": [...], "message": str, "solver_status": str}
"""
from __future__ import annotations

import math
from collections import defaultdict

from ortools.sat.python import cp_model

DEFAULT_DAYS = ["ორშაბათი", "სამშაბათი", "ოთხშაბათი", "ხუთშაბათი", "პარასკევი"]

W_SUBSTITUTE = 10
W_OFF_PREFERRED = 15
W_MOVED = 5
W_EMPTY_DAY = 20
W_REPEAT_IN_DAY = 8
W_UNPLACED = 1000


def _norm(s) -> str:
    return (s or "").strip().lower()


def _result(status, rows=None, unplaced=None, message="", solver_status=""):
    return {
        "status": status,
        "rows": rows or [],
        "unplaced": unplaced or [],
        "message": message,
        "solver_status": solver_status,
    }


def solve_schedule(
    data: dict,
    disruption: dict | None = None,
    base_schedule: list[dict] | None = None,
    time_limit: float = 10.0,
) -> dict:
    disruption = disruption or {}
    days = list(data.get("days") or DEFAULT_DAYS)
    periods = int(data.get("periods_per_day") or 5)
    classes = list(data.get("classes") or [])
    teachers = list(data.get("teachers") or [])
    lessons = [
        l for l in (data.get("lessons") or [])
        if l.get("class") in classes and int(l.get("count") or 0) > 0
    ]

    if not lessons:
        return _result("empty", message="გაკვეთილები არ არის.")

    day_idx = {d: i for i, d in enumerate(days)}
    teacher_by_id = {t["id"]: t for t in teachers}
    allow_sub = disruption.get("allow_substitutes", True)

    # ---- absences -> {(teacher_id, day_index)} ----
    absent: set[tuple[str, int]] = set()
    for item in disruption.get("absences") or []:
        tid = item.get("teacher_id")
        if tid not in teacher_by_id:
            continue
        idxs = [day_idx[d] for d in (item.get("days") or []) if d in day_idx]
        for d in idxs or range(len(days)):
            absent.add((tid, d))

    # ---- base schedule (for minimal change) ----
    lesson_ids = {l["id"] for l in lessons}
    base_slots: dict[str, set[tuple[int, int]]] = defaultdict(set)
    hints: list[tuple[str, int, int, str]] = []
    for r in base_schedule or []:
        lid, dname = r.get("lessonId"), r.get("day")
        if lid in lesson_ids and dname in day_idx:
            d, p = day_idx[dname], int(r["period"]) - 1
            base_slots[lid].add((d, p))
            if r.get("teacherId"):
                hints.append((lid, d, p, r["teacherId"]))

    # ---- eligible teachers per lesson ----
    def eligible(lesson: dict) -> list[str]:
        orig = lesson.get("teacher_id")
        out = [orig] if orig in teacher_by_id else []
        if allow_sub:
            subj = _norm(lesson["subject"])
            for t in teachers:
                if t["id"] == orig:
                    continue
                extra = {_norm(s) for s in (t.get("can_substitute") or [])}
                if _norm(t.get("subject")) == subj or subj in extra:
                    out.append(t["id"])
        return out

    model = cp_model.CpModel()
    x: dict[tuple[int, int, int, str], cp_model.IntVar] = {}
    by_lesson = defaultdict(list)
    by_lesson_day = defaultdict(list)
    by_class_slot = defaultdict(list)
    by_teacher_slot = defaultdict(list)
    penalties = []
    elig_by_lesson: dict[int, list[str]] = {}

    for li, l in enumerate(lessons):
        elig = eligible(l)
        elig_by_lesson[li] = elig
        pref = {day_idx[d] for d in (l.get("preferred_days") or []) if d in day_idx}
        lid = l["id"]
        for d in range(len(days)):
            for tid in elig:
                if (tid, d) in absent:
                    continue
                for p in range(periods):
                    v = model.NewBoolVar(f"x{li}_{d}_{p}_{tid}")
                    x[(li, d, p, tid)] = v
                    by_lesson[li].append(v)
                    by_lesson_day[(li, d)].append(v)
                    by_class_slot[(l["class"], d, p)].append(v)
                    by_teacher_slot[(tid, d, p)].append(v)

                    cost = 0
                    if tid != l.get("teacher_id"):
                        cost += W_SUBSTITUTE
                    if pref and d not in pref:
                        cost += W_OFF_PREFERRED
                    if lid in base_slots and (d, p) not in base_slots[lid]:
                        cost += W_MOVED
                    if cost:
                        penalties.append(cost * v)

    # ---- every lesson placed `count` times (or reported as missing) ----
    miss = {}
    for li, l in enumerate(lessons):
        count = int(l["count"])
        miss[li] = model.NewIntVar(0, count, f"miss{li}")
        model.Add(sum(by_lesson[li]) + miss[li] == count)
        penalties.append(W_UNPLACED * miss[li])
        per_day = max(1, math.ceil(count / len(days)))
        for d in range(len(days)):
            vs = by_lesson_day.get((li, d))
            if vs and len(vs) > per_day:
                # one extra repeat in a day is allowed, but penalised
                extra = model.NewBoolVar(f"extra{li}_{d}")
                model.Add(sum(vs) <= per_day + extra)
                penalties.append(W_REPEAT_IN_DAY * extra)

    # ---- teacher conflicts ----
    for vs in by_teacher_slot.values():
        if len(vs) > 1:
            model.Add(sum(vs) <= 1)

    # ---- class slots: busy var, at most one lesson, no holes ----
    active_classes = sorted({l["class"] for l in lessons})
    busy = {}
    for c in active_classes:
        for d in range(len(days)):
            for p in range(periods):
                b = model.NewBoolVar(f"busy_{c}_{d}_{p}")
                busy[(c, d, p)] = b
                vs = by_class_slot.get((c, d, p))
                if vs:
                    model.Add(sum(vs) == b)
                else:
                    model.Add(b == 0)
            for p in range(1, periods):
                model.Add(busy[(c, d, p)] <= busy[(c, d, p - 1)])
            penalties.append(W_EMPTY_DAY * (1 - busy[(c, d, 0)]))

    model.Minimize(sum(penalties))

    for lid, d, p, tid in hints:
        li = next((i for i, l in enumerate(lessons) if l["id"] == lid), None)
        v = x.get((li, d, p, tid)) if li is not None else None
        if v is not None:
            model.AddHint(v, 1)

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = float(time_limit)
    solver.parameters.num_workers = 8
    solver.parameters.random_seed = 1
    status = solver.Solve(model)
    status_name = solver.StatusName(status)

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return _result(
            "error",
            message="ცხრილის აგება დროში ვერ მოხერხდა. სცადეთ ხელახლა.",
            solver_status=status_name,
        )

    # ---- build rows ----
    rows = []
    placed = defaultdict(int)
    for (li, d, p, tid), v in x.items():
        if solver.Value(v) != 1:
            continue
        l = lessons[li]
        placed[li] += 1
        substitute = tid != l.get("teacher_id")
        moved = l["id"] in base_slots and (d, p) not in base_slots[l["id"]]
        orig = teacher_by_id.get(l.get("teacher_id"))
        if substitute:
            note = f"ჩანაცვლება ({orig['name'] if orig else l.get('teacher_id')})"
        elif moved:
            note = "გადატანილია"
        else:
            note = "ძირითადი"
        rows.append(
            {
                "lessonId": l["id"],
                "day": days[d],
                "period": p + 1,
                "gradeName": l["class"],
                "subject": l["subject"],
                "teacherId": tid,
                "teacher": teacher_by_id[tid]["name"],
                "isSubstitute": substitute,
                "moved": moved,
                "note": note,
            }
        )
    rows.sort(key=lambda r: (day_idx[r["day"]], r["period"], r["gradeName"]))

    # ---- unplaced lessons with reasons ----
    unplaced = []
    for li, l in enumerate(lessons):
        missing = int(l["count"]) - placed[li]
        if missing <= 0:
            continue
        elig = elig_by_lesson[li]
        if not elig:
            reason = "ამ საგნის მასწავლებელი არ არის."
        elif not by_lesson[li]:
            reason = "მასწავლებელი არმყოფია და ჩამნაცვლებელი ვერ მოიძებნა."
        else:
            reason = "თავისუფალი სლოტი ვერ მოიძებნა (კლასი ან მასწავლებელი გადატვირთულია)."
        unplaced.append(
            {
                "lessonId": l["id"],
                "gradeName": l["class"],
                "subject": l["subject"],
                "missing": missing,
                "reason": reason,
            }
        )

    return _result(
        "partial" if unplaced else "ok",
        rows=rows,
        unplaced=unplaced,
        message="ზოგი გაკვეთილი ვერ განთავსდა." if unplaced else "",
        solver_status=status_name,
    )


def validate_schedule(
    rows: list[dict],
    periods_per_day: int | None = None,
    absences: list[dict] | None = None,
) -> list[str]:
    """Independent check of a finished schedule. Empty list = no problems."""
    problems: list[str] = []
    teacher_slots = defaultdict(list)
    class_slots = defaultdict(list)
    class_day_periods = defaultdict(set)

    absent = set()
    for item in absences or []:
        for d in item.get("days") or []:
            absent.add((item.get("teacher_id"), d))
    absent_all = {i.get("teacher_id") for i in absences or [] if not i.get("days")}

    for r in rows:
        teacher_slots[(r["teacherId"], r["day"], r["period"])].append(r)
        class_slots[(r["gradeName"], r["day"], r["period"])].append(r)
        class_day_periods[(r["gradeName"], r["day"])].add(r["period"])
        if periods_per_day and r["period"] > periods_per_day:
            problems.append(f"{r['gradeName']}: №{r['period']} სლოტი დღის ლიმიტს აღემატება.")
        if (r["teacherId"], r["day"]) in absent or r["teacherId"] in absent_all:
            problems.append(f"{r['teacher']} არმყოფია, მაგრამ {r['day']} №{r['period']} გაკვეთილი აქვს.")

    for (_, day, p), rs in teacher_slots.items():
        if len(rs) > 1:
            problems.append(
                f"{rs[0]['teacher']} ერთდროულად ორ კლასშია ({day} №{p}): "
                + ", ".join(r["gradeName"] for r in rs)
            )
    for (g, day, p), rs in class_slots.items():
        if len(rs) > 1:
            problems.append(f"{g} კლასს ერთდროულად ორი გაკვეთილი აქვს ({day} №{p}).")
    for (g, day), ps in class_day_periods.items():
        if ps != set(range(1, max(ps) + 1)):
            problems.append(f"{g}, {day}: გაკვეთილებს შორის ცარიელი სლოტია.")
    return problems
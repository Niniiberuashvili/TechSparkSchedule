import os
from pathlib import Path

import pandas as pd
import streamlit as st

env_path = Path(__file__).parent / ".env"
if env_path.exists():
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))

from ai_helper import parse_disruption, summarize_changes
from db import (
    DEFAULT_DAYS,
    add_class,
    add_lesson,
    add_teacher,
    delete_class,
    delete_lesson,
    delete_teacher,
    get_active_school,
    load_all_schools,
    register_school,
    set_active_school,
)
from solver import solve_schedule

st.set_page_config(
    page_title="Smart-Schedule",
    page_icon="📅",
    layout="wide",
    initial_sidebar_state="expanded",
)

# --- სადა და მშვიდი ვიზუალური სტილები ---
st.markdown(
    """
    <style>
        .block-container {
            padding-top: 1.4rem;
            padding-bottom: 2.5rem;
            max-width: 1340px;
        }
        .soft-header {
            background: linear-gradient(135deg, #2d3446 0%, #3d4760 100%);
            color: #f8fafc;
            padding: 1.25rem 1.6rem;
            border-radius: 16px;
            margin-bottom: 1.2rem;
            border: 1px solid rgba(255, 255, 255, 0.08);
            box-shadow: 0 4px 16px rgba(31, 36, 48, 0.06);
        }
        .soft-header h1 {
            margin: 0;
            font-size: 1.7rem;
            font-weight: 700;
            color: #ffffff;
        }
        .soft-header p {
            margin: 0.25rem 0 0 0;
            font-size: 0.92rem;
            color: #d6dde8;
        }
        .soft-card {
            background: rgba(148, 163, 184, 0.05);
            border: 1px solid rgba(148, 163, 184, 0.22);
            border-radius: 14px;
            padding: 1rem 1.15rem;
            margin-bottom: 1rem;
        }
        .class-badge {
            display: inline-block;
            background: rgba(79, 109, 138, 0.14);
            color: #6b8cae;
            border: 1px solid rgba(107, 140, 174, 0.35);
            padding: 0.24rem 0.68rem;
            border-radius: 999px;
            font-size: 0.84rem;
            font-weight: 600;
            margin: 0.16rem 0.25rem 0.16rem 0;
        }
        div[data-testid="stMetric"] {
            background: rgba(148, 163, 184, 0.06);
            border: 1px solid rgba(148, 163, 184, 0.2);
            padding: 0.75rem 0.9rem;
            border-radius: 12px;
        }
        div[data-testid="stForm"] {
            background: rgba(148, 163, 184, 0.04);
            border: 1px solid rgba(148, 163, 184, 0.2);
            border-radius: 14px;
            padding: 1rem 1.1rem;
        }
        .stButton > button {
            border-radius: 10px;
        }
        .stButton > button[kind="primary"] {
            font-weight: 600;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

db = load_all_schools()
active_school = get_active_school(db)
school_id = active_school["id"]
data = active_school["data"]

teacher_id_to_name = {t["id"]: t["name"] for t in data["teachers"]}
teacher_name_to_id = {t["name"]: t["id"] for t in data["teachers"]}


def _format_schedule(rows: list[dict]) -> list[dict]:
    formatted = []
    for r in rows:
        item = dict(r)
        tid = item.get("teacher_id")
        if tid in teacher_id_to_name:
            item["მასწავლებელი"] = teacher_id_to_name[tid]
        formatted.append(item)
    return formatted


def compute_schedule_safe(school_data: dict, disruption: dict | None = None) -> list[dict]:
    if not school_data.get("lessons"):
        return []
    raw = solve_schedule(school_data, disruption)
    return _format_schedule(raw)


cache_key = f"base_schedule_{school_id}"
if cache_key not in st.session_state:
    st.session_state[cache_key] = compute_schedule_safe(data)


def rebuild_base_schedule(target_school_id=None):
    sid = target_school_id or school_id
    fresh_db = load_all_schools()
    for s in fresh_db["schools"]:
        if s["id"] == sid:
            st.session_state[f"base_schedule_{sid}"] = compute_schedule_safe(s["data"])
            break


# --- მარცხენა პანელი: სკოლის მართვა და მეტრიკები ---
with st.sidebar:
    st.markdown("### სკოლა")
    school_map = {
        f"{s['name']} ({s['city']})" if s.get("city") else s["name"]: s["id"]
        for s in db["schools"]
    }
    labels = list(school_map.keys())
    cur_lbl = next((k for k, v in school_map.items() if v == school_id), labels[0])
    chosen = st.selectbox("აქტიური სკოლა:", labels, index=labels.index(cur_lbl))
    if school_map[chosen] != school_id:
        db = set_active_school(db, school_map[chosen])
        rebuild_base_schedule(school_map[chosen])
        st.rerun()

    st.divider()
    st.markdown("#### ახალი სკოლის რეგისტრაცია")
    with st.form("reg_school_form", clear_on_submit=True):
        s_name = st.text_input("სკოლის სახელი")
        s_city = st.text_input("ქალაქი")
        empty_start = st.checkbox("ცარიელი სკოლით დაწყება", value=True)
        if st.form_submit_button("დარეგისტრირება", use_container_width=True):
            if s_name.strip():
                db = register_school(db, s_name, s_city, start_empty=empty_start)
                rebuild_base_schedule(db["active_school_id"])
                st.rerun()
            else:
                st.warning("შეიყვანეთ სკოლის სახელი.")

    st.divider()
    st.metric("კლასები", len(data["classes"]))
    st.metric("მასწავლებლები", len(data["teachers"]))
    st.metric("გაკვეთილები", len(data["lessons"]))


# --- ზედა ჰედერი და ფუნქციის არჩევა ---
city_suffix = f" ({active_school['city']})" if active_school.get("city") else ""
st.markdown(
    f"""
    <div class="soft-header">
        <h1>Smart-Schedule</h1>
        <p>აქტიური სკოლა: <strong>{active_school['name']}{city_suffix}</strong></p>
    </div>
    """,
    unsafe_allow_html=True,
)

page = st.radio(
    "ფუნქცია:",
    ["1. ცხრილის შედგენა", "2. AI გადანაცვლება"],
    horizontal=True,
)
st.write("")


# ==============================================================================
# 1. ცხრილის შედგენა
# ==============================================================================
if page == "1. ცხრილის შედგენა":
    st.markdown('<div class="soft-card">', unsafe_allow_html=True)
    h_left, h_right = st.columns([3, 1], vertical_alignment="center")
    with h_left:
        st.subheader("1. ცხრილის შედგენა")
        st.caption("შეიყვანეთ კლასები, მასწავლებლები და გაკვეთილები, შემდეგ შეადგინეთ ცხრილი.")
    with h_right:
        if st.button("📅 ცხრილის შედგენა", type="primary", use_container_width=True):
            rebuild_base_schedule(school_id)
            st.success("ცხრილი შედგა!")

    if st.session_state[cache_key]:
        sched_df = pd.DataFrame(st.session_state[cache_key])
        view_mode = st.radio(
            "ხედვის ფორმატი:",
            ["მატრიცა (დღე × კლასი)", "სრული სია"],
            horizontal=True,
        )
        if view_mode.startswith("მატრიცა") and {"დღე", "გაკვეთილი_№", "კლასი", "საგანი"}.issubset(sched_df.columns):
            mat_df = sched_df.copy()
            mat_df["სლოტი"] = mat_df["დღე"].astype(str) + " • №" + mat_df["გაკვეთილი_№"].astype(str)
            mat_df["უჯრა"] = mat_df["საგანი"].astype(str) + " (" + mat_df["მასწავლებელი"].astype(str) + ")"
            pivot_tbl = mat_df.pivot_table(
                index="სლოტი",
                columns="კლასი",
                values="უჯრა",
                aggfunc=lambda vals: " / ".join(vals),
                fill_value="—",
            )
            st.dataframe(pivot_tbl, width="stretch")
        else:
            st.dataframe(sched_df, width="stretch", hide_index=True)
    else:
        st.info("შეიყვანეთ კლასები, მასწავლებლები და გაკვეთილები ქვემოთ და დააჭირეთ „ცხრილის შედგენა“.")
    st.markdown("</div>", unsafe_allow_html=True)

    left_col, right_col = st.columns([1.15, 1.35], gap="large")

    with left_col:
        with st.expander("კლასის დამატება", expanded=True):
            with st.form("add_cls_form", clear_on_submit=True):
                cname = st.text_input("კლასი (Iა-დან XII-მდე, რამდენიც გინდათ)")
                if st.form_submit_button("კლასის დამატება", use_container_width=True):
                    db = add_class(db, school_id, cname)
                    rebuild_base_schedule(school_id)
                    st.rerun()

        with st.expander("მასწავლებლის დამატება", expanded=True):
            with st.form("add_tch_form", clear_on_submit=True):
                tname = st.text_input("მასწავლებლის სახელი და გვარი")
                tsubj = st.text_input("საგანი (მაგ: ქართული, მათემატიკა, ინგლისური)")
                if st.form_submit_button("მასწავლებლის დამატება", use_container_width=True):
                    db = add_teacher(db, school_id, tname, tsubj)
                    rebuild_base_schedule(school_id)
                    st.rerun()

        with st.expander("გაკვეთილის დამატება", expanded=True):
            if data["classes"] and data["teachers"]:
                with st.form("add_lsn_form", clear_on_submit=True):
                    lcls = st.selectbox("კლასი", data["classes"])
                    ldays = st.multiselect(
                        "დღეები (აირჩიეთ 1 ან მეტი; ცარიელი = ნებისმიერი დღე)",
                        DEFAULT_DAYS,
                    )
                    lsubj = st.text_input("საგანი")
                    lcnt = st.number_input("გაკვეთილების რაოდენობა", min_value=1, max_value=10, value=2)
                    t_map = {f"{t['name']} ({t['subject']})": t["id"] for t in data["teachers"]}
                    ltch = st.selectbox("მასწავლებელი", list(t_map.keys()))
                    if st.form_submit_button("გაკვეთილის დამატება", use_container_width=True):
                        db = add_lesson(db, school_id, lcls, lsubj, int(lcnt), t_map[ltch], ldays)
                        rebuild_base_schedule(school_id)
                        st.rerun()
            else:
                st.info("ჯერ დაამატეთ მინიმუმ 1 კლასი და 1 მასწავლებელი.")

    with right_col:
        st.markdown('<div class="soft-card">', unsafe_allow_html=True)
        st.markdown("**კლასები**")
        if data["classes"]:
            badges = "".join(f'<span class="class-badge">{c}</span>' for c in data["classes"])
            st.markdown(badges, unsafe_allow_html=True)
            dc1, dc2 = st.columns([2, 1])
            with dc1:
                del_c = st.selectbox("წასაშლელი კლასი", data["classes"], label_visibility="collapsed")
            with dc2:
                if st.button("კლასის წაშლა", use_container_width=True):
                    db = delete_class(db, school_id, del_c)
                    rebuild_base_schedule(school_id)
                    st.rerun()
        else:
            st.caption("კლასები ჯერ არ არის.")
        st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div class="soft-card">', unsafe_allow_html=True)
        st.markdown("**მასწავლებლები და საგნები**")
        if data["teachers"]:
            st.dataframe(
                pd.DataFrame(
                    [{"მასწავლებელი": t["name"], "საგანი": t["subject"]} for t in data["teachers"]]
                ),
                width="stretch",
                hide_index=True,
            )
            t_opts = {f"{t['name']} — {t['subject']}": t["id"] for t in data["teachers"]}
            dt1, dt2 = st.columns([2, 1])
            with dt1:
                del_t = st.selectbox("წასაშლელი მასწავლებელი", list(t_opts.keys()), label_visibility="collapsed")
            with dt2:
                if st.button("მასწავლებლის წაშლა", use_container_width=True):
                    db = delete_teacher(db, school_id, t_opts[del_t])
                    rebuild_base_schedule(school_id)
                    st.rerun()
        else:
            st.caption("მასწავლებლები ჯერ არ არის.")
        st.markdown("</div>", unsafe_allow_html=True)

        st.markdown('<div class="soft-card">', unsafe_allow_html=True)
        st.markdown("**გაკვეთილები**")
        if data["lessons"]:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "კლასი": l["class"],
                            "დღეები": ", ".join(l.get("preferred_days") or []) or "ნებისმიერი დღე",
                            "საგანი": l["subject"],
                            "რაოდენობა": l["count"],
                            "მასწავლებელი": teacher_id_to_name.get(l["teacher_id"], l["teacher_id"]),
                        }
                        for l in data["lessons"]
                    ]
                ),
                width="stretch",
                hide_index=True,
            )
            l_opts = {
                f"{l['class']} | {', '.join(l.get('preferred_days') or []) or 'ნებისმიერი'} | {l['subject']} ({l['count']} სთ) — {teacher_id_to_name.get(l['teacher_id'], l['teacher_id'])}": l["id"]
                for l in data["lessons"]
            }
            dl1, dl2 = st.columns([2, 1])
            with dl1:
                del_l = st.selectbox("წასაშლელი გაკვეთილი", list(l_opts.keys()), label_visibility="collapsed")
            with dl2:
                if st.button("გაკვეთილის წაშლა", use_container_width=True):
                    db = delete_lesson(db, school_id, l_opts[del_l])
                    rebuild_base_schedule(school_id)
                    st.rerun()
        else:
            st.caption("გაკვეთილები ჯერ არ არის.")
        st.markdown("</div>", unsafe_allow_html=True)


# ==============================================================================
# 2. AI გადანაცვლება
# ==============================================================================
else:
    st.subheader("2. AI გადანაცვლება")
    if not data["lessons"]:
        st.info("ჯერ „1. ცხრილის შედგენა“ გვერდზე შეიყვანეთ გაკვეთილები და შეადგინეთ ცხრილი.")
    else:
        ctrl_col, res_col = st.columns([1.05, 1.95], gap="large")

        with ctrl_col:
            st.markdown('<div class="soft-card">', unsafe_allow_html=True)
            absent_names = st.multiselect("ვინც ვერ მოდის:", list(teacher_name_to_id.keys()))
            extra_text = st.text_area("დამატებითი ცვლილება (არასავალდებულო):", height=85)
            run_ai = st.button("⚡ ცხრილის გადანაცვლება (AI)", type="primary", use_container_width=True)
            st.markdown("</div>", unsafe_allow_html=True)

        with res_col:
            if run_ai:
                with st.spinner("მიმდინარეობს გადანაცვლება..."):
                    disruption = (
                        parse_disruption(extra_text, data)
                        if extra_text.strip()
                        else {
                            "teacher_unavailability": [],
                            "closed_rooms": [],
                            "closed_floors": [],
                            "unknown_entities": [],
                            "user_intent_summary": "მასწავლებლის ჩანაცვლება",
                        }
                    )
                    existing_ids = {
                        x.get("teacher_id") for x in (disruption.get("teacher_unavailability") or [])
                    }
                    for name in absent_names:
                        tid = teacher_name_to_id[name]
                        if tid not in existing_ids:
                            disruption.setdefault("teacher_unavailability", []).append(
                                {"teacher_id": tid, "days": data["days"], "periods": data["periods"]}
                            )

                    new_sched = compute_schedule_safe(data, disruption)

                try:
                    st.info(summarize_changes(st.session_state[cache_key], new_sched, disruption))
                except Exception as err:
                    st.warning(f"AI შეჯამება ვერ ჩაიტვირთა ({err}), მაგრამ ცხრილი გადაეწყო.")

                sub_a, sub_b = st.tabs(["განახლებული ცხრილი", "საწყისი ცხრილი"])
                with sub_a:
                    st.dataframe(pd.DataFrame(new_sched), width="stretch", hide_index=True)
                with sub_b:
                    st.dataframe(pd.DataFrame(st.session_state[cache_key]), width="stretch", hide_index=True)
            else:
                st.markdown("**საწყისი ცხრილი**")
                st.dataframe(pd.DataFrame(st.session_state[cache_key]), width="stretch", hide_index=True)
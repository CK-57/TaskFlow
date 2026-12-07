"""
TaskFlow - "What should I work on right now?"
=============================================

A productivity web app (Python + Streamlit + SQLite) that recommends the most
suitable task for your current situation instead of just listing tasks.

It looks at five things:
    1. Deadline        - when must the task be finished?
    2. Priority        - how important is it? (1 = low .. 5 = critical)
    3. Duration        - how many minutes of work are left?
    4. Available time  - how much time do you have right now?
    5. Dependencies    - must another task be finished first?

Main features
    * Recommendation : ranks every ready task and explains why the top one won
    * Task splitting : a big task is spread across several days
    * Overload check : warns when there is more work than time before a deadline
    * Rescheduling   : the plan is rebuilt from the minutes still remaining, so
                       missed or overdue work moves forward automatically
    * Workspaces     : each person types a workspace name and only sees the
                       tasks saved under that name (no password needed)

How to run
    pip install streamlit pandas
    streamlit run taskflow_app.py

How to run the built-in tests (no Streamlit needed)
    python taskflow_app.py --test
"""
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date, timedelta

# ============================================================================
# 1. SETTINGS
# ============================================================================
DB_PATH = "taskflow.db"   # SQLite file, created automatically on first run
HORIZON_DAYS = 90         # how many days ahead the planner looks

# Weights of the recommendation score. They must add up to 1.
W_URGENCY = 0.45          # how close / tight the deadline is
W_PRIORITY = 0.30         # how important the task is
W_FIT = 0.25              # how well the task fits the time you have now


def set_db_path(path):
    """Point the app at a different database file (the tests use a temp file)."""
    global DB_PATH
    DB_PATH = path


# ============================================================================
# 2. STORAGE LAYER (SQLite)
# ============================================================================
def run(sql, params=(), fetch=False):
    """
    Execute one SQL statement.
      fetch=True  -> return all rows as a list of dictionaries
      fetch=False -> return the id of the last inserted row
    A new connection is opened and closed on every call, which is simple and
    safe for a small single-user app.
    """
    with closing(sqlite3.connect(DB_PATH)) as con:
        con.row_factory = sqlite3.Row
        cur = con.execute(sql, params)
        result = [dict(r) for r in cur.fetchall()] if fetch else cur.lastrowid
        con.commit()
        return result


DEFAULT_WORKSPACE = "default"


def clean_workspace(name):
    """Turn what the user typed into a safe workspace name (letters, digits, - and _)."""
    name = (name or "").strip().lower().replace(" ", "-")
    name = "".join(c for c in name if c.isalnum() or c in "-_")[:30]
    return name or DEFAULT_WORKSPACE


def init_db():
    """Create the tables if they do not exist yet."""
    run(
        """CREATE TABLE IF NOT EXISTS tasks (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT    NOT NULL,
            deadline    TEXT,                -- ISO date (YYYY-MM-DD) or NULL
            priority    INTEGER NOT NULL,    -- 1 (low) .. 5 (critical)
            duration    INTEGER NOT NULL,    -- original estimate in minutes
            remaining   INTEGER NOT NULL,    -- minutes still to do
            depends_on  TEXT    DEFAULT '',  -- comma separated ids, e.g. "1,3"
            status      TEXT    DEFAULT 'todo',  -- 'todo' or 'done'
            created     TEXT,
            workspace   TEXT    DEFAULT 'default'  -- whose task list this belongs to
        )"""
    )
    # Upgrade a database that was created before workspaces existed
    columns = [c["name"] for c in run("PRAGMA table_info(tasks)", fetch=True)]
    if "workspace" not in columns:
        run("ALTER TABLE tasks ADD COLUMN workspace TEXT DEFAULT 'default'")
    # Key/value table for capacity settings (the key includes the workspace name)
    run("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")


def get_setting(key, default, workspace=DEFAULT_WORKSPACE):
    rows = run("SELECT value FROM settings WHERE key=?", (f"{workspace}|{key}",), fetch=True)
    return rows[0]["value"] if rows else default


def set_setting(key, value, workspace=DEFAULT_WORKSPACE):
    run("INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
        (f"{workspace}|{key}", str(value)))


def load_tasks(workspace=DEFAULT_WORKSPACE):
    """
    Read every task of one workspace from the database.
    Two conveniences are added to each task dictionary:
      deadline -> converted from text to a datetime.date (or None)
      deps     -> converted from "1,3" to the list [1, 3]
    """
    tasks = []
    for row in run("SELECT * FROM tasks WHERE workspace=? ORDER BY id", (workspace,), fetch=True):
        row["deadline"] = date.fromisoformat(row["deadline"]) if row["deadline"] else None
        row["deps"] = [int(x) for x in (row["depends_on"] or "").split(",") if x.strip()]
        tasks.append(row)
    return tasks


def add_task(title, deadline, priority, duration, deps=(), workspace=DEFAULT_WORKSPACE):
    """Validate and insert a new task. Returns its id. Raises ValueError if invalid."""
    errors = []
    if not title or not title.strip():
        errors.append("Title is required.")
    if not 1 <= priority <= 5:
        errors.append("Priority must be between 1 and 5.")
    if duration < 1:
        errors.append("Duration must be at least 1 minute.")
    if errors:
        raise ValueError(" ".join(errors))

    return run(
        "INSERT INTO tasks(title, deadline, priority, duration, remaining, depends_on,"
        " created, workspace) VALUES (?,?,?,?,?,?,?,?)",
        (
            title.strip(),
            deadline.isoformat() if deadline else None,
            priority,
            duration,
            duration,                      # nothing is done yet: remaining = duration
            ",".join(map(str, deps)),
            date.today().isoformat(),
            workspace,
        ),
    )


# The functions below all check the workspace, so one workspace can never
# change the tasks of another, even if it somehow knew a task id.
def log_progress(task_id, minutes, workspace=DEFAULT_WORKSPACE):
    """
    Record that you worked `minutes` on a task. The minutes are capped at what
    is left, and the task is marked done when nothing remains.
    Returns the number of minutes actually logged.
    """
    rows = run("SELECT remaining FROM tasks WHERE id=? AND workspace=? AND status='todo'",
               (task_id, workspace), fetch=True)
    if not rows or minutes <= 0:
        return 0
    logged = min(minutes, rows[0]["remaining"])
    left = rows[0]["remaining"] - logged
    if left <= 0:
        run("UPDATE tasks SET remaining=0, status='done' WHERE id=?", (task_id,))
    else:
        run("UPDATE tasks SET remaining=? WHERE id=?", (left, task_id))
    return logged


def mark_done(task_id, workspace=DEFAULT_WORKSPACE):
    run("UPDATE tasks SET remaining=0, status='done' WHERE id=? AND workspace=?",
        (task_id, workspace))


def delete_task(task_id, workspace=DEFAULT_WORKSPACE):
    """Delete a task and remove it from the dependency list of the other tasks."""
    run("DELETE FROM tasks WHERE id=? AND workspace=?", (task_id, workspace))
    for t in run("SELECT id, depends_on FROM tasks WHERE workspace=?", (workspace,), fetch=True):
        ids = [x for x in (t["depends_on"] or "").split(",") if x.strip()]
        kept = [x for x in ids if x.strip() != str(task_id)]
        if len(kept) != len(ids):
            run("UPDATE tasks SET depends_on=? WHERE id=?", (",".join(kept), t["id"]))


def set_deadline(task_id, new_deadline, workspace=DEFAULT_WORKSPACE):
    run("UPDATE tasks SET deadline=? WHERE id=? AND workspace=?",
        (new_deadline.isoformat(), task_id, workspace))


# ============================================================================
# 3. RECOMMENDATION ENGINE
# These functions work on plain task dictionaries (no database, no UI), which
# makes them easy to test.
# ============================================================================
def open_tasks(tasks):
    """{id: task} for every task that is not finished yet."""
    return {t["id"]: t for t in tasks if t["status"] == "todo"}


def is_ready(task, open_ids):
    """A task is ready when none of the tasks it depends on are still open."""
    return all(dep not in open_ids for dep in task["deps"])


def effective_deadlines(tasks):
    """
    A task must also be finished before the deadline of anything that depends
    on it. Example: 'Report' is due Friday and needs 'Collect data', which has
    no deadline of its own -> 'Collect data' is effectively due Friday too.

    We repeat the propagation until nothing changes. The round limit stops an
    endless loop if the user created a circular dependency.
    """
    open_t = open_tasks(tasks)
    eff = {i: t["deadline"] for i, t in open_t.items()}
    changed, rounds = True, 0
    while changed and rounds <= len(open_t) + 1:
        changed, rounds = False, rounds + 1
        for i, t in open_t.items():
            if eff[i] is None:
                continue
            for dep in t["deps"]:
                if dep in eff and (eff[dep] is None or eff[i] < eff[dep]):
                    eff[dep] = eff[i]
                    changed = True
    return eff


def score_task(task, eff_deadline, available, daily_min, today=None):
    """
    Give one task a score (higher = do it sooner) and a list of reasons.

        score = 0.45 * urgency + 0.30 * priority + 0.25 * fit
    """
    today = today or date.today()
    reasons = []

    # --- Urgency: how little slack is there before the deadline? ------------
    if eff_deadline is None:
        urgency = 0.15                         # no deadline -> never urgent
        reasons.append("no deadline, so it is not urgent")
    else:
        days_left = (eff_deadline - today).days
        if days_left < 0:
            urgency = 1.5                      # overdue -> beats everything else
            reasons.append(f"overdue by {-days_left} day(s)")
        else:
            # slack = days until the deadline minus days of work still needed
            days_of_work = task["remaining"] / max(daily_min, 1)
            slack = days_left - days_of_work
            urgency = max(0.0, min(1.0, 1 - slack / 7))   # 0 (relaxed) .. 1 (tight)
            if days_left == 0:
                reasons.append("due today")
            elif days_left == 1:
                reasons.append("due tomorrow")
            else:
                reasons.append(f"due in {days_left} days")
            if slack < 1:
                reasons.append("very little slack left")

    # --- Priority: 1..5 scaled to 0.2..1 -------------------------------------
    priority = task["priority"] / 5
    if task["priority"] >= 4:
        reasons.append("high priority")

    # --- Fit: does the task finish inside the time you have now? ------------
    if task["remaining"] <= available:
        fit = 1.0
        reasons.append(f"fits in your {available} min window")
    else:
        fit = 0.6 * available / task["remaining"]      # partial credit
        reasons.append("too long for one go, so work on it in a chunk")

    score = W_URGENCY * urgency + W_PRIORITY * priority + W_FIT * fit
    return score, reasons


def recommend(tasks, available, daily_min, skipped=(), today=None):
    """
    Rank every task that can be started now. Blocked tasks (unfinished
    dependencies) and tasks the user skipped are left out.
    Returns [{"task", "score", "reasons"}, ...] with the best task first.
    """
    open_t = open_tasks(tasks)
    eff = effective_deadlines(tasks)
    ranked = []
    for i, t in open_t.items():
        if i in skipped or not is_ready(t, open_t):
            continue
        score, reasons = score_task(t, eff[i], available, daily_min, today)
        ranked.append({"task": t, "score": score, "reasons": reasons})
    ranked.sort(key=lambda r: r["score"], reverse=True)
    return ranked


def task_state(task, open_t, today=None):
    """One-word status shown in the task table."""
    today = today or date.today()
    if task["status"] != "todo":
        return "done"
    if task["deadline"] and task["deadline"] < today:
        return "overdue"
    return "ready" if is_ready(task, open_t) else "blocked"


# ============================================================================
# 4. PLANNER (scheduling, overload detection, rescheduling)
# ============================================================================
def is_workday(day, skip_weekends):
    return not (skip_weekends and day.weekday() >= 5)   # 5 = Saturday, 6 = Sunday


def capacity_until(end, daily_min, today_min, skip_weekends, today=None):
    """Total minutes you can work from today up to and including `end`."""
    today = today or date.today()
    if end < today:
        return 0
    total, day = 0, today
    while day <= end:
        if is_workday(day, skip_weekends):
            total += today_min if day == today else daily_min   # today may be partly gone
        day += timedelta(days=1)
    return total


def build_plan(tasks, daily_min, today_min, skip_weekends, today=None):
    """
    Allocate work to days.

    For each day we keep choosing the ready task with the earliest effective
    deadline (ties: higher priority first) and give it as many minutes as still
    fit that day. Whatever is left carries over to the next day, which is how
    big tasks get SPLIT across days.

    The plan is always rebuilt from the minutes REMAINING, so work you missed
    or tasks that are overdue are automatically RESCHEDULED starting today.

    Returns (schedule, finish, late, unscheduled)
      schedule     list of {"day", "id", "title", "minutes"}
      finish       {task_id: the day it will be finished}
      late         tasks that finish after their own deadline (lowest priority first)
      unscheduled  tasks that could not be placed (circular dependency)
    """
    today = today or date.today()
    open_t = open_tasks(tasks)
    eff = effective_deadlines(tasks)
    remaining = {i: t["remaining"] for i, t in open_t.items()}
    schedule, finish = [], {}

    for offset in range(HORIZON_DAYS):
        day = today + timedelta(days=offset)
        if not is_workday(day, skip_weekends):
            continue
        capacity = today_min if offset == 0 else daily_min

        while capacity > 0:
            # A task is ready when every dependency has no minutes left to schedule
            ready = [
                i for i, t in open_t.items()
                if remaining[i] > 0
                and all(dep not in remaining or remaining[dep] <= 0 for dep in t["deps"])
            ]
            if not ready:
                break
            # Earliest deadline first, then highest priority, then shortest
            ready.sort(key=lambda i: (eff[i] or date.max, -open_t[i]["priority"], remaining[i]))
            i = ready[0]
            minutes = min(capacity, remaining[i])
            schedule.append({"day": day, "id": i, "title": open_t[i]["title"], "minutes": minutes})
            remaining[i] -= minutes
            capacity -= minutes
            if remaining[i] <= 0:
                finish[i] = day

        if all(v <= 0 for v in remaining.values()):
            break

    unscheduled = [open_t[i] for i, v in remaining.items() if v > 0]

    late = []
    for i, finish_day in finish.items():
        deadline = open_t[i]["deadline"]
        if deadline and finish_day > deadline:
            late.append(
                {"task": open_t[i], "planned_finish": finish_day,
                 "days_late": (finish_day - deadline).days}
            )
    late.sort(key=lambda x: x["task"]["priority"])      # least important first
    return schedule, finish, late, unscheduled


def detect_overload(tasks, daily_min, today_min, skip_weekends, today=None):
    """
    For every deadline, compare the work that MUST be finished by then with the
    time you actually have until then. If work > time, that deadline is overloaded.
    """
    today = today or date.today()
    open_t = open_tasks(tasks)
    eff = effective_deadlines(tasks)
    issues = []
    for deadline in sorted({e for e in eff.values() if e}):
        needed = sum(open_t[i]["remaining"] for i, e in eff.items() if e and e <= deadline)
        available = capacity_until(deadline, daily_min, today_min, skip_weekends, today)
        if needed > available:
            issues.append(
                {"deadline": deadline, "needed": needed,
                 "available": available, "deficit": needed - available}
            )
    return issues


# ============================================================================
# 5. SELF-TESTS    ->  python taskflow_app.py --test
# ============================================================================
def mk(id, title="t", deadline=None, priority=3, remaining=60, deps=(), status="todo"):
    """Build a task dictionary the same way load_tasks() does (for tests)."""
    return {"id": id, "title": title, "deadline": deadline, "priority": priority,
            "remaining": remaining, "deps": list(deps), "status": status}


MON = date(2026, 12, 7)      # fixed dates keep the tests repeatable
FRI = date(2026, 12, 4)


class StorageTests(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        set_db_path(os.path.join(self.tmp.name, "test.db"))
        init_db()

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_and_load(self):
        add_task("Report", date(2026, 12, 10), 4, 120)
        t = load_tasks()[0]
        self.assertEqual((t["title"], t["remaining"], t["deadline"]), ("Report", 120, date(2026, 12, 10)))

    def test_invalid_task_is_rejected(self):
        with self.assertRaises(ValueError):
            add_task("  ", None, 3, 30)
        with self.assertRaises(ValueError):
            add_task("x", None, 9, 30)

    def test_progress_is_capped_and_completes_task(self):
        tid = add_task("A", None, 3, 50)
        self.assertEqual(log_progress(tid, 30), 30)
        self.assertEqual(log_progress(tid, 100), 20)       # only 20 were left
        self.assertEqual(load_tasks()[0]["status"], "done")

    def test_delete_removes_dependency_links(self):
        a = add_task("A", None, 3, 30)
        add_task("B", None, 3, 30, [a])
        delete_task(a)
        self.assertEqual(load_tasks()[0]["deps"], [])

    def test_workspaces_are_separate(self):
        add_task("A", None, 3, 30, workspace="alice")
        add_task("B", None, 3, 30, workspace="bob")
        self.assertEqual([t["title"] for t in load_tasks("alice")], ["A"])
        self.assertEqual([t["title"] for t in load_tasks("bob")], ["B"])

    def test_cannot_change_another_workspaces_task(self):
        tid = add_task("A", None, 3, 50, workspace="alice")
        self.assertEqual(log_progress(tid, 10, "bob"), 0)
        mark_done(tid, "bob")
        set_deadline(tid, MON, "bob")
        delete_task(tid, "bob")
        t = load_tasks("alice")[0]
        self.assertEqual((t["remaining"], t["status"], t["deadline"]), (50, "todo", None))

    def test_settings_are_per_workspace(self):
        set_setting("daily_hours", 4, "alice")
        self.assertEqual(get_setting("daily_hours", 6, "alice"), "4")
        self.assertEqual(get_setting("daily_hours", 6, "bob"), 6)

    def test_workspace_names_are_cleaned(self):
        self.assertEqual(clean_workspace("  Team 7!  "), "team-7")
        self.assertEqual(clean_workspace(""), DEFAULT_WORKSPACE)

    def test_old_database_is_upgraded(self):
        import os
        set_db_path(os.path.join(self.tmp.name, "old.db"))
        run("CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,"
            " deadline TEXT, priority INTEGER NOT NULL, duration INTEGER NOT NULL,"
            " remaining INTEGER NOT NULL, depends_on TEXT DEFAULT '', status TEXT DEFAULT 'todo',"
            " created TEXT)")
        run("INSERT INTO tasks(title, priority, duration, remaining) VALUES ('old task', 3, 30, 30)")
        init_db()
        self.assertEqual([t["title"] for t in load_tasks()], ["old task"])


class RecommendationTests(unittest.TestCase):
    def test_blocked_task_is_not_recommended(self):
        ranked = recommend([mk(1, priority=1), mk(2, priority=5, deps=[1])], 60, 360, today=MON)
        self.assertEqual([r["task"]["id"] for r in ranked], [1])

    def test_deadline_passes_to_prerequisite(self):
        tasks = [mk(1), mk(2, deadline=date(2026, 12, 9), deps=[1])]
        self.assertEqual(effective_deadlines(tasks)[1], date(2026, 12, 9))

    def test_overdue_task_wins(self):
        tasks = [mk(1, deadline=date(2026, 12, 20)), mk(2, deadline=date(2026, 12, 5))]
        self.assertEqual(recommend(tasks, 60, 360, today=MON)[0]["task"]["id"], 2)

    def test_available_time_changes_the_answer(self):
        long_task = mk(1, deadline=date(2026, 12, 8), priority=4, remaining=300)
        short_task = mk(2, deadline=date(2026, 12, 8), priority=4, remaining=15)
        ranked = recommend([long_task, short_task], 15, 360, today=MON)
        self.assertEqual(ranked[0]["task"]["id"], 2)       # only the short one fits 15 min


class PlannerTests(unittest.TestCase):
    def test_task_is_split_across_days(self):
        schedule, finish, late, _ = build_plan([mk(1, remaining=240)], 120, 120, False, today=MON)
        self.assertEqual([s["minutes"] for s in schedule], [120, 120])
        self.assertEqual((finish[1], late), (date(2026, 12, 8), []))

    def test_weekends_are_skipped(self):
        schedule, *_ = build_plan([mk(1, remaining=300)], 240, 240, True, today=FRI)
        self.assertEqual([(s["day"], s["minutes"]) for s in schedule], [(FRI, 240), (MON, 60)])

    def test_prerequisite_comes_first(self):
        tasks = [mk(1, remaining=60), mk(2, remaining=60, deadline=date(2026, 12, 8), deps=[1])]
        schedule, *_ = build_plan(tasks, 600, 600, False, today=MON)
        self.assertEqual([s["id"] for s in schedule], [1, 2])

    def test_late_task_is_detected_and_rescheduled(self):
        tasks = [mk(1, remaining=240, deadline=MON, priority=5),
                 mk(2, remaining=240, deadline=MON, priority=1)]
        _, _, late, _ = build_plan(tasks, 240, 240, False, today=MON)
        self.assertEqual([x["task"]["id"] for x in late], [2])        # low priority slips
        self.assertEqual(late[0]["planned_finish"], date(2026, 12, 8))

    def test_overload_is_detected(self):
        tasks = [mk(1, remaining=300, deadline=MON)]
        issues = detect_overload(tasks, 240, 240, False, today=MON)
        self.assertEqual(issues[0]["deficit"], 60)
        self.assertEqual(detect_overload([mk(1, remaining=60, deadline=MON)], 240, 240, False, today=MON), [])

    def test_circular_dependency_is_unscheduled(self):
        tasks = [mk(1, deps=[2]), mk(2, deps=[1]), mk(3)]
        schedule, _, _, unscheduled = build_plan(tasks, 600, 600, False, today=MON)
        self.assertEqual([s["id"] for s in schedule], [3])
        self.assertEqual(sorted(t["id"] for t in unscheduled), [1, 2])


# ============================================================================
# 6. USER INTERFACE (Streamlit)
# Streamlit and pandas are imported inside main() so the tests above can run
# on a machine that does not have them installed.
# ============================================================================
def fmt_min(minutes):
    """90 -> '1h 30m', 45 -> '45m'."""
    h, m = divmod(int(minutes), 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def fmt_date(d):
    return d.strftime("%a %d %b") if d else "none"


def label(task):
    return f"#{task['id']} {task['title']}"


def load_demo_data(workspace):
    """A few sample tasks so a new workspace is not empty."""
    today = date.today()
    data = add_task("Collect survey data", today + timedelta(days=1), 4, 90, workspace=workspace)
    add_task("Write project report", today + timedelta(days=3), 5, 240, [data], workspace)
    add_task("Reply to emails", today, 2, 20, workspace=workspace)
    add_task("Prepare slides", today + timedelta(days=5), 3, 120, [data], workspace)
    add_task("Read research paper", None, 2, 60, workspace=workspace)


def main():
    import pandas as pd
    import streamlit as st

    st.set_page_config(page_title="TaskFlow", page_icon="🎯", layout="wide")
    init_db()

    # ------------------------------------------------------------------ sidebar
    with st.sidebar:
        st.title("🎯 TaskFlow")
        st.caption("Stop choosing. Start doing.")
        workspace = clean_workspace(st.text_input(
            "Your workspace name", value=DEFAULT_WORKSPACE,
            help="Tasks are saved under this name. Pick your own name to keep your list separate."))
        st.caption("Anyone who types the same name sees the same tasks. "
                   "There is no password, so do not store private information.")
        if st.session_state.get("workspace") != workspace:   # switched workspace
            st.session_state.workspace = workspace
            st.session_state.skipped = set()                 # forget "not now" choices
        st.subheader("Your capacity")
        daily_hours = st.number_input(
            "Work hours per day", 0.5, 16.0,
            float(get_setting("daily_hours", 6, workspace)), 0.5)
        skip_weekends = st.checkbox(
            "Skip weekends", value=get_setting("skip_weekends", "1", workspace) == "1")
        today_hours = st.number_input(
            "Hours left today", 0.0, 16.0, float(daily_hours), 0.5,
            help="Lower this if today is partly gone; the rest is moved to later days.")
        set_setting("daily_hours", daily_hours, workspace)   # remembered between runs
        set_setting("skip_weekends", "1" if skip_weekends else "0", workspace)
        if not load_tasks(workspace) and st.button("Load demo tasks"):
            load_demo_data(workspace)
            st.rerun()

    daily_min = int(daily_hours * 60)
    today_min = int(today_hours * 60)
    tasks = load_tasks(workspace)
    open_t = open_tasks(tasks)

    tab_focus, tab_add, tab_tasks, tab_plan = st.tabs(
        ["🎯 Focus now", "➕ Add task", "📋 All tasks", "🗓️ Planner"])

    # ------------------------------------------------------------- Focus now tab
    with tab_focus:
        st.header("What should I work on right now?")
        available = st.number_input("Minutes available right now", 5, 600, 60, 5)
        ranked = recommend(tasks, available, daily_min, st.session_state.skipped)

        if not open_t:
            st.success("Nothing pending. Add a task or enjoy the free time.")
        elif not ranked:
            st.info("No ready tasks. Everything left is blocked or skipped.")
            if st.session_state.skipped and st.button("Reset skipped tasks"):
                st.session_state.skipped = set()
                st.rerun()
        else:
            best = ranked[0]
            task = best["task"]
            session = min(available, task["remaining"])      # how long to work now
            with st.container(border=True):
                st.subheader(f"👉 {task['title']}")
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Deadline", fmt_date(task["deadline"]))
                c2.metric("Priority", f"{task['priority']} / 5")
                c3.metric("Remaining", fmt_min(task["remaining"]))
                c4.metric("Suggested session", fmt_min(session))
                st.write("**Why this task:** " + "; ".join(best["reasons"]) + ".")

                b1, b2, b3 = st.columns(3)
                if b1.button(f"✅ I worked {fmt_min(session)}", type="primary",
                             use_container_width=True):
                    log_progress(task["id"], session, workspace)
                    st.rerun()
                if b2.button("🏁 Mark complete", use_container_width=True):
                    mark_done(task["id"], workspace)
                    st.rerun()
                if b3.button("⏭️ Not now, suggest another", use_container_width=True):
                    st.session_state.skipped.add(task["id"])
                    st.rerun()

        blocked = [t for t in open_t.values() if not is_ready(t, open_t)]
        if blocked:
            with st.expander(f"🔒 Blocked tasks ({len(blocked)})"):
                for t in blocked:
                    waiting = [label(open_t[d]) for d in t["deps"] if d in open_t]
                    st.write(f"**{t['title']}** is waiting for: {', '.join(waiting)}")

    # --------------------------------------------------------------- Add task tab
    with tab_add:
        st.header("Add a task")
        with st.form("add_task_form", clear_on_submit=True):
            title = st.text_input("Title")
            f1, f2 = st.columns(2)
            has_deadline = f1.checkbox("Has a deadline", value=True)
            deadline = f1.date_input("Deadline", value=date.today() + timedelta(days=3))
            priority = f2.slider("Priority (1 = low, 5 = critical)", 1, 5, 3)
            duration = f2.number_input("Estimated duration (minutes)", 5, 5000, 60, 5)
            choices = {label(t): t["id"] for t in open_t.values()}
            deps = st.multiselect("Depends on (must be finished first)", list(choices))
            if st.form_submit_button("Add task", type="primary"):
                try:
                    add_task(title, deadline if has_deadline else None, priority,
                             int(duration), [choices[d] for d in deps], workspace)
                    st.success(f"Added “{title.strip()}”.")
                    st.rerun()
                except ValueError as error:
                    st.error(str(error))

    # -------------------------------------------------------------- All tasks tab
    with tab_tasks:
        st.header("All tasks")
        if not tasks:
            st.info("No tasks yet.")
        else:
            st.dataframe(
                pd.DataFrame([
                    {"ID": t["id"], "Task": t["title"], "Deadline": fmt_date(t["deadline"]),
                     "Priority": t["priority"], "Remaining": fmt_min(t["remaining"]),
                     "Depends on": ", ".join(map(str, t["deps"])) or "-",
                     "State": task_state(t, open_t)}
                    for t in tasks
                ]),
                hide_index=True, use_container_width=True)

            by_label = {label(t): t for t in tasks}
            chosen = by_label[st.selectbox("Select a task", list(by_label))]
            a1, a2 = st.columns(2)
            if a1.button("✅ Mark done"):
                mark_done(chosen["id"], workspace)
                st.rerun()
            if a2.button("🗑️ Delete"):
                delete_task(chosen["id"], workspace)
                st.rerun()

    # --------------------------------------------------------------- Planner tab
    with tab_plan:
        st.header("Planner")
        if not open_t:
            st.info("Nothing to plan.")
        else:
            schedule, finish, late, unscheduled = build_plan(
                tasks, daily_min, today_min, skip_weekends)
            overload = detect_overload(tasks, daily_min, today_min, skip_weekends)

            p1, p2, p3 = st.columns(3)
            p1.metric("Work remaining", fmt_min(sum(t["remaining"] for t in open_t.values())))
            p2.metric("Daily capacity", fmt_min(daily_min))
            p3.metric("Projected finish", fmt_date(max(finish.values())) if finish else "n/a")

            # Overload detection
            if overload:
                st.error("⚠️ Overload: more work than time before these deadlines.")
                st.dataframe(
                    pd.DataFrame([
                        {"Deadline": fmt_date(o["deadline"]),
                         "Work needed": fmt_min(o["needed"]),
                         "Time available": fmt_min(o["available"]),
                         "Shortfall": fmt_min(o["deficit"])}
                        for o in overload
                    ]),
                    hide_index=True, use_container_width=True)
            else:
                st.success("✅ No overload. Your work fits before every deadline.")

            # Automatic rescheduling of tasks that cannot meet their deadline
            if late:
                st.warning("With the current plan these tasks finish after their deadline:")
                st.dataframe(
                    pd.DataFrame([
                        {"Task": x["task"]["title"], "Priority": x["task"]["priority"],
                         "Deadline": fmt_date(x["task"]["deadline"]),
                         "Planned finish": fmt_date(x["planned_finish"]),
                         "Days late": x["days_late"]}
                        for x in late
                    ]),
                    hide_index=True, use_container_width=True)
                if st.button("🔁 Reschedule late tasks to their planned finish dates"):
                    for x in late:
                        set_deadline(x["task"]["id"], x["planned_finish"], workspace)
                    st.rerun()

            if unscheduled:
                st.error("Could not schedule (circular dependency?): "
                         + ", ".join(t["title"] for t in unscheduled))

            # Day-by-day plan
            if schedule:
                st.subheader("Day-by-day plan")
                df = pd.DataFrame(schedule)
                for day, rows in df.groupby("day"):
                    capacity = today_min if day == date.today() else daily_min
                    header = (f"{day.strftime('%A %d %b')}  ·  "
                              f"{fmt_min(rows['minutes'].sum())} of {fmt_min(capacity)}")
                    with st.expander(header, expanded=(day == date.today())):
                        for _, r in rows.iterrows():
                            note = " ✔ finishes" if finish.get(r["id"]) == day else " (continues)"
                            st.write(f"- **{r['title']}**: {fmt_min(r['minutes'])}{note}")

                st.subheader("Load per day")
                chart = df.assign(day=df["day"].astype(str)).pivot_table(
                    index="day", columns="title", values="minutes",
                    aggfunc="sum", fill_value=0)
                st.bar_chart(chart)


# ============================================================================
# ENTRY POINT
#   streamlit run taskflow_app.py   -> starts the web app
#   python taskflow_app.py --test   -> runs the self-tests only
# ============================================================================
if __name__ == "__main__":
    if "--test" in sys.argv:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    else:
        main()

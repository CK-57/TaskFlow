# TaskFlow (single-file version with workspaces)

Productivity app that recommends **what to work on right now** using deadline,
priority, duration, available time and dependencies.

## Run it in your browser

1. Install Python 3.9 or newer from https://www.python.org (tick "Add Python to PATH" on Windows).
2. Unzip this folder, then open a terminal / Command Prompt **inside** it
   (the folder that contains `taskflow_app.py`).
3. Install the packages:

       pip install -r requirements.txt

4. Start the app (do NOT start it with plain `python`):

       streamlit run taskflow_app.py

5. Your browser opens at http://localhost:8501 (if not, paste that address in yourself).
6. In the sidebar type a workspace name, click **Load demo tasks**, then open **Focus now**.

Stop the app with Ctrl + C. If `streamlit` is not recognised, use
`python -m streamlit run taskflow_app.py` (Mac/Linux: `python3 -m ...`).

## Workspaces (separate task lists)

The sidebar asks for a **workspace name**. Tasks and capacity settings are saved under
that name, so people who use different names never see each other's tasks.

* There is no password: anyone who types the same name sees the same tasks.
  Do not store private information.
* One workspace can never change another workspace's tasks (this is covered by tests).
* Databases from the earlier version are upgraded automatically; their tasks appear
  in the workspace called `default`.

## Run the tests (19 tests, no Streamlit needed)

    python taskflow_app.py --test

## Files

| File | Purpose |
|---|---|
| `taskflow_app.py` | The whole app (about 800 lines): storage, recommendation, planner, tests, UI |
| `requirements.txt` | Packages to install |
| `taskflow.db` | Created automatically on first run; holds the tasks |

## Putting it online (Streamlit Community Cloud)

1. Create a public GitHub repository and upload `taskflow_app.py` and `requirements.txt`
   (not `taskflow.db`).
2. Go to https://share.streamlit.io, sign in with GitHub, click **Create app**,
   choose the repository and set the main file to `taskflow_app.py`, then **Deploy**.
3. The free hosting can restart and reset `taskflow.db`, so reload the demo tasks
   before a review.

## Team split (by section of `taskflow_app.py`)

| Member | Section | Also responsible for |
|---|---|---|
| 1 | 4. Planner (`build_plan`, `detect_overload`, rescheduling) | `PlannerTests`, report, slides, roadmap |
| 2 | 2. Storage layer (SQLite, workspaces) | `StorageTests`, database diagram |
| 3 | 3. Recommendation engine (scoring, dependencies) | `RecommendationTests`, scoring flowchart |
| 4 | 6. User interface (Streamlit tabs) | Live demo, screenshots, manual test-case table |

## Scoring

    score = 0.45 * urgency + 0.30 * priority + 0.25 * fit

## Possible future work

Real login with passwords, recurring tasks, subtasks, calendar import, reminders,
backup and restore, progress charts.

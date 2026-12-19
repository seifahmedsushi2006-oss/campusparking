# campusparking

Cairo University · Software Engineering Phase 3. Local Django 6.1.4 demo using Python 3.13 and SQLite.

## Windows PowerShell

From the folder containing manage.py, run

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python manage.py migrate
.\.venv\Scripts\python manage.py seed_data
.\.venv\Scripts\python manage.py test
code .
.\.venv\Scripts\python manage.py runserver
```

Open http://127.0.0.1:8000/ and sign in. Ctrl+C stops the server. The seed command preserves existing accounts and prices.

## Demo

All five passwords are `pass123`. Use the main dashboard for approvals. Django /admin/ is a separate read-only inspection interface for a superuser.

1. As student1 register CU-100. As admin1 approve the vehicle.
2. As student1 apply for Zone A - Engineering. As admin1 approve. A 120-day permit reserves no space.
3. As security1 open Gate simulator. Use controller key `gate-demo`, CU100 and Zone A. Enter, replay the same ID, then exit with a new ID. Use another new ID to show an unmatched exit.
4. As staff1 sponsor a future visit of up to 12 hours. Approve before the start as admin1. Test single entry during the Cairo time window.
5. As officer1 report BAD_PARKING. Confirm as admin1, change the catalog price and check the original EGP 150 fine. Record an external payment reference once. NO_PERMIT starts at EGP 100.

Zone A has 2 spaces and Zone B - Science has 5. Counts are recorded stays, never sensor readings. Admin reconciliation resets a zone count to its open stays and records the reason.

## Architecture and Phase 2 changes

Django models represent MVC models, templates render the view and Django views act as controllers. parking/services.py owns rules BR01–BR14. Student, Staff, ParkingAdmin, ParkingOfficer and GateSecurityOfficer are User proxies sharing one login table.

Vehicles start Pending Verification, become Verified or Rejected and can be Archived when eligible. Permits go from Pending to Active or Rejected. Active permits become Expired on access at the end time. A newly registered plate needs fresh authorization.

Entry checks credentials, space and an active entitlement. Exit independently matches a stay even after expiry. Event IDs are global. Use one per physical movement. Atomic transactions include decisions, audit and counters. SQLite uses IMMEDIATE writer transactions because select_for_update alone does not lock rows there. The concurrency test uses a separate file database and two threads. The fine snapshot trigger is SQLite-specific.

## GitHub

Keep .venv, the local database and credentials out of Git. This is a localhost demo with DEBUG enabled and public demo defaults. Set DJANGO_SECRET_KEY and GATE_KEY in the environment and replace demo credentials before any deployment.

For a new private repository, with Git and GitHub CLI installed, run once from the project root

```powershell
git init -b main
git add .
git status --short
git commit -m "Build campusparking Phase 3"
gh auth login
gh repo create campusparking --private --source=. --remote=origin --push
```


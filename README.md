# Campus Parking Management System

Cairo University · Software Engineering · Phase 3

A Django application for registering vehicles, reviewing permits, sponsoring visitors, recording gate movements and managing fines. A permit authorizes a vehicle for a zone. It does not reserve a space.

## Team

| Student ID | Name |
| --- | --- |
| 20256008 | Mohamed elsayed |
| 20255044 | Omar ali kamal |
| 20255014 | Seif Ahmed mohamed |
| 20255083 | Mohamed hassan Abdellatif |

## Run locally

Tested with Python 3.13, Django 6.1.4 and SQLite. Open the folder containing `manage.py` in VS Code. In a Windows PowerShell terminal, run these commands once.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py seed_data
```

The seed command creates missing demo records and preserves existing accounts and prices. Start the server with this command each time.

```powershell
.\.venv\Scripts\python.exe manage.py runserver 8088
```

Open [CampusParking](http://127.0.0.1:8088/) and leave the terminal running. Press Ctrl+C to stop. GitHub Pages displays documentation only. The interactive application needs a running Python server.

## Account registration and approval

For an existing checkout, run `.\.venv\Scripts\python.exe manage.py migrate` before restarting Django. Migration 0004 keeps existing users out of the signup queue.

1. Choose **Register** on the login page or open [/register/](http://127.0.0.1:8088/register/).
2. Enter your name, username and password twice. Request Student, Staff or Gate security officer. Public signup cannot create an administrator or parking officer.
3. New accounts cannot sign in yet. Sign in as a parking administrator (local demo **admin1** / **pass123**) and check **Account requests**. Verify the identity and requested role against university records outside the app before approving, especially for staff and security.
4. Select **Approve account** or **Reject**. Sign out and try the new account. Approved users get their requested dashboard. Rejected accounts remain disabled and their usernames stay reserved. A security account still needs the controller key to submit gate movements.

Django handles password checks and hashing through [forms.py](parking/forms.py). The service records the request and review in the audit log. The six tests in `AccountRegistration` cover the three successful role flows, invalid inputs, rejection, permission checks, duplicate names and suspended accounts.

## Automated testing · Phase 2, Section 10

The bonus requires at least three core acceptance cases. [parking/tests.py](parking/tests.py) covers all 18 case IDs across 28 automated tests using Django's unittest-based TestCase and TransactionTestCase. The suite uses a separate test database and creates its own fixtures. No running server or seeded demo database is required.

From the project root, run the full suite in a second terminal.

```powershell
.\.venv\Scripts\python.exe manage.py test -v 2
```

With the virtual environment activated, the equivalent command is `python manage.py test -v 2`. Look for `Ran 28 tests` and `OK`. The reviewed run passed all 28 tests with no Django system check issues.

| Case | Test method | Behavior checked |
| --- | --- | --- |
| AT01 / FR01 | `test_AT01_login_and_roles` | Correct and incorrect login, forbidden admin action. |
| AT02 / FR02 | `test_AT02_registration` | Normalizes the plate, creates a pending vehicle and rejects duplicates and a third vehicle. |
| AT03 / FR03 | `test_AT03_review_reason` | Reject with a reason and record the reviewer. |
| AT04 / FR04 | `test_AT04_second_application` | Prevent duplicate requests and archival while pending. |
| AT05 / FR05 | `test_AT05_expiry` | Approval grants exactly 120 days. Entry at the expiry instant is denied. |
| AT06 / FR06 | `test_AT06_capacity_and_closure` | Capacity bounds and exit while closed. |
| AT07 / FR07 | `test_AT07_availability` | Ten spaces minus three stays, timestamp shown. |
| AT08 / FR08 | `test_AT08_duration` | Reject a 13-hour visit. |
| AT09 / FR09 | `test_AT09_tokens` | Distinct tokens issued at approval. |
| AT10 / FR10 | `test_AT10_last_space` and `test_AT10_replay` | Two concurrent requests for one space yield one Allow and one Deny. Replaying a saved event leaves occupancy unchanged. |
| AT11 / FR11 | `test_AT11_exit` | Exit succeeds after permit expiry. Replay does not decrement twice. Unmatched exits require review. |
| AT12 / FR12 | `test_AT12_officer_only` | Reject student report and accept officer report. |
| AT13 / FR13 | `test_AT13_snapshot_and_reference` | A fine retains its confirmation amount. Payment requires a unique, nonempty external reference. |
| AT14 / FR14 | `test_AT14_missing_stay` | Logged correction, capacity enforcement and matching exit. |
| AT15 / FR15 | `test_AT15_audit_scope` | Check structured decisions and audit access restrictions. |
| AT16 / FR16 | `test_AT16_personal_records` | Isolate vehicles and fines by owner. |
| AT17 / FR17 | `test_AT17_add_category` | Create a category, reject duplicates and negative amounts. |
| AT18 / FR18 | `test_AT18_archival` | Archiving frees a slot. An active permit or open stay blocks archival. |

Three additional tests cover single-use visitor admission, controller authentication and transaction rollback, and role-specific page access and privacy.

To demonstrate the last-space race independently, run

```powershell
.\.venv\Scripts\python.exe manage.py test parking.tests.ConcurrentGate.test_AT10_last_space -v 2
```

## Manual demonstration

All five local demo accounts use `pass123`. The simulator's separate controller key is `gate-demo`. Use the main sign-in page for every role. Sign out when switching roles.

| Step | Account | Action and expected result |
| --- | --- | --- |
| 1 | student1 | Register CU-100. The plate appears as CU100 with Pending Verification status. |
| 2 | admin1 | Approve the vehicle. Its status becomes Verified. |
| 3 | student1 | Request a permit for Zone A - Engineering. The application becomes Pending. |
| 4 | admin1 | Approve the permit. Check the validity dates and verify that occupancy has not changed. |
| 5 | security1 | In Gate simulator, enter CU100 in Zone A with a new event ID. Expect Allow and one additional occupied space. Repeat the same ID and verify the count stays unchanged. |
| 6 | security1 | Exit with a fresh ID. The count returns to its starting value. Another fresh exit requires review. |
| 7 | officer1 | Report BAD_PARKING for CU100. A Reported violation appears. |
| 8 | admin1 | Confirm the report, check the unpaid fine, then record a unique external payment reference. Verify Paid and review the activity log. |
| 9 | staff1 | Sponsor a different plate for a future visit of up to 12 hours. Have admin1 approve before the start. During the window, test entry, exit and denied re-entry with distinct IDs. |

Use fresh plates and event IDs for repeat demonstrations. Zone A starts with two spaces and Zone B - Science with five. The initial catalog lists NO_PERMIT at EGP 100 and BAD_PARKING at EGP 150.

## Architecture and code quality

| Component | Responsibility |
| --- | --- |
| [Models](parking/models.py) | Domain entities, relationships and database constraints. Student, Staff, ParkingAdmin, ParkingOfficer and GateSecurityOfficer are proxy subclasses sharing one User table. |
| [Services](parking/services.py) | Business rules BR01–BR14, role and ownership checks, separate entry and exit workflows, audit records and transaction boundaries. |
| [Routing](parking/urls.py) and [views](parking/views.py) | MVC controller responsibilities. Route requests, delegate decisions to services and return responses. |
| [Templates](parking/templates/parking/) | MVC presentation layer. Render role-specific HTML forms, decisions and recorded availability. |
| [Migrations](parking/migrations/) | Recreate the schema and protect confirmed fine amounts with a SQLite trigger. |
| [Demo data](parking/management/commands/seed_data.py) | Create reproducible accounts, zones and violation categories. |

**Vehicle lifecycle.** Pending Verification leads to Verified or Rejected. Eligible vehicles can be Archived to retain history. An account may hold up to two non-archived vehicles.

**Permit lifecycle.** Pending leads to Active or Rejected. Active becomes Expired after 120 days. An account may have only one pending or active permit across its vehicles.

**Concurrency.** SQLite uses IMMEDIATE transactions to serialize writers before they check availability. SQLite does not provide row locking through select_for_update. The stay, counter, visitor consumption, gate event and audit entry commit together or roll back together.

**Scope.** Occupancy comes from recorded stays. The gate is simulated and payment happens externally. Replace the demo credentials and keys, disable debug mode and configure deployment settings before public use.


## Upgrade from the original Phase 3 release

Stop the development server and back up db.sqlite3 before replacing project files. Keep the existing database and virtual environment. Run the migration command above before restarting. Migration 0003 adds fields and gives existing approved and used passes unique tokens. Earlier audit rows retain their original details and are labeled Legacy.

**Design refinement.** The dashboard delegates audit visibility to an interchangeable policy. AdminAudit returns all records, SecurityAudit selects only gate records and the base policy denies access. The service accepts a policy mapping and checks authorization independently. The ORM remains a direct dependency. The pass token identifies the approval. Gate authorization still uses plate, zone, server time and consumption status.

## Additional manual test record

These are manual checks for the team to perform. Automated results do not substitute for observed outcomes. Record tester, date and evidence during the run.

| ID | Steps | Expected result | Actual / evidence |
| --- | --- | --- | --- |
| AT07 | Note the time, admit one car and refresh the zone panel. | Occupancy increases and the Cairo timestamp updates. | Pending |
| AT09 | Approve two visits for distinct plates and inspect the staff dashboard. | Each approved visit shows a different token. | Pending |
| AT14 | With a free space use Open missing stay, plate TEST42, owner student1, incident INC42 and reason Gate offline. Retry at capacity. | First stay opens with audit evidence. No overbooking. Exit TEST42 to release the space. | Pending |
| AT15 | Inspect Activity log as admin1, security1 and student1. | All records, gate records only, then no audit panel. Personal records remain visible. | Pending |
| AT17 | Add a new category LANE_BLOCK for 75 EGP, then try the same code and a negative price. | Only the original valid category is saved. | Pending |

The suite maps to all 18 acceptance IDs. It checks selected scenarios, not every possible input combination.

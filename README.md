# timetable-generation-and-monitoring
A web-based timetable generation and monitoring system using Genetic Algorithm, with teacher leave management and automated substitution.

## Substitution email setup

When an administrator assigns a substitute from **Update Timetable**, the system
records the assignment and can email both the absent teacher and substitute.
Gmail requires 2-Step Verification and an App Password; use the App Password,
not the account password.

```powershell
Copy-Item .env.example .env
# Edit .env and set SMTP_EMAIL and SMTP_APP_PASSWORD
pip install -r requirements.txt
python manage.py runserver
```

Place `.env` in the repository root, next to `manage.py`; settings resolve this
absolute path from `config/settings.py`, independent of the server's working
directory. The file is ignored by Git; never commit your app password. Both
recipient checkboxes are enabled by default and can be selected independently.
The substitution is saved even if an email address is missing or Gmail delivery
fails. The page shows the exact SMTP exception, and server logs include whether
the sender is configured and whether the app-password length is 16, never the
password itself.

## Saturday schedules

Generated Monday-to-Friday timetables use the full school day. Saturday omits
the lunch break and runs the middle four-period block continuously between the
morning and afternoon breaks. It includes only periods ending by the configured
Saturday cutoff, which defaults to 12:30 PM and can be changed in **Create
Timetable**. To extend a specific Saturday for a class and section, select that
date in **Update Timetable** and use **Convert Saturday to Full Day**; the
afternoon periods can then be assigned or covered by a substitute.

In **Create Timetable**, administrators can optionally set a shared period
duration in minutes. The value applies to every period and must fit within the
school day around its breaks. Leave it blank to keep automatic period timing.
The weekday layout uses eight periods in four blocks of two, separated by the
morning break, lunch, and afternoon break. On Saturday the second and third
blocks become one continuous four-period block without lunch. Both short breaks
have separately configurable start and end times.

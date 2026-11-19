# timetable-generation-and-monitoring
A web-based timetable generation and monitoring system using Genetic Algorithm, with teacher leave management and automated substitution.

## Substitution email setup

When an administrator assigns a substitute from **Update Timetable**, the system
records the assignment and emails the substitute teacher. Configure an SMTP
account in the environment before starting Django:

```powershell
$env:EMAIL_HOST = "smtp.gmail.com"
$env:EMAIL_PORT = "587"
$env:EMAIL_USE_TLS = "true"
$env:EMAIL_USE_SSL = "false"
$env:EMAIL_HOST_USER = "school@example.com"
$env:EMAIL_HOST_PASSWORD = "your-smtp-app-password"
$env:DEFAULT_FROM_EMAIL = "school@example.com"
python manage.py runserver
```

Use the SMTP credentials or app password supplied by your email provider; do
not commit credentials to the repository. If SMTP delivery fails, the
substitution remains recorded and the administrator is shown a delivery error.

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

# Publication reports

This directory is maintained by `.github/workflows/update-index.yml`.

- `latest.md`: last hourly publication report.
- `hourly/YYYY-MM-DD/HHMM.md`: one Markdown report per hourly run.
- `daily/YYYY-MM-DD.md`: aggregate report for the day.

The workflow writes reports to a temporary work area, then commits generated Markdown, `public/index.*` and the Telegram message cross-index `public/telegram-index.json`. No runner-local state, token or document byte is committed.

The report distinguishes:

- `new_acts`: new acts appeared in the current window.
- `changed_acts`: existing act metadata changed.
- `removed_acts`: acts left the current window.
- `no_changes`: no index difference was observed.

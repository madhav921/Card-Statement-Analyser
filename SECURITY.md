# Security

Only the latest version gets fixes.

To report a problem, open an [issue](https://github.com/madhav921/Card-Statement-Analyser/issues) that says you found one, without the details, and the maintainer will arrange a private way to share them. Never attach a real statement.

- **Local page:** listens on `127.0.0.1` only. Checks `Host` and `Origin` on every request, so other websites cannot reach it. Strict Content-Security-Policy.
- **Demo:** the same page plus rate limits. No database, secrets, cookies or accounts.
- **PDFs:** at most 10 MB and 60 pages (3 MB and 30 pages in the demo). Unlocked in a private temp folder that is always deleted.
- **Logs:** an unexpected error logs its type only, never its text.

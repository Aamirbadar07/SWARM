# Troubleshooting

Run the doctor first. It names the problem and the fix without printing secrets:

```powershell
.runtime\Scripts\python.exe scripts\doctor.py
```

| Symptom | Cause | Fix |
|---|---|---|
| "Python 3.12 or newer was not found" | Python missing or not on PATH | Install Python 3.14 from python.org and tick **Add python.exe to PATH**. Typing `python` and seeing the Microsoft Store means the PATH option was not set. |
| Setup: "Package installation failed" | No internet, proxy or firewall | Connect and rerun `SETUP-SWARM.cmd`. Behind a proxy set `HTTPS_PROXY` first. |
| "Existing .runtime does not work on this PC" | An environment copied from another computer | Setup rebuilds it automatically. You can also delete the `.runtime` folder. |
| "The user interface is not built and Node.js is not installed" | Running from a source clone without `frontend/out` | Use the release ZIP, or install Node.js 20.9+ and rerun setup. |
| "Port 8765 is used by another program" | Another app on the port | `set PORT=8775` then `START-SWARM.cmd`, or close the other app. `STOP-SWARM.cmd` only stops SWARM. |
| Browser shows "This site can't be reached" | Server window closed | Run `START-SWARM.cmd` again and keep the window open. |
| "Cannot reach the SWARM server" banner | Server stopped while the page was open | Restart, then press Retry or reload. Your session is saved in `swarm.db`. |
| "Session unavailable" | Different browser profile or cleared cookies (sessions belong to the browser) | Choose **New procurement**. |
| "Planning was interrupted" | The server restarted during a run | Press **Edit** and **Recalculate plan**. The constraints were kept. |
| "Use whole rupees and today's vegetarian demo menu only" | The local grammar refuses diets, allergens, decimals, "tomorrow" and similar | Rephrase, or use **Edit** for exact values. |
| "Use a time such as before 4 PM or before 15:00" | Ambiguous time like "before 4" | Add AM/PM or use 24-hour time. |
| Activity shows "OpenRouter Free timed out · Local rules (fallback)" | Free provider slow or busy | Expected sometimes. The result came from local rules. Check the brief, or use Edit. |
| "authentication failed (401)" / "rate limited (429)" | Wrong key, or quota reached | Issue a new key privately. The provider cools down automatically (300 s or `Retry-After`). |
| Mode label says "Local rules" although you set a key | `SWARM_MODE=auto` or the `SWARM_ALLOW_*` flag is missing | Set both, then restart. The doctor lists enabled providers. |
| `database is locked` | Another program holds `swarm.db` (for example a sync tool or DB browser) | Close it. SWARM uses WAL mode so its own reads do not block. |
| Corrupt or unwanted local data | — | Stop SWARM, then rename `swarm.db` (and `swarm.db-wal`, `swarm.db-shm`). A fresh database is created on start. Rename rather than delete, so you keep a backup. |
| PowerShell: "running scripts is disabled on this system" | Execution policy applies to `.ps1` files | SWARM uses `.cmd` launchers, which are not affected. Double-click them or run `cmd /c START-SWARM.cmd`. |
| PowerShell API calls lose the ₹ sign | Windows PowerShell 5.1 does not send bodies as UTF-8 | Write `INR 5000` or `Rs 5000` in scripts. |
| `npm run build` warns about another lock file | A `package-lock.json` in a parent folder | Already pinned with `outputFileTracingRoot`. Update `next.config.mjs` only if you moved the frontend. |
| Docker: "failed to connect to the docker API" | Docker Desktop not running | Start Docker Desktop and wait for "Engine running". |

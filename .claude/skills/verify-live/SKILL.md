---
name: verify-live
description: Check a running deployment from the outside with the live checks. Use after every deployment and before calling a feature done.
---

# Check a deployment

1. Give the script the logins of the deployment through the environment. Without them it uses those of `make dev`:

   ```bash
   ADMIN_EMAIL=... ADMIN_PASSWORD=... VIEWER_EMAIL=... VIEWER_PASSWORD=... MCP_TOKEN=... \
     make verify URL=https://<domain>
   ```

2. Read every line, not only the last one. A line shows what was seen, for example which model answered after a failure.
3. If a check fails, run it again once by itself through the same request with `curl -i`, and open its trace in the admin UI with the ID from `x-tomato-trace-id`. The trace shows every attempt.
4. Failures that are not bugs: a `429` of a provider account with a low limit, and a daily budget of the platform that is used up. The trace names both.
5. A new feature needs its own check in `scripts/verify_live.py`: a function that asserts what the spec promises and returns one line about what it saw.
6. Afterwards look at the pages in a browser, at laptop and phone width. The script does not see the UI.

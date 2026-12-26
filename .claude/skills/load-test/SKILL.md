---
name: load-test
description: Measure the gateway under load and update the report. Use after a change of the hot path, or to get numbers for another machine.
---

# Run the load test

1. Commit first. The report names the commit, and the platform for the test is built from the working tree.
2. Close what uses the processor. The client, the gateway and the mock providers share one machine.
3. Run it. It takes about 20 minutes, needs about 4 GB of memory for a platform of its own, and leaves a running `make dev` alone:

   ```bash
   make load MACHINE="MacBook Pro"
   ```

   On a server without uv: `python3 loadtest/run.py "<name>"`, then copy the file from `loadtest/results/` back and run `uv run python loadtest/report.py`.
4. Read `docs/LOAD_TEST.md`. Look at these first:
   - **Client late, p95.** Above 10 ms the client itself was too slow, and the numbers of that step say nothing about the gateway.
   - **Added** against **own number**. A large gap means time in front of the gateway's timer: the reverse proxy, new connections or a busy event loop.
   - **Traces saved** after the database came back. They must equal the traces sent.
5. If a target is missed, keep the number and look for the cause. Do not run it again until it looks better.
6. Never type a number into the docs. `report.py` writes them. If the measured answers changed, update the text in `ARCHITECTURE.md` section 17.

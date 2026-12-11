# Broadcast Command (example Termora plugin)

Runs one command on several SSH servers and shows each server's output and result in its own tab.

* Choose servers in the checklist (or right-click a server in the Server Manager → **Add to Broadcast**).
* Enter a single-line command and click **Run on selected servers**.
* Termora shows the command and every server and asks you to approve the run; dangerous commands are flagged
  and need an extra confirmation. Nothing runs without your approval.
* Each server gets a tab with ✓ / ✗ / ■ status, the exit code and the output. **Cancel** stops the run.

Permissions: `read_servers`, `execute_command`, `register_sidebar`, `register_menu`, `show_notifications`.
Commands run through Termora's own SSH service (your saved credentials and host-key checks); the plugin never
sees passwords or keys.

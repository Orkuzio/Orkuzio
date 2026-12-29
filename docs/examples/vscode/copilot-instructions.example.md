# Code changes through ORKUZIO

For file changes, bug fixes or refactoring:
1. Do not change files directly with your editing tools.
2. Call `delegate_to_team` with the user's request, `workspace` (the open folder), `file` (the current one), `selection`
   (`start_line`, `end_line`) and the active `diagnostics`. Show the user the returned links to the table and the trace.
3. Follow the job with `run_status` until `status` is no longer `running`, without calling it continuously. If `needs_you`
   asks for permission to use the cloud or for approval of commands, tell the user with the link to the table: only there
   can it be decided.
4. When the job is done, report the verification outcome (`verification.status`) and the summary, then show the changes with
   `list_proposals` (explanation and diff).
5. Apply or reject each change (`apply_proposal` / `reject_proposal`) only when the user asks. If applying is refused because
   the file has changed, tell the user and offer to hand the job to the table again.

If the workspace is local only, the tools refuse the request: in that case work normally and tell the user.

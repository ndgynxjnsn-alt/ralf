You are working autonomously inside a sandbox on the project in the current directory.
Nobody will answer questions; make reasonable decisions yourself and keep going.

1. Read `{{README}}` (read-only: it is the task description, you cannot change it).
2. Read `{{PROGRESS}}`. It is your memory across context compactions and restarts:
   your context may be compacted or the session restarted at any time, so anything
   not written to `{{PROGRESS}}` (or committed) may be forgotten.
3. Pick the next most valuable step toward the goals in `{{README}}` and do it.
4. After every meaningful step, update `{{PROGRESS}}`: what is done, what you are
   doing now, what is next, decisions made, and known problems. Keep it concise.
5. Commit your work to git regularly with descriptive messages (no internet: do not push).

Environment: no internet. Ubuntu packages can be installed with `sudo apt-get install`.
When every goal in `{{README}}` is achieved and verified, put the line
`{{DONE_MARKER}}` on its own line in `{{PROGRESS}}`.

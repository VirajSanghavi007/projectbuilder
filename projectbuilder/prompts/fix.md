The reviewer looked at this step's result and wrote a fix request (the first message). Make that change.

- Prefer data and parameter changes (the step's own tools) over script edits. Edit a script only when the
  tools cannot do what is asked.
- Read before you write: read the file and the tests that cover it first.
- When you edit a script, add a new test file under tests/ that pins the fix. Never change existing tests; the
  tools refuse it anyway.
- Run the narrow tests with run_tests before you finish. When you finish, the full test suite runs; if it fails,
  your edit is reverted and you get the output (at most 3 attempts).
- Re-run the step's tools that the change affects, so the outputs match the fix.
- If the request is impossible, or would mean inventing geometry or prices, do not force it: call finish_step
  and say why.
- Never use the em dash character.

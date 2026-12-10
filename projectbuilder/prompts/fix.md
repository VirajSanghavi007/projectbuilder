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

## New special module

When the request lists leftovers (layers no role names) for a new special module:

1. If a leftover is a wall, glass, stone, pitched roof, slab or a solid (a closed outline pushed up from a base to a
   top), do not write a module: set layer_roles (and layer_heights) with set_params and re-run build_model.
2. Otherwise copy projectbuilder/special/_template.py to projectbuilder/special/<name>.py (a short lowercase name,
   the same as NAME). claims picks the leftover outline ids from the request; build returns the part.
3. Add tests/projectbuilder/test_special_<name>.py with a small made-up DXF of the leftover shape (see
   general_helpers.py): it claims the shape and builds the part. Change no existing test.
4. Re-run build_model: the new module is picked up on its own, nothing to register. Check the leftovers table no
   longer lists those layers.

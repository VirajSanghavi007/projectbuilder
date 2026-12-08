# Step 5: Costing sheet

Write the costing sheet from the imported panels and the step 4 yields.

1. If the reviewer or the prompt points to a rates file in the project folder, call `set_rates_file` with its
   path (relative to the project folder, for example `input/rates.json`). Otherwise the shipped rates file is
   used: it is a placeholder with no prices yet.
2. `build_costing`.

Never invent a rate or a price. A missing rate stays empty; the Amount cells are formulas that fill in once a
rate is there. If the rates file is a placeholder, say plainly that the sheet has no real prices yet.

Your summary gives the rows, panels, kWp and kWh per year, how many rows have a rate, and whether any panel
specs or rates are placeholders.

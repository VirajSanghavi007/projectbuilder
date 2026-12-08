Design a 1440 px desktop web app screen for ProjectBuilder, a local tool for an Indian architecture firm.

Users: architects and a BIPV (building-integrated solar) partner. They upload one CAD drawing (DWG) and a short prompt; an AI agent then runs five steps: read and clean the drawing, build a 3D Revit model, import the solar components the partner placed, compute the sun path and yearly generation, and write a costing sheet. After each step the agent stops at a review gate.

Their problems: they must judge each step quickly and trust it. They need to see what the agent did, the 3D result, and how much each step cost. They correct a step by typing a plain fix request; the agent may change data or scripts and then proposes a reusable lesson they can save for this surface, this project or all projects. Sometimes the agent asks them a question and waits.

Constraints: plain HTML page, no framework; a three.js 3D viewer must take most of the space; status must never rely on colour alone; light theme.

How it looks now: three columns. Left: project list and a New project form (name, drawing file, prompt), plus an upload box for the partner's components file. Centre: the 3D viewer with a colour mode select (by component kind or by kWh per kWp), a day select and a time slider that moves the sun and shadows, a sun path dome, and a small legend; step 1 shows the cleaned plan image instead. Right: the five steps with status chips (pending, running, waiting for you, at gate, approved, stale, failed), then the gate: summary, token use and cost, metrics, problems, a monthly kWh bar chart, tables, notes, file links, lessons used, the fix result, a question box, a Save lesson card, Approve and Re-run buttons, and the fix request box. A second tab lists all lessons with Edit and Retire. A banner warns when the AI, AutoCAD or Revit is unavailable. The header shows the AI model in use and the project's running cost.

Propose a clearer layout and visual style.

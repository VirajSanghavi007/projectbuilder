Redesign a 1440 px desktop web app screen for ProjectBuilder, a local tool for an Indian architecture firm. Make it look polished and calm, like a modern design tool.

Users: architects and a BIPV (building-integrated solar) partner. They upload one CAD drawing and a short prompt; an AI agent runs five steps (clean the drawing, 3D model, import solar panels, sun path and yearly yield, costing) and stops after each one for their review.

Problems: steps can take minutes and they cannot tell if anything is happening. They must judge each result quickly, see what the agent did and what it cost, and correct it by typing a fix request. Sometimes the agent asks a question and waits.

Needs: both side panels can be collapsed to a thin edge and pulled back out, so the 3D view can fill the screen. A clear live "working on X, 1 min 12 s" state. Status never by colour alone.

Constraints: plain HTML, no framework; a three.js 3D viewer takes most of the space; light theme.

How it looks now: three plain columns. Left: project list, a New project form (name, drawing file, prompt) and an upload box for the partner's panels file. Centre: the 3D viewer with colour mode, day and time controls, a sun path dome and a legend; step 1 shows a plan image instead. Right: project name with Rename and Delete, five steps with status chips (pending, running, waiting for you, at review, approved, stale, failed), a live "Now:" line, a "What it did" activity list, then the review: summary, cost, metrics, problems, a monthly kWh chart, tables, files, lessons used, the agent's question with an answer box, Approve, Re-run, and a fix request box. A second tab lists saved lessons. A header shows the AI model and the cost so far; a banner warns when a tool is missing.

Propose a clearer layout, hierarchy and visual style.

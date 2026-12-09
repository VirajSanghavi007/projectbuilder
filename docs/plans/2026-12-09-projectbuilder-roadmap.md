# ProjectBuilder roadmap (2026-12-09)

The code belongs to the company; it is built by Viraj as an intern. No obfuscation (it would break the self-editing fix agent).

Changes and Additional Feature Integration, in the order to do them (1 to 6 are decisions and requests that can start right away while coding continues):

1) Ask Soham for a sample panel file so the panel-area matching isn't blocked later
2) Get written employer approval before client drawings are sent to OpenAI/Anthropic/Gemini
3) Decide whose API key each installed copy uses, and add spending limits
4) Real costing rates: `rates/rates.json` is still a placeholder with every rate empty, so step 5 produces quantities but no prices until the company's costing sheets are loaded
5) Choose which Revit versions are supported and test on each of them
6) Packaging trial run: build a rough .exe and test it on a second PC to find what breaks outside this machine
7) Drawing units and scale check: confirm mm, m or inches before building the model, or every dimension and kWp downstream is off
8) Site location and true north for every project: the sun path and kWh depend on them, so the app must ask for or confirm them every time rather than use a silent default
9) Fix the Browse option on set folders for DWG files and panel designs so the person can pick from them directly every time
10) Work only in designated folder spaces, and move any project cancelled after review into a separate cancelled folder
11) AI messages a person can read: say what was done, what was assumed and what is uncertain
12) More model types: today only `walls_roofs` is finished (the skylight type isn't committed yet), so collect the main kinds of drawing the company gets and add a type for each, or most DWGs will be forced into the wrong type
13) Auto-prompting: for every DWG, draft the prompt from a summary of the drawing and of what the app can build; the person approves or edits it; if no model type fits, the app says what is missing
14) Real panel component format: step 3 reads a stand-in JSON format we invented, and it has to be replaced or converted once Soham's real file is known
15) Match the panel areas to the cleaned 3D model after the 2D to 3D conversion (Soham), once his file format is known
16) Shading: generation is unshaded today, so the yield is too high wherever a roof or nearby building blocks the sun; it needs at least self-shading before numbers go to a client
17) Backups and undo back to the last approved version of a model
18) Log files and crash reports that users can send when something fails
19) Lock a project while someone has it open so two people can't corrupt it
20) Batch several projects at once as a queue: each project isolated, resumes after a crash, Revit work one project at a time, each project still stopping at its review points
21) Cost meter showing the AI spend for each project live
22) Approval trail showing who approved each step and when
23) Project dashboard with each project's status and search
24) Notifications when a batch finishes or a project is waiting for review
25) Before and after compare of a fix in the 3D viewer
26) Connect to Google Drive to get DWG files and Google Sheets for the costing sheet (Slides left for later), after the employer approves Google access
27) Client report export as a PDF with the model, panel layout, sun path and costing
28) The Revit version (hardcoded to 2027), the pyRevit path and the seed `.rvt` must come from the setup wizard instead of being fixed in code, and pyRevit must be on the wizard's checklist
29) Setup wizard that detects Revit, AutoCAD and other required tools, sets up the configuration and shows a checklist with download links for anything missing
30) A screen to enter the API key that stores it in Windows Credential Manager: today it must be set as an environment variable, which normal users won't do
31) Ship git, Python and the test suite with the installed copy: the fix agent commits its edits with git and checks them by running the tests, so without these the fix agent can't work on another PC
32) Installer with a launcher .exe and its own app window, a SHA-256 checksum for the download, no obfuscation
33) Updates that install a new version without wiping projects or lessons (app files and user data in separate folders)
34) Shared lessons and fixes across machines, with someone approving them, so the copies don't drift apart
35) Expect the Windows "unknown publisher" warning without a code-signing certificate, and warn colleagues
36) Demo project with a sample DWG that runs end to end, for training and showing your employer

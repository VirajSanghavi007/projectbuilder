#! python3
"""pyRevit entry point for the Maitri build: runs dynamo/maitri_revit.py in Revit with pyRevit's CPython.

    pyrevit run dynamo\maitri_pyrevit.py <seed.rvt> --revit=2027 --purge

The seed model is only what pyRevit opens to start Revit; the build makes a new project from the
template and saves it to revit/Maitri.rvt, so do not pass revit/Maitri.rvt itself as the seed.
The step log goes to revit/checks/maitri_build.json (ends with "done": true).
"""
import os

ROOT = r"C:\Storage\Projects\Internship\workflow"
SCRIPT = os.path.join(ROOT, "dynamo", "maitri_revit.py")
exec(compile(open(SCRIPT, encoding="utf-8").read(), SCRIPT, "exec"))

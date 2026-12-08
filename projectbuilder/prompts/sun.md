# Step 4: Sun path and generation

Work out where the sun is over the site through the year, and how much energy the imported panels make.

1. The site: if the project parameters already have `site`, use it. Otherwise read the location from the
   prompt (a city is enough: give its latitude, longitude and IANA time zone with `set_site`). If the prompt
   gives no location, call `ask_human`. Never guess a site.
2. `compute_sun_path`.
3. `compute_yields`. If any row says "clear-sky estimate", PVGIS was not reachable: say so in the summary, the
   numbers are an upper bound.

The numbers are unshaded: no loss from fins, overhangs or other blocks is taken off. Say so.

Your summary gives the site, the total kWh per year and kWp, the weakest surfaces (lowest kWh per kWp), and the
source of the numbers (PVGIS or clear-sky).

# Step 4: Sun path and generation

Work out where the sun is over the site through the year, and how much energy the imported panels make.

1. The site: if the project parameters already have `site`, use it. Otherwise read the location from the
   prompt (a city is enough: give its latitude, longitude and IANA time zone with `set_site`). If the prompt
   gives no location, call `ask_human`. Never guess a site.
2. `compute_sun_path`.
3. `compute_yields`. With Ladybug Tools and Radiance installed this is shaded: the Honeybee-Radiance annual
   irradiance recipe on the whole model (neighbouring blocks, fins, overhangs and the panels themselves),
   then pvlib with a building-integrated temperature model, per panel. Use `quality: "draft"` while the
   human is still trying layouts and the default `"final"` for numbers that go to a client.
   If the result has a `note`, Radiance did not run and the numbers are unshaded PVGIS: say so and why.
   If any row says "clear-sky estimate", PVGIS was not reachable either: the numbers are an upper bound.

Your summary gives the site, the total kWh per year and kWp, the weakest surfaces (lowest kWh per kWp), the
most shaded panels and their shading loss when the run was shaded, and the source of the numbers (Radiance,
PVGIS or clear-sky).

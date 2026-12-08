# Costing rates file

Step 5 (`projectbuilder/costing.py`) fills the Rate column of `costing.xlsx` from a rates file. Viraj's costing
sheets are not here yet, so the shipped `rates/rates.json` is a **placeholder**: it has the right shape but no
prices (every `rate` is `null`), and the sheet says so. Replace it (or point a project at another file with the
step's `set_rates_file` tool) once the real rates arrive.

```json
{
  "placeholder": true,
  "currency": "INR",
  "note": "free text shown in the Notes sheet",
  "rates": {
    "roof_tiles:Tile 1200x420": {"rate": null, "unit": "each"},
    "spandrel:*": {"rate": 4500, "unit": "m2"}
  }
}
```

| Key | Meaning |
|---|---|
| `placeholder` | `true` while the values are not real prices; the Notes sheet then says "Rates: placeholder, not real prices" |
| `currency` | shown in the Rate and Amount column headers |
| `rates` | price key to `{rate, unit}`; `rate` `null` leaves the cell empty |
| `unit` | `each` (per panel), `m2` (per square metre of panel) or `kWp` |

A component's price key is its spec's `price_key`, else `<type>:<spec name>`. A key `<type>:*` is the fallback for
every component of that type. The Amount cell is a formula (quantity in the rate's unit times the rate), so it
also fills in when someone types a rate into the sheet by hand.

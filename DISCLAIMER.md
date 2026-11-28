# Disclaimer

floorplan-suite is a **design aid**. It is **not** a building-permit compliance check, and it does not replace a licensed architect or engineer, or the authority having jurisdiction.

- **Packs store values and citations, not code text.** Code packs record a numeric value, its unit, a citation (document and, where confirmed, clause) and a status. They never reproduce the wording of building codes, many of which are copyrighted.
- **Statuses mean what they say.**
  - `code` means the value was checked against the official text.
  - `secondary` means it was taken from a secondary source.
  - `unverified` means nobody has checked it yet.

  Unverified values appear as **warnings** in every gate report and are never presented as a pass or fail.
- **v0.1 values are almost all unverified.** Every code value, and every benchmark and block value except the 0.3 m planning module (a floorplan-suite convention), was written without a checked source. A value is only marked `benchmark` once its citation is filled in. Check them before any use beyond early design.
- **Codes change and are adopted locally with amendments.** Always confirm the current regulation, local amendments and planning rules with the authority for your site.
- **Benchmark values** (furniture sizes, clearances, wall thicknesses, area targets) are common practice or starter values. They are not legal requirements.
- **You are responsible** for verifying every value and every drawing before using them for permits, tender or construction.

The software is provided "as is", without warranty of any kind (see LICENSE).

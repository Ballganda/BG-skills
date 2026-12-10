---
"bg-skills": minor
---

`decomp.py report` gathers open flag claims per unit. A unit with claims gets one `flag-claim:` line: each alternate with the tickets claiming it, and the count of the unit's functions matched under its own flags. A unit with claims and matches ends its line with `SUSPECT-BOUNDARY`, since a unit has one flag set. A `FLAG-CLAIM` line tells the user to run `/decomp-setup`. A project with no open claim prints none of these lines, and a parked ticket is never counted as matched. The early warning names the contract's alternates as the first thing to test when it lists any, and reads as before when it lists none. No contract key is added, so `decomp-setup`'s upgrade changes nothing for an existing project.

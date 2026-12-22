# skill-writer checklist - kicad-skill (2026-12-22, render noise per view)

- [x] Change: references/gotchas.md, "High-quality 3D renders are not bit-reproducible", Do line.
      The single "under 0.4 % of pixels left" threshold is replaced by the measured noise per view
      (about 0.02 % top and bottom, about 0.8 % iso), a cutoff at half of a view's figure, the
      diff-image command and how to read it, the compare's exit codes, and the action for edge
      noise (restore) and for a change in one place (commit).
- [x] Decisions: d-20261222-d247f223
- [x] RED (headless claude -p, text only, haiku and opus, the page as on origin/main): for a
      0.6 % iso result after a net rename both answered NOT STATED for what to do, and NOT STATED
      for how to tell noise from a small real change.
- [x] Every command executed before GREEN (ImageMagick 7.1.2-5, synthetic 1600x1200 renders):
      the one-command compare prints `121 (6.30208e-05)` for 121 changed pixels; on colour input
      the diff image marks changed pixels srgb(255,0,0) on white (grayscale input gives a grayscale
      image, so the colour is stated for real renders only); exit 0 for identical images, 1 for
      differing ones, 2 for a missing file.
- [x] GREEN round 1 (both tiers, four questions): all quoted. Gaps closed: exit 1 is not a
      failure while 2 is, a net rename moves no rendered pixel, the restore command.
- [x] GREEN round 2 (both tiers, three touched questions): all quoted. Gaps closed: "well below"
      given a number (half of the view's figure), the action for a change in one place.
- [x] GREEN round 3 (both tiers: 1.1 % iso and 0.01 % top after a moved part; 0.3 % iso and
      0.005 % top): both opened the diff for the first pair and called the second noise, quoting
      the cutoff sentence. No new undecided gap.
- [x] Declined gaps: a value exactly at half of a view's figure (both tiers sent it to the diff
      image, which is the safe side); how many renders the noise figures rest on (two boards, two
      dates; the figures are stated as approximate); renders at other quality levels (the trap is
      about `--quality high`, named in its first line).
- [x] Fix-round checks: no added line over the file's 120 columns, no non-ASCII, fences
      untouched; the paragraph after the edit (the Gerbers sentence) still reads on its own.
- [x] `skill_decisions.py check kicad-skill`: 0 findings.

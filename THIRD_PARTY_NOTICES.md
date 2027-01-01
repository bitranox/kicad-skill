# Third-party notices

kicad-skill includes material adapted from the following projects. Each is used under its own
license, reproduced below.

## kicad-happy

- Source: https://github.com/aklofas/kicad-happy
- Commit: 6b9767e19979cdef91631573753b1547efdbeab9
- Files:
  - `skills/kicad/scripts/kicad_core/sexp.py`, used in `src/kicad_skill/domain/sexpr.py` (the
    s-expression tokenizer rules: C escapes in quoted tokens, `#` comments at line start, atom
    boundaries, the nesting cap, KiCad's brace-escape table and `UnescapeString` behaviour)
  - `skills/kicad/SKILL.md`, sections "Design Review Contract", "Minimum Review Checklist" and
    "Common Review Failure Modes", adapted in `skills/kicad-skill/references/design-review.md`
- License: MIT

```text
MIT License

Copyright (c) 2025 Andrew Klofas

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## kicad-claude-skills

- Source: https://github.com/forstnernoqq/kicad-claude-skills
- Commit: 126bbd20234085bd42d25e310b1a764093e204e5
- Files:
  - `skills/kicad-schematic/SKILL.md` (readability conventions, the restructuring procedure, the
    schematic gotchas), adapted in `skills/kicad-skill/references/schematic-readability.md`
  - `skills/kicad-pcb-workflow/reference_jlcpcb.md` (JLCPCB board rules, assembly and part
    selection), adapted in `skills/kicad-skill/references/fab-jlcpcb.md`
  - `skills/kicad-pcb-workflow/templates/jlcpcb_2layer.kicad_dru` and `jlcpcb_4layer.kicad_dru`,
    copied to `skills/kicad-skill/templates/` with one added comment line naming the source
  - `skills/kicad-pcb-workflow/scripts/jlc_assembly.py` (JLC's BOM and CPL columns, fitted parts
    only, references in natural order, and the report of parts without an LCSC number, fitted
    parts without a position and placed parts that are not assembled), adapted in
    `src/kicad_skill/domain/fab/jlc.py`, driven by `src/kicad_skill/adapters/kicad_cli/jlc_files.py`
- License: Unlicense

```text
This is free and unencumbered software released into the public domain.

Anyone is free to copy, modify, publish, use, compile, sell, or
distribute this software, either in source code form or as a compiled
binary, for any purpose, commercial or non-commercial, and by any
means.

In jurisdictions that recognize copyright laws, the author or authors
of this software dedicate any and all copyright interest in the
software to the public domain. We make this dedication for the benefit
of the public at large and to the detriment of our heirs and
successors. We intend this dedication to be an overt act of
relinquishment in perpetuity of all present and future rights to this
software under copyright law.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT.
IN NO EVENT SHALL THE AUTHORS BE LIABLE FOR ANY CLAIM, DAMAGES OR
OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE,
ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR
OTHER DEALINGS IN THE SOFTWARE.

For more information, please refer to <https://unlicense.org/>
```

## NewStroke font

- Source: http://vovanium.ru/sledy/newstroke/en, and `tools/newstroke` in
  https://gitlab.com/kicad/code/kicad
- Author: Vladimir Uryvaev
- Files: the glyph corners in `src/kicad_skill/domain/pcb/stroke_font.py`, measured from Gerber
  plots kicad-cli makes of the font. No text of KiCad's generated `newstroke_font.cpp`, which
  carries a GPL notice, is used.
- License: CC0, by the author's page and the font's own `README.txt` in KiCad's repository:
  https://creativecommons.org/publicdomain/zero/1.0/

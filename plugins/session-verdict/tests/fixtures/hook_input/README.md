# Hook input fixtures

These files are the shape of the JSON a Claude Code `SessionStart` command hook receives on stdin, taken from the
vendor's hooks reference (the "Common input fields" and "SessionStart input" sections) as the SV-D13 design record
read it. **From the docs, not witnessed**: no hook ran to produce them, so no field here is a measurement of what
Claude Code sends. `@CWD@` is replaced by the test with a temporary repo path. `_provenance` is not a field the hook
sends; the recorder ignores it. SV-D13c is the item that witnesses the real input.

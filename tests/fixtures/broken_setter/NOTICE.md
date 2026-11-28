# About this recorded data

`junit.xml` is the real pytest report of aiohttp's 12 `last_modified` tests (aiohttp, Apache License 2.0),
run on 28 Nov 2026 against a deliberately broken copy of `StreamResponse.last_modified`'s setter: the
branch that accepts a number (int or float) was removed, so setting the date as a number raises
`TypeError`. Three tests fail. The machine's host name is replaced by "redacted". The broken edit was
local only and never committed.

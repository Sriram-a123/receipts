# About this recorded data

`old.txt` and `new.txt` are aiohttp's `aiohttp/web_response.py` (aiohttp, Apache License 2.0) before and after
the change of the demo copy's pull request of 30 Nov 2026 (Sriram-a123/aiohttp-receipts-demo, branch
`demo/one-pr`): six lines added to `StreamResponse.last_modified`'s setter, a branch for a plain date, right after
a line that is only `)`. `git diff` places the added block at new lines 269-274; Python's difflib, given the whole
two files, places it one line higher (268-273). The files are kept whole because difflib's placing depends on all
of each file.

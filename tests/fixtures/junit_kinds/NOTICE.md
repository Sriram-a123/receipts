# About this recorded data

`kinds.xml` and `collection.xml` are pytest's own JUnit reports (xunit1, the family aiohttp
uses), recorded on 29 Nov 2026 by running the two small test files next to them with pytest 9:
one test for each way a test can end (an assert, pytest.raises, a TypeError, a NameError, a
fixture that breaks during setup, and a file that cannot be imported). The machine's host name
is replaced by "redacted", and the path of the Python install by "/python/". They are kept so Receipts reads failures exactly as pytest writes them.

`collection_and_teardown.xml` is the same kind of real report, recorded on 29 Nov 2026 with pytest 9.2.0
(xunit1, `--continue-on-collection-errors`) from the two files in `collection_and_teardown/`: a file that
cannot be imported (pytest names it with an empty classname and its dotted module name) and a test that
fails and whose fixture then breaks while tearing down (pytest writes that test TWICE: a failure, then an
error). The host name is "redacted", the time is fixed, the project's folder reads "/project" and the
Python install "/python/".

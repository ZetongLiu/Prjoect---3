# Recorded official pages

Written by `python -m cbtalks check-sources --record tests/fixtures/sources`
on 21 December 2026: one gzip file per page, named by a hash of its address,
and `manifest.json` recording each address, its status, the headers kept and
when it was read. Tests and the replay read these instead of the network.

One page was cut by hand to keep the fixtures small: Bank Indonesia's
speeches page keeps only its speech list (marked with an HTML comment).

Record again after changing an adapter, then update the expected values in
`tests/test_sources.py` from the new pages.

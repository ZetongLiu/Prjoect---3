# Recorded official pages

Written by `python -m cbtalks check-sources --record tests/fixtures/sources`
on 21 December 2026: one gzip file per page, named by a hash of its address,
and `manifest.json` recording each address, its status, the headers kept and
when it was read. Tests and the replay read these instead of the network.

The recorder keeps only what the tracker reads, so the fixtures stay small
and do not republish the banks' pages: scripts, styles, comments, forms,
navigation and footers are dropped; and a page with a `<main>` element keeps
its `<head>` and its main content only. A listing keeps the lines its entries
are read from, and only the first paragraph of running text (300 visible
characters or more). An entry's own page (a speech, an article, a news item)
keeps only its first 300 characters of paragraph and list-item text, the lead
that may name who spoke. Emptied paragraphs and list items keep their markup.
Article headers stay, since they carry a talk's speaker and date.
Feeds and data services are kept whole.

Record again after changing an adapter, then update the expected values in
`tests/test_sources.py` from the new pages.

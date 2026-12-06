# Test fixtures

All fixtures are **synthetic**. Nobody fetched them from a real site.

- `challenges/` and `pages/`: HTTP responses (status line, headers, blank line,
  body). They follow the vendor signatures of `docs/politeness.md` section 9.2.
- `avril/`: Avril product pages. They are written from the schema.org Product
  vocabulary (JSON-LD and microdata) and from the markup that the research report
  quotes (`docs/research/stores-and-sources.md` section 4.6: `<meta itemprop=...>`,
  `data-price-type`, `data-price-amount`). The real pages can differ.

The owner checks the adapters against real pages on the server, with the real
User-Agent. Then a real page (saved with `network.keep_raw = true`) can replace
or join these files. A real page must be marked as real in this file, with its
date and URL.

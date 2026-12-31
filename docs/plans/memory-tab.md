# The Library's Memory tab

Asked by the owner on 2026-12-13: open a memoryfield page from its evening-review card, and read or edit every live page as a document in the Library, like the Instructions tab.

## Usage list

- The owner, at the cockpit on either laptop, reads a review card and presses "Open page": the Library opens on that page's current text.
- He browses the Memory tab: pages grouped by category (`seams/omp`, `notes`, ...), about 170 of them, titles from each page's frontmatter.
- He fixes a wrong line and saves. The save goes through `pronis-memory write -` with `replaces` set to the page's id, so it is committed and pushed to every box like any write, and the old page is deleted. The page id changes (it hashes the content), so the reader switches to the new id.
- Things around him: the other box wrote the same page meanwhile (the base check refuses the save and says so); `pronis-memory` is missing or fails (the error shows, nothing is lost from the editor); a page id from a stale card no longer exists (the card's button says the page was replaced or removed); a crafted id (`../`, a path) is refused.

## Chunk 1 (surface, branch `memory-tab`)

- Files: new `src/surface/memory_pages.py` (library.py is 714 lines, so the tab lives beside it); `library.py`'s `index()`, `read()` and `write()` dispatch ids `memory:<page_id>` to it; `cockpit/library.js` shows the tab; `cockpit/proposals.js` adds "Open page" on a page card with `change.page_id`; tests in `tests/test_memory_pages.py`.
- Constraints: read page files straight from the shared memoryfield checkout (`proposals.shared_dir(root)/memoryfield/pages`, the same root `proposals.nearest` names); write only through `proposals.memory_cli()` (`PRONIS_MEMORY_CLI` points tests at a stand-in), never by writing the file; a page id must match `[a-z0-9][a-z0-9-]*` and resolve under `pages/`; the save keeps the page's title, category, source and provenance, with provenance `owner_decision`.
- Done: the new tests pass and were seen red first; surface's gate passes; on this box the tab lists the pages and one card's button opens its page (screenshot, headless).

## Chunk 2 (root docs)

- `docs/memory.md` says where to read and edit a page, and `surface/src/surface/library.py` names that page for the tab's `?`.

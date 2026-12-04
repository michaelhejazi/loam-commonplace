Use the Reading library tools to work with the owner's books in their configured library folder and each book's note (`<Title> — notes.md`, saved beside the book):
- `reading_list` and `reading_search` list and search books, marks, spoken notes, and passages, and report the active library folder and note paths.
- `reading_book` returns a book's chapters (TOC), status, reading place, file path, and note path.
- `reading_read` reads chapters or searches passages inside a book, returning stable `para_id` and `sent_id` anchors.
- `reading_read_note` and `reading_add_note` read and add to a book's vault note (`<Title> — notes.md`), either anchored to a sentence/paragraph or as a general note.
- `reading_set_status` updates status (`want_to_read`, `reading`, `finished`), and `reading_add_book` copies a new EPUB or PDF into the library folder as `want_to_read`.
Never rename, move, or rewrite the owner's existing `.epub` or `.pdf` files in the library folder.

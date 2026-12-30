# Dogwood Credit Union

A QIF file in UTF-8. The first line is `!Type:Bank`. Without it, it is not a Dogwood file.

Each entry is some lines, and a line with only `^` ends it. The first character of a line says what it is:

- `D` the date, month first: `D1/5'26` is 5 January 2026. Months and days can have a space or a zero in front: `D 1/ 5'26`. Years before
  2000 have a slash instead of the apostrophe, and none are that old, so refuse a file with such a date.
- `T` the amount, with commas between thousands and a point: `T-1,250.00`. `U` is the same amount again.
- `P` the payee. `M` a memo. `N` a check number. `C` whether it was reconciled. `L` a category of theirs.
- `S`, `E` and `$` are the parts of a split entry: category, memo and amount of one part. They come in this order, `E` can be missing, and
  each `S` starts a new part.

- The text is the payee. With a memo it is the payee, a space, and the memo in round brackets: `Corner bakery (Rolls)`.
- With a check number it begins with `Check 104: `.
- An entry can have no payee and no memo. That part of the text is then empty, without a space at the end: `Check 104:`.
- A split entry becomes one entry for each part. Its text is the payee and the part's memo, in the same way. When the parts do not add up
  to `T`, the file is bad.
- Entries whose `T` is zero are notes. Leave them out.
- The file is in no order. Sort it by date, and keep the order of the file within a day.

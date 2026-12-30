# Hazel Bank

A text file in UTF-16 with tabs between the columns, as an old spreadsheet program saves it.

- The first line has the names of the columns: `Date`, `Details`, `Money out`, `Money in`, `Balance`. They can come in any order, and there
  can be others in between. When one of these five is missing it is not a Hazel file.
- `Date` is `05-Jan-26`. An empty date means the same day as the line above.
- `Money out` and `Money in` are amounts without a sign, such as `1,250.00`, and one of the two is empty. Money in round brackets counts the other
  way: `(12.50)` in `Money out` came in.
- `Balance` is what was there after the entry. Below zero it has round brackets, or `OD` behind it.
- Some files have the oldest entry first, others the newest. The balances tell which: each one is the one before it, and the entry.
  When they fit in neither direction, the file is bad. When they fit in both, the oldest is first.
- A line whose `Details` is empty and that has an amount belongs to the entry above it in the file: a fee, which gets the text `Fee: ` and the details of that entry.
- Lines without any amount, such as `Balance brought forward`, are not entries. Neither are empty lines.
- Entries are kept oldest first.

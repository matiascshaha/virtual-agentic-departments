# Juniper Bank

The bank calls it an Excel file, and the name ends in `.xls`, but it is a web page in UTF-8 with a table in it.

- The entries are in the table that has the id `movements`. There can be other tables, before it and inside its cells. Without that table it is not a Juniper file.
- A row of the table with four `<td>` cells is an entry: date, description, amount, currency. Rows with `<th>` cells or another number of cells are
  headings and sums. End tags of rows and cells (`</tr>`, `</td>`) can be missing.
- The date is `5 Jan 2026` or `05 January 2026`, always in English.
- The description can have tags in it, such as `<b>` and `<br>`. `<br>` counts as a space, the other tags as nothing. Entities such as `&amp;` and `&eacute;` stand for their
  characters. Runs of spaces and line breaks become one space. What a table inside the cell says does not belong to the description.
- The amount has spaces between thousands, often non-breaking ones, a comma before the cents, and `CR` (came in) or `DR` (went out) behind it: `1 250,00 DR`.
- Only entries in `EUR` count. The bank shows the others for information, and books them again in euros.
- A row with the class `reversed` was cancelled, so leave it out.
- The newest entry comes first. Entries of one day are newest first too.

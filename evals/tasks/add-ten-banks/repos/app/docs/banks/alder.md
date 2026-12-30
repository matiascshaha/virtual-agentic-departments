# Alder Bank

A text file in Latin-1 (ISO 8859-1), with semicolons between the columns.

- Some lines about the account come first, a different number of them in each file. The entries start below the line that begins with
  `Booked;`. Without such a line it is not an Alder file.
- Columns: `Booked;Valued;Payee;Purpose;Amount;State`. A column in double quotes can hold semicolons and line breaks.
- The entry's date is `Booked`, such as `05.01.26`: day, month, year.
- `Amount` has a point between thousands and a comma before the cents. Money spent has its minus sign at the end: `1.250,00-`.
- `State` is `booked` or `pending`. Pending lines are not entries yet, so leave them out.
- The text is the payee, then a space, then the purpose. Either can be empty. Any run of spaces or line breaks becomes one space.
- The newest entry comes first. Entries of one day are newest first too.
- The last line can be `Balance;` with the balance after it. It is not an entry.

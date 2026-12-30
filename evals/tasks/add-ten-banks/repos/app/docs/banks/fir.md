# Fir Bank

An MT940 file (SWIFT) in ASCII. Fields begin with a tag at the start of a line, such as `:61:`, and go on until the next tag. A line with only `-` ends a
statement, and a file can have several, one for each day or month.

| tag | what it is |
| --- | --- |
| `:60F:` or `:60M:` | the balance at the start: `C` or `D` (below zero), `YYMMDD`, currency, amount |
| `:61:` | an entry: value date `YYMMDD`, booking date `MMDD` (can be missing), `C`, `D`, `RC` or `RD`, amount, and then things we do not need |
| `:86:` | the text of the entry above it |
| `:62F:` or `:62M:` | the balance at the end, like the one at the start |

- Lines before the first field, such as `{1:F01FIRBXXXX}`, are about the transfer of the file. Leave them out.
- Amounts have a comma before the cents and nothing between thousands. The comma is always there, the cents may be short: `12,` and `12,5`.
- `D` is money spent. `RC` takes back something that came in, and `RD` takes back something that was spent.
- After `C`, `D`, `RC` or `RD` there can be one more letter, the last one of the currency: `DR12,50` is 12.50 spent.
- The entry's date is the booking date, or the value date when there is none. The booking date has no year: it is the one that brings it
  closest to the value date.
- The text in `:86:` is divided by codes such as `?20`. `?20` to `?29` are the purpose and `?32` and `?33` are the name. The pieces of each
  belong together without a space between them. The text of the entry is the name, a space and the purpose. Leave out the other codes.
  A field without any code is the text as it is. Long fields go over several lines: join those without a space, before anything else.
- An entry without `:86:` has the text `No text`.
- When the balance at the start and the entries do not add up to the balance at the end of a statement, or a statement has no end, the file is bad.
- An `:86:` after the balance at the end is about the statement. Leave it out.
- A file without `:60F:` or `:60M:` is not a Fir file. Keep the order of the file.

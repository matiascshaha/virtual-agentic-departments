# Birch Savings

A text file in ASCII with one record on each line. The first two characters say what the record is. Positions count from 1.

| record | positions | what it is |
| --- | --- | --- |
| `10` start | 3-10 | the first day of the statement, `YYYYMMDD` |
| | 11-13 | the currency, always `EUR` |
| | 14-25 | the balance at the start, in cents, with zeros in front |
| `20` entry | 3-6 | the day, `MMDD`, without a year |
| | 7-8 | `C ` came in, `D ` went out, `RC` takes back something that came in, `RD` takes back something that went out |
| | 9-20 | the amount in cents, with zeros in front |
| | 21-52 | the text, filled up with spaces |
| `21` more text | 3-52 | more text for the entry above it. There can be several |
| `90` end | 3-6 | how many entries there are, with zeros in front |
| | 7-18 | the balance at the end, in cents, with zeros in front |

- A statement covers at most three months and can run over the new year. A month before the month of the first day is in the next year.
- Join the texts of an entry with one space, without the spaces at their ends.
- Balances are never below zero.
- The file is oldest first.
- Files get cut off on their way. When the end record is missing, or its number of entries or its balance does not fit the entries, the
  file is bad.

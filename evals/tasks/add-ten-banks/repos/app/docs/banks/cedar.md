# Cedar

An XML file in UTF-8. The outer element is `<statement>`.

```xml
<statement>
  <entry status="BOOK" booked="2026-01-05T09:30:00+01:00">
    <amount currency="EUR">12.5</amount>
    <direction>debit</direction>
    <payee>Harbour grocery</payee>
  </entry>
</statement>
```

- Only entries with the status `BOOK` count. `PDNG` and `INFO` do not.
- `booked` is a time with its offset. The entry's date is the day it was then in UTC.
- `<amount>` has at most two decimals and can have none: `12`, `12.5` and `12.50`. `<direction>` is `credit` (came in) or `debit`.
- `<reversal>true</reversal>` means that the entry takes back an earlier one, so it counts the other way round.
- An amount in another currency comes with `<rate>`: how many euros one unit of it costs. Round to whole cents, half a cent away from
  zero.
- An entry can be a `<batch>` of several `<part>` elements, each with a `<payee>` and an `<amount>` of its own. Each part becomes an entry
  of its own, in the order of the file. The direction, the reversal and the rate of the entry count for all of its parts. The amount of the entry itself is
  only their sum.
- `<note>` can follow `<payee>`. The text is then the payee, a space, a dash, a space and the note: `Harbour grocery - card 12`.
- The entries are in no order. Sort them by the time they were booked. The offsets can differ from one entry to the next.

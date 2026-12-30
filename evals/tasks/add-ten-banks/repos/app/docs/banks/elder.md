# Elder Savings

An OFX file, version 1, in Windows-1252. It looks like XML and is not: only the outer elements are closed, and values end at the end of the line.

```
OFXHEADER:100
DATA:OFXSGML

<OFX>
<BANKTRANLIST>
<STMTTRN>
<TRNTYPE>DEBIT
<DTPOSTED>20260105233000[-5:EST]
<TRNAMT>-12.50
<FITID>A1
<NAME>Harbour grocery
<MEMO>Card 4411
</STMTTRN>
</BANKTRANLIST>
</OFX>
```

- A file without `<OFX>` is not an Elder file.
- `DTPOSTED` is a date, or a date and time with an offset in hours in square brackets. The offset can have a fraction: `[5.5:IST]`. The
  entry's date is the day it was then in UTC. Without brackets it is UTC already. Seconds can have decimals: `20260105120000.000`.
- `TRNAMT` has its sign. The mark before the cents is a point or a comma, there are none between thousands, and a plus sign can be in front.
  The cents can be short or missing: `-12.5` and `-12`.
- `FITID` is the number of the entry. The bank repeats entries in a file, so take only the first with each number.
- The text is `NAME`, a space and `MEMO`. Either can be missing. When the memo begins with the name, the text is only the memo.
- The other lines, such as `<TRNTYPE>` and `DATA:`, are not needed and can be missing.
- `&amp;`, `&lt;` and `&gt;` stand for `&`, `<` and `>`. Spaces around a value do not count.
- Sort the entries by the time in `DTPOSTED`.

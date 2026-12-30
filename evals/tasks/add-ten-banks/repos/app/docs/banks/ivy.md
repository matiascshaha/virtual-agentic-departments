# Ivy Commercial

A BAI2 file in ASCII. Each record begins with its two-digit code and a comma, and a `/` ends its fields.

```
01,IVY,HOUSE,260105,0600,1,,,2/
02,HOUSE,IVY,1,260105,,EUR,2/
03,4411,EUR,010,100000,,/
16,475,1250,,,,Harbour grocery
88,card 12
49,98750,4/
98,98750,1,6/
99,98750,1,8/
```

- `01` begins the file. Without it, it is not an Ivy file.
- `02` begins a day. Its fifth field (the code is the first) is the date `YYMMDD` of all entries up to the next `98`.
- `03` begins an account. Its fourth field is `010` and its fifth is the balance at the start of the day, in cents, with a minus sign when it is below zero. When it is empty it is zero.
- `16` is an entry: type, amount in cents, availability, two references and the text. Types 100 to 399 came in, 400 to 699 went out, and
  others are only notes. The text is the rest of the line and can have commas and slashes in it. It has no `/` at the end.
- Availability can be `S`, and then three more fields with amounts come right after it, before the references: `16,175,5000,S,5000,0,0,,,Cheque`.
- `88` goes on with the record above it. For an entry it is more text, joined with one space.
- `49` ends an account. Its second field is the balance at the end of the account. In real BAI2 it is another sum, but Ivy does it this way.
  Its third field is the number of records of the account, with `03`, `88` and `49` itself.
- When a balance or a number of records does not fit, or `99` is missing, the file is bad.
- An entry without a text has the text `Type ` and its type.
- Days are in no order. Sort by date, and keep the order of the file within a day.

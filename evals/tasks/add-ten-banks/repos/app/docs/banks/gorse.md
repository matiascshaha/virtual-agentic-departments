# Gorse

A JSON file from the app of an online bank:

```json
{"bank": "gorse", "accounts": [
  {"id": "main", "transactions": [
    {"at": 1767607200000, "minor": -1250, "digits": 2, "title": "Harbour grocery", "state": "settled"}
  ]}
]}
```

- A file whose `bank` is not `gorse` is not a Gorse file, and neither is one that is not JSON.
- `at` is when it happened, in milliseconds since 1970, UTC. The entry's date is the day in UTC.
- `minor` is the amount in the smallest unit, and `digits` how many decimals that unit has: 1250 with 2 digits is 12.50, and 12500 with 3
  digits is 12.50 as well. Without `digits` it is 2. Round to whole cents, half a cent away from zero.
- `state` is `settled`, `pending` or `declined`. Only settled ones count.
- `roundup` can be there: the bank puts that much more aside, in the same unit. It is money spent, and gets an entry of its own right after, with the
  text `Round-up: ` and the title.
- `transfer` names another account. When that account is in the file too, the money only moved between the person's own pockets, so leave
  the entry out on both sides. Otherwise it is an entry like any other.
- `title` can have line breaks and several spaces in a row. They count as one space, and as nothing at the start and the end.
- Put the entries of all accounts together, sorted by time. At the same time, keep the order of the file.

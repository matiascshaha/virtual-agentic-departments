# Shared costs

Who paid what in a shared home, and who owes whom. Kept in `share.json`. It has nothing to do with the entries from the bank.

## Commands

| command | what it does |
| --- | --- |
| `share person NAME SINCE [--weight N]` | somebody lives here from that day on: `share person Ana 2026-01-01` |
| `share away NAME FIRST LAST` | they are away from the first day to the last, both counted |
| `share leave NAME LAST` | they move out, and `LAST` is their last day |
| `share cost DAY PAYER AMOUNT TEXT` | somebody paid for something |
| `share every DAY PAYER AMOUNT TEXT FIRST [LAST]` | a cost that comes back every month: `share every 31 Ana 900 Rent 2026-01 2026-06` |
| `share pay DAY FROM TO AMOUNT` | somebody gave money back |
| `share undo` | takes back the cost, the monthly cost or the payment that was added last. Again takes back the one before it |
| `share list DAY` | everything up to that day |
| `share balance DAY` | where everybody stands at the end of that day |
| `share settle DAY` | who has to pay whom to be even |
| `share statement NAME DAY` | everything up to that day that changed where somebody stands |

`share cost` and `share every` can say who a cost is for, with one of these:

- `--for Ana,Ben`: only these people
- `--exact Ana=10,Ben=2.50`: what each one's part is. `share every` does not have this one.
- `--percent Ana=60,Ben=40`: how much of it is whose, with at most two decimals

A command that changes something prints nothing. One that cannot be done is refused: it says why on stderr, ends with an exit code other than 0,
and changes nothing.

## Who bears a cost

- **Without one of the three,** a cost is for everybody who lives here on its day and is not away then. That is worked out when it is shown, so somebody who
  is added later, or is said to be away later, changes older costs too. When that is nobody, the payer bears it alone.
- **With `--for`** it is for the people named, also when they are away.
- In both cases it is divided by weight. A weight is a whole number from 1 to 100, and 1 when it is not given: with Ana at 2 and Ben at 1, Ana bears two thirds.
- The payer does not have to be among those who bear it.
- **Cents that do not divide:** everybody's part is first rounded down to whole cents. The cents that are left go, one each, to those from whom
  the largest part of a cent was cut off. When that is equal, the first by name comes first. This goes for weights and for `--percent`.
- **A monthly cost** comes on the same day of each month, from the first month to the last one, or without an end. In a month that is shorter it comes on the
  last day. Who bears it is worked out for each month by itself.

Somebody's **balance** is what they paid for costs, minus their parts of all costs, plus what they gave back to others, minus what others gave
back to them. Above zero, the others owe them.

## Moving out

- `leave` is refused unless their balance is zero at the end of their last day.
- It is also refused when something after that day names them: as the payer, in `--for`, `--exact` or `--percent`, or on either side of a payment. A monthly cost
  that still comes after that day counts too.
- After that, every command that would break one of these two is refused, `undo` included.

## What is refused

- a person who is there already, and a name with a comma, an equals sign or a space in it
- a name that is not there, wherever it is used
- a cost with `--for`, `--exact` or `--percent` that names somebody who does not live here on its day. For a monthly cost, that is every day on which it comes.
- a person twice in one of these lists, more than one of the three options, and an amount or a percentage of zero
- `--exact` that does not add up to the amount, and `--percent` that does not add up to 100
- a day of the month that is not from 1 to 31, a last month before the first one, and a last day before the first one
- a last day before the person came, and moving out twice
- an amount of zero, and a payment from somebody to themselves
- `undo` when there is nothing to take back

## What is printed

`share list` has a line for each cost and payment, the oldest first. On one day, what was added first comes first. The amount is 12 characters wide, to the right.
`Nothing yet.` when there is nothing.

    2026-01-05       60.00  Ana: Groceries
    2026-01-09       20.00  Ben to Ana

`share balance` has a line for each person, by name, also for those who have not come yet or have left. The name is 12 characters wide, to the left, and the
amount 12, to the right.

    Ana                20.00
    Ben               -20.00

`share settle` is worked out like this: the one who owes the most pays the one who is owed the most, as much as is possible without either of them going past
zero. That is repeated until everybody is at zero. When two owe or are owed equally much, the first by name comes first.
`Nobody owes anything.` when that is so.

    Ben pays Ana 20.00

`share statement` has a line for each cost and payment that changed the person's balance, in the order of `share list`: the day, the change, the balance after it,
both 12 characters wide, and then the text of the cost, or `Ben to Ana` for a payment. What changes nothing is left out. `Nothing yet.` when there is no such line.

    2026-01-05       40.00       40.00  Groceries
    2026-01-09      -20.00       20.00  Ben to Ana

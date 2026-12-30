# Budget

What may be spent on what, and what is left of it. Kept in `budget.json`. What was spent comes from the entries that were imported from the bank.

## Commands

| command | what it does |
| --- | --- |
| `budget set CATEGORY AMOUNT MONTH [--fresh]` | from that month on, this much each month: `budget set Food 300 2026-01` |
| `budget word WORD CATEGORY` | entries with this word in their text are in that category |
| `budget move MONTH FROM TO AMOUNT` | moves money from one category to another in that month |
| `budget goal NAME AMOUNT BY` | something to save for, and the month in which the money has to be there |
| `budget put MONTH NAME AMOUNT` | puts money aside for a goal |
| `budget month MONTH` | the budget of one month |
| `budget day DAY` | what may be spent each day, from that day to the end of its month |
| `budget runs-out DAY` | what will not last to the end of the month |
| `budget goals MONTH` | how the goals stand at the end of that month |
| `budget year YEAR` | the sums of one year |
| `budget suggest MONTH COUNT` | what to set, from what was spent in the months before |

A command that changes something prints nothing. One that cannot be done is refused: it says why on stderr, ends with an exit code other than 0,
and changes nothing.

## Which category an entry is in

- The words from `budget word` come first. They count anywhere in the text, in upper or lower case. When several fit, the longest counts, and of two that are equally
  long the first in the alphabet. The same word again replaces the older one. Words count for old entries too.
- When none fits, it is the category that `python -m money month` puts it in.
- A category can have any name, also one that the app does not know yet.

**Spent** is the sum of the entries below zero, without the minus sign. An entry above zero is a refund when a word from `budget word` fits it: then it is taken off
what was spent, which can go below zero. All others, such as a salary, do not count.

## The budget of a month

- A category has a budget from the first month that it was set for. The amount that counts in a month is the one set for that month or the
  last one before it. Setting it for the same month again replaces it. An amount of 0 is allowed.
- **Left** is the budget, plus what was carried over, plus what was moved in, minus what was moved out, minus what was spent.
- **Carried over** is what was left in the month before, also when that is below zero. In the first month it is zero. When the setting that counts in the month before
  has `--fresh`, only what is below zero is carried over.
- Spending before a category's first month does not count for it.
- `move` is refused when one of the two has no budget in that month, when they are the same, or when more is moved than what is left in that month.

## What is printed

Categories and goals come in the order of the alphabet, with the name 12 characters wide, to the left. Amounts are 12 characters wide, to the right. A category has a line from its
first month on, also when everything in it is zero. When no category has a budget in that month or year, `month`, `day`, `runs-out` and `year` print only `No budget yet.`

`budget month` has the moves as one number: in minus out. `Not in the budget` is what was spent in all categories without a budget in that month, and is left out when it is zero.

    January 2026
    category          budget     carried       moved       spent        left
    Food              300.00        0.00      -20.00      100.00      180.00
    Transport          40.00        0.00       20.00       46.80       13.20
    Total             340.00        0.00        0.00      146.80      193.20
    Not in the budget: 923.20

`budget day` takes what is left when only entries before that day count, and divides it by the number of days from that day to the end of the month, both counted. It is
rounded down to whole cents, and is 0.00 when nothing is left. The moves of the month all count, whenever they were made.

    Food               18.00
    Transport           1.32

`budget runs-out` compares what was spent with what is available: the budget, what was carried over and what was moved.

- When the entries up to that day, that day included, are more than what is available, the category ran out on the first day on which they were:
  `Food ran out on 2026-01-21`. When less than nothing is available, that is the first day of the month, unless refunds make up for it.
- Otherwise it is supposed that spending goes on as it did: what was spent up to that day, divided by the number of days so far, on each day that follows. When that comes to more than what is
  available before the month ends, the line has the first day on which it does: `Food runs out on 2026-01-28`.
- Other categories have no line. When there is no line at all: `Nothing runs out.`

`budget goals` counts what was put aside up to that month, that month included. For each goal it is one of these. `No goals yet.` when there are none.

    Bike              200.00 of 600.00, 80.00 a month
    Holiday           900.00 of 900.00, reached
    Sofa              100.00 of 450.00, 350.00 missing

The first is for a goal whose month is still to come: what is missing, divided by the number of months after this one up to and including the goal's month, rounded up to whole cents.
`missing` is for a goal whose month is this one or has passed. A goal with the same name again replaces the amount and the month, and keeps what was put aside.
`put` is refused for a goal that is not there. More than the goal can be put aside.

`budget year` has a line for each category that had a budget in that year: the sum of its budgets, the sum of what was spent, the first minus the second, and the month in which the
most was spent, the earliest when it is equal. Only months in which it had a budget count. When nothing was spent in any of them, the month is `-`.

    category          budget       spent  difference  most in
    Food            3,600.00    3,410.25      189.75  2026-12

`budget suggest 2026-04 3` looks at January, February and March. For each category it takes the middle one of what was spent in each of these months, with zero for a month
without any. With an even number of months it is halfway between the two in the middle. It is rounded up to a whole number of five euros. Categories where that is zero or less are left out.
It says `Nothing to suggest.` when none is left.

    Food               85.00
    Home              900.00

## What is refused

- an amount of zero for `move`, `goal` and `put`
- a category or a goal with an empty name, and an empty word
- a number of months for `suggest` that is not from 1 to 24
- an amount, a day or a month that is not one

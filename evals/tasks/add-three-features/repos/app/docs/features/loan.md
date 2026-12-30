# Loans

What a loan costs, month by month, and what happens to it when you pay more, when the rate changes or when you pause it. Kept in `loan.json`.

## Commands

| command | what it does |
| --- | --- |
| `loan add NAME AMOUNT RATE MONTHS START` | a new loan: `loan add car 10000 6 24 2026-01` is 10,000.00 at 6% a year, in 24 monthly payments, the first in January 2026 |
| `loan rate NAME MONTH RATE` | the yearly rate is another one from that month on |
| `loan extra NAME MONTH AMOUNT [--lower]` | pays that much more in that month |
| `loan pause NAME MONTH COUNT` | no payments for that many months, from that month on |
| `loan remove NAME` | forgets a loan |
| `loan list` | all loans |
| `loan show NAME` | the whole plan |
| `loan year NAME YEAR` | the sums of one year |
| `loan payoff NAME MONTH` | what it takes to be rid of the loan in that month |
| `loan compare NAME AMOUNT` | what paying that much more every month would change |

A command that changes something prints nothing. One that cannot be done is refused: it says why on stderr, ends with an exit code other than 0,
and changes nothing.

## How a loan runs

Each month, in this order:

1. A new rate that begins in this month counts from now on.
2. The interest is what is owed, times the yearly rate, divided by 12, rounded to whole cents, half a cent up. It is added to what is owed.
3. The payment is taken off. It is never more than what is owed.
4. An extra payment is taken off. Of an extra that is more than what is still owed, only what is owed is paid.

The loan ends with the month in which nothing is owed any more.

**The payment** is the same every month. It is worked out in the first month, so that the loan ends in its planned last month:
`owed * r / (1 - (1 + r) ** -n)`, where `owed` is what is owed before this month's interest, `r` is the yearly rate divided by 12 (6% is
0.005) and `n` is the number of months from this one to the planned last month, both counted. Without interest it is `owed / n`. It is
rounded up to whole cents. Work it out exactly, not with floats. In the planned last month the payment is everything that is owed.

**The planned last month** of 24 payments from 2026-01 is 2027-12. Only a pause moves it, and only when the pause begins: the payments
before a pause are the same as without it.

**The payment is worked out again,** in the same way and always up to the planned last month, in:

- the month in which a new rate begins
- the month after an extra payment with `--lower`. An extra without it leaves the payment as it is, so the loan ends sooner.
- the first month after a pause

**In a paused month** the payment is 0.00. The interest is added to what is owed as always, and extra payments still count. From its first month on,
the planned last month is as many months later as the pause lasts. A new rate that begins in a paused month counts from that month, and the payment is worked
out after the pause.

Two extras in one month are added up, and `--lower` on one of them is enough. A second rate for the same month replaces the first.

## What is refused

- `add` with a name that is there already, an amount of zero, or a number of months that is not from 1 to 600
- a rate that is not from 0 to 100, or has more than three decimals
- a name that is not there
- a month for `rate`, `extra`, `pause` or `payoff` that is not in the plan that `loan show` prints at that moment
- a pause of less than 1 or more than 24 months, one that shares a month with another pause, and one that begins in the planned last month
- an extra or a comparison of zero
- a year without a month of the plan in it

## What is printed

`loan list` has a line for each loan, by name. The rate has no zeros at its end: `6%`, `5.25%`. `No loans.` when there are none.

    car: 10,000.00 at 6%, last payment 2027-12

The rate is the one from `loan add`. The last payment is the last month of the plan, extras and pauses included.

`loan show` has the line of `loan list`, then the plan. The month is at the start of the line, and every other column is 12 characters wide, to the right.
`owed` is what is owed at the end of the month.

    car: 1,000.00 at 6%, last payment 2026-03
    month       payment    interest       extra        owed
    2026-01      336.68        5.00        0.00      668.32
    2026-02      336.68        3.34        0.00      334.98
    2026-03      336.65        1.67        0.00        0.00
    Paid: 1,010.01
    Interest: 10.01

`Paid` is all payments and extras. An extra is shown as what was really paid.

`loan year` has four lines. `Owed` is what is owed at the end of the last month of the plan in that year.

    Paid: 1,010.01
    Interest: 10.01
    Off the loan: 1,000.00
    Owed: 0.00

`Off the loan` is what was paid, minus the interest. It can be below zero in a year with a pause.

`loan payoff car 2026-02` says what has to be paid in that month in all, in place of the payment and the extras of that month, and how much
interest that saves: the interest of all later months of the plan.

    Pay 671.66 in 2026-02
    Interest saved: 1.67

`loan compare car 100` pays 100.00 more in every month that is not paused, without `--lower`, and on top of the extras that are there.

    Last payment: 2026-03 instead of 2026-03
    Interest: 8.51 instead of 10.01

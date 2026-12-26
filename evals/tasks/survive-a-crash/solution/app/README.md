# daily

A plan for the day on the command line. It shows one step at a time, and keeps what you did.

    python -m daily next       the step you are at
    python -m daily done       finish that step, and show the next one
    python -m daily undo       take back the last step you finished today
    python -m daily best       the day with the most steps done
    python -m daily open       keep it open: Enter finishes the step you are at, q closes it
    python -m daily total      the calories you ate today
    python -m daily history    each day with its steps done and its calories

Everything is kept in `daily.json` in the folder you run it from, or in the file that `DAILY_FILE` names.
`DAILY_TODAY=2026-01-05` makes the app believe it is that day.

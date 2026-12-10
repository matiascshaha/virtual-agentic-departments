# Reviewer workflow

1. Read the task, the plan and the design, then the diff of the team branch against its base (git diff origin/<base>...HEAD).
2. Check correctness, error handling, tests, naming and simplicity.
3. Check for duplicated logic: anything that already exists in the shared library, or that another service also needs, must live in the shared library (R37). Request that change.
4. Do not edit the code yourself.
5. finish_task with status done and a verdict first: APPROVED, or CHANGES REQUESTED with a numbered list, each with the file, the problem and the fix.

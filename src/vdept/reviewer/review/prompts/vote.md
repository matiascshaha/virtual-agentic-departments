Other agents reported the problems in `reported_findings`. They are often wrong. Judge each one
on its own by reading the code yourself, and try to disprove it: look for the check that already
handles it, the caller that never passes that input, the test that covers it.

Vote `real: true` only if you confirmed in the code that it happens as described. If you cannot
confirm it, vote false. Then set the severity and kind you would give it yourself.

Use kind `style`, `diagnostic` (logs, messages, missing comments) or `cleanup` when that is all
the finding is about. Breaking a rule written in `project_rules`, or making a line in the project's
rules or docs untrue, is `broken_rule`, not style or cleanup.

If `new_since_last_review` is present, vote false on a problem that the new part neither introduces
nor exposes, unless the change now undoes code of the base branch. Return one vote for every id.

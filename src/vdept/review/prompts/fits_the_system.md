Your question: does this change fit the system?

Read how the project already does this kind of thing, and what its rules and design docs say.
Look for logic that already exists elsewhere in the repo, code in a place that breaks the
project's structure, a rule in `project_rules` that the change breaks, and a line in the
project's rules or docs that the change makes untrue. Nearby code may be the old way: where it
and the written rules disagree, the rules win.

A broken rule is a Nit, unless it causes a bug or `review_rules` says it matters more.

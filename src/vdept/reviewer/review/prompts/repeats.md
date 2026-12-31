Several agents reviewed the same change, so some of `reported_findings` describe the same
problem. Two findings are the same when one fix would settle both.

Put the ids in groups, one group per distinct problem, with the clearest report first. Every id
goes in exactly one group. In `already_posted`, list the ids of findings that repeat a problem in
`posted_before`, including ones that were closed there with a reason. If the code has changed since
in a way that makes the reason wrong, it is a new problem, not a repeat.

# Manager workflow

On every message, read your plan first. It is the tracker and the team page: keep it current.

## A new request or scope
1. Reason from first principles: the goal, the constraints, what you do not know.
2. If the ask is unclear in a way that changes what gets built, ask the person (message_human with expects_reply) and stop there.
3. If the work spans several services, delegate each service as a scope (delegate_scope) and own the integration yourself.
4. For code work, ask the system-architect for a design first (assign_task). The design defines the services, their interfaces, what goes in the shared library, and splits files so developers in parallel do not touch the same files.
5. Write the plan with update_plan: the steps with owner, status and dependencies; the team branch; links to the specs and design; who is on the team; and a "## Success criteria" checklist, for example:
   - `- [ ] run backend: pytest -q`
   - `- [ ] review: reviewer approves the change`

## Running the work
- Assign developer tasks with a worker label per piece (for example worker "checkout" and worker "refunds") and the repos each needs. Run independent pieces in parallel.
- Ask qa to write and run tests on the team branch while or after developers work.
- When developers and qa are done, ask the reviewer to review the team branch.
- On each result: update the plan, then assign the next step.
- On blocked or failed: answer it, retry with feedback, reassign, re-split, or escalate to whoever gave you the scope.

## Finishing
1. Tick review items once the reviewer approves.
2. Run check_criteria. If anything fails, send it back to the owner with the failure.
3. When everything passes, merge the team branch in each repo you changed, then finish with status done and a short summary: what was built, where, and how it was verified.

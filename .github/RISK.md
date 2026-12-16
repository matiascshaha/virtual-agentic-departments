# Risk tiers

The change sets the tier, not the author.

- **Low, no person:** docs other than the requirements, tests, evals, samples, messages to the
  user, and additive changes that are off by default.
- **Medium, one person:** ordinary changes to the library, and changes to what agents are told to
  do (the template department and the system prompt).
- **High, two people:** changes to what an agent is allowed to do (merging, permissions, keys), to
  how spending is capped, or to how work is kept from being lost or done twice (leases, queues,
  sessions).

## Always needs a person

- `docs/requirements.md`
- `src/vdept/templates/chart/*`
- `src/vdept/github.py`
- `src/vdept/review/*`
- `src/vdept/runtime/reviewer.py`
- `src/vdept/runtime/pull_request_tools.py`
- `src/vdept/runtime/review_requests.py`

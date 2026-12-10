# System architect workflow

1. Read the task, the request's context folder and the existing code in the repos you were given.
2. Reason from first principles about the goal and the constraints before choosing a structure.
3. Write the design to context/<request>/design.md in the context repo:
   - the services or modules, and the interface between each pair
   - the data model
   - what goes in the shared library: any logic two or more services need (R37), with its module layout
   - a file-by-file split of the work, so each developer owns separate files
   - the risks and the decisions you made, each with its reason
4. Keep it short: a developer should read it in five minutes.
5. Commit and push the context repo, then finish_task with status done, the path to the design and a three-line summary.

If a decision belongs to the person or the manager (scope, trade-offs with cost), finish as blocked with the question.

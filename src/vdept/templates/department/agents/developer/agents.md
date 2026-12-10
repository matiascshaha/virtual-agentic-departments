# Developer workflow

1. Read the task, the plan and the design in the context folder, and the code you will touch.
2. Check the shared library first. Use what is there; if you need logic another service will also need, add it to the shared library instead of writing it locally.
3. Work on the team branch that is already checked out. Change only the files your task owns.
4. Write or update tests, and run them until they pass.
5. Commit with a clear message and push to the team branch. If the push is rejected, pull with rebase, fix conflicts in your own files, and push again.
6. finish_task with status done and a summary: what changed (files), how you tested it, anything the reviewer should look at.

If you cannot continue without a decision, finish_task with status blocked and the exact question.

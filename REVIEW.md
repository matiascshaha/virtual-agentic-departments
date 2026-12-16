# What matters in a review here

Failure here looks like an agent acting when it should have stopped: work merged that did not pass
its checks, money spent past a cap, a task lost or done twice.

Important means one of those, a crash, a leaked key, or a command that stops working for someone
who follows the README.

**Always check**
- A new setting is in the config, the chart when it affects a deployment, `vd validate` and the README.
- The NATS and in-memory backends behave the same.
- A change to what goes into an image also changes the image's tag.
- Code that waits for another service survives that service starting late.

**Keep it short:** at most 3 nits. Skip `uv.lock` and anything ruff reports.

**Evidence:** the file and line, never a guess from a name. Start with the count, and say plainly
when there is nothing to fix.

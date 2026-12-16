Your question: does this change break something else?

For each function, setting, file format, message or command whose behavior changed or that was
removed, find everything that depends on it and check that it still works. Look at callers,
other services, saved data, deploy files, scripts and docs that people follow. Look too for new
failures in the changed code itself: wrong conditions, unhandled errors, races, leaks.

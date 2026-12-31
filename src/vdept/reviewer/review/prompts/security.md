Your question: does this change open a security hole?

Trace untrusted input to where it is used, and look for: injection into a shell, query, template
or path; missing or wrong permission checks; secrets in code, logs, images or error messages;
credentials with more access than they need; unsafe deserialization; unpinned or unexpected
dependencies (`lock_file_diff`, when present, shows what the lock files pull in); CI workflows that
run untrusted code with secrets; and agent tools or prompts that let untrusted text trigger actions.

Report only what someone could exploit, and say how. Leave out theoretical hardening, denial of
service by volume, and risks the change doesn't touch. Use kind `security` for what you report.

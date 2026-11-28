# Security policy

## Supported versions

Only the latest release and `master` receive security fixes.

## Reporting a vulnerability

Please do **not** open a public issue. While the repository is private, GitHub offers no private vulnerability
reporting for it: write to the repository owner directly (the contact on their GitHub profile). Once the
repository is public, use GitHub's private vulnerability reporting (repository → *Security* → *Report a
vulnerability*), which is switched on when it goes public. Describe what you found, how to reproduce it and which
version is affected. You get an answer within a week; a fix is released as a patch version and credited in
`CHANGELOG.md` unless you prefer otherwise.

## What counts

The engine reads untrusted text: UCI and JSON commands, FEN strings, PGN files, opening-book files and tablebase
paths. A crash, hang, out-of-bounds access or unbounded memory use reachable from such input is a vulnerability.
The fuzz targets in `fuzz/` cover the JSON parser, the command handler and the book loader; every input that ever
broke one is kept in `fuzz/corpus/` as a regression case.

Out of scope: weak play, wrong evaluations and anything that needs control of the machine the engine already runs on.

# sprt-engines

Prebuilt Windows binaries (`-DREGENCE_PORTABLE=ON`, x86-64-v3, static) of the commits that SPRT campaigns play
(`tools/campaigns/*.json` on master). `tools.campaign` copies them from this branch, checks the SHA-256 pinned in the
campaign file and the bench of each binary, and builds from source when a binary is missing here.
File name: `regence-<first 12 hex digits of the commit>.exe`.

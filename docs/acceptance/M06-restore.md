# M06 — offline restore acceptance

PR #10 merged be5354ce544e1eb1593b7c4072fb4f82b96c846f. [CI](https://github.com/Lalalalendia/fuul/actions/runs/48064469473) 2/2 SUCCESS, 31 unit tests per OS. Linux 9 and Windows 10 checks, eight databases. Real Python restore match, preserved originals, error rollback, process exit recovery, held Windows file refusal, invalid SQLite rejection. Exclusive offline profile only. Startup integration, journal finalization, power-loss and broad filesystem testing deferred. No user data.

#!/usr/bin/env python3
"""hr_cards_git_commit — the F2 (the 3.3.1 the POL-HR-19, the
Task-B audit fix, dev_1796307124270): the scoped git the
commit-if-dirty (the house cron the EVERY 30 min — the 2
supervisor services the minute 5/35, the cron spec the minute
the SCALAR the 0 supervisor code change + the manual trigger
the sys_cli daemon trigger).

The stdlib-only (the subprocess git CLI, the Golden Stack the
services.json the VERBATIM) + the idempotent: the dirty tree
= the ONE commit (the `hr-cards auto-commit <ts> (<N> files)`),
the clean tree = the no-op the exit 0 (the 0 empty commits,
the 0 card writes — the .git metadata ONLY, the POL-HR-19
B-5 the tooling the READ-ONLY the cards). The .gitignore the
.space/ + attachments/ + the xlsx the EXCLUDED by
construction (the POL-HR-18 the CONFIDENTIAL the 0 git).
"""

import os
import subprocess
import sys
from datetime import datetime

# the on-disk dir names are RU (owner data zone) - kept verbatim as
# \u escapes per the Rule #3 zero-Cyrillic gate (the values unchanged)
CARDS = os.path.join(
    os.path.expanduser("~"), "Documents", "Obsidian Vault",
    "Studio", "\u041a\u043e\u043c\u0430\u043d\u0434\u0430",
    "\u0421\u043e\u0442\u0440\u0443\u0434\u043d\u0438\u043a\u0438")


def main() -> int:
    st = subprocess.run(
        ["git", "status", "--porcelain"], cwd=CARDS,
        capture_output=True, text=True)
    if st.returncode != 0:
        print("hr_cards ERR: the git status FAILED: %s"
              % st.stderr.strip()[:200], file=sys.stderr)
        return 1
    entries = [l for l in st.stdout.splitlines() if l.strip()]
    if not entries:
        print("hr_cards OK: the clean tree (the no-op, the 0 "
              "commits)")
        return 0
    subprocess.run(["git", "add", "-A"], cwd=CARDS, check=True,
                   capture_output=True, text=True)
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    subprocess.run(
        ["git", "commit", "-m",
         "hr-cards auto-commit %s (%d entries)" % (now,
                                                   len(entries))],
        cwd=CARDS, check=True, capture_output=True, text=True)
    print("hr_cards OK: committed the %d entries (%s)"
          % (len(entries), now))
    return 0


if __name__ == "__main__":
    sys.exit(main())

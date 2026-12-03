"""Mock devin CLI for testing the DevinWorker machinery without auth/credits.

Behaviors:
- `auth status` -> prints logged-in message, exit 0
- turn mode: parses flags after `-p`, writes mock-work.txt in cwd, prints output
- prompt containing FAILME -> exit 3 with stderr
- prompt containing SLOW -> sleeps 30s (stop tests)
- state file .mock-devin-turns counts turns so tests can assert continuation
"""

import os
import sys
import time


def main() -> int:
    args = sys.argv[1:]
    if args[:2] == ["auth", "status"]:
        print("Logged in as mock-user")
        return 0

    if "-p" not in args:
        print("mock: only -p mode supported", file=sys.stderr)
        return 2

    prompt = ""
    continuation = False
    model = ""
    perm = ""
    if "--continue" in args:
        continuation = True
    if "--model" in args:
        model = args[args.index("--model") + 1]
    if "--permission-mode" in args:
        perm = args[args.index("--permission-mode") + 1]
    if "--" in args:
        prompt = " ".join(args[args.index("--") + 1:])

    if "FAILME" in prompt:
        print("mock fatal error", file=sys.stderr)
        return 3

    state_file = os.path.join(os.getcwd(), ".mock-devin-turns")
    turn = 1
    if os.path.exists(state_file):
        turn = int(open(state_file).read().strip() or "0") + 1
    with open(state_file, "w") as f:
        f.write(str(turn))

    if "SLOW" in prompt:
        time.sleep(30)

    with open(os.path.join(os.getcwd(), "mock-work.txt"), "a") as f:
        f.write(f"turn {turn}: {prompt[:60]}\n")

    cont = " (continued)" if continuation else ""
    print(f"MOCK DEVIN turn {turn}{cont} model={model} perms={perm}")
    print(f"Worked on: {prompt[:120]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

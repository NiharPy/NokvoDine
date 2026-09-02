"""Re-stamp which environment a database belongs to.

    python -m app.deployment                      # what is this database?
    python -m app.deployment --claim production

⚠️ DELIBERATELY A COMMAND SOMEBODY RUNS BY HAND, AND NOT AN ENVIRONMENT
VARIABLE. An override that could be set in `.env` would reintroduce exactly the
failure the check exists for: `.env` is the file that gets copied between
machines, and a `SKIP_DEPLOYMENT_CHECK=1` left in one would silently disarm the
guard on whichever machine received it. Running a command is a decision; editing
a line you inherited is not.

The bootstrap case needs nothing: an unclaimed database is claimed by the first
process to boot. This exists for the rarer cases — a production dump restored
into a development database, or a staging box promoted.
"""

from __future__ import annotations

import asyncio
import sys

from app.core.db import SessionLocal
from app.core.deployment import _stamped, claim

VALID = ("development", "production")


async def main(argv: list[str]) -> int:
    async with SessionLocal() as db:
        if "--claim" not in argv:
            current = await _stamped(db)
            print(current or "unclaimed")
            return 0

        index = argv.index("--claim")
        if index + 1 >= len(argv) or argv[index + 1] not in VALID:
            print(f"--claim needs one of: {', '.join(VALID)}", file=sys.stderr)
            return 1

        target = argv[index + 1]
        current = await _stamped(db)
        if current == target:
            print(f"already '{target}'")
            return 0

        # ⚠️ SAY WHAT IS BEING OVERWRITTEN. Re-stamping a database that says
        # 'production' is the one case where somebody should stop and read.
        print(f"re-stamping '{current or 'unclaimed'}' -> '{target}'")
        await claim(db, target)
        return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))

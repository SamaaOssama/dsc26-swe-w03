# AI usage

Keep all three headings exactly as they are. If this file is missing or any heading is
missing, the grader stops and gives 0 ("AI_USAGE.md missing or incomplete"). The content
is not scored, but your Track Mentor reads it and the W8 defence can ask about it.

## Tools

## Tools

- Claude, for the first draft of the models, migration and API. I checked the schema with `alembic check`, ran the tests and fixed what didn't fit.

## What AI got wrong

- The first migration run failed with `ModuleNotFoundError: No module named 'app'` because
  `alembic.ini` was missing `prepend_sys_path = .`. I noticed it when `alembic upgrade head`
  crashed, and fixed the config before `alembic check` could compare the schema.
- Declaring the body as a `TransferIn` parameter would make FastAPI validate the JSON body
  before auth, the rate limit and the Idempotency-Key check ran, so a bad body with no token
  would get 422 instead of 401. The spec requires auth first, then the rate limit, so the
  endpoint reads the raw body only after those checks.

## In my own words

<!-- Answer without AI, one or two sentences each. -->

1. Why does a transfer to someone else's account return 404 and not 403?
   A 403 would tell the caller "this account exists, you just can't touch it", which leaks
   information about other customers' accounts. Returning 404 makes someone else's account look
   exactly like an account that doesn't exist, so an attacker can't guess valid account IDs.

2. What would happen to a customer if your idempotency record were written in a separate transaction after the transfer?

   If the server crashed (or the second write failed) after the transfer committed but before the
   record was saved, the money would move but no record would exist. When the phone retries with
   the same key, the server wouldn't find it and would send the money a second time, so the
   customer gets charged twice.

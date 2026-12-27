---
name: retry-budget
description: Decide if a failed HTTP request can be retried before its deadline. Check 429, 503, 401, Retry-After and duplicate writes. 限流、重试、重复写入。
---

# Is there time for another attempt?

Give a recommendation. Leave scheduling and sending to the host.

1. Stop on **401**. Ask the operator to check authentication. Never ask for a token.
2. Consider only **429** and **503**. For any other status, stop and report it.
3. Could repeating the request create another charge, print job or message?
   If the host cannot guarantee safe replay, hand off to a human to check
   the first attempt. A timeout alone tells you nothing about its effects.
4. Check the attempt budget and the task deadline. Stop if either is exhausted.
   Read `Retry-After` as nonnegative whole seconds from response receipt or
   an HTTP date in UTC. If any required timing or safety evidence is missing
   or ambiguous, ask for it before suggesting a retry.
5. The earliest start is the later of now and the server's retry time.
   It must be **strictly before** the task deadline. Honor any longer host
   backoff. If the wait reaches the deadline, stop. Never shorten the wait.
   Say how long to wait and why, or explain the blocker.

With eight seconds left, a safe GET that returns 429 and `Retry-After: 3`
can wait three seconds and try once if a slot remains. With three seconds
left the same response is too late. A 503 on an unconfirmed label print
goes to an operator even if the server suggests no delay.

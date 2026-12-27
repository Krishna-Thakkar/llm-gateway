# Load test

This file is written by `loadtest/report.py`. All numbers were measured by `loadtest/run.py`.

**How it works.** A client keeps a number of streams open. When one ends, the next one begins. The
mock provider needs 300 ms until the first token and then sends 80 words, one every 20 ms, so an
answer takes about 2 seconds. Limits, budgets, the search for personal data, the cache search and
tracing are all on. Every prompt is new, so no answer comes from the cache. One in ten prompts holds
a phone number.

**What is measured.** The client measures the time until the first token twice: through the gateway,
and directly from the mock provider. The difference is what the gateway adds, including the network
and the reverse proxy. It is a difference of two percentiles, so p99 can be smaller than p95 when
the direct run had a slow request too. The gateway also measures its own part, which is the column
"Own number".

**First burst and steady state.** All streams begin at the same moment, which is the first burst.
After that they are spread over 2 seconds, like real traffic.

Client, gateway, Redis, Postgres and the mock providers all run on the same machine and share its
processor.

## MacBook Pro

Apple M4 Pro, 12 cores and 8.2 GB for Docker (Docker Desktop), 3.4 GB of it free after the start, 2 gateway workers, 27 December 2026, commit `6682817`.

| Target | Measured by the client | Measured by the gateway |
| --- | ---: | ---: |
| 50 streams, p95 below 50 ms | 4.8 ms, met | 7.3 ms, met |
| 100 streams, p99 below 50 ms | 3.6 ms, met | 8.6 ms, met |
| First burst of 50 streams, p95 below 50 ms | 71.1 ms, missed | 19.9 ms, met |
| First burst of 100 streams, p99 below 50 ms | 86 ms, missed | 11.2 ms, met |

### 50 and 100 streams

Milliseconds until the first token, as p50 / p95 / p99.

| Streams | Phase | Direct | Through the gateway | Added | Own number | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | First burst | 324.2 / 333.8 / 334.1 | 394.2 / 404.9 / 405.5 | 70 / 71.1 / 71.4 | 6 / 19.9 / 21.4 | 0 of 50 |
| 50 | Steady | 302.6 / 307 / 312.4 | 306.9 / 311.8 / 314.8 | 4.3 / 4.8 / 2.4 | 3.7 / 7.3 / 9.7 | 0 of 1447 |
| 100 | First burst | 329.5 / 331.1 / 331.5 | 391.7 / 415.4 / 417.5 | 62.2 / 84.3 / 86 | 2.6 / 10 / 11.2 | 0 of 100 |
| 100 | Steady | 302.3 / 305.4 / 308.2 | 305.8 / 309.4 / 311.8 | 3.5 / 4 / 3.6 | 3.3 / 6.4 / 8.6 | 0 of 2909 |

### More and more streams

The number of streams grows until more than 1% of the requests fail, or until the gateway adds more than a second at p95. The last step without trouble was 500 streams. The climb ended at 600.

Milliseconds until the first token, as p50 / p95 / p99.

| Streams | Phase | Direct | Through the gateway | Added | Own number | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 200 | First burst | 340.4 / 347.9 / 349.8 | 406.9 / 454.8 / 458.1 | 66.5 / 106.9 / 108.3 | 2.4 / 10.9 / 13.2 | 0 of 200 |
| 200 | Steady | 302.2 / 305.5 / 310.3 | 305.2 / 308.9 / 312.1 | 3 / 3.4 / 1.8 | 2.9 / 5.7 / 8.4 | 0 of 1808 |
| 300 | First burst | 349.1 / 355.3 / 356.5 | 471.4 / 577 / 590.1 | 122.3 / 221.7 / 233.6 | 2.4 / 15 / 21.7 | 0 of 300 |
| 300 | Steady | 302.1 / 304.7 / 308.6 | 305.2 / 309.3 / 312.3 | 3.1 / 4.6 / 3.7 | 3 / 6.2 / 8.7 | 0 of 2702 |
| 400 | First burst | 387.5 / 394.4 / 396.2 | 446.5 / 517.5 / 521.1 | 59 / 123.1 / 124.9 | 2 / 9.3 / 17.1 | 0 of 400 |
| 400 | Steady | 302.3 / 304.8 / 306.8 | 305.2 / 309.9 / 314.7 | 2.9 / 5.1 / 7.9 | 2.9 / 6.1 / 9.4 | 0 of 3614 |
| 500 | First burst | 348.9 / 364 / 373.7 | 446.9 / 543.5 / 549.8 | 98 / 179.5 / 176.1 | 2 / 13.3 / 16.8 | 0 of 500 |
| 500 | Steady | 302.3 / 304.6 / 306.3 | 306.6 / 314.4 / 323.2 | 4.3 / 9.8 / 16.9 | 3.7 / 9 / 13.4 | 0 of 4493 |
| 600 | First burst | 352.2 / 357 / 358.3 | 487.3 / 612.3 / 619.5 | 135.1 / 255.3 / 261.2 | 2.1 / 4.3 / 15.1 | 41 of 600 (overloaded 41) |
| 600 | Steady | 302.5 / 304.8 / 306.5 | 306.1 / 313.7 / 321.9 | 3.6 / 8.9 / 15.4 | 3.3 / 8.1 / 14.1 | 1130 of 5975 (overloaded 1130) |

Average processor time, where 100% is one core, and the most memory. The mock provider runs four times, and the numbers are those of one.

| Streams | Requests per second | Gateway | Caddy | Redis | Postgres | Trace worker | Mockllm | Client late, p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 200 | 100.4 | 42.7% / 1744 MB | 19.4% / 89 MB | 4.3% / 46 MB | 2.1% / 44 MB | 6.2% / 66 MB | 4.6% / 53 MB | 1.9 ms |
| 300 | 150.1 | 55.5% / 1757 MB | 28.3% / 113 MB | 6.1% / 52 MB | 2.5% / 49 MB | 7.6% / 66 MB | 5.8% / 55 MB | 2.2 ms |
| 400 | 200.7 | 77.8% / 1766 MB | 37.9% / 142 MB | 9.2% / 62 MB | 3.6% / 57 MB | 11.3% / 66 MB | 7.9% / 56 MB | 1.7 ms |
| 500 | 249.7 | 91.3% / 1775 MB | 46.8% / 167 MB | 11.7% / 74 MB | 4.5% / 65 MB | 12.5% / 66 MB | 8.8% / 57 MB | 1.9 ms |
| 600 | 328.8 | 103.4% / 1782 MB | 54.2% / 185 MB | 13% / 85 MB | 5.7% / 120 MB | 15% / 66 MB | 10.1% / 58 MB | 1.5 ms |

### Without the limit on requests in flight

Each worker refuses requests above a number in flight, and that ended the climb. Here the same steps run without this limit, to see what it protects from.

Milliseconds until the first token, as p50 / p95 / p99.

| Streams | Phase | Direct | Through the gateway | Added | Own number | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 600 | First burst | 371.2 / 377.3 / 381.1 | 520.4 / 652 / 659.5 | 149.2 / 274.7 / 278.4 | 2 / 11.7 / 20.5 | 0 of 600 |
| 600 | Steady | 302.4 / 305 / 307.9 | 307.6 / 324.7 / 340.6 | 5.2 / 19.7 / 32.7 | 4 / 14.3 / 21.8 | 0 of 5380 |
| 800 | First burst | 364 / 370.5 / 372.3 | 530.1 / 700.1 / 712.6 | 166.1 / 329.6 / 340.3 | 2.2 / 46.4 / 55.3 | 0 of 800 |
| 800 | Steady | 302.5 / 305 / 307.9 | 352.4 / 550.6 / 662.2 | 49.9 / 245.6 / 354.3 | 24.9 / 189.5 / 286.8 | 0 of 6924 |
| 1000 | First burst | 360.6 / 378 / 397 | 654.9 / 940.5 / 990.1 | 294.3 / 562.5 / 593.1 | 2.5 / 74.4 / 98.2 | 0 of 1000 |
| 1000 | Steady | 302 / 304.1 / 305.5 | 527.7 / 899.7 / 1025.1 | 225.7 / 595.6 / 719.6 | 159.8 / 531.1 / 658.4 | 0 of 7983 |
| 1200 | First burst | 386.4 / 403.5 / 407.4 | 640 / 1160.5 / 1248.5 | 253.6 / 757 / 841.1 | 2.6 / 9.4 / 26.1 | 0 of 1200 |
| 1200 | Steady | 302.2 / 304.7 / 305.9 | 840.5 / 1419.5 / 1570.9 | 538.3 / 1114.8 / 1265 | 447 / 945.4 / 1086.5 | 0 of 8653 |

Average processor time, where 100% is one core, and the most memory. The mock provider runs four times, and the numbers are those of one.

| Streams | Requests per second | Gateway | Caddy | Redis | Postgres | Trace worker | Mockllm | Client late, p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 600 | 299.1 | 119.5% / 1618 MB | 59.1% / 188 MB | 16.5% / 98 MB | 6.7% / 85 MB | 17.3% / 66 MB | 11% / 59 MB | 1.4 ms |
| 800 | 386.3 | 145.9% / 1634 MB | 74.6% / 219 MB | 21.5% / 117 MB | 7% / 99 MB | 15.8% / 66 MB | 14.7% / 61 MB | 1.6 ms |
| 1000 | 449.3 | 158.7% / 1646 MB | 78.1% / 278 MB | 25% / 138 MB | 4.4% / 114 MB | 11.8% / 66 MB | 16.1% / 64 MB | 1.7 ms |
| 1200 | 492.7 | 161.4% / 1658 MB | 75.7% / 336 MB | 22.9% / 160 MB | 4.1% / 132 MB | 10.8% / 66 MB | 16.6% / 67 MB | 1.8 ms |

### A provider dies

50 streams. At half time groq, which answers first until then, begins to refuse every request with status 503. The slow requests of the second half tried it, waited a moment, tried it again and went to another model. When its circuit breaker is open, requests go to the other model at once.

Milliseconds as p50 / p95 / p99.

| Half | Requests | Failed | Answered by another model | First token | Added |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before | 698 | 0 | 0 | 306.8 / 310.4 / 312.7 | 4.2 / 5.1 / 3.5 |
| After | 742 | 0 | 742 | 306.8 / 475.6 / 581.4 | 4.2 / 170.3 / 272.2 |

### Postgres stops

50 streams. At half time the database is killed.

Milliseconds as p50 / p95 / p99.

| Half | Requests | Failed | Answered by another model | First token | Added |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before | 699 | 0 | 0 | 306.9 / 311.6 / 314 | 3.9 / 4.8 / 4.4 |
| After | 749 | 0 | 0 | 306.9 / 313.1 / 317 | 3.9 / 6.3 / 7.4 |

The database was started again, and after 1 s 1500 of 1500 traces were in it.

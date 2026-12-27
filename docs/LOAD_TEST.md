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

Apple M4 Pro, 12 cores and 8.2 GB for Docker (Docker Desktop), 3.5 GB of it free after the start, 2 gateway workers, 27 December 2026, commit `a3d531d`.

| Target | Measured by the client | Measured by the gateway |
| --- | ---: | ---: |
| 50 streams, p95 below 50 ms | 3.7 ms, met | 6.9 ms, met |
| 100 streams, p99 below 50 ms | 4.2 ms, met | 7.6 ms, met |
| First burst of 50 streams, p95 below 50 ms | 43.5 ms, met | 13.3 ms, met |
| First burst of 100 streams, p99 below 50 ms | 74.4 ms, missed | 30.1 ms, met |

### 50 and 100 streams

Milliseconds until the first token, as p50 / p95 / p99.

| Streams | Phase | Direct | Through the gateway | Added | Own number | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 50 | First burst | 321.3 / 326.4 / 330.5 | 359.5 / 369.9 / 371.4 | 38.2 / 43.5 / 40.9 | 4 / 13.3 / 14.7 | 0 of 50 |
| 50 | Steady | 302.5 / 307.2 / 309 | 306.7 / 310.9 / 313.9 | 4.2 / 3.7 / 4.9 | 3.7 / 6.9 / 8.4 | 0 of 1447 |
| 100 | First burst | 341.2 / 343.6 / 345.7 | 377.5 / 420 / 420.1 | 36.3 / 76.4 / 74.4 | 2.5 / 7.8 / 30.1 | 0 of 100 |
| 100 | Steady | 302.4 / 305.8 / 307.1 | 305.7 / 308.9 / 311.3 | 3.3 / 3.1 / 4.2 | 3.2 / 5.8 / 7.6 | 0 of 2915 |

### More and more streams

The number of streams grows until more than 1% of the requests fail, or until the gateway adds more than a second at p95. The last step without trouble was 500 streams. The climb ended at 600.

Milliseconds until the first token, as p50 / p95 / p99.

| Streams | Phase | Direct | Through the gateway | Added | Own number | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 200 | First burst | 341.3 / 356.1 / 357.6 | 383.9 / 431.9 / 433 | 42.6 / 75.8 / 75.4 | 2.2 / 5.7 / 12.7 | 0 of 200 |
| 200 | Steady | 302.1 / 305.3 / 308.3 | 305.2 / 309.1 / 311.8 | 3.1 / 3.8 / 3.5 | 2.8 / 6 / 8 | 0 of 1801 |
| 300 | First burst | 340.4 / 346 / 349.3 | 434.1 / 482 / 489.1 | 93.7 / 136 / 139.8 | 2 / 5.3 / 7.5 | 0 of 300 |
| 300 | Steady | 302.3 / 305.2 / 307.3 | 304.9 / 308.3 / 310.7 | 2.6 / 3.1 / 3.4 | 2.6 / 5.4 / 7.3 | 0 of 2711 |
| 400 | First burst | 387.4 / 392.4 / 394.1 | 437.4 / 504.5 / 508.3 | 50 / 112.1 / 114.2 | 1.9 / 5.7 / 11.6 | 0 of 400 |
| 400 | Steady | 302.1 / 304.2 / 306 | 305.1 / 309.7 / 313.7 | 3 / 5.5 / 7.7 | 2.8 / 6 / 8.9 | 0 of 3615 |
| 500 | First burst | 371.5 / 376.2 / 379.3 | 448.2 / 544.4 / 548.2 | 76.7 / 168.2 / 168.9 | 2 / 8.3 / 15.3 | 0 of 500 |
| 500 | Steady | 302.2 / 304.6 / 306.5 | 306.5 / 312.8 / 316.7 | 4.3 / 8.2 / 10.2 | 3.6 / 8.1 / 10.8 | 0 of 4486 |
| 600 | First burst | 354.5 / 362.9 / 365.2 | 499 / 622.8 / 647.7 | 144.5 / 259.9 / 282.5 | 2.2 / 15.8 / 20.9 | 13 of 600 (overloaded 13) |
| 600 | Steady | 302.6 / 304.9 / 307.2 | 306.2 / 321.2 / 384.1 | 3.6 / 16.3 / 76.9 | 3.3 / 12 / 40.8 | 818 of 5801 (overloaded 818) |

Average processor time, where 100% is one core, and the most memory. The mock provider runs four times, and the numbers are those of one.

| Streams | Requests per second | Gateway | Caddy | Redis | Postgres | Trace worker | Mockllm | Client late, p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 200 | 100.1 | 40.4% / 1738 MB | 19.3% / 85 MB | 4.1% / 41 MB | 2% / 43 MB | 5.8% / 67 MB | 4.4% / 48 MB | 2 ms |
| 300 | 150.6 | 56.4% / 1752 MB | 26.5% / 106 MB | 6.1% / 47 MB | 2.6% / 48 MB | 8.1% / 67 MB | 5.9% / 49 MB | 1.9 ms |
| 400 | 200.8 | 76.6% / 1763 MB | 37.2% / 130 MB | 9% / 56 MB | 3.5% / 55 MB | 10.8% / 67 MB | 7.8% / 60 MB | 1.8 ms |
| 500 | 249.4 | 89.1% / 1775 MB | 45.7% / 155 MB | 11.5% / 68 MB | 4.5% / 64 MB | 12.1% / 67 MB | 8.8% / 52 MB | 1.8 ms |
| 600 | 320.1 | 110.2% / 1782 MB | 58.3% / 170 MB | 14.2% / 80 MB | 6% / 74 MB | 15.8% / 67 MB | 10.9% / 53 MB | 1.5 ms |

### Without the limit on requests in flight

Each worker refuses requests above a number in flight, and that ended the climb. Here the same steps run without this limit, to see what it protects from.

Milliseconds until the first token, as p50 / p95 / p99.

| Streams | Phase | Direct | Through the gateway | Added | Own number | Failed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 600 | First burst | 379.8 / 385.5 / 388.3 | 524.1 / 639.2 / 650.5 | 144.3 / 253.7 / 262.2 | 2 / 14.8 / 20.2 | 0 of 600 |
| 600 | Steady | 302.3 / 304.8 / 306.9 | 307.4 / 333.5 / 353.3 | 5.1 / 28.7 / 46.4 | 3.8 / 17.9 / 32.8 | 0 of 5392 |
| 800 | First burst | 349.1 / 382.3 / 383.6 | 522.5 / 669.8 / 681.1 | 173.4 / 287.5 / 297.5 | 2 / 4.1 / 12.6 | 0 of 800 |
| 800 | Steady | 302.2 / 305.1 / 309.2 | 320.4 / 453.3 / 603.8 | 18.2 / 148.2 / 294.6 | 9.6 / 99.9 / 242.6 | 0 of 7015 |
| 1000 | First burst | 349.1 / 364.5 / 386.5 | 594.8 / 852.3 / 885.7 | 245.7 / 487.8 / 499.2 | 2.2 / 6 / 39.9 | 0 of 1000 |
| 1000 | Steady | 302 / 304.3 / 305.6 | 517.9 / 951.3 / 1155.9 | 215.9 / 647 / 850.3 | 151.8 / 572.3 / 785.2 | 0 of 8026 |
| 1200 | First burst | 367 / 417.6 / 422.8 | 613.2 / 926.2 / 972.7 | 246.2 / 508.6 / 549.9 | 2.2 / 8.5 / 39.5 | 0 of 1200 |
| 1200 | Steady | 302 / 304 / 305.1 | 789.9 / 1338.4 / 1485.3 | 487.9 / 1034.4 / 1180.2 | 403 / 902 / 1073.8 | 0 of 8791 |

Average processor time, where 100% is one core, and the most memory. The mock provider runs four times, and the numbers are those of one.

| Streams | Requests per second | Gateway | Caddy | Redis | Postgres | Trace worker | Mockllm | Client late, p95 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 600 | 299.6 | 115.5% / 1619 MB | 56.4% / 169 MB | 16.5% / 94 MB | 6.5% / 131 MB | 16.6% / 67 MB | 10.8% / 53 MB | 1.6 ms |
| 800 | 390.9 | 145.4% / 1633 MB | 73.7% / 224 MB | 22.3% / 112 MB | 7.8% / 157 MB | 18.5% / 67 MB | 14.4% / 56 MB | 1.5 ms |
| 1000 | 451.4 | 156.3% / 1646 MB | 77.1% / 258 MB | 24.6% / 133 MB | 4.7% / 114 MB | 13% / 67 MB | 15.9% / 59 MB | 1.7 ms |
| 1200 | 499.6 | 158.6% / 1659 MB | 75.7% / 313 MB | 23.7% / 154 MB | 4.2% / 132 MB | 10.9% / 66 MB | 16.4% / 62 MB | 1.7 ms |

### A provider dies

50 streams. At half time groq, which answers first until then, begins to refuse every request with status 503. The slow requests of the second half tried it, waited a moment, tried it again and went to another model. When its circuit breaker is open, requests go to the other model at once.

Milliseconds as p50 / p95 / p99.

| Half | Requests | Failed | Answered by another model | First token | Added |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before | 696 | 0 | 0 | 306.8 / 310.5 / 312.5 | 3.9 / 3.7 / 3.1 |
| After | 748 | 0 | 748 | 306.9 / 474.6 / 577.2 | 4 / 167.8 / 267.8 |

### Postgres stops

50 streams. At half time the database is killed.

Milliseconds as p50 / p95 / p99.

| Half | Requests | Failed | Answered by another model | First token | Added |
| --- | ---: | ---: | ---: | ---: | ---: |
| Before | 697 | 0 | 0 | 306.8 / 311.6 / 314.3 | 3.9 / 5.4 / 3.8 |
| After | 747 | 0 | 0 | 306.7 / 311.8 / 315 | 3.8 / 5.6 / 4.5 |

The database was started again, and after 4 s 1496 of 1496 traces were in it.

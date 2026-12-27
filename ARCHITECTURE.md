# Architecture

How the platform is built and why. `docs/SPEC.md` says what each feature does and how it is checked. This file describes the design. The feature status table in the README says what is finished.

## 1. The system in one picture

```mermaid
flowchart TB
    subgraph outside [Callers]
        apps[Team apps<br/>OpenAI SDK]
        ui[Admin UI in a browser]
        mcpc[MCP clients]
    end

    subgraph server [One server, Docker Compose]
        caddy[Caddy<br/>HTTPS, static UI files]
        gw[Gateway<br/>several workers]
        cp[Control plane]
        agent[Refund agent]
        mcp[MCP server]
        tw[Trace worker]
        jw[Job worker]
        redis[(Redis 8)]
        pg[(Postgres 17)]
    end

    prov[(OpenAI, Anthropic,<br/>Gemini, Groq)]

    apps & ui & mcpc --> caddy
    caddy -->|/v1| gw
    caddy -->|/api| cp
    caddy -->|/agent| agent
    caddy -->|/mcp| mcp
    agent -->|/v1| gw
    jw -->|/v1| gw
    mcp -->|read API| cp
    gw --> prov
    gw <--> redis
    cp --> redis
    cp --> pg
    redis --> tw --> pg
    redis --> jw
    jw <--> pg
```

The gateway is the **data plane**. It handles every model call, so it must be fast and stay up. The control plane is where people change settings. It can be down for a while without stopping any traffic.

Three rules shape the rest:

1. **The hot path uses memory and Redis only.** The gateway has no Postgres connection.
2. **The caller never waits for work they do not need.** Final cost, cache writes and traces happen after the last byte.
3. **The provider can change until the first token, and never after.** The caller has already seen part of an answer by then.

## 2. Where state lives

| State | Lives in | Why there |
|---|---|---|
| Teams, keys, routes, prompts, prices | Postgres, copied to Redis, then to gateway memory | Postgres is the record. The copies keep it off the hot path |
| Rate limit windows, budget totals, open reservations | Redis | All workers must share one count, and it changes on every request |
| Semantic cache | Redis, one vector set for each team and scope | Off the Postgres path, and a search cannot reach another team |
| Circuit breakers | Redis, copied to gateway memory every second | Workers agree on what is down, and reading it is free |
| Traces | Postgres, by way of a Redis stream | Needed for reports, not for serving requests |
| Copied requests for shadow traffic | A Redis stream, until the job worker is done | The gateway hands them over without waiting |
| Datasets, eval runs and their results | Postgres | An unfinished run is the job, so there is no queue that could disagree with it |
| Requests in flight | Gateway memory | Lost if the worker dies, and nothing else depends on it |

The gateway holds nothing that another worker cannot rebuild from Redis. That is what makes adding workers or servers safe.

## 3. Request flow

```mermaid
sequenceDiagram
    participant C as Caller
    participant G as Gateway
    participant R as Redis
    participant P as Provider
    participant W as Trace worker

    C->>G: POST /v1/chat/completions
    Note over G: check key, validate, choose route and variant,<br/>fill prompt, redact PII, order the candidates
    G->>R: trip 1: rate limit, budget, reserve
    R-->>G: admitted
    Note over G: blocked topics, embed the last message
    G->>R: trip 2: nearest cached answer
    R-->>G: miss
    G->>P: call the first candidate
    P-->>G: first token
    G-->>C: status 200, headers, first token
    P-->>G: more tokens
    G-->>C: more tokens, then the last byte
    Note over C,G: the caller is done here
    G->>R: real cost, cache entry, breaker result, trace, shadow copy
    R->>W: trace
```

**Nothing is sent to the caller until a provider produces a first token.** Not even the status line. An HTTP status cannot be taken back, so sending it early would remove the option to fall back. It is also why the `x-tomato-provider` header can name the provider that really answered.

**Two round trips before the provider call.** Trip 1 is one Lua script that makes every admission decision together. Trip 2 is the cache search. Two rare cases add one more: a key or a prompt that the worker has not seen before, and claiming the single probe of a half-open breaker.

**Order of the steps.** Admission runs before the CPU work, so a caller over its limit costs almost nothing. PII redaction runs before anything that stores or forwards text, and after the prompt is filled in, so it also covers the variables.

**Settlement is protected.** It runs in a task that a client disconnect cannot cancel, and a worker that is shutting down waits for its open settlements.

**Overload.** Each worker has a cap on requests in flight. Above it the answer is an immediate `503` with `Retry-After`.

## 4. Providers

The gateway speaks the OpenAI format inside. OpenAI, Groq and Gemini share one adapter, and Anthropic has its own. Streams are handled as plain dicts, because building a model object for every chunk is slow.

Each model has a catalog row that says what it supports, what it costs, and which defaults to send. Differences between providers live in the adapter or the catalog, and never in the routing code.

| Difference | Handling |
|---|---|
| Models think by default and spend the caller's `max_tokens` on it | Send the lowest reasoning setting the model allows, unless the caller chose one |
| Some models cannot turn thinking off, so a very small `max_tokens` gives empty text | The catalog holds a useful minimum per model. Below it, that model moves to the end of the list |
| OpenAI rejects `max_tokens` on new models, others use it | The adapter renames it |
| OpenAI allows tools on Chat Completions only with reasoning off | The adapter turns it off when tools are present |
| Claude Haiku 5.5 rejects `temperature`, `top_p` and `top_k` | The adapter leaves them out |
| Groq rejects a JSON schema together with tools | Routing skips it for that combination |
| Gemini leaves `index` out of streamed tool calls, and the OpenAI SDK needs it | The adapter adds it |
| Gemini and Groq send usage in more than one chunk | Keep the last value and never add them up |
| Gemini rejects a tool call history without a thought signature | Pass `extra_content` through. When the call came from another provider, add the placeholder value Google documents |
| Prices jump above a prompt size on some models | The catalog caps the input at the size where the higher price starts |

## 5. Routing and fallback

```mermaid
flowchart TD
    start[Ordered candidates] --> pick[Next candidate with a closed breaker]
    pick --> send[Call the provider]
    send --> result{Result}
    result -->|first token| stream[Stream to the caller]
    result -->|connection error or 5xx| retry{Already retried?}
    retry -->|no| pause[Wait 100 to 300 ms] --> send
    retry -->|yes| other
    result -->|429, timeout, 401, 403| other[Put models from other providers first]
    result -->|400| bad{Second provider<br/>to say 400?}
    bad -->|no| other
    bad -->|yes| return400[Return the first 400]
    other --> left{Attempts left?}
    left -->|yes| pick
    left -->|no| fail[Return 503]
```

**Policies** only order the list. `cheapest` sorts by expected cost, `fastest` by recent time to first token, `best_quality` by the score in the catalog. Models that cannot serve the request, for example because it has tools, are removed first.

**Other providers go first after a failure.** Several models from one dead provider could otherwise use up all five attempts.

**A 400 gets a second opinion.** Some providers answer 400 when the model itself wrote bad JSON or a bad tool call, which is not the caller's fault. If a second provider also says 400, the request is bad and the caller gets the first answer. A 400 never counts against a breaker.

**Two sets of timeouts.** Streaming calls have a limit on the time to first token and on silence between chunks. Calls that do not stream have one longer limit, because their first byte arrives with the whole answer.

**Circuit breaker.** One per provider and model. It opens after at least 5 failures at a failure rate of 50% or more within 30 seconds, or after 10 failures in a row. The second rule is for busy times: when thousands of calls went well, a dead provider would need thousands of failures to reach 50%. An open breaker waits 20 seconds, then lets one probe through at a time. All breakers are fields of one Redis hash, so a worker reads them with one command every second. A script adds a result, which keeps parallel results from overwriting each other. A worker applies its own results at once and picks up other workers' results within a second. If every breaker is open, the gateway tries the one closest to reopening.

**Failure injection** goes through the same path, with one difference: its breaker is keyed by team and failed provider, so one team's test cannot affect another team's routing.

**Turning fallback off.** `X-Tomato-No-Fallback: true` limits a request to its first candidate, which can still be retried once. Evals use it, because a fallback would credit the wrong model.

## 6. Limits and budgets

One Lua script makes the admission decision, so 50 parallel requests cannot all read the same balance and pass.

1. Reject if the key has used its requests for the last 60 seconds.
2. Drop expired reservations.
3. Reject if spent plus reserved has reached the token budget or the ₹ budget.
4. Reserve the estimate, even if less is left.

**Why step 3 does not ask whether the estimate fits.** That would refuse the very first request of a team with a tiny budget. The cost is that the last request admitted may go over the budget by what it costs itself. Every request after it is refused, because the reservation counts in full.

After the response, settlement replaces the reservation with the real cost. It first removes the reservation and charges only if it was still there, so a repeated settlement cannot charge twice. A reservation expires by itself, so a crashed worker cannot lock a budget.

**Leaving early is not free.** If the caller closes the connection, the provider has not reported usage yet. The gateway then charges the size of the prompt and of the text that had arrived, at 4 bytes per token.

**Money is an integer.** The unit is the micro-rupee. Prices are stored in USD per million tokens, which gives a simple formula with no hidden conversions:

```
cost in micro-rupees = tokens × USD per million tokens × INR per USD
```

Each token type has its own price: input, cached input, cache write and output. The result is rounded up once per attempt. Prices have an `effective_from` date, so a price change does not alter old traces.

**A daily cap for the whole platform** protects the real provider accounts. Gateways read the total once a second, so checking it costs a request nothing, and it can lag by a second.

## 7. Semantic cache

A cached answer is served only when all three checks pass:

1. **Same scope.** A hash of the whole request except the last user message and the stream flags. Hashing everything means a field added later cannot be forgotten.
2. **Similar message.** Cosine similarity at or above the team's threshold.
3. **Same meaning by rule.** Both messages ask the same kind of question and hold the same meaningful words, including numbers, names and negations. Unknown words count as meaningful, so doubt leads to a provider call.

The third check exists because similarity cannot see it. "Refund within 7 days" and "refund within 30 days" look almost the same to an embedding model. On 76 near misses that were held back while the rules were written, similarity alone served 65 wrong answers and the rules served none. The price is that 30 of 40 real paraphrases hit instead of 39. `scripts/calibrate_cache.py` repeats this measurement.

The embedding model is a static lookup table that runs on the CPU. It loads as a memory-mapped file, so the workers on a server share one copy. The server needs enough memory to keep it there.

Each team and scope has its own Redis vector set, so a search never touches another team's entries. Vector sets do not expire single entries. A sorted set beside each one holds the end times, the search filters on them, and each write removes what has ended. One Lua script changes both keys together.

The answer is written after the last byte. The search is the second and last Redis trip before the provider call. If Redis fails there, the request counts as a miss and goes on.

## 8. Guardrails

| Guardrail | Runs | Design |
|---|---|---|
| PII redaction | Before every other step that reads text | Patterns, over every role, tool arguments, tool results and prompt variables. Arguments are parsed first, so the JSON stays valid |
| Blocked topics | After admission, only for teams that have topics | The topic name blocks at once. Otherwise a small model answers yes or no through the normal routing code, so it has fallback too |
| JSON schema | On the response | The gateway validates the output itself. One repair attempt, then a clear error |

**Personal data in words.** Three rules find what has no digits:

- A run of number words, such as "nau aath double saat", counts when it holds at least ten digits. Words like "do" and "ek" have other meanings, but nobody writes ten of them in a row, so ordinary amounts and counting to ten stay.
- A name is what follows "mera naam" or "my name is", up to the first word that cannot be part of a name. If that word comes at once, as in "my name is wrong on the bill", nothing is replaced.
- An address is what follows "mera pata" or "my address is", up to the verb, the end of the sentence or the next thought. The question after it has to reach the model.

A name without such a phrase is not found. That would need a model for names, which costs time on every request and is still wrong now and then.

Every pattern has to read a text once. An early version searched the end of an address again from each space, and 50,000 spaces took it minutes. A test now holds this kind of input against a time limit.

PII never comes back out. The placeholder stays in the response, so there is no mapping table to leak.

A schema request is called upstream without streaming, even if the caller asked for a stream. The answer has to be complete before it can be checked.

If the topic model fails or takes over 2 seconds, the request goes ahead and the trace is flagged. Blocking all traffic because a helper model is slow would be worse.

## 9. Control plane

FastAPI over Postgres. It serves the admin UI, and it is the only service that changes settings.

**Publishing.** A change is written to Postgres, then the affected config is written to Redis, then a message tells the gateways to reload it. The call returns only after the Redis write, so a new key works on its first request. The control plane also rewrites all config every 30 seconds, which repairs an empty Redis or a lost message without anyone noticing.

**An old row never replaces a newer one.** Every publish takes one lock in Postgres, reads the rows, writes them to Redis, and then lets go of the lock. Without it, two keys revoked at the same moment could bring each other back until the next rewrite. The lock is in the database and not in the process, so it also holds between two control planes.

**Login.** A session is a random token in a cookie that scripts cannot read. Redis holds only its hash, so a copy of Redis does not open the admin UI. The role is read from Postgres on every request, so a change applies at once. Passwords are hashed with scrypt in a thread, because one hash takes longer than the event loop should wait.

**The UI is a static app.** Caddy serves the files, and the browser calls the same API that scripts can use. Its TypeScript types are generated from the API description, so a renamed field fails the build and not a page. The playground sends real requests to `/v1` with a key that works for an hour, so it shows what any other caller would get. That key exists only in Redis, and a change of its team is written to it like to every other key.

## 10. Prompts and evals

**A prompt is config.** One Redis entry holds all its versions and the number of the one in production. The gateway keeps it in memory like a key, so naming a prompt costs no round trip after the first request. Versions never change once saved. Promoting moves the number, rolling back moves it to an older version, and requests that are running keep the messages they started with.

**Filling in.** The messages of the prompt come first, and the messages of the request come after them. All variables are replaced in one pass, so a value that contains `{{name}}` stays as it is. A missing variable is a `400`, because a model would answer a half-filled prompt without complaint. The variables are then dropped from the request. The name and version stay, which has two effects: the trace shows them, and the cache keeps the answers of two versions apart.

**A run is a row.** The job worker looks for the oldest run without an end time and works on it. The key of a result is run, question, version and model, so a restarted worker asks only what is missing, and an answer cannot be saved twice.

**Evals take the same path as everyone else**, with three differences:

| Difference | Why |
|---|---|
| The cache is off | A cached answer would make a version look fast and free |
| Fallback is off | Another model's answer would be credited to the wrong one |
| They belong to a team of their own, with a budget | They cannot use up the budget of a product team |

**Time and cost come from the traces**, by trace ID. The report therefore shows what the gateway measured and charged, and there is no second way to compute it.

**A rate limit is not a wrong answer.** The worker waits longer after each refusal, for over a minute in total. If there is still no answer, the result counts as wrong and the report shows how many of them there are. A model that got that far has one try for each remaining question, so that one dead provider does not hold up the run.

**Scoring** belongs to the dataset, so two runs on it can be compared. Three scorers are plain code. The fourth asks a model whether two answers mean the same. Its cost is charged to the evals team and is not part of the cost of a version.

## 11. A/B tests and shadow traffic

Both answer the question whether another model or prompt would do better. An A/B test shows it to some callers and measures what they think. Shadow traffic shows it to nobody and compares the answers.

**An A/B test rewrites the request.** The gateway hashes team, route and session ID, and the result picks a variant by weight. Then it writes the model or the prompt version of the variant into the request, as if the caller had asked for it. Everything after that follows without knowing about tests: the cache keeps the variants apart because its scope covers the whole request, and the fallback order starts with the model of the variant.

- **Nothing is stored.** Every worker computes the same variant for a conversation. The price is that a change of the weights can move a conversation that is running.
- **Callers can opt out.** A request that names a model, or a version of the tested prompt, gets exactly that.
- **A changed test starts a new report.** The time of the change is part of the test, and the report counts only newer traces, so it never mixes two tests.

**Feedback takes the way of the traces.** `POST /v1/feedback` checks the key and puts the score in the same stream. It can overtake its trace, so there is no foreign key between them. The team is part of the primary key, so nobody can change a score of another team.

**Shadow traffic starts after the last byte.**

```mermaid
sequenceDiagram
    participant C as Caller
    participant G as Gateway
    participant R as Redis stream
    participant J as Job worker
    participant P as Postgres
    C->>G: request
    G-->>C: answer of the route
    G->>R: redacted request and answer
    R->>J: up to 4 copies at a time
    J->>G: the same request, for the candidate
    G-->>J: answer of the candidate
    J->>P: similarity, and the IDs of both traces
```

- **The caller cannot notice it.** The copy is made when the answer is complete, and a slow or failing candidate only keeps the job worker busy.
- **The copy is an ordinary request** with the key of a team called Shadow. So it has a trace, limits and a budget like any other, and the report reads time and cost from the two traces. The cache and fallback are off, because they would credit another model.
- **A failure of the candidate is a result.** A failure of the platform, such as a used-up budget of the Shadow team, is not, and leaves no row.
- **Similarity is the cosine of two embeddings**, from the same model that the cache uses. It finds answers that talk about something else. It cannot tell which of two answers is right, so the report lists the most different pairs for a person to read. Tool calls count as alike only if names and arguments are equal.

## 12. Traces

```
gateway → queue in memory → Redis stream → trace worker → Postgres
```

Each arrow protects the step before it:

- The memory queue means a slow Redis cannot slow a request. If it fills up, traces are dropped and counted.
- The stream means Postgres can be down without losing traces. It has a maximum length, so it cannot fill Redis.
- The worker inserts in batches and removes the entries after the commit. The trace ID is the primary key, so a repeated delivery does nothing.

**The backlog is easy to read.** Only unsaved traces are left in the stream. Its length is the backlog, and the ID of its first entry holds the time it was added. The overview page shows both.

**One bad trace cannot block the rest.** Callers choose the session ID and the model name, so both are cut at 200 characters, and the NUL character, which Postgres refuses, is removed. The table has no foreign key to the team.

**What a trace explains.** It has every attempt with its start, length, failure and cost, and the models that were skipped because their breaker was open. Without the second part, a request that went elsewhere without a failed attempt would look like a mistake.

**Numbers on the overview** are computed from the traces table on every load. That is exact and simple at this size. Rollups per minute are the next step when the queries become slow.

Budgets do not depend on traces. They are settled separately, so a dropped trace never changes what a team has spent.

## 13. Agent and MCP server

**The refund agent** is an ordinary client. It uses the OpenAI SDK, has its own team, key, budget and prompt, and reaches models only through the gateway. Its code knows nothing about providers, retries or prices.

```mermaid
sequenceDiagram
    participant C as Customer
    participant A as Agent
    participant G as Gateway
    participant S as Shop tables
    C->>A: One of two rolls was missing
    loop at most 6 model calls
        A->>G: prompt refund-agent, messages, tools
        G-->>A: tool calls, or an answer
        A->>S: look up, check the rules, pay
        A-->>C: every step as an event
    end
    A-->>C: answer, orders as they are now
```

- **The rules are in code.** They are inside the `issue_refund` tool, so no message can talk a model into breaking them. The worst that a deceived model can do is to pay what the rules allow to the customer who asks.
- **Refunds are paid once.** The order is the primary key of a refund, so of two calls at the same moment one inserts a row and the other learns that the order was refunded.
- **The model never says who the customer is.** Tools see only the orders of the conversation they run in.
- **There is always a reply.** After 6 calls, an error of the gateway or an empty answer, the loop hands over to a person and says so.
- **The rules leave little to interpret.** The policy tool says what to do in each case in one or two sentences. With looser wording, the cheap models offered ₹1000 for a ₹2400 order that never arrived.
- **UUIDs are not personal data.** The redaction leaves them alone, because the conversation ID joins the traces and tools need whole IDs. Some random UUIDs hold digits that look like a phone or Aadhaar number.

**The MCP server** answers questions about spend, usage, provider health, live prompts and single requests.

- **It cannot change anything.** It has no database access. It calls the control plane's API and logs in as the viewer, so the control plane would refuse a change even if a tool had a mistake.
- **One token opens it.** The token comes from the environment and is compared in constant time. The MCP specification uses OAuth, which needs an identity provider. That pays off when every user should see only a part of the data, and here there is one operator who may see all of it.
- **Every request stands alone.** There are no MCP sessions, so a restart loses nothing and a second instance would need no sticky routing.
- **Answers are made for a model.** Amounts are rupees in text, because a model misreads micro-rupees. Times are on Indian clocks, because "yesterday" is a day in India. An unknown prompt name gives an error with the names that exist, so the model can ask again.
- **Text that callers wrote is left out**, and so are the names of the people who edited a prompt.

## 14. Data model

```mermaid
erDiagram
    teams ||--o{ api_keys : has
    teams ||--o{ routes : has
    teams ||--o{ traces : produces
    models ||--o{ model_prices : "priced by"
    prompts ||--o{ prompt_versions : has
    prompts ||--o{ eval_runs : "compared in"
    datasets ||--o{ dataset_items : has
    datasets ||--o{ eval_runs : "used by"
    eval_runs ||--o{ eval_results : has
    traces |o--o| eval_results : "time and cost of"
    traces |o--o| feedback : receives
    traces |o--o| shadow_results : "compared in"

    teams {
        uuid id PK
        text name
        bigint monthly_token_budget
        bigint monthly_budget_micro_inr
        text[] blocked_topics
        jsonb cache_settings
        text default_route
        bool is_test
    }
    users {
        uuid id PK
        text email UK
        text password_hash
        text role
    }
    api_keys {
        uuid id PK
        uuid team_id FK
        text key_hash UK
        text prefix
        int rpm
        timestamptz revoked_at
    }
    models {
        uuid id PK
        text provider
        text name
        jsonb capabilities
        jsonb request_defaults
        int max_input_tokens
        int min_output_tokens
        int quality_score
        int default_ttft_ms
        bool enabled
    }
    model_prices {
        uuid model_id FK
        date effective_from
        numeric input_usd
        numeric cached_input_usd
        numeric cache_write_usd
        numeric output_usd
    }
    routes {
        uuid id PK
        uuid team_id FK
        text name
        text policy
        jsonb candidates
        jsonb ab_config
        jsonb shadow_config
    }
    prompts {
        uuid id PK
        text name UK
        int production_version
    }
    prompt_versions {
        uuid prompt_id PK
        int version PK
        jsonb messages
        text created_by
    }
    datasets {
        uuid id PK
        text name UK
        text scorer
        text json_field
    }
    dataset_items {
        uuid dataset_id PK
        int position PK
        jsonb variables
        text expected
    }
    eval_runs {
        uuid id PK
        uuid prompt_id FK
        uuid dataset_id FK
        int[] versions
        text[] models
        timestamptz finished_at
    }
    traces {
        text id PK
        uuid team_id "no constraint"
        timestamptz created_at
        text provider
        text model
        jsonb attempts
        text[] skipped
        bigint cost_micro_inr
        float overhead_ms
        text cache_result
        text prompt_name
        int prompt_version
        text variant
        text session_id
    }
    feedback {
        uuid team_id PK
        text trace_id PK
        float score
        text comment
    }
    shadow_results {
        text trace_id PK
        uuid team_id
        text route
        text model
        text candidate_trace_id
        text error
        float similarity
    }
    eval_results {
        uuid run_id PK
        int item PK
        int version PK
        text model PK
        bool correct
        bool failed
        text output
        text note
        text trace_id
    }
```

The refund agent has its tables `conversations`, `orders` and `refunds` in the schema `shop`. Nothing else reads them.

**Redis keys**

| Key | Type | Expires |
|---|---|---|
| `cfg:catalog`, `cfg:key:{hash}`, `cfg:prompt:{name}` | string | Never |
| `rl:{team}:key` | sorted set of request times | After the window |
| `budget:{team}:2026-12` | hash of tokens and micro-rupees | Never |
| `resv:{team}` | sorted set of open reservations | Each entry has its own deadline |
| `platform:2026-12-25` | micro-rupees spent by all teams that day | Never |
| `test-teams:{ip}` | number of test teams created | After an hour |
| `cache:{team}:{scope}`, `cache:{team}:{scope}:until` | vector set, sorted set of end times | With the last answer in it |
| `breakers` | hash with one field per scope and model | Each field after a quiet period |
| `breaker-probe:{scope}:{model}` | string | After 30 seconds |
| `stream:traces`, `stream:shadow` | stream | Capped by length |
| `traces:dropped` | number of lost traces | Never |
| `session:{hash}` | ID of a user | After 24 hours |
| `logins:{ip}` | number of login attempts | After 15 minutes |

The `{team}` part is a hash tag. It keeps the keys used by one Lua script on the same node if Redis becomes a cluster.

Redis writes an append-only file every second, so a restart loses at most about a second of spend. It may evict only keys that expire, so budgets are never evicted.

## 15. When something fails

| Failure | What callers see | What repairs it |
|---|---|---|
| A provider is down | An answer from another provider | The breaker closes after two good probes |
| All providers are down | `503` with the reason | Same |
| Postgres is down | Nothing. Settings cannot be edited, and traces wait in the stream | The worker catches up |
| Redis is down | Known keys keep working without limits, budgets or cache. An unknown key gets `503`, because the gateway cannot tell whether it is valid | Config is rewritten within 30 seconds |
| A gateway worker dies | Its open streams break. New requests go to other workers | Restart. Its reservations expire |
| The gateway is updated | Open streams finish. New requests wait until the last stream has ended, 25 seconds at most, and for the start of the new gateway | Two gateways behind Caddy, updated one after the other, would remove the wait |
| The control plane is down | Nothing for API callers. The admin UI does not load data | Restart |
| The trace worker is down | Late traces | It continues with what is left in the stream |
| The refund agent is down | Only its page stops working | Refunds that were paid are in the database |
| The job worker is down | Nothing for API callers. Eval runs and shadow traffic stand still | It continues with the answers and copies that are missing |
| Too much traffic | Some requests get an immediate `503` | More workers or servers |
| The caller disconnects | Nothing | The upstream call is cancelled, and usage is estimated and marked as such |
| The server dies | Everything is down | Restart the server. This is the main weakness of the design |

## 16. Trade-offs

| Decision | Gain | Cost |
|---|---|---|
| Python instead of Go | One language for all services | More CPU per stream, so more workers for the same load |
| One server with Docker Compose | Simple to run, and the same setup locally and live | A single point of failure |
| Redis for limits, cache, config and queues | One system to run, and few round trips | One busy core is shared by all of it |
| Traffic continues when Redis is down | Support stays online | Unmetered spend during the outage |
| Admit while any budget is left | Small budgets work | The last request can go over by its own cost |
| Traces can be dropped | Requests are never slowed by tracing | Gaps in traces under extreme load |
| Settlement after the last byte | Lower latency | A crash at that moment loses one request's cost |
| Redaction by pattern | Fast and predictable | Redacts some numbers that are not personal data |
| Strict meaning rules in the cache | No wrong answer in the labelled pairs | About a quarter of real paraphrases still go to a provider |
| Schema answers are not streamed live | The caller never sees invalid JSON | A slower first token for those requests |
| A variant is computed from the session ID and not stored | No state and no extra round trip | A change of the weights can move a running conversation |
| Eval traffic goes through the live gateway | It measures what callers get | It shares the providers' rate limits and the breakers with them |
| One lock for every config change | Redis never goes back to an old state | Changes wait for each other |

## 17. Scaling up

**What breaks first.** Section 9 of the spec has the predictions. This is what the load test found on a laptop with two gateway workers. All numbers are in [docs/LOAD_TEST.md](docs/LOAD_TEST.md).

| Order | Limit | What was seen |
|---|---|---|
| 1 | The cap on requests in flight, 300 for each worker | At 600 streams the gateway refused 818 of 5801 requests with a quick `503`. The others stayed fast, with 16 ms added to the first token at p95 |
| 2 | The processor time of the gateway workers | Without the cap nothing fails, but everybody waits: at p95, 29 ms are added at 600 streams, 148 ms at 800 and 1 s at 1200. Every word of every stream passes through Python |
| 3 | Redis and Postgres | Not reached. At 1000 streams, which were 451 requests a second, Redis used a quarter of one core and Postgres less than a tenth |

- **The cap is where it should be.** It ends the climb shortly before the workers have no time left.
- **One prediction was wrong.** The gateway's own number was expected to look fine while callers already wait. It grows too, because an answer from Redis has to wait for its turn on the busy event loop.
- **One limit was not predicted: memory.** Each worker needs about 790 MB for the tokenizer, and the shared embedding table has to stay in memory. On a machine that is short of memory the table is read from the disk again and again, and the event loop waits for it. The load test therefore checks the free memory first.
- **The first burst is slower than the steady state.** When 100 streams start in the same moment, 74 ms are added at p99. The gateway's own part of it is 30 ms. The rest is new connections, and requests that wait for each other. This number changes from run to run, because it is one moment and not an average.
- **Rate limits of the providers** cannot be measured with mock providers. With real ones they come before everything else in this list.

**What to do about it**, in this order:

1. **A bigger server and more gateway workers.** No code changes.
2. **Several gateway servers behind a load balancer**, with Redis and Postgres on their own machines. This removes the single point of failure for the gateway. No code changes, because the gateway holds no state.
3. **Separate Redis for the cache**, so that vector search does not slow admission.
4. **A Redis cluster split by team, and ClickHouse for traces.**

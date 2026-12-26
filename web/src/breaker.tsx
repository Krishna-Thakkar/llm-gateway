/** Whether a model gets requests at the moment. */

import type { Breaker } from "./api";

const STATES = { closed: "Healthy", open: "Paused", testing: "Testing" };

/** The state in one word, and how long a pause still lasts. */
export function BreakerState({ breaker }: { breaker?: Breaker }) {
  if (!breaker) return null;
  return (
    <span
      className={`whitespace-nowrap ${breaker.state === "closed" ? "text-muted" : "text-failed"}`}
    >
      {STATES[breaker.state]}
      {breaker.state === "open" && ` for ${Math.ceil(breaker.retry_seconds ?? 0)} s`}
    </span>
  );
}

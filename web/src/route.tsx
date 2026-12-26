/** Shows which providers a request went to, and which one answered. */

import { Link } from "react-router";
import type { Attempt, Trace } from "./api";
import { inr, ms } from "./format";

/** The providers in the order they were tried. Failed ones are crossed out, skipped ones are counted. */
export function RoutePath({ trace }: { trace: Trace }) {
  const steps: { provider: string; failed: boolean; tries: number }[] = [];
  for (const attempt of trace.attempts ?? []) {
    const last = steps.at(-1);
    const failed = !!attempt.failure;
    if (last?.provider === attempt.provider && last.failed === failed) last.tries += 1;
    else steps.push({ provider: attempt.provider, failed, tries: 1 });
  }
  if (trace.cache === "hit") return <span>Cache</span>;
  if (!steps.length) return <span className="text-muted">Not sent</span>;
  return (
    <span className="inline-flex flex-wrap gap-x-2">
      {!!trace.skipped?.length && (
        <span className="text-muted">{trace.skipped.length} skipped</span>
      )}
      {steps.map((step, index) => (
        <span key={index} className={step.failed ? "text-failed" : ""}>
          <span className={step.failed ? "line-through" : ""}>{step.provider}</span>
          {step.tries > 1 && ` ${step.tries} times`}
          {step.failed && <span className="sr-only"> failed</span>}
        </span>
      ))}
    </span>
  );
}

const REASONS: Record<string, string> = {
  timeout: "no answer in time",
  connection: "no connection",
  server: "server error",
  rate_limited: "rate limited",
  bad_request: "refused the request",
  misconfigured: "refused our key",
};

/** Why an attempt failed, in words. */
function reason(attempt: Attempt): string {
  const words = REASONS[attempt.failure ?? ""] ?? attempt.failure;
  return attempt.status ? `${attempt.status}, ${words}` : `${words}`;
}

/** Every attempt as a bar on one time axis, so that waiting and falling back can be seen. */
export function Timeline({ trace }: { trace: Trace }) {
  const attempts = trace.attempts ?? [];
  const total = Math.max(trace.total_ms, 1);
  if (trace.cache === "hit") {
    return (
      <p>
        Answered from the cache after {ms(trace.total_ms)}, which saved{" "}
        {inr(trace.saved_micro_inr ?? 0)}. The question has a similarity of{" "}
        {trace.cache_similarity?.toFixed(2)} to{" "}
        <Link to={`/traces/${trace.cache_trace_id}`} className="underline">
          the one that was answered first
        </Link>
        .
      </p>
    );
  }
  if (!attempts.length) {
    return (
      <p className="text-muted">
        The gateway answered this itself after {ms(trace.total_ms)}. No provider was called.
      </p>
    );
  }
  const last = attempts.at(-1)!;
  const streamed = trace.stream && !last.failure ? last.started_ms + last.duration_ms : null;
  return (
    <div>
      {!!trace.skipped?.length && (
        <p className="mb-3 text-muted">
          Skipped because of an open circuit breaker: {trace.skipped.join(", ")}
        </p>
      )}
      <ol className="space-y-3">
        {attempts.map((attempt, index) => (
          <Bar
            key={index}
            name={attempt.model}
            detail={attempt.failure ? reason(attempt) : inr(attempt.cost_micro_inr ?? 0)}
            failed={!!attempt.failure}
            start={attempt.started_ms}
            length={attempt.duration_ms}
            total={total}
          />
        ))}
        {streamed !== null && (
          <Bar
            name="Stream to the caller"
            detail=""
            start={streamed}
            length={total - streamed}
            total={total}
            light
          />
        )}
      </ol>
      <div className="mt-2 flex justify-between border-t border-line pt-1 text-sm text-muted sm:ml-56">
        <span>0 ms</span>
        <span>{ms(total)}</span>
      </div>
    </div>
  );
}

/** One row of the timeline. */
function Bar(props: {
  name: string;
  detail: string;
  start: number;
  length: number;
  total: number;
  failed?: boolean;
  light?: boolean;
}) {
  const look = props.failed
    ? "border border-failed bg-[repeating-linear-gradient(135deg,transparent_0_4px,var(--color-failed)_4px_5px)]"
    : props.light
      ? "bg-coral-wash border border-coral"
      : "bg-coral";
  const left = (props.start / props.total) * 100;
  return (
    <li className="gap-4 sm:flex sm:items-center">
      <div className="flex justify-between gap-3 sm:block sm:w-52 sm:shrink-0">
        <p className={props.failed ? "text-failed line-through" : "font-medium"}>{props.name}</p>
        <p className="text-sm text-muted tabular-nums">
          {ms(props.length)}
          {props.detail && `, ${props.detail}`}
        </p>
      </div>
      <div className="relative mt-1 h-5 flex-1 bg-wash sm:mt-0">
        <div
          className={`absolute inset-y-0 min-w-1 rounded-xs ${look}`}
          style={{ left: `${left}%`, width: `${Math.min((props.length / props.total) * 100, 100 - left)}%` }}
        />
      </div>
    </li>
  );
}

/** What the caller got, in a word. */
export function Outcome({ trace }: { trace: Trace }) {
  const failed = trace.status >= 500 || trace.error_code === "stream_interrupted";
  const words =
    trace.status === 499
      ? "caller left"
      : (trace.error_code ?? "ok").replaceAll("_", " ");
  return (
    <span className={failed ? "text-failed" : trace.status === 200 ? "" : "text-muted"}>
      {trace.status !== 499 && `${trace.status} `}
      {words}
    </span>
  );
}

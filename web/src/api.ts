/** Calls to the control plane. The types are generated from its OpenAPI description. */

import type { components } from "./schema";

type Schemas = components["schemas"];
export type User = Schemas["User"];
export type Team = Schemas["TeamView"];
export type TeamInput = Schemas["TeamInput"];
export type NewKey = Schemas["NewKey"];
export type Trace = Schemas["TraceView"];
export type Attempt = Schemas["TraceAttempt"];
export type Overview = Schemas["Overview"];
export type Point = Schemas["Point"];
export type Breaker = Schemas["BreakerView"];
export type PlaygroundKey = Schemas["PlaygroundKey"];
export type Prompt = Schemas["PromptView"];
export type PromptVersion = Schemas["VersionView"];
export type PromptMessage = Schemas["PromptMessage"];
export type Dataset = Schemas["DatasetView"];
export type DatasetInput = Schemas["DatasetInput"];
export type EvalRun = Schemas["RunView"];
export type EvalReport = Schemas["RunReport"];
export type RunInput = Schemas["RunInput"];

/** An answer that is not a success, with the field it is about if there is one. */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly code: string | null = null,
    readonly field: string | null = null,
  ) {
    super(message);
  }
}

/** Send a request and return the parsed answer. The session cookie goes along by itself. */
export async function api<T>(path: string, method = "GET", body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: body === undefined ? {} : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "The server cannot be reached. Check your connection and try again.");
  }
  if (!response.ok) {
    throw await toError(response);
  }
  return response.status === 204 ? (undefined as T) : response.json();
}

/** Read the error body, which has the same shape in every service. */
export async function toError(response: Response): Promise<ApiError> {
  const body = await response.json().catch(() => null);
  const error = body?.error;
  const message = error?.message ?? `The server answered with status ${response.status}.`;
  return new ApiError(response.status, message, error?.code, error?.param);
}

/** A path with the parameters that have a value. */
export function withParams(path: string, params: Record<string, string | undefined>): string {
  const query = new URLSearchParams();
  for (const [name, value] of Object.entries(params)) {
    if (value) query.set(name, value);
  }
  return query.size ? `${path}?${query}` : path;
}

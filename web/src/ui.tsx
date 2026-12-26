/** Small building blocks that the pages share. */

import { type ComponentProps, type ReactNode, useEffect, useId, useRef } from "react";
import { ApiError } from "./api";

const BOX =
  "w-full rounded-md border border-line bg-white px-2.5 py-1.5 disabled:bg-wash disabled:text-muted";

/** A button. The primary one is for the main action of a page or dialog. */
export function Button({ primary, ...props }: ComponentProps<"button"> & { primary?: boolean }) {
  const look = primary
    ? "bg-coral font-medium enabled:hover:bg-coral-deep"
    : "border border-line bg-white enabled:hover:bg-wash";
  return (
    <button
      type="button"
      {...props}
      className={`rounded-md px-3 py-1.5 whitespace-nowrap disabled:opacity-50 ${look} ${props.className ?? ""}`}
    />
  );
}

/** A label above an input, with a hint or an error below it. */
function Labelled(props: {
  id: string;
  label: string;
  hint?: ReactNode;
  error?: string | null;
  children: ReactNode;
}) {
  return (
    <div>
      <label htmlFor={props.id} className="mb-1 block font-medium">
        {props.label}
      </label>
      {props.children}
      {props.error ? (
        <p id={`${props.id}-note`} className="mt-1 text-sm text-failed">
          {props.error}
        </p>
      ) : (
        props.hint && (
          <p id={`${props.id}-note`} className="mt-1 text-sm text-muted">
            {props.hint}
          </p>
        )
      )}
    </div>
  );
}

type FieldProps = { label: string; hint?: ReactNode; error?: string | null };

/** A text input with its label. */
export function Field({ label, hint, error, ...props }: ComponentProps<"input"> & FieldProps) {
  const id = useId();
  return (
    <Labelled id={id} label={label} hint={hint} error={error}>
      <input id={id} aria-describedby={`${id}-note`} aria-invalid={!!error} {...props} className={BOX} />
    </Labelled>
  );
}

/** A text input with several lines. */
export function Area({ label, hint, error, ...props }: ComponentProps<"textarea"> & FieldProps) {
  const id = useId();
  return (
    <Labelled id={id} label={label} hint={hint} error={error}>
      <textarea id={id} aria-describedby={`${id}-note`} {...props} className={BOX} />
    </Labelled>
  );
}

/** A choice from a list, with its label. */
export function Select({ label, hint, ...props }: ComponentProps<"select"> & FieldProps) {
  const id = useId();
  return (
    <Labelled id={id} label={label} hint={hint}>
      <select id={id} aria-describedby={`${id}-note`} {...props} className={BOX} />
    </Labelled>
  );
}

/** A switch for one setting, with its label on the right. */
export function Checkbox({ label, ...props }: ComponentProps<"input"> & { label: string }) {
  return (
    <label className="flex items-center gap-2">
      <input type="checkbox" className="size-4 accent-ink" {...props} />
      {label}
    </label>
  );
}

/** A title with the controls of the page next to it. */
export function PageHeader({ title, children }: { title: ReactNode; children?: ReactNode }) {
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <h1>{title}</h1>
      {children}
    </header>
  );
}

const RANGES = {
  "1h": "1 hour",
  "24h": "24 hours",
  "7d": "7 days",
  today: "Today",
  yesterday: "Yesterday",
};

/** The choice of a period, for pages with numbers. */
export function Period(props: { range: string; onChange: (range: string) => void }) {
  return (
    <div role="group" aria-label="Period" className="flex rounded-md border border-line p-0.5">
      {Object.entries(RANGES).map(([value, name]) => (
        <button
          key={value}
          type="button"
          aria-pressed={props.range === value}
          onClick={() => props.onChange(value)}
          className={`rounded-sm px-2.5 py-1 ${props.range === value ? "bg-coral-wash font-medium" : "hover:bg-wash"}`}
        >
          {name}
        </button>
      ))}
    </div>
  );
}

/** What stands in for a page that is still loading or could not be loaded. */
export function Pending({ error, retry }: { error: Error | null; retry: () => void }) {
  if (!error) {
    return (
      <p role="status" className="py-10 text-muted">
        Loading
      </p>
    );
  }
  return (
    <div role="alert" className="py-10">
      <p className="mb-3">{error.message}</p>
      {!(error instanceof ApiError && error.status === 404) && (
        <Button onClick={retry}>Try again</Button>
      )}
    </div>
  );
}

/** What a list says when there is nothing in it, and what to do about it. */
export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-8 text-muted">{children}</p>;
}

/** A native dialog, which handles focus and the Escape key by itself. */
export function Dialog(props: {
  title: string;
  wide?: boolean;
  onClose: () => void;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const title = useId();
  useEffect(() => ref.current?.showModal(), []);
  return (
    <dialog
      ref={ref}
      onClose={props.onClose}
      aria-labelledby={title}
      className={`m-auto w-full rounded-lg border border-line p-6 text-ink ${props.wide ? "max-w-2xl" : "max-w-md"}`}
    >
      <h2 id={title} className="mb-4 text-lg">
        {props.title}
      </h2>
      {props.children}
    </dialog>
  );
}

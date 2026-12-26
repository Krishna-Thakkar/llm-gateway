/** Turns numbers and times into text. */

const whole = new Intl.NumberFormat("en-IN");
const rupees = new Intl.NumberFormat("en-IN", {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
});
const time = new Intl.DateTimeFormat("en-IN", { timeStyle: "medium", hour12: false });
const dateTime = new Intl.DateTimeFormat("en-IN", {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hour12: false,
});
const date = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium" });

const NOTHING = "–";

/** A count with separators. */
export function count(value: number): string {
  return whole.format(value);
}

/** Micro-rupees as rupees. One request costs a tiny part of a rupee, so it gets more digits. */
export function inr(micro: number): string {
  if (micro === 0) return "₹0";
  const value = micro / 1_000_000;
  return value < 1 ? `₹${value.toFixed(4)}` : `₹${rupees.format(value)}`;
}

/** An exact amount that the API sent as text. */
export function inrText(amount: string): string {
  return inr(Number(amount) * 1_000_000);
}

/** A duration, or a dash if there is none. */
export function ms(value: number | null | undefined): string {
  if (value === null || value === undefined) return NOTHING;
  if (value >= 1000) return `${(value / 1000).toFixed(2)} s`;
  return `${value < 10 ? value.toFixed(1) : Math.round(value)} ms`;
}

/** A share of a total. Without a total there is nothing to say. */
export function percent(part: number, total: number): string {
  if (!total) return NOTHING;
  const share = (part / total) * 100;
  return `${share > 0 && share < 10 ? share.toFixed(1) : Math.round(share)}%`;
}

/** The time of day if it is today, and the date too if it is not. */
export function moment(iso: string): string {
  const value = new Date(iso);
  const today = value.toDateString() === new Date().toDateString();
  return (today ? time : dateTime).format(value);
}

/** Date and time. */
export function fullMoment(iso: string): string {
  return dateTime.format(new Date(iso));
}

/** Only the date. */
export function day(iso: string): string {
  return date.format(new Date(iso));
}

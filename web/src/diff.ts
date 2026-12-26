/** Finds the words that differ between two texts. */

// Above this the page would stand still, so very long texts are shown one after the other.
const MOST_COMPARISONS = 4_000_000;

export type Change = { kind: "same" | "added" | "removed"; text: string };

/** Compare word by word. Spaces and line breaks belong to the word before them. */
export function diffWords(before: string, after: string): Change[] {
  const old = before.match(/\S+\s*|\s+/g) ?? [];
  const now = after.match(/\S+\s*|\s+/g) ?? [];
  if (old.length * now.length > MOST_COMPARISONS) {
    return [
      { kind: "removed", text: before },
      { kind: "added", text: after },
    ];
  }
  const equal = (i: number, j: number) => old[i]?.trim() === now[j]?.trim();
  // How many words the rests of both texts have in common, from old[i] and now[j] on.
  const width = now.length + 1;
  const common = new Uint16Array((old.length + 1) * width);
  const rest = (i: number, j: number) => common[i * width + j] ?? 0;
  for (let i = old.length - 1; i >= 0; i--) {
    for (let j = now.length - 1; j >= 0; j--) {
      common[i * width + j] = equal(i, j)
        ? rest(i + 1, j + 1) + 1
        : Math.max(rest(i + 1, j), rest(i, j + 1));
    }
  }
  const changes: Change[] = [];
  const add = (kind: Change["kind"], text = "") => {
    const last = changes.at(-1);
    if (last?.kind === kind) last.text += text;
    else changes.push({ kind, text });
  };
  let i = 0;
  let j = 0;
  while (i < old.length || j < now.length) {
    if (i < old.length && j < now.length && equal(i, j)) {
      add("same", now[j]);
      i++;
      j++;
    } else if (i < old.length && (j === now.length || rest(i + 1, j) >= rest(i, j + 1))) {
      add("removed", old[i++]);
    } else {
      add("added", now[j++]);
    }
  }
  return changes;
}

// Turns a unified diff (repo -> live) into rows for a side-by-side view.

export interface Cell {
  line: number;
  text: string;
  kind: "context" | "removed" | "added";
}

export interface Row {
  left: Cell | null;
  right: Cell | null;
}

export interface Hunk {
  header: string;
  /** First line of the hunk on the repo (left) side, from the @@ header. */
  leftStart: number;
  rows: Row[];
}

const HUNK = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/;

export function parseUnifiedDiff(text: string): Hunk[] {
  const hunks: Hunk[] = [];
  let hunk: Hunk | null = null;
  let left = 0;
  let right = 0;
  let removed: Cell[] = [];
  let added: Cell[] = [];

  const flush = () => {
    if (!hunk) return;
    const n = Math.max(removed.length, added.length);
    for (let i = 0; i < n; i++) hunk.rows.push({ left: removed[i] ?? null, right: added[i] ?? null });
    removed = [];
    added = [];
  };

  for (const raw of text.split("\n")) {
    const header = HUNK.exec(raw);
    if (header) {
      flush();
      hunk = { header: raw, leftStart: Number(header[1]), rows: [] };
      hunks.push(hunk);
      left = Number(header[1]);
      right = Number(header[2]);
      continue;
    }
    if (!hunk || raw.startsWith("\\")) continue; // file headers, "\ No newline at end of file"
    const body = raw.slice(1);
    if (raw.startsWith("-")) {
      removed.push({ line: left++, text: body, kind: "removed" });
    } else if (raw.startsWith("+")) {
      added.push({ line: right++, text: body, kind: "added" });
    } else if (raw.startsWith(" ")) {
      flush();
      hunk.rows.push({
        left: { line: left++, text: body, kind: "context" },
        right: { line: right++, text: body, kind: "context" },
      });
    }
  }
  flush();
  return hunks;
}

/** Lines the diff skips between the previous hunk (or the file start) and this one. */
export function unchangedBefore(hunks: Hunk[], index: number): number {
  const hunk = hunks[index];
  if (!hunk) return 0;
  const lefts = (h: Hunk) => h.rows.flatMap((r) => (r.left ? [r.left.line] : []));
  const own = lefts(hunk);
  const start = own.length ? Math.min(...own) : hunk.leftStart + 1;
  const prev = index === 0 ? [] : lefts(hunks[index - 1] as Hunk);
  const prevEnd = prev.length ? Math.max(...prev) : index === 0 ? 0 : (hunks[index - 1] as Hunk).leftStart;
  return Math.max(0, start - prevEnd - 1);
}

export interface WordDiff {
  pre: string;
  removed: string;
  added: string;
  post: string;
}

const isWord = (c: string | undefined) => c !== undefined && /\w/.test(c);

/** The part of two lines that differs, widened to whole words. Used for the inline highlight. */
export function wordDiff(a: string, b: string): WordDiff {
  let p = 0;
  while (p < a.length && p < b.length && a[p] === b[p]) p++;
  while (p > 0 && isWord(a[p - 1]) && (isWord(a[p]) || isWord(b[p]))) p--;
  let s = 0;
  while (s < a.length - p && s < b.length - p && a[a.length - 1 - s] === b[b.length - 1 - s]) s++;
  while (s > 0 && isWord(a[a.length - s]) && (isWord(a[a.length - s - 1]) || isWord(b[b.length - s - 1]))) s--;
  return { pre: a.slice(0, p), removed: a.slice(p, a.length - s), added: b.slice(p, b.length - s), post: a.slice(a.length - s) };
}

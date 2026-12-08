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
      hunk = { header: raw, rows: [] };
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

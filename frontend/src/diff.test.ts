import { expect, test } from "vitest";
import { parseUnifiedDiff, unchangedBefore, wordDiff } from "./diff";

const DIFF = [
  "--- repo/script",
  "+++ live/script",
  "@@ -1,4 +1,5 @@",
  " #!/bin/zsh",
  "-old line",
  "-second old",
  "+new line",
  "+another",
  "+extra",
  " tail",
  "",
].join("\n");

test("pairs removed and added lines side by side with line numbers", () => {
  const [hunk] = parseUnifiedDiff(DIFF);
  expect(hunk?.rows).toHaveLength(5);
  expect(hunk?.rows[0]).toMatchObject({ left: { line: 1, kind: "context" }, right: { line: 1, kind: "context" } });
  expect(hunk?.rows[1]).toMatchObject({
    left: { line: 2, text: "old line", kind: "removed" },
    right: { line: 2, text: "new line", kind: "added" },
  });
  expect(hunk?.rows[3]).toMatchObject({ left: null, right: { line: 4, text: "extra" } });
  expect(hunk?.rows[4]).toMatchObject({ left: { line: 4, text: "tail" }, right: { line: 5, text: "tail" } });
});

test("handles several hunks and a missing side", () => {
  const hunks = parseUnifiedDiff("--- a\n+++ b\n@@ -1 +0,0 @@\n-gone\n@@ -9,2 +8,2 @@\n x\n-y\n+z\n");
  expect(hunks).toHaveLength(2);
  expect(hunks[0]?.rows).toEqual([{ left: { line: 1, text: "gone", kind: "removed" }, right: null }]);
  expect(hunks[1]?.rows[1]).toMatchObject({ left: { line: 10 }, right: { line: 9 } });
});

test("empty input yields no hunks", () => {
  expect(parseUnifiedDiff("")).toEqual([]);
});

test("word diff isolates the changed value and snaps to whole words", () => {
  expect(wordDiff("  Defer: false", "  Defer: true")).toEqual({ pre: "  Defer: ", removed: "false", added: "true", post: "" });
  expect(wordDiff("mode: enable", "mode: disable")).toMatchObject({ removed: "enable", added: "disable" });
  expect(wordDiff("group: All Macs", "group: All Macs (excl. Lab)")).toMatchObject({ removed: "", added: " (excl. Lab)" });
});

test("counts the unchanged lines between hunks", () => {
  const hunks = parseUnifiedDiff("@@ -3,1 +3,1 @@\n-a\n+b\n@@ -30,2 +30,2 @@\n x\n-y\n+z\n");
  expect(unchangedBefore(hunks, 0)).toBe(2);
  expect(unchangedBefore(hunks, 1)).toBe(26);
});

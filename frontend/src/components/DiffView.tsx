import { Fragment } from "react";
import { parseUnifiedDiff, unchangedBefore, wordDiff, type Cell } from "../diff";
import { Icon } from "./Icon";

/** Side-by-side expected (repo, left) vs actual (live, right) view of a unified diff. */
export default function DiffView({ diff, expected = "Expected · repo", actual = "Actual · tenant" }: { diff: string; expected?: string; actual?: string }) {
  const hunks = parseUnifiedDiff(diff);
  if (hunks.length === 0) return <p className="sc-muted">No line changes to show.</p>;
  return (
    <div className="sc-card sc-card--flush">
      <div className="sc-diffhead">
        <div><Icon name="baseline" /><span>{expected}</span></div>
        <div><Icon name="scan" /><span>{actual}</span></div>
      </div>
      <div className="sc-tablewrap">
        <table className="sc-diff" aria-label="Expected versus actual">
          <colgroup><col className="ln" /><col /><col className="ln" /><col /></colgroup>
          <tbody>
            {hunks.map((hunk, h) => {
              const skipped = unchangedBefore(hunks, h);
              return (
                <Fragment key={h}>
                  {skipped > 0 && (
                    <tr className="fold" title={hunk.header}><td colSpan={4}>{skipped} unchanged line{skipped === 1 ? "" : "s"}</td></tr>
                  )}
                  {hunk.rows.map((row, r) => {
                    const { left, right } = row;
                    const cls = left && right && left.kind !== "context" ? "chg" : left?.kind === "removed" ? "rem" : right?.kind === "added" ? "add" : "ctx";
                    const words = cls === "chg" && left && right ? wordDiff(left.text, right.text) : null;
                    const partial = words && (words.pre !== "" || words.post !== "");
                    return (
                      <tr key={r} className={cls}>
                        <Side cell={left} side="l" words={partial ? words : null} />
                        <Side cell={right} side="r" words={partial ? words : null} />
                      </tr>
                    );
                  })}
                </Fragment>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Side({ cell, side, words }: { cell: Cell | null; side: "l" | "r"; words: ReturnType<typeof wordDiff> | null }) {
  const sep = side === "r" ? " sep" : "";
  if (!cell) {
    return (
      <>
        <td className={`ln ${side} empty${sep}`} />
        <td className={`${side} empty`} />
      </>
    );
  }
  const mark = cell.kind === "removed" ? "−" : cell.kind === "added" ? "+" : " ";
  const label = cell.kind === "context" ? undefined : cell.kind;
  const mid = words ? (side === "l" ? words.removed : words.added) : null;
  return (
    <>
      <td className={`ln ${side}${sep}`}>{cell.line}</td>
      <td className={side}>
        <span className="mk" aria-label={label}>{mark}</span>
        {words && mid !== null ? (
          <>{words.pre}{mid && <span className="wd">{mid}</span>}{words.post}</>
        ) : (
          cell.text
        )}
      </td>
    </>
  );
}

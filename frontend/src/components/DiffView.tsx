import { parseUnifiedDiff } from "../diff";

/** Side-by-side repo (left) vs live (right) view of a unified diff. */
export default function DiffView({ diff }: { diff: string }) {
  const hunks = parseUnifiedDiff(diff);
  if (hunks.length === 0) return <p className="muted">No line changes to show.</p>;
  return (
    <div className="sbs" role="table" aria-label="Repo versus live">
      <div className="sbs-head" role="row">
        <span role="columnheader">Repo (desired)</span>
        <span role="columnheader">Live tenant (actual)</span>
      </div>
      {hunks.map((hunk, h) => (
        <div key={h} className="hunk">
          <div className="hunk-header">{hunk.header}</div>
          {hunk.rows.map((row, r) => (
            <div key={r} className="sbs-row" role="row">
              <Side cell={row.left} />
              <Side cell={row.right} />
            </div>
          ))}
        </div>
      ))}
    </div>
  );
}

function Side({ cell }: { cell: ReturnType<typeof parseUnifiedDiff>[number]["rows"][number]["left"] }) {
  if (!cell) return <div className="cell empty-cell" role="cell" />;
  return (
    <div className={`cell ${cell.kind}`} role="cell">
      <span className="ln">{cell.line}</span>
      <code>{cell.text || " "}</code>
    </div>
  );
}

"use client";

import * as React from "react";
import { diffLines } from "diff";
import { Columns2, Rows3 } from "lucide-react";

import { cn } from "@/lib/utils";

type Row =
  | { type: "context"; oldNo: number; newNo: number; text: string }
  | { type: "add"; newNo: number; text: string }
  | { type: "remove"; oldNo: number; text: string };

/**
 * A GitHub-style diff of two source strings, computed client-side with jsdiff.
 * Supports an inline (unified) view and a split (side-by-side) view, with line
 * numbers and red/green gutters — the way diffs are shown on GitHub.
 */
export function CodeDiffViewer({
  oldCode,
  newCode,
  className,
}: {
  oldCode: string;
  newCode: string;
  className?: string;
}) {
  const [mode, setMode] = React.useState<"split" | "inline">("split");
  const rows = React.useMemo(() => buildRows(oldCode, newCode), [oldCode, newCode]);

  if (!oldCode && !newCode) {
    return (
      <p className="rounded-lg border border-border bg-muted/30 px-4 py-6 text-center text-sm text-muted-foreground">
        No source code was captured for this change.
      </p>
    );
  }

  const unchanged = rows.every((r) => r.type === "context");

  return (
    <div className={cn("space-y-2", className)}>
      <div className="flex items-center justify-end gap-1">
        <ToggleButton
          active={mode === "split"}
          onClick={() => setMode("split")}
          icon={<Columns2 className="h-3.5 w-3.5" />}
          label="Split"
        />
        <ToggleButton
          active={mode === "inline"}
          onClick={() => setMode("inline")}
          icon={<Rows3 className="h-3.5 w-3.5" />}
          label="Inline"
        />
      </div>

      {unchanged ? (
        <p className="rounded-lg border border-border bg-muted/30 px-4 py-6 text-center text-sm text-muted-foreground">
          The source is identical on both sides.
        </p>
      ) : mode === "inline" ? (
        <InlineView rows={rows} />
      ) : (
        <SplitView rows={rows} />
      )}
    </div>
  );
}

function ToggleButton({
  active,
  onClick,
  icon,
  label,
}: {
  active: boolean;
  onClick: () => void;
  icon: React.ReactNode;
  label: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className={cn(
        "inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium transition",
        active
          ? "border-primary/40 bg-primary/10 text-primary"
          : "border-border text-muted-foreground hover:bg-muted",
      )}
    >
      {icon}
      {label}
    </button>
  );
}

function InlineView({ rows }: { rows: Row[] }) {
  return (
    <div className="overflow-x-auto rounded-lg border border-border bg-muted/10 font-mono text-xs leading-relaxed">
      {rows.map((row, i) => (
        <div
          key={i}
          className={cn(
            "flex whitespace-pre",
            row.type === "add" && "bg-success/10",
            row.type === "remove" && "bg-destructive/10",
          )}
        >
          <span className="w-10 shrink-0 select-none px-1 text-right text-muted-foreground/60">
            {row.type === "add" ? "" : row.oldNo}
          </span>
          <span className="w-10 shrink-0 select-none px-1 text-right text-muted-foreground/60">
            {row.type === "remove" ? "" : row.newNo}
          </span>
          <span
            className={cn(
              "w-4 shrink-0 select-none text-center",
              row.type === "add" && "text-success",
              row.type === "remove" && "text-destructive",
            )}
          >
            {row.type === "add" ? "+" : row.type === "remove" ? "-" : " "}
          </span>
          <span
            className={cn(
              "px-2",
              row.type === "add" && "text-success",
              row.type === "remove" && "text-destructive",
            )}
          >
            {row.text || " "}
          </span>
        </div>
      ))}
    </div>
  );
}

function SplitView({ rows }: { rows: Row[] }) {
  const { left, right } = toSideBySide(rows);
  return (
    <div className="rounded-lg border border-border bg-muted/10 font-mono text-xs leading-relaxed">
      {/* min-w-0 on each grid column lets it shrink to 50% and clip its own
          overflow, so long un-wrapped lines scroll within the column instead
          of bleeding across the divider onto the other side. */}
      <div className="grid grid-cols-2 divide-x divide-border">
        <Side cells={left} side="old" />
        <Side cells={right} side="new" />
      </div>
    </div>
  );
}

type Cell =
  | { kind: "context"; no: number; text: string }
  | { kind: "add"; no: number; text: string }
  | { kind: "remove"; no: number; text: string }
  | { kind: "empty" };

function Side({ cells, side }: { cells: Cell[]; side: "old" | "new" }) {
  return (
    <div className="min-w-0 overflow-x-auto">
      {cells.map((cell, i) => (
        <div
          key={i}
          className={cn(
            "flex whitespace-pre",
            cell.kind === "add" && "bg-success/10",
            cell.kind === "remove" && "bg-destructive/10",
            cell.kind === "empty" && "bg-muted/30",
          )}
        >
          <span className="w-10 shrink-0 select-none px-1 text-right text-muted-foreground/60">
            {cell.kind === "empty" ? "" : cell.no}
          </span>
          <span
            className={cn(
              "w-4 shrink-0 select-none text-center",
              cell.kind === "add" && "text-success",
              cell.kind === "remove" && "text-destructive",
            )}
          >
            {cell.kind === "add" ? "+" : cell.kind === "remove" ? "-" : " "}
          </span>
          <span
            className={cn(
              "px-2",
              cell.kind === "add" && "text-success",
              cell.kind === "remove" && "text-destructive",
            )}
          >
            {cell.kind === "empty" ? " " : cell.text || " "}
          </span>
        </div>
      ))}
    </div>
  );
}

// --- diff computation ------------------------------------------------------

function buildRows(oldCode: string, newCode: string): Row[] {
  const parts = diffLines(oldCode ?? "", newCode ?? "");
  const rows: Row[] = [];
  let oldNo = 1;
  let newNo = 1;

  for (const part of parts) {
    const lines = part.value.split("\n");
    // diffLines keeps a trailing newline that yields an empty final element.
    if (lines.length && lines[lines.length - 1] === "") lines.pop();

    for (const text of lines) {
      if (part.added) {
        rows.push({ type: "add", newNo: newNo++, text });
      } else if (part.removed) {
        rows.push({ type: "remove", oldNo: oldNo++, text });
      } else {
        rows.push({ type: "context", oldNo: oldNo++, newNo: newNo++, text });
      }
    }
  }
  return rows;
}

/**
 * Convert the linear row list into aligned left/right columns. A run of removes
 * is paired against the following run of adds so a modified line sits on the
 * same row on both sides, GitHub-style.
 */
function toSideBySide(rows: Row[]): { left: Cell[]; right: Cell[] } {
  const left: Cell[] = [];
  const right: Cell[] = [];
  let i = 0;

  while (i < rows.length) {
    const row = rows[i];
    if (row.type === "context") {
      left.push({ kind: "context", no: row.oldNo, text: row.text });
      right.push({ kind: "context", no: row.newNo, text: row.text });
      i++;
      continue;
    }

    // Gather a contiguous block of removes then adds.
    const removes: Row[] = [];
    const adds: Row[] = [];
    while (i < rows.length && rows[i].type === "remove") removes.push(rows[i++]);
    while (i < rows.length && rows[i].type === "add") adds.push(rows[i++]);

    const max = Math.max(removes.length, adds.length);
    for (let j = 0; j < max; j++) {
      const r = removes[j] as Extract<Row, { type: "remove" }> | undefined;
      const a = adds[j] as Extract<Row, { type: "add" }> | undefined;
      left.push(
        r ? { kind: "remove", no: r.oldNo, text: r.text } : { kind: "empty" },
      );
      right.push(
        a ? { kind: "add", no: a.newNo, text: a.text } : { kind: "empty" },
      );
    }
  }

  return { left, right };
}

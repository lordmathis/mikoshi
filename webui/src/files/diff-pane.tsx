import { Loader2 } from "lucide-react";

interface DiffPaneProps {
  diff: string | null;
  isLoading: boolean;
}

function diffLineClass(line: string): string {
  if (line.startsWith("+")) return "text-cp-green";
  if (line.startsWith("-")) return "text-cp-red";
  if (line.startsWith("@@") || line.startsWith("diff --git")) return "text-cp-cyan";
  return "text-foreground/70";
}

export function DiffPane({ diff, isLoading }: DiffPaneProps) {
  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-4">
        <Loader2 className="h-4 w-4 text-primary animate-spin" />
      </div>
    );
  }

  const lines = diff ? diff.replace(/\n$/, "").split("\n") : [];

  if (lines.length === 0 || (lines.length === 1 && !lines[0])) {
    return (
      <div className="py-4 text-center text-xs text-foreground/70">
        No tracked changes
      </div>
    );
  }

  return (
    <div className="max-h-72 overflow-auto rounded-md border border-cp-border bg-cp-surface2 p-2">
      <pre className="font-mono text-[11px] leading-relaxed whitespace-pre">
        {lines.map((line, i) => (
          <div key={i} className={diffLineClass(line)}>
            {line || " "}
          </div>
        ))}
      </pre>
    </div>
  );
}

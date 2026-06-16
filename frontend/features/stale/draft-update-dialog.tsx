"use client";

import * as React from "react";
import { Loader2, Sparkles } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { DiffViewer } from "@/components/shared/diff-viewer";
import { CodeDiffViewer } from "@/components/shared/code-diff-viewer";
import { Markdown } from "@/components/shared/markdown";
import { useDraftUpdate, useResolveFlag } from "@/hooks/use-docengine";
import { ApiError } from "@/lib/api";
import type { DraftUpdateResponse, StalenessFlag } from "@/types";

/**
 * Drafts an updated documentation version for a stale flag and shows the
 * unified diff against the current docs, plus a rendered preview.
 */
export function DraftUpdateDialog({
  flag,
  open,
  onOpenChange,
}: {
  flag: StalenessFlag | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const [draft, setDraft] = React.useState<DraftUpdateResponse | null>(null);
  const draftUpdate = useDraftUpdate();
  const resolveFlag = useResolveFlag();

  // Generate the draft whenever a new flag is opened.
  React.useEffect(() => {
    if (!open || !flag) {
      setDraft(null);
      return;
    }
    let cancelled = false;
    draftUpdate
      .mutateAsync(flag.id)
      .then((res) => !cancelled && setDraft(res))
      .catch((err) => {
        toast.error("Could not draft update", {
          description: err instanceof ApiError ? err.message : "Unexpected error.",
        });
        onOpenChange(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, flag?.id]);

  const onResolve = async () => {
    if (!flag) return;
    try {
      // Apply the AI-drafted doc (if we have one) as we resolve, so the stored
      // documentation is updated and the entity's baseline advances.
      await resolveFlag.mutateAsync({
        flagId: flag.id,
        draftedMarkdown: draft?.drafted_markdown,
      });
      toast.success("Update applied", {
        description: "Docs updated and the flag cleared.",
      });
      onOpenChange(false);
    } catch {
      toast.error("Could not apply update");
    }
  };

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-5xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="h-4 w-4 text-primary" />
            Draft documentation update
          </DialogTitle>
          <DialogDescription className="break-all font-mono text-xs">
            {flag?.qualified_name}
          </DialogDescription>
        </DialogHeader>

        {!draft ? (
          <div className="flex flex-col items-center justify-center py-16 text-sm text-muted-foreground">
            <Loader2 className="mb-3 h-6 w-6 animate-spin text-primary" />
            Drafting an updated version…
          </div>
        ) : (
          <>
            {/* min-w-0 on the grid child (Tabs) stops the non-wrapping diff
                content from expanding the dialog past its max width — the diff
                scrolls inside its own box instead of bleeding off-screen. */}
            <Tabs defaultValue="code" className="w-full min-w-0">
              <TabsList>
                <TabsTrigger value="code">Code changes</TabsTrigger>
                <TabsTrigger value="diff">Doc diff</TabsTrigger>
                <TabsTrigger value="preview">Preview</TabsTrigger>
              </TabsList>
              <TabsContent value="code">
                <div className="max-h-[60vh] min-w-0 overflow-auto">
                  <CodeDiffViewer
                    oldCode={draft.old_source ?? ""}
                    newCode={draft.new_source ?? ""}
                  />
                </div>
              </TabsContent>
              <TabsContent value="diff">
                <div className="max-h-[60vh] min-w-0 overflow-auto">
                  <DiffViewer diff={draft.unified_diff} />
                </div>
              </TabsContent>
              <TabsContent value="preview">
                <div className="max-h-[60vh] min-w-0 overflow-auto rounded-lg border border-border p-4">
                  <Markdown content={draft.drafted_markdown} />
                </div>
              </TabsContent>
            </Tabs>

            <div className="flex items-center justify-between">
              <span className="text-xs text-muted-foreground">
                Drafted by {draft.generator === "ai" ? "AI" : "fallback"}
              </span>
              <div className="flex gap-2">
                <Button variant="ghost" onClick={() => onOpenChange(false)}>
                  Close
                </Button>
                <Button onClick={onResolve} disabled={resolveFlag.isPending}>
                  {resolveFlag.isPending && (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  )}
                  Accept & apply
                </Button>
              </div>
            </div>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}

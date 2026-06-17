"use client";

import * as React from "react";
import { Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { useDeleteRepository } from "@/hooks/use-docengine";
import { ApiError } from "@/lib/api";

/**
 * Confirmation dialog for permanently deleting a repository. Deleting removes
 * the git clone, generated docs, staleness flags, the vector index used for AI
 * chat, and all database rows — the user must re-add the repo afterwards.
 */
export function DeleteRepoDialog({
  repositoryId,
  repositoryName,
  trigger,
  onDeleted,
}: {
  repositoryId: number;
  repositoryName: string;
  trigger?: React.ReactNode;
  onDeleted?: () => void;
}) {
  const [open, setOpen] = React.useState(false);
  const remove = useDeleteRepository();

  const confirm = async () => {
    try {
      await remove.mutateAsync(repositoryId);
      toast.success("Repository deleted", {
        description: "Its clone, docs, flags, and chat index were all removed.",
      });
      setOpen(false);
      onDeleted?.();
    } catch (err) {
      const message =
        err instanceof ApiError ? err.message : "Could not delete the repository.";
      toast.error("Deletion failed", { description: message });
    }
  };

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        {trigger ?? (
          <Button variant="destructive">
            <Trash2 className="h-4 w-4" />
            Delete
          </Button>
        )}
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Delete this repository?</DialogTitle>
          <DialogDescription>
            This permanently removes{" "}
            <span className="font-medium text-foreground">{repositoryName}</span>{" "}
            — the cloned source, all generated documentation, staleness flags,
            and the AI chat index. This cannot be undone; you&apos;ll need to add
            the repository again to restore it.
          </DialogDescription>
        </DialogHeader>
        <div className="flex justify-end gap-2">
          <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
            Cancel
          </Button>
          <Button
            variant="destructive"
            onClick={confirm}
            disabled={remove.isPending}
          >
            {remove.isPending ? (
              <Loader2 className="h-4 w-4 animate-spin" />
            ) : (
              <Trash2 className="h-4 w-4" />
            )}
            Delete repository
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

import { useState, useEffect, useCallback } from "react";
import { api, type GitStatus, type GitResult, type GitBranch } from "../lib/api.ts";

export function useGit(workspaceId: string | null) {
  const [status, setStatus] = useState<GitStatus | null>(null);
  const [branches, setBranches] = useState<GitBranch[]>([]);
  const [isLoading, setIsLoading] = useState(false);

  const refresh = useCallback(async () => {
    if (!workspaceId) return;
    try {
      const [s, b] = await Promise.all([
        api.gitStatus(workspaceId),
        api.gitBranches(workspaceId),
      ]);
      setStatus(s);
      setBranches(b.branches);
    } catch {
      setStatus(null);
      setBranches([]);
    }
  }, [workspaceId]);

  useEffect(() => {
    if (workspaceId) {
      void refresh();
    } else {
      setStatus(null);
    }
  }, [workspaceId, refresh]);

  const commit = useCallback(
    async (message: string): Promise<GitResult> => {
      if (!workspaceId) return { success: false, output: "No workspace" };
      setIsLoading(true);
      try {
        const result = await api.gitCommit(workspaceId, message);
        await refresh();
        return result;
      } catch (error) {
        console.error("Git commit failed:", error);
        return { success: false, output: error instanceof Error ? error.message : "Commit failed" };
      } finally {
        setIsLoading(false);
      }
    },
    [workspaceId, refresh]
  );

  const pull = useCallback(async (): Promise<GitResult> => {
    if (!workspaceId) return { success: false, output: "No workspace" };
    setIsLoading(true);
    try {
      const result = await api.gitPull(workspaceId);
      await refresh();
      return result;
    } catch (error) {
      console.error("Git pull failed:", error);
      return { success: false, output: error instanceof Error ? error.message : "Pull failed" };
    } finally {
      setIsLoading(false);
    }
  }, [workspaceId, refresh]);

  const push = useCallback(async (): Promise<GitResult> => {
    if (!workspaceId) return { success: false, output: "No workspace" };
    setIsLoading(true);
    try {
      const result = await api.gitPush(workspaceId);
      await refresh();
      return result;
    } catch (error) {
      console.error("Git push failed:", error);
      return { success: false, output: error instanceof Error ? error.message : "Push failed" };
    } finally {
      setIsLoading(false);
    }
  }, [workspaceId, refresh]);

  const checkout = useCallback(
    async (branch: string, create = false): Promise<GitResult> => {
      if (!workspaceId) return { success: false, output: "No workspace" };
      setIsLoading(true);
      try {
        const result = await api.gitCheckout(workspaceId, branch, create);
        await refresh();
        return result;
      } catch (error) {
        console.error("Git checkout failed:", error);
        return { success: false, output: error instanceof Error ? error.message : "Checkout failed" };
      } finally {
        setIsLoading(false);
      }
    },
    [workspaceId, refresh]
  );

  return { status, branches, isLoading, commit, pull, push, checkout, refresh };
}

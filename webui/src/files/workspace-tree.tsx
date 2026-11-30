import { useState, useEffect, useCallback, useRef } from "react";
import { Folder, File, ChevronRight, ChevronDown, Loader2, Pencil, Trash2, Plus, ArrowDownFromLine, ArrowUpFromLine, Check, GitBranch } from "lucide-react";
import { api, type FileNode } from "../lib/api.ts";
import { showError } from "../lib/show-error.ts";
import { EmptyState } from "../shared/empty-state.tsx";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from "../ui/dropdown-menu.tsx";
import { useGit } from "./use-git.ts";

interface WorkspaceTreeProps {
  tree: FileNode | null;
  activeFilePath: string | null;
  onFileClick: (path: string) => void;
  workspaceId?: string | null;
  onRefreshTree: () => Promise<void>;
  onFileDeleted: (path: string) => void;
  onFileRenamed: (oldPath: string, newPath: string) => void;
  hasRepo?: boolean;
}

function TreeNode({
  node,
  level,
  activeFilePath,
  onFileClick,
  onLoadChildren,
  loadingPaths,
  onRefreshTree,
  onFileDeleted,
  onFileRenamed,
  workspaceId,
}: {
  node: FileNode;
  level: number;
  activeFilePath: string | null;
  onFileClick: (path: string) => void;
  onLoadChildren: (path: string) => void;
  loadingPaths: Set<string>;
  onRefreshTree: () => Promise<void>;
  onFileDeleted: (path: string) => void;
  onFileRenamed: (oldPath: string, newPath: string) => void;
  workspaceId?: string | null;
}) {
  const [expanded, setExpanded] = useState(false);
  const [isRenaming, setIsRenaming] = useState(false);
  const [renameValue, setRenameValue] = useState(node.name);
  const [isDragOver, setIsDragOver] = useState(false);
  const renameInputRef = useRef<HTMLInputElement>(null);
  const isDir = node.type === "dir";
  const isActive = activeFilePath === node.path;
  const isLoading = loadingPaths.has(node.path);

  useEffect(() => {
    if (isRenaming && renameInputRef.current) {
      renameInputRef.current.focus();
      renameInputRef.current.select();
    }
  }, [isRenaming]);

  const handleClick = () => {
    if (isRenaming) return;
    if (isDir) {
      if (!expanded && !node.children) {
        onLoadChildren(node.path);
      }
      setExpanded(!expanded);
    } else {
      onFileClick(node.path);
    }
  };

  const handleDelete = async (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!workspaceId) return;
    try {
      await api.deleteWorkspaceFile(workspaceId, node.path);
      onFileDeleted(node.path);
      await onRefreshTree();
    } catch (err) {
      console.error("Failed to delete file:", err);
      showError(`Failed to delete "${node.name}": ${err instanceof Error ? err.message : "unknown error"}`);
    }
  };

  const handleRenameStart = (e: React.MouseEvent) => {
    e.stopPropagation();
    setRenameValue(node.name);
    setIsRenaming(true);
  };

  const handleRenameConfirm = async () => {
    setIsRenaming(false);
    const trimmed = renameValue.trim();
    if (!trimmed || trimmed === node.name) return;
    const newPath = node.path.slice(0, -node.name.length) + trimmed;
    if (!workspaceId) return;
    try {
      const result = await api.renameWorkspaceFile(workspaceId, node.path, newPath);
      onFileRenamed(node.path, result.new_path);
      await onRefreshTree();
    } catch (err) {
      console.error("Failed to rename file:", err);
      showError(`Failed to rename "${node.name}": ${err instanceof Error ? err.message : "unknown error"}`);
    }
  };

  const handleRenameKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      void handleRenameConfirm();
    } else if (e.key === "Escape") {
      setIsRenaming(false);
    }
  };

  const handleDragStart = (e: React.DragEvent) => {
    e.dataTransfer.setData("text/plain", node.path);
    e.dataTransfer.effectAllowed = "move";
  };

  const handleDragOver = (e: React.DragEvent) => {
    if (!isDir) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
  };

  const handleDragEnter = (e: React.DragEvent) => {
    if (!isDir) return;
    e.preventDefault();
    setIsDragOver(true);
  };

  const handleDragLeave = (e: React.DragEvent) => {
    if (!isDir) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const x = e.clientX;
    const y = e.clientY;
    if (x < rect.left || x > rect.right || y < rect.top || y > rect.bottom) {
      setIsDragOver(false);
    }
  };

  const handleDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    setIsDragOver(false);
    if (!isDir || !workspaceId) return;
    const srcPath = e.dataTransfer.getData("text/plain");
    if (!srcPath || srcPath === node.path) return;
    if (node.path !== "" && srcPath.startsWith(node.path + "/")) return;
    const fileName = srcPath.split("/").pop() ?? srcPath;
    const newPath = node.path ? `${node.path}/${fileName}` : fileName;
    if (newPath === srcPath) return;
    try {
      const result = await api.renameWorkspaceFile(workspaceId, srcPath, newPath);
      onFileRenamed(srcPath, result.new_path);
      await onRefreshTree();
    } catch (err) {
      console.error("Failed to move file:", err);
      showError(`Failed to move "${fileName}": ${err instanceof Error ? err.message : "unknown error"}`);
    }
  };

  return (
    <div>
      <div
        className={`group flex items-center gap-2 py-1 px-2 rounded-md cursor-pointer transition-colors ${
          isDragOver
            ? "bg-primary/15 ring-1 ring-primary/40"
            : isActive
              ? "bg-primary/10 text-primary"
              : "hover:bg-accent hover:text-accent-foreground"
        }`}
        style={{ paddingLeft: `${level * 16 + 8}px` }}
        onClick={handleClick}
        draggable={!isDir}
        onDragStart={handleDragStart}
        onDragOver={handleDragOver}
        onDragEnter={handleDragEnter}
        onDragLeave={handleDragLeave}
        onDrop={(e) => void handleDrop(e)}
      >
        {isDir ? (
          <button className="flex items-center justify-center w-4 h-4">
            {isLoading ? (
              <Loader2 className="h-3 w-3 animate-spin" />
            ) : expanded ? (
              <ChevronDown className="h-3 w-3" />
            ) : (
              <ChevronRight className="h-3 w-3" />
            )}
          </button>
        ) : (
          <div className="w-4" />
        )}
        {isDir ? (
          <Folder className="h-4 w-4 text-cp-blue flex-shrink-0" />
        ) : (
          <File className="h-4 w-4 text-foreground/70 flex-shrink-0" />
        )}
        {isRenaming ? (
          <input
            ref={renameInputRef}
            className="text-sm bg-transparent border-b border-primary outline-none flex-1 min-w-0"
            value={renameValue}
            onChange={(e) => setRenameValue(e.target.value)}
            onKeyDown={handleRenameKeyDown}
            onBlur={() => void handleRenameConfirm()}
            onClick={(e) => e.stopPropagation()}
          />
        ) : (
          <span className="text-sm truncate min-w-0 flex-1">{node.name}</span>
        )}
        {!isRenaming && (
          <div className="flex items-center gap-0.5 opacity-0 group-hover:opacity-100 transition-opacity flex-shrink-0">
            <button
              className="p-0.5 rounded hover:bg-accent/80 [&:hover>svg]:text-accent-foreground"
              onClick={handleRenameStart}
              title="Rename"
            >
              <Pencil className="h-3 w-3 text-primary-foreground transition-transform hover:scale-110" />
            </button>
            {!isDir && (
              <button
                className="p-0.5 rounded hover:bg-accent/80 [&:hover>svg]:text-accent-foreground"
                onClick={(e) => void handleDelete(e)}
                title="Delete"
              >
                <Trash2 className="h-3 w-3 text-primary-foreground transition-transform hover:scale-110" />
              </button>
            )}
          </div>
        )}
      </div>
      {isDir && expanded && node.children && (
        <div>
          {node.children.map((child) => (
            <TreeNode
              key={child.path}
              node={child}
              level={level + 1}
              activeFilePath={activeFilePath}
              onFileClick={onFileClick}
              onLoadChildren={onLoadChildren}
              loadingPaths={loadingPaths}
              onRefreshTree={onRefreshTree}
              onFileDeleted={onFileDeleted}
              onFileRenamed={onFileRenamed}
              workspaceId={workspaceId}
            />
          ))}
        </div>
      )}
    </div>
  );
}

export function WorkspaceTree({ tree, activeFilePath, onFileClick, workspaceId, onRefreshTree, onFileDeleted, onFileRenamed, hasRepo = true }: WorkspaceTreeProps) {
  const [loadingPaths, setLoadingPaths] = useState<Set<string>>(new Set());
  const [localTree, setLocalTree] = useState<FileNode | null>(tree);
  const [isCreating, setIsCreating] = useState(false);
  const [newFileName, setNewFileName] = useState("");
  const [isRootDragOver, setIsRootDragOver] = useState(false);
  const [isCommitting, setIsCommitting] = useState(false);
  const [commitMessage, setCommitMessage] = useState("");
  const [flashBtn, setFlashBtn] = useState<string | null>(null);
  const [shakeBtn, setShakeBtn] = useState<string | null>(null);
  const newFileInputRef = useRef<HTMLInputElement>(null);
  const commitInputRef = useRef<HTMLInputElement>(null);
  const git = useGit(workspaceId ?? null);

  useEffect(() => {
    setLocalTree(tree);
  }, [tree]);

  useEffect(() => {
    void git.refresh();
  }, [tree, git.refresh]);

  useEffect(() => {
    if (isCreating && newFileInputRef.current) {
      newFileInputRef.current.focus();
    }
  }, [isCreating]);

  useEffect(() => {
    if (isCommitting && commitInputRef.current) {
      commitInputRef.current.focus();
    }
  }, [isCommitting]);

  useEffect(() => {
    if (!flashBtn) return;
    const t = setTimeout(() => setFlashBtn(null), 300);
    return () => clearTimeout(t);
  }, [flashBtn]);

  useEffect(() => {
    if (!shakeBtn) return;
    const t = setTimeout(() => setShakeBtn(null), 300);
    return () => clearTimeout(t);
  }, [shakeBtn]);

  const loadChildren = useCallback(
    async (path: string) => {
      if (!workspaceId) return;
      setLoadingPaths((prev) => new Set(prev).add(path));
      try {
        const node = await api.getWorkspaceTree(workspaceId, path);
        setLocalTree((prev) => {
          if (!prev) return prev;
          return mergeChildren(prev, path, node.children || []);
        });
      } catch (error) {
        console.error("Failed to load tree children:", error);
      } finally {
        setLoadingPaths((prev) => {
          const next = new Set(prev);
          next.delete(path);
          return next;
        });
      }
    },
    [workspaceId]
  );

  const handleCreateFile = async () => {
    const trimmed = newFileName.trim();
    if (!trimmed || !workspaceId) return;
    setIsCreating(false);
    setNewFileName("");
    try {
      await api.createWorkspaceFile(workspaceId, trimmed);
      await onRefreshTree();
      onFileClick(trimmed);
    } catch (err) {
      console.error("Failed to create file:", err);
      showError(`Failed to create "${trimmed}": ${err instanceof Error ? err.message : "unknown error"}`);
    }
  };

  const handleNewFileKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      void handleCreateFile();
    } else if (e.key === "Escape") {
      setIsCreating(false);
      setNewFileName("");
    }
  };

  const handleGitPull = async () => {
    const result = await git.pull();
    if (result.success) {
      setFlashBtn("pull");
      await onRefreshTree();
    } else {
      setShakeBtn("pull");
    }
  };

  const handleGitPush = async () => {
    const result = await git.push();
    if (result.success) {
      setFlashBtn("push");
    } else {
      setShakeBtn("push");
    }
  };

  const handleGitCheckout = async (branch: string) => {
    const result = await git.checkout(branch);
    if (result.success) {
      setFlashBtn("branch");
      await onRefreshTree();
    } else {
      setShakeBtn("branch");
      showError(`Failed to switch to "${branch}": ${result.output}`);
    }
  };

  const submitCommit = async (msg: string) => {
    const result = await git.commit(msg);
    if (result.success) {
      setFlashBtn("commit");
      await onRefreshTree();
    } else {
      setShakeBtn("commit");
    }
  };

  const handleCommitKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "Enter") {
      const msg = commitMessage.trim();
      if (!msg) return;
      setIsCommitting(false);
      setCommitMessage("");
      void submitCommit(msg);
    } else if (e.key === "Escape") {
      setIsCommitting(false);
      setCommitMessage("");
    }
  };

  const gitStatus = git.status;
  const totalChanges = gitStatus
    ? gitStatus.staged + gitStatus.unstaged + gitStatus.untracked
    : 0;
  const statusDetail: string[] = [];
  if (gitStatus) {
    statusDetail.push(
      totalChanges > 0
        ? `staged ${gitStatus.staged} · unstaged ${gitStatus.unstaged} · untracked ${gitStatus.untracked}`
        : "working tree clean"
    );
    if (gitStatus.ahead === null || gitStatus.behind === null) {
      statusDetail.push("no upstream");
    } else if (gitStatus.ahead > 0 || gitStatus.behind > 0) {
      statusDetail.push(`ahead ${gitStatus.ahead} · behind ${gitStatus.behind}`);
    } else {
      statusDetail.push("in sync");
    }
  }

  const localBranches = git.branches.filter((b) => !b.is_remote);
  const remoteOnlyBranches = git.branches.filter(
    (b) =>
      b.is_remote &&
      !localBranches.some((l) => l.name === b.name.replace(/^[^/]+\//, ""))
  );

  const btnClass = (id: string) =>
    `p-1 rounded hover:bg-accent transition-colors [&:hover>svg]:text-accent-foreground ${flashBtn === id ? "cp-flash-success" : ""} ${shakeBtn === id ? "cp-shake-error" : ""}`;

  const handleRootDrop = async (e: React.DragEvent) => {
    e.preventDefault();
    setIsRootDragOver(false);
    if (!workspaceId) return;
    const srcPath = e.dataTransfer.getData("text/plain");
    if (!srcPath) return;
    const fileName = srcPath.split("/").pop() ?? srcPath;
    if (fileName === srcPath) return;
    try {
      const result = await api.renameWorkspaceFile(workspaceId, srcPath, fileName);
      onFileRenamed(srcPath, result.new_path);
      await onRefreshTree();
    } catch (err) {
      console.error("Failed to move file:", err);
      showError(`Failed to move "${fileName}": ${err instanceof Error ? err.message : "unknown error"}`);
    }
  };

  if (!localTree) {
    return <EmptyState>No files loaded</EmptyState>;
  }

  return (
    <div
      className={`space-y-0.5 rounded-md transition-colors ${isRootDragOver ? "bg-primary/10 ring-1 ring-primary/30" : ""}`}
      onDragOver={(e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; }}
      onDragEnter={() => setIsRootDragOver(true)}
      onDragLeave={(e) => {
        const rect = e.currentTarget.getBoundingClientRect();
        const { clientX: x, clientY: y } = e;
        if (x < rect.left || x > rect.right || y < rect.top || y > rect.bottom) {
          setIsRootDragOver(false);
        }
      }}
      onDrop={(e) => void handleRootDrop(e)}
    >
      <div className="flex items-center px-1 pb-1 gap-0.5 border-b border-border">
        <button
          className="p-1 rounded hover:bg-accent transition-colors [&:hover>svg]:text-accent-foreground"
          onClick={() => setIsCreating(true)}
          title="New file"
        >
          <Plus className="h-3.5 w-3.5 text-foreground" />
        </button>
        {hasRepo && (
          <>
            <button
              className={btnClass("commit")}
              onClick={() => setIsCommitting(true)}
              disabled={git.isLoading}
              title="Commit"
            >
              <Check className="h-3.5 w-3.5 text-foreground" />
            </button>
            <button
              className={btnClass("pull")}
              onClick={() => void handleGitPull()}
              disabled={git.isLoading}
              title={git.status ? `Pull (branch: ${git.status.branch})` : "Pull"}
            >
              {git.isLoading && flashBtn !== "pull" && shakeBtn !== "pull" ? (
                <Loader2 className="h-3.5 w-3.5 text-foreground animate-spin" />
              ) : (
                <ArrowDownFromLine className="h-3.5 w-3.5 text-foreground" />
              )}
            </button>
            <button
              className={btnClass("push")}
              onClick={() => void handleGitPush()}
              disabled={git.isLoading}
              title={git.status ? `Push (branch: ${git.status.branch})` : "Push"}
            >
              {git.isLoading && flashBtn !== "push" && shakeBtn !== "push" ? (
                <Loader2 className="h-3.5 w-3.5 text-foreground animate-spin" />
              ) : (
                <ArrowUpFromLine className="h-3.5 w-3.5 text-foreground" />
              )}
            </button>
          </>
        )}
        {hasRepo && gitStatus && (
          <div
            className="ml-auto flex items-center gap-1 text-xs"
            title={statusDetail.join(" — ")}
          >
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <button
                  className={`flex items-center gap-1 rounded px-1 py-0.5 hover:bg-accent transition-colors [&:hover>svg]:text-accent-foreground ${flashBtn === "branch" ? "cp-flash-success" : ""} ${shakeBtn === "branch" ? "cp-shake-error" : ""}`}
                  disabled={git.isLoading}
                  title="Switch branch"
                >
                  {git.isLoading && flashBtn !== "branch" && shakeBtn !== "branch" ? (
                    <Loader2 className="h-3 w-3 text-foreground animate-spin" />
                  ) : (
                    <GitBranch className="h-3 w-3 text-foreground" />
                  )}
                  <span className="text-foreground">{gitStatus.branch}</span>
                  <ChevronDown className="h-3 w-3 text-foreground/70" />
                </button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {localBranches.map((b) => (
                  <DropdownMenuItem
                    key={b.name}
                    onClick={() => void handleGitCheckout(b.name)}
                  >
                    <Check className={`mr-2 h-3.5 w-3.5 ${b.is_current ? "text-foreground" : "opacity-0"}`} />
                    <span>{b.name}</span>
                  </DropdownMenuItem>
                ))}
                {remoteOnlyBranches.length > 0 && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuLabel>Remote branches</DropdownMenuLabel>
                    {remoteOnlyBranches.map((b) => {
                      const name = b.name.replace(/^[^/]+\//, "");
                      return (
                        <DropdownMenuItem
                          key={b.name}
                          onClick={() => void handleGitCheckout(name)}
                        >
                          <Check className="mr-2 h-3.5 w-3.5 opacity-0" />
                          <span>{name}</span>
                        </DropdownMenuItem>
                      );
                    })}
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
            {gitStatus.ahead !== null && gitStatus.ahead > 0 && (
              <span className="text-primary">↑{gitStatus.ahead}</span>
            )}
            {gitStatus.behind !== null && gitStatus.behind > 0 && (
              <span className="text-cp-cyan">↓{gitStatus.behind}</span>
            )}
            {totalChanges > 0 && (
              <span className="text-foreground">· {totalChanges}</span>
            )}
          </div>
        )}
      </div>
      {isCommitting && (
        <div className="flex items-center gap-2 py-1 px-2 rounded-md bg-accent/50">
          <Check className="h-4 w-4 text-foreground/70 flex-shrink-0" />
          <input
            ref={commitInputRef}
            className="text-sm bg-transparent border-b border-primary outline-none flex-1 min-w-0"
            placeholder="commit message"
            value={commitMessage}
            onChange={(e) => setCommitMessage(e.target.value)}
            onKeyDown={handleCommitKeyDown}
            onBlur={() => {
              if (!commitMessage.trim()) {
                setIsCommitting(false);
              }
            }}
          />
        </div>
      )}
      {isCreating && (
        <div className="flex items-center gap-2 py-1 px-2 rounded-md bg-accent/50">
          <File className="h-4 w-4 text-foreground/70 flex-shrink-0" />
          <input
            ref={newFileInputRef}
            className="text-sm bg-transparent border-b border-primary outline-none flex-1 min-w-0"
            placeholder="filename.txt"
            value={newFileName}
            onChange={(e) => setNewFileName(e.target.value)}
            onKeyDown={handleNewFileKeyDown}
            onBlur={() => {
              if (!newFileName.trim()) {
                setIsCreating(false);
              }
            }}
          />
        </div>
      )}
      {(localTree.children || []).map((child) => (
        <TreeNode
          key={child.path}
          node={child}
          level={0}
          activeFilePath={activeFilePath}
          onFileClick={onFileClick}
          onLoadChildren={(path) => void loadChildren(path)}
          loadingPaths={loadingPaths}
          onRefreshTree={onRefreshTree}
          onFileDeleted={onFileDeleted}
          onFileRenamed={onFileRenamed}
          workspaceId={workspaceId}
        />
      ))}
    </div>
  );
}

function isDescendantPath(targetPath: string, path: string): boolean {
  return targetPath === path || targetPath.startsWith(path + "/");
}

export function mergeChildren(root: FileNode, targetPath: string, children: FileNode[]): FileNode {
  if (root.path === targetPath) {
    return { ...root, children };
  }
  if (root.children) {
    return {
      ...root,
      children: root.children.map((child) =>
        isDescendantPath(targetPath, child.path)
          ? mergeChildren(child, targetPath, children)
          : child
      ),
    };
  }
  return root;
}

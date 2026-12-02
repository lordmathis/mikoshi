import { useState, useEffect, useCallback, useRef } from "react";
import { api, isWorkspaceChange, type ChatWithMessages, type Message, type FileResource, type PendingApproval, type ChatRenamedEvent, ApiError } from "../lib/api.ts";
import { type ChatSettings } from "./chat-settings-dialog.tsx";
import { localCache } from "../lib/local-cache.ts";
import { notifications } from "../lib/notifications.ts";
import { showError } from "../lib/show-error.ts";

function messagesCacheKey(chatId: string): string {
  return `mikoshi-cache:messages:${chatId}`;
}

function chatSettingsFrom(chat: ChatWithMessages): ChatSettings {
  return {
    baseModel: chat.model || "",
    systemPrompt: chat.system_prompt || "",
    enabledTools: chat.tool_servers || [],
    modelParams: chat.model_params || {
      max_iterations: 5,
    },
  };
}

function tryParseWorkspaceChange(
  content: string,
): { paths: string[] } | null {
  try {
    const parsed: unknown = JSON.parse(content);
    if (isWorkspaceChange(parsed)) {
      return { paths: parsed.paths };
    }
  } catch {}
  return null;
}

function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

const TITLE_POLL_INTERVAL_MS = 2000;
const TITLE_POLL_ATTEMPTS = 8;
const UNTITLED_CHAT = "Untitled Chat";

function errorMessage(content: string, sequence: number): Message {
  return {
    id: `error-${Date.now()}`,
    role: "error",
    content,
    sequence,
    created_at: new Date().toISOString(),
  };
}

export function useMessages(
  chatId: string | undefined,
  onWorkspaceChange?: (paths: string[]) => void | Promise<void>,
  onChatRenamed?: (chatId: string, title: string) => void
) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [pendingApprovals, setPendingApprovals] = useState<Record<string, PendingApproval>>({});
  const [isLoading, setIsLoading] = useState(false);
  const [isSending, setIsSending] = useState(false);
  const [chat, setChat] = useState<ChatWithMessages | null>(null);
  const [loadError, setLoadError] = useState<{ message: string; status: number | null } | null>(null);
  const [loadedChatId, setLoadedChatId] = useState<string | undefined>(undefined);
  const streamAbortRef = useRef<AbortController | null>(null);
  const titlePollAbortRef = useRef<AbortController | null>(null);
  const pendingApprovalsRef = useRef<Record<string, PendingApproval>>({});
  pendingApprovalsRef.current = pendingApprovals;
  const chatIdRef = useRef(chatId);
  chatIdRef.current = chatId;
  const chatRef = useRef(chat);
  chatRef.current = chat;
  const lastAssistantRef = useRef<string | null>(null);
  const wasSendingRef = useRef(false);
  const [chatSettings, setChatSettings] = useState<ChatSettings>({
    baseModel: "",
    systemPrompt: "",
    enabledTools: [],
    modelParams: {
      max_iterations: 5,
    },
  });

  const loadDefaultSettings = useCallback(async () => {
    try {
      const defaults = await api.getDefaultChatConfig();
      setChatSettings({
        baseModel: defaults.model || "",
        systemPrompt: defaults.system_prompt || "",
        enabledTools: defaults.tool_servers || [],
        modelParams: defaults.model_params || { max_iterations: 5 },
      });
    } catch (error) {
      console.error("Failed to load default settings:", error);
    }
  }, []);

  const reloadMessages = useCallback(async () => {
    if (!chatId) return;
    try {
      const chatData = await api.getChat(chatId);
      if (chatIdRef.current !== chatId) return;
      setMessages(chatData.messages);
      setChat(chatData);
      setChatSettings(chatSettingsFrom(chatData));
      localCache.set(messagesCacheKey(chatId), chatData);
      setLoadError(null);
    } catch (error) {
      console.error("Failed to reload messages:", error);
      if (chatIdRef.current !== chatId) return;
      setLoadError({
        message: error instanceof Error ? error.message : "Failed to load messages",
        status: error instanceof ApiError ? error.status : null,
      });
    } finally {
      if (chatIdRef.current === chatId) {
        setLoadedChatId(chatId);
      }
    }
    if (chatIdRef.current !== chatId) return;
    try {
      const { approvals } = await api.listApprovals(chatId);
      if (chatIdRef.current !== chatId) return;
      const map: Record<string, PendingApproval> = {};
      for (const a of approvals) {
        if (a.message_id) map[a.message_id] = a;
      }
      setPendingApprovals(map);
    } catch (error) {
      console.error("Failed to load approvals:", error);
      showError(`Failed to load approvals: ${error instanceof Error ? error.message : "unknown error"}`);
    }
  }, [chatId]);

  const beginStream = useCallback(() => {
    streamAbortRef.current?.abort();
    lastAssistantRef.current = null;
    const controller = new AbortController();
    streamAbortRef.current = controller;
    return controller;
  }, []);

  const applyTitle = useCallback(
    (renamedChatId: string, title: string) => {
      setChat((prev) => (prev && prev.id === renamedChatId ? { ...prev, title } : prev));
      onChatRenamed?.(renamedChatId, title);
    },
    [onChatRenamed]
  );

  const pollForTitle = useCallback(
    async (polledChatId: string) => {
      titlePollAbortRef.current?.abort();
      const controller = new AbortController();
      titlePollAbortRef.current = controller;
      for (let attempt = 0; attempt < TITLE_POLL_ATTEMPTS; attempt++) {
        await new Promise((resolve) => setTimeout(resolve, TITLE_POLL_INTERVAL_MS));
        if (controller.signal.aborted || chatIdRef.current !== polledChatId) return;
        try {
          const { title } = await api.getChatTitle(polledChatId);
          if (controller.signal.aborted || chatIdRef.current !== polledChatId) return;
          if (title && title !== UNTITLED_CHAT) {
            applyTitle(polledChatId, title);
            return;
          }
        } catch {
          return;
        }
      }
    },
    [applyTitle]
  );

  const handleEvent = useCallback(
    (event: { type: string; data: unknown }) => {
      if (event.type === "message") {
        const msg = event.data as Message;
        setMessages((prev) => {
          const idx = prev.findIndex((m) => m.id === msg.id);
          if (idx >= 0) {
            const next = [...prev];
            next[idx] = msg;
            return next;
          }
          return [...prev, msg];
        });

        if (msg.role === "assistant" && msg.content) {
          lastAssistantRef.current = msg.content;
        }

        if (msg.role === "tool") {
          const change = tryParseWorkspaceChange(msg.content);
          if (change) {
            void onWorkspaceChange?.(change.paths);
          }
        }
      } else if (event.type === "tool_approval_request") {
        const req = event.data as {
          approval_id: string;
          message_id: string;
          tool_name: string;
          arguments: Record<string, unknown>;
          rule: string | null;
        };
        const approval: PendingApproval = {
          id: req.approval_id,
          message_id: req.message_id,
          tool_name: req.tool_name,
          arguments: req.arguments,
          rule: req.rule,
          created_at: null,
        };
        setPendingApprovals((prev) => ({ ...prev, [req.message_id]: approval }));
        notifications.notifyWhenHidden(
          chatRef.current?.title ?? "Mikoshi",
          `Tool approval needed: ${req.tool_name}`
        );
      } else if (event.type === "chat_renamed") {
        const { chat_id, title } = event.data as ChatRenamedEvent;
        applyTitle(chat_id, title);
      } else if (event.type === "error") {
        const errMsg = (event.data as { message: string }).message;
        console.error('[Messages] error event:', errMsg);
        setMessages((prev) => [...prev, errorMessage(errMsg, prev.length)]);
      }
    },
    [onWorkspaceChange, applyTitle]
  );

  useEffect(() => {
    if (!chatId) {
      setMessages([]);
      setChat(null);
      setPendingApprovals({});
      setLoadError(null);
      setLoadedChatId(undefined);
      void loadDefaultSettings();
      return;
    }
    const abortController = beginStream();
    // Paint the cached chat synchronously; fetchInitial revalidates below.
    const cached = localCache.get<ChatWithMessages>(messagesCacheKey(chatId));
    if (cached) {
      setMessages(cached.messages);
      setChat(cached);
      setChatSettings(chatSettingsFrom(cached));
      setLoadedChatId(chatId);
    }
    const fetchInitial = async () => {
      setIsLoading(!cached);
      await reloadMessages();
      setIsLoading(false);
      try {
        if (chatIdRef.current !== chatId || abortController.signal.aborted) return;
        const { active } = await api.getStreamStatus(chatId);
        if (chatIdRef.current !== chatId || abortController.signal.aborted) return;
        if (!active) return;
        setIsSending(true);
        for await (const event of api.subscribeStream(chatId, abortController.signal)) {
          handleEvent(event);
        }
      } catch (e) {
        if (!isAbortError(e)) console.error("[Messages] stream reconnect error:", e);
      } finally {
        setIsSending(false);
        if (streamAbortRef.current === abortController) {
          streamAbortRef.current = null;
        }
      }
    };
    void fetchInitial();
    return () => {
      abortController.abort();
      titlePollAbortRef.current?.abort();
    };
  }, [chatId, reloadMessages, loadDefaultSettings, handleEvent, beginStream]);

  useEffect(() => {
    if (wasSendingRef.current && !isSending) {
      const finishedChat = chatRef.current;
      // The auto-title runs as a background task after the turn; fetch it
      // when it lands so the header and sidebar update without a reload.
      if (finishedChat && (!finishedChat.title || finishedChat.title === UNTITLED_CHAT)) {
        void pollForTitle(finishedChat.id);
      }
      const content = lastAssistantRef.current;
      if (content) {
        notifications.notifyWhenHidden(finishedChat?.title ?? "Mikoshi", content);
      }
    }
    wasSendingRef.current = isSending;
  }, [isSending, pollForTitle]);

  const send = useCallback(async (text: string, files: FileResource[]) => {
    if (!chatId) return;

    notifications.requestPermission();
    const controller = beginStream();

    const tempId = `temp-${Date.now()}`;
    const optimisticMessage: Message = {
      id: tempId,
      role: "user",
      content: text,
      sequence: messages.length,
      created_at: new Date().toISOString(),
      files: files.map((f) => ({
        id: f.id,
        filename: f.filename,
        content_type: f.content_type,
        source: f.source,
      })),
    };

    setMessages((prev) => [...prev, optimisticMessage]);

    console.debug('[Messages] send() START — streaming message to chat', chatId);
    try {
      setIsSending(true);
      for await (const event of api.streamMessage(chatId, {
        message: text,
        file_ids: files.map((f) => f.id),
      }, controller.signal)) {
        if (chatIdRef.current !== chatId) return;
        handleEvent(event);
      }
      console.debug('[Messages] send() COMPLETE — stream ended normally');
    } catch (error) {
      if (isAbortError(error) || chatIdRef.current !== chatId) return;
      console.error('[Messages] send() ERROR:', error);
      setMessages((prev) => [
        ...prev.filter((m) => m.id !== tempId),
        errorMessage(error instanceof Error ? error.message : "Failed to send message", prev.length),
      ]);
    } finally {
      console.debug('[Messages] send() finally — setting isSending=false');
      setIsSending(false);
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null;
      }
    }
  }, [chatId, messages.length, beginStream, handleEvent]);

  const retry = useCallback(async () => {
    if (!chatId) return;
    const controller = beginStream();
    try {
      setIsSending(true);
      await reloadMessages();
      for await (const event of api.streamRetry(chatId, controller.signal)) {
        if (chatIdRef.current !== chatId) return;
        handleEvent(event);
      }
    } catch (error) {
      if (!isAbortError(error) && chatIdRef.current === chatId) {
        console.error('[Messages] retry() ERROR:', error);
        setMessages((prev) => [
          ...prev,
          errorMessage(error instanceof Error ? error.message : "Failed to retry", prev.length),
        ]);
      }
    } finally {
      setIsSending(false);
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null;
      }
    }
  }, [chatId, beginStream, reloadMessages, handleEvent]);

  const edit = useCallback(async (text: string) => {
    if (!chatId) return;
    const controller = beginStream();
    try {
      setIsSending(true);
      await reloadMessages();
      for await (const event of api.streamEdit(chatId, text, controller.signal)) {
        if (chatIdRef.current !== chatId) return;
        handleEvent(event);
      }
    } catch (error) {
      if (!isAbortError(error) && chatIdRef.current === chatId) {
        console.error('[Messages] edit() ERROR:', error);
        setMessages((prev) => [
          ...prev,
          errorMessage(error instanceof Error ? error.message : "Failed to edit message", prev.length),
        ]);
      }
    } finally {
      setIsSending(false);
      if (streamAbortRef.current === controller) {
        streamAbortRef.current = null;
      }
    }
  }, [chatId, beginStream, reloadMessages, handleEvent]);

  const resolveApproval = useCallback(
    (messageId: string, content: string) => {
      setPendingApprovals((prev) => {
        const next = { ...prev };
        delete next[messageId];
        return next;
      });
      setMessages((prev) =>
        prev.map((m) =>
          m.id === messageId
            ? { ...m, content, status: "completed" }
            : m
        )
      );
    },
    []
  );

  const approveApproval = useCallback(
    async (messageId: string, rule?: string) => {
      const approval = pendingApprovalsRef.current[messageId];
      if (!approval) return;
      try {
        const { result } = await api.approveTool(approval.id, rule);
        resolveApproval(messageId, result);
      } catch (e) {
        console.error("[Messages] approve failed:", e);
        showError(`Failed to approve tool: ${e instanceof Error ? e.message : "unknown error"}`);
      }
    },
    [resolveApproval]
  );

  const denyApproval = useCallback(
    async (messageId: string) => {
      const approval = pendingApprovalsRef.current[messageId];
      if (!approval) return;
      try {
        await api.denyTool(approval.id);
        resolveApproval(
          messageId,
          `Tool '${approval.tool_name}' was denied by the user.`
        );
      } catch (e) {
        console.error("[Messages] deny failed:", e);
        showError(`Failed to deny tool: ${e instanceof Error ? e.message : "unknown error"}`);
      }
    },
    [resolveApproval]
  );

  const isStale = loadedChatId !== chatId;

  return {
    messages: isStale ? [] : messages,
    isLoading: isLoading || isStale,
    isSending,
    loadError: isStale ? null : loadError?.message ?? null,
    loadErrorStatus: isStale ? null : loadError?.status ?? null,
    chat: isStale ? null : chat,
    chatSettings,
    setChatSettings,
    pendingApprovals: isStale ? {} : pendingApprovals,
    send,
    retry,
    edit,
    approveApproval,
    denyApproval,
  };
}

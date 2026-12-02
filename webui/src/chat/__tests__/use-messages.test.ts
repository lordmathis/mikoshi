import { describe, it, expect, vi, beforeEach, afterEach } from "vitest";
import { renderHook, act, waitFor } from "@testing-library/react";
import { useMessages } from "../use-messages.ts";
import { api, type Message, type StreamEvent } from "../../lib/api.ts";
import { notifications } from "../../lib/notifications.ts";

function chat(id: string, messages: Message[]) {
  return {
    id,
    title: id,
    created_at: "",
    updated_at: "",
    messages,
  };
}

function message(id: string, role: Message["role"], content: string): Message {
  return { id, role, content, sequence: 0, created_at: "" };
}

function manualStream() {
  const queue: StreamEvent[] = [];
  let wakeup: (() => void) | undefined;
  let finished = false;
  return {
    push(event: StreamEvent) {
      queue.push(event);
      wakeup?.();
    },
    end() {
      finished = true;
      wakeup?.();
    },
    stream: async function* (): AsyncGenerator<StreamEvent> {
      while (true) {
        if (queue.length > 0) {
          yield queue.shift()!;
        } else if (finished) {
          return;
        } else {
          await new Promise<void>((resolve) => {
            wakeup = resolve;
          });
        }
      }
    },
  };
}

describe("useMessages", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.spyOn(api, "getChat").mockResolvedValue(chat("chat-a", []));
    vi.spyOn(api, "listApprovals").mockResolvedValue({ approvals: [] });
    vi.spyOn(api, "getStreamStatus").mockResolvedValue({ active: false });
    vi.spyOn(api, "getDefaultChatConfig").mockResolvedValue({ tool_servers: [] });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it("does not append old chat's stream events after switching chats", async () => {
    const manual = manualStream();
    const streamMessage = vi
      .spyOn(api, "streamMessage")
      .mockImplementation(async function* (_chatId, _data, signal) {
        expect(signal).toBeInstanceOf(AbortSignal);
        yield* manual.stream();
      });

    const { result, rerender } = renderHook(
      ({ id }) => useMessages(id),
      { initialProps: { id: "chat-a" } }
    );

    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let sendPromise: Promise<void> | undefined;
    act(() => {
      sendPromise = result.current.send("hello", []);
    });
    await waitFor(() =>
      expect(result.current.messages.some((m) => m.content === "hello")).toBe(true)
    );
    expect(streamMessage).toHaveBeenCalledWith(
      "chat-a",
      expect.objectContaining({ message: "hello" }),
      expect.any(AbortSignal)
    );

    vi.mocked(api.getChat).mockResolvedValue(chat("chat-b", [message("b1", "user", "b msg")]));
    rerender({ id: "chat-b" });
    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.messages.map((m) => m.id)).toEqual(["b1"]);

    // Old chat's stream is aborted and its events must not bleed into chat-b
    const signal = streamMessage.mock.calls[0][2]!;
    expect(signal.aborted).toBe(true);
    act(() => {
      manual.push({ type: "message", data: message("a-reply", "assistant", "old chat reply") });
    });

    await act(async () => {
      manual.end();
      await sendPromise;
    });
    expect(result.current.messages.map((m) => m.id)).toEqual(["b1"]);
  });

  it("chat_renamed updates the chat title and notifies the caller", async () => {
    const manual = manualStream();
    vi.spyOn(api, "streamMessage").mockImplementation(async function* () {
      yield* manual.stream();
    });
    const onChatRenamed = vi.fn();

    const { result } = renderHook(
      ({ id }) => useMessages(id, undefined, onChatRenamed),
      { initialProps: { id: "chat-a" } }
    );
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let sendPromise: Promise<void> | undefined;
    act(() => {
      sendPromise = result.current.send("hello", []);
    });
    await waitFor(() =>
      expect(result.current.messages.some((m) => m.content === "hello")).toBe(true)
    );

    act(() => {
      manual.push({ type: "chat_renamed", data: { chat_id: "chat-a", title: "Hello Plan" } });
    });
    await waitFor(() => expect(result.current.chat?.title).toBe("Hello Plan"));
    expect(onChatRenamed).toHaveBeenCalledWith("chat-a", "Hello Plan");

    await act(async () => {
      manual.end();
      await sendPromise;
    });
  });

  it("polls for the generated title after the turn and applies it", async () => {
    vi.mocked(api.getChat).mockResolvedValue({
      ...chat("chat-a", []),
      title: "Untitled Chat",
    });
    const getChatTitle = vi
      .spyOn(api, "getChatTitle")
      .mockResolvedValueOnce({ chat_id: "chat-a", title: "Untitled Chat" })
      .mockResolvedValue({ chat_id: "chat-a", title: "Granola Guide" });
    const manual = manualStream();
    vi.spyOn(api, "streamMessage").mockImplementation(async function* () {
      yield* manual.stream();
    });
    const onChatRenamed = vi.fn();

    const { result } = renderHook(
      ({ id }) => useMessages(id, undefined, onChatRenamed),
      { initialProps: { id: "chat-a" } }
    );
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let sendPromise: Promise<void> | undefined;
    act(() => {
      sendPromise = result.current.send("hello", []);
    });
    await waitFor(() =>
      expect(result.current.messages.some((m) => m.content === "hello")).toBe(true)
    );

    vi.useFakeTimers();
    try {
      await act(async () => {
        manual.end();
        await sendPromise;
      });
      expect(getChatTitle).not.toHaveBeenCalled();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(getChatTitle).toHaveBeenCalledTimes(1);
      expect(result.current.chat?.title).toBe("Untitled Chat");

      await act(async () => {
        await vi.advanceTimersByTimeAsync(2000);
      });
      expect(result.current.chat?.title).toBe("Granola Guide");
      expect(onChatRenamed).toHaveBeenCalledWith("chat-a", "Granola Guide");
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not poll for a title when the chat is already named", async () => {
    const getChatTitle = vi
      .spyOn(api, "getChatTitle")
      .mockResolvedValue({ chat_id: "chat-a", title: "x" });
    const manual = manualStream();
    vi.spyOn(api, "streamMessage").mockImplementation(async function* () {
      yield* manual.stream();
    });

    const { result } = renderHook(() => useMessages("chat-a"), {
      initialProps: { id: "chat-a" },
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let sendPromise: Promise<void> | undefined;
    act(() => {
      sendPromise = result.current.send("hello", []);
    });
    await waitFor(() =>
      expect(result.current.messages.some((m) => m.content === "hello")).toBe(true)
    );

    vi.useFakeTimers();
    try {
      await act(async () => {
        manual.end();
        await sendPromise;
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
      });
      expect(getChatTitle).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("notifies with the last assistant message when the response completes", async () => {
    const notify = vi.spyOn(notifications, "notifyWhenHidden").mockImplementation(() => {});
    const manual = manualStream();
    vi.spyOn(api, "streamMessage").mockImplementation(async function* () {
      yield* manual.stream();
    });

    const { result } = renderHook(({ id }) => useMessages(id), {
      initialProps: { id: "chat-a" },
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let sendPromise: Promise<void> | undefined;
    act(() => {
      sendPromise = result.current.send("hello", []);
    });

    act(() => {
      manual.push({ type: "message", data: message("reply", "assistant", "the answer") });
    });
    await waitFor(() =>
      expect(result.current.messages.some((m) => m.id === "reply")).toBe(true)
    );
    expect(notify).not.toHaveBeenCalled();

    await act(async () => {
      manual.end();
      await sendPromise;
    });
    expect(notify).toHaveBeenCalledWith("chat-a", "the answer");
  });

  it("notifies when a tool approval is requested", async () => {
    const notify = vi.spyOn(notifications, "notifyWhenHidden").mockImplementation(() => {});
    const manual = manualStream();
    vi.spyOn(api, "streamMessage").mockImplementation(async function* () {
      yield* manual.stream();
    });

    const { result } = renderHook(({ id }) => useMessages(id), {
      initialProps: { id: "chat-a" },
    });
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    let sendPromise: Promise<void> | undefined;
    act(() => {
      sendPromise = result.current.send("hello", []);
    });

    act(() => {
      manual.push({
        type: "tool_approval_request",
        data: {
          approval_id: "appr-1",
          message_id: "m1",
          tool_name: "shell",
          arguments: { cmd: "ls" },
          rule: null,
        },
      });
    });
    await waitFor(() =>
      expect(notify).toHaveBeenCalledWith("chat-a", "Tool approval needed: shell")
    );

    await act(async () => {
      manual.end();
      await sendPromise;
    });
  });

  it("stops loading and reports an error when fetching a chat fails", async () => {
    vi.spyOn(api, "getChat").mockRejectedValue(new Error("network down"));

    const { result } = renderHook(() => useMessages("chat-x"));

    await waitFor(() => expect(result.current.isLoading).toBe(false));
    expect(result.current.loadError).toBe("network down");
    expect(result.current.messages).toEqual([]);
  });

  it("paints cached messages before revalidation replaces them", async () => {
    const cached = chat("chat-c", [message("c1", "user", "cached msg")]);
    localStorage.setItem("mikoshi-cache:messages:chat-c", JSON.stringify(cached));

    const { result } = renderHook(() => useMessages("chat-c"));

    expect(result.current.messages.map((m) => m.content)).toEqual(["cached msg"]);
    expect(result.current.isLoading).toBe(false);

    await waitFor(() =>
      expect(result.current.messages.map((m) => m.content)).toEqual([])
    );
  });

  it("writes the fetched chat to the cache", async () => {
    vi.mocked(api.getChat).mockResolvedValue(chat("chat-d", [message("d1", "user", "hi")]));

    const { result } = renderHook(() => useMessages("chat-d"));
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    const stored = JSON.parse(
      localStorage.getItem("mikoshi-cache:messages:chat-d") ?? "null"
    ) as { messages: { content: string }[] };
    expect(stored.messages.map((m) => m.content)).toEqual(["hi"]);
  });

  it("does not cache chats whose payload exceeds the cache limit", async () => {
    vi.mocked(api.getChat).mockResolvedValue(
      chat("chat-e", [message("e1", "user", "x".repeat(512 * 1024))])
    );

    const { result } = renderHook(() => useMessages("chat-e"));
    await waitFor(() => expect(result.current.isLoading).toBe(false));

    expect(localStorage.getItem("mikoshi-cache:messages:chat-e")).toBeNull();
    expect(result.current.messages).toHaveLength(1);
  });
});

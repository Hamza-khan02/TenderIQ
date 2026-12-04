import { ArrowDown, FileCode2, FileJson, Link2, Menu } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { ApiError, api, errorMessage } from "@/lib/api";
import { describePaste } from "@/lib/format";
import { applyEvent } from "@/lib/chatEvents";
import { readEvents } from "@/lib/sse";
import type { ChatMessage, ChatSummary, Health } from "@/lib/types";
import Composer from "./Composer";
import Message from "./Message";
import Sidebar from "./Sidebar";

const PENDING_ID = "pending-assistant";

function emptyMessage(role: "user" | "assistant", extra: Partial<ChatMessage> = {}): ChatMessage {
  return { id: `${role}-${Date.now()}`, role, content: "", attachments: [], results: [], batches: [], question: null, ...extra };
}

function chatIdFromUrl(): string | null {
  if (typeof window === "undefined") return null;
  return new URLSearchParams(window.location.search).get("c");
}

function setUrl(chatId: string | null, replace = false) {
  const url = chatId ? `/?c=${chatId}` : "/";
  if (window.location.pathname + window.location.search === url) return;
  if (replace) window.history.replaceState(null, "", url);
  else window.history.pushState(null, "", url);
}

export default function ChatApp() {
  const [health, setHealth] = useState<Health | null>(null);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadingChat, setLoadingChat] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [atBottom, setAtBottom] = useState(true);
  const scroller = useRef<HTMLDivElement>(null);
  const abort = useRef<AbortController | null>(null);
  // Each change of the visible chat (New chat, selecting a chat, Back/Forward) starts a new "view".
  // A run started in an earlier view keeps streaming in the background (the server finishes and saves
  // it) but can no longer touch the current view: no stale messages, no locked composer.
  const view = useRef(0);
  const activeRef = useRef<string | null>(null);
  const running = useRef<Set<string>>(new Set());          // chats with a run still in progress

  const refreshChats = useCallback(async () => {
    try {
      setChats(await api.listChats());
    } catch {
      /* shown through backendError */
    }
  }, []);

  const loadChat = useCallback(async (id: string | null) => {
    const token = ++view.current;
    activeRef.current = id;
    setActiveId(id);
    setSidebarOpen(false);
    setBusy(false);                // the composer belongs to the new view
    setAtBottom(true);
    if (!id) {
      setMessages([]);
      setLoadingChat(false);
      requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('textarea[aria-label="Message"]')?.focus());
      return;
    }
    setMessages([]);
    setLoadingChat(true);
    const withPlaceholder = (list: ChatMessage[]) => [
      ...list,
      emptyMessage("assistant", {
        id: `${PENDING_ID}-background-${id}`, streaming: true,
        stages: [{ stage: "background", label: "Still processing this message…" }],
      }),
    ];
    // a run of this chat is in progress on the server (page reloaded, or started in another view):
    // check back until its reply is saved, as long as this chat stays on screen
    const poll = async () => {
      if (view.current !== token) return;
      try {
        const fresh = await api.getChat(id);
        if (view.current !== token) return;
        if (fresh.busy) {
          window.setTimeout(poll, 3000);
          return;
        }
        setMessages(fresh.messages);
        refreshChats();
      } catch {
        window.setTimeout(poll, 5000);
      }
    };
    try {
      const chat = await api.getChat(id);
      if (view.current !== token) return;          // the user moved on while this was loading
      const inThisTab = running.current.has(id);   // its own stream reloads the chat when it ends
      if (chat.busy || inThisTab) {
        setMessages(withPlaceholder(chat.messages));
        if (!inThisTab) window.setTimeout(poll, 3000);
      } else {
        setMessages(chat.messages);
      }
    } catch (err) {
      if (view.current !== token) return;
      setMessages([]);
      if (err instanceof ApiError && err.status === 404) {
        activeRef.current = null;
        setActiveId(null);
        setUrl(null, true);
      }
    } finally {
      if (view.current === token) {
        setLoadingChat(false);
        requestAnimationFrame(() => scroller.current?.scrollTo({ top: scroller.current.scrollHeight }));
      }
    }
  }, [refreshChats]);

  useEffect(() => {
    // initial load: backend status, chat list, chat from ?c=
    (async () => {
      try {
        setHealth(await api.health());
        setBackendError(null);
      } catch (err) {
        setBackendError(err instanceof Error ? err.message : "Backend not reachable");
      }
      await refreshChats();
      await loadChat(chatIdFromUrl());
    })();
    const onPop = () => loadChat(chatIdFromUrl());
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, [loadChat, refreshChats]);

  // keep the view pinned to the bottom while streaming, unless the user scrolled up
  useEffect(() => {
    if (atBottom) scroller.current?.scrollTo({ top: scroller.current.scrollHeight });
  }, [messages, atBottom]);

  async function send(text: string, files: File[]) {
    if (busy) return;
    const token = view.current;
    const isCurrent = () => view.current === token;
    setBusy(true);
    setAtBottom(true);
    let chatId = activeId;
    const paste = describePaste(text);
    const userMessage = emptyMessage("user", {
      content: paste.pasted ? paste.instruction : text,
      attachments: [
        ...files.map((f, i) => ({ id: `file-${i}`, filename: f.name, size: f.size, kind: "" })),
        ...(paste.pasted ? [{ id: "pasted", filename: `pasted ${paste.kind}`, size: paste.pasted.length, kind: paste.kind }] : []),
      ],
    });
    let pendingId = `${PENDING_ID}-${Date.now()}`;
    const assistant = emptyMessage("assistant", { id: pendingId, streaming: true, stages: [] });
    setMessages((list) => [...list.map((m) => ({ ...m, question: null })), userMessage, assistant]);
    // updates reach the screen only while this run's view is still the visible one
    const update = (fn: (m: ChatMessage) => ChatMessage) => {
      if (isCurrent()) setMessages((list) => list.map((m) => (m.id === pendingId ? fn(m) : m)));
    };
    let controller: AbortController | null = null;

    try {
      if (!chatId) {
        const chat = await api.createChat();
        chatId = chat.id;
        setChats((list) => [chat, ...list]);
        if (isCurrent()) {
          activeRef.current = chat.id;
          setActiveId(chat.id);
          setUrl(chat.id);
        }
      }
      running.current.add(chatId);
      let uploadIds: string[] = [];
      if (files.length) {
        update((m) => ({ ...m, stages: [{ stage: "upload", label: `Uploading ${files.length} file(s)` }] }));
        const uploads = await Promise.all(files.map((file) => api.upload(file, chatId!)));
        uploadIds = uploads.map((u) => u.id);
      }
      controller = new AbortController();
      if (isCurrent()) abort.current = controller;
      const response = await api.sendMessage(chatId, text, uploadIds, controller.signal);
      if (!response.ok) throw new ApiError(response.status, await errorMessage(response));
      for await (const event of readEvents(response, controller.signal)) {
        if (event.event === "assistant_message") {
          const title = event.data.title;
          setChats((list) => list.map((c) => (c.id === chatId ? { ...c, title } : c)));
        }
        update((m) => applyEvent(m, event));
        if (event.event === "assistant_message") pendingId = event.data.id;
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") {
        update((m) => ({ ...m, stopped: true }));
      } else {
        const message = err instanceof Error ? err.message : "Something went wrong";
        update((m) => ({ ...m, error: message }));
      }
    } finally {
      update((m) => ({ ...m, streaming: false }));
      if (abort.current === controller) abort.current = null;
      if (chatId) running.current.delete(chatId);
      if (isCurrent()) {
        setBusy(false);
      } else if (chatId && activeRef.current === chatId) {
        loadChat(chatId);          // the user came back to this chat while it ran: show the saved reply
      }
      refreshChats();
    }
  }

  function stop() {
    abort.current?.abort();
  }

  async function renameChat(id: string, title: string) {
    const updated = await api.renameChat(id, title);
    setChats((list) => list.map((c) => (c.id === id ? updated : c)));
  }

  async function deleteChat(id: string) {
    await api.deleteChat(id);
    setChats((list) => list.filter((c) => c.id !== id));
    if (id === activeId) {
      setUrl(null);
      loadChat(null);
    }
  }

  const empty = !messages.length && !loadingChat;

  return (
    <div className="flex h-full">
      <Sidebar
        chats={chats}
        activeId={activeId}
        open={sidebarOpen}
        onClose={() => setSidebarOpen(false)}
        onNew={() => {
          setUrl(null);
          loadChat(null);
        }}
        onSelect={(id) => {
          setUrl(id);
          loadChat(id);
        }}
        onRename={renameChat}
        onDelete={deleteChat}
      />

      <main className="relative flex min-w-0 flex-1 flex-col">
        <header className="relative flex items-center justify-center px-4 pb-2 pt-4">
          <button
            type="button"
            onClick={() => setSidebarOpen(true)}
            className="absolute left-3 top-4 rounded-lg p-2 text-muted hover:bg-surface md:hidden"
            aria-label="Open sidebar"
          >
            <Menu size={20} />
          </button>
          <div className="text-center">
            <h1 className="text-lg font-semibold tracking-tight sm:text-xl">DGMarket AI Assistant</h1>
            <p className="text-xs text-muted sm:text-sm">Your intelligent tender extraction assistant</p>
          </div>
        </header>

        {backendError && (
          <div className="mx-auto mt-2 w-full max-w-3xl px-4">
            <div className="rounded-lg border border-danger/40 bg-danger/10 px-3 py-2 text-sm text-red-300">
              Backend unavailable: {backendError}
            </div>
          </div>
        )}

        <div
          ref={scroller}
          className="flex-1 overflow-y-auto"
          onScroll={(e) => {
            const el = e.currentTarget;
            setAtBottom(el.scrollHeight - el.scrollTop - el.clientHeight < 80);
          }}
        >
          <div className="mx-auto flex w-full max-w-3xl flex-col gap-5 px-4 py-6">
            {empty && <Welcome />}
            {loadingChat && <div className="py-10 text-center text-sm text-faint">Loading chat…</div>}
            {messages.map((message, index) => (
              <Message
                key={message.id}
                message={message}
                isLast={index === messages.length - 1}
                busy={busy}
                onAnswer={(value) => send(value, [])}
              />
            ))}
          </div>
        </div>

        {!atBottom && (
          <button
            type="button"
            onClick={() => {
              setAtBottom(true);
              scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
            }}
            className="absolute bottom-36 left-1/2 -translate-x-1/2 rounded-full border border-line bg-surface p-2 text-muted shadow-lg hover:text-fg"
            aria-label="Scroll to bottom"
          >
            <ArrowDown size={18} />
          </button>
        )}

        <div className="mx-auto w-full max-w-3xl px-4 pb-3">
          <Composer busy={busy} maxUploadMb={health?.max_upload_mb ?? 25} onSend={send} onStop={stop} autoFocus />
          <p className="mt-2 text-center text-[11px] text-faint">DGMarket AI can make mistakes. Always validate important data.</p>
        </div>
      </main>
    </div>
  );
}

function Welcome() {
  const tips = [
    { icon: <FileCode2 size={18} />, title: "Paste or attach a notice", text: "HTML, page text or notice_text from any portal — or a PDF / Word / scanned image of the notice (read with OCR)." },
    { icon: <FileJson size={18} />, title: "Attach JSON, a ZIP or input files", text: "Scraper JSON (one record or a batch), a ZIP with the notice and its PDFs, or the files notice_text, notice_url, script_name, crawled_at together." },
    { icon: <Link2 size={18} />, title: "Type any input yourself", text: "One per line: notice_url: https://…, script_name: in_ireps_spn, crawled_at: 2026-01-30 10:30, notice_text: …" },
  ];
  return (
    <div className="mx-auto mt-6 max-w-2xl text-center sm:mt-14" data-testid="welcome">
      <h2 className="text-2xl font-semibold tracking-tight sm:text-3xl">What tender should I extract?</h2>
      <p className="mt-2 text-sm text-muted">
        I turn the five scraper inputs into DGMarket&apos;s complete, schema-validated 72-field JSON.
      </p>
      <div className="mt-8 grid gap-3 text-left sm:grid-cols-3">
        {tips.map((tip) => (
          <div key={tip.title} className="rounded-xl border border-line bg-surface/70 p-4">
            <div className="text-muted">{tip.icon}</div>
            <div className="mt-2 text-sm font-medium">{tip.title}</div>
            <div className="mt-1 text-xs leading-relaxed text-faint">{tip.text}</div>
          </div>
        ))}
      </div>
    </div>
  );
}

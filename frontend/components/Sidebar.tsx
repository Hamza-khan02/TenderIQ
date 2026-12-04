import { Activity, Check, MessageSquare, Pencil, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";

import { Link } from "@/lib/router";

import { displayTitle, groupChats } from "@/lib/format";
import type { ChatSummary } from "@/lib/types";


interface Props {
  chats: ChatSummary[];
  activeId: string | null;
  open: boolean;
  onClose: () => void;
  onNew: () => void;
  onSelect: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onDelete: (id: string) => void;
}

export default function Sidebar({ chats, activeId, open, onClose, onNew, onSelect, onRename, onDelete }: Props) {
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");
  const groups = groupChats(chats);

  return (
    <>
      {open && <div className="fixed inset-0 z-30 bg-black/50 md:hidden" onClick={onClose} aria-hidden />}
      <aside
        className={`fixed inset-y-0 left-0 z-40 flex w-72 flex-col bg-sidebar transition-transform md:static md:translate-x-0 ${
          open ? "translate-x-0" : "-translate-x-full"
        }`}
        data-testid="sidebar"
      >
        <div className="flex items-center gap-2 px-3 pb-2 pt-3">
          <button
            type="button"
            onClick={onNew}
            data-testid="new-chat"
            className="flex flex-1 items-center gap-2 rounded-lg border border-line px-3 py-2 text-sm font-medium transition hover:bg-surface"
          >
            <Plus size={16} /> New chat
          </button>
          <button type="button" onClick={onClose} className="rounded-lg p-2 text-muted hover:bg-surface md:hidden" aria-label="Close sidebar">
            <X size={18} />
          </button>
        </div>

        <nav className="flex-1 overflow-y-auto px-2 pb-3">
          {!chats.length && <p className="px-3 py-6 text-sm text-faint">No chats yet. Paste a tender to start.</p>}
          {groups.map((group) => (
            <div key={group.label} className="mt-3">
              <div className="px-3 pb-1 text-[11px] font-semibold uppercase tracking-wide text-faint">{group.label}</div>
              {group.chats.map((chat) => {
                const active = chat.id === activeId;
                if (editing === chat.id) {
                  return (
                    <form
                      key={chat.id}
                      className="flex items-center gap-1 rounded-lg bg-surface px-2 py-1.5"
                      onSubmit={(e) => {
                        e.preventDefault();
                        if (draft.trim()) onRename(chat.id, draft.trim());
                        setEditing(null);
                      }}
                    >
                      <input
                        autoFocus
                        value={draft}
                        onChange={(e) => setDraft(e.target.value)}
                        onKeyDown={(e) => e.key === "Escape" && setEditing(null)}
                        className="min-w-0 flex-1 bg-transparent text-sm outline-none"
                        aria-label="Chat title"
                      />
                      <button type="submit" className="text-muted hover:text-fg" aria-label="Save title">
                        <Check size={14} />
                      </button>
                    </form>
                  );
                }
                return (
                  <div
                    key={chat.id}
                    className={`group flex items-center gap-2 rounded-lg px-3 py-2 text-sm transition ${
                      active ? "bg-surface-2 text-fg" : "text-muted hover:bg-surface hover:text-fg"
                    }`}
                  >
                    <button type="button" onClick={() => onSelect(chat.id)} className="flex min-w-0 flex-1 items-center gap-2 text-left">
                      <MessageSquare size={14} className="shrink-0 opacity-60" />
                      <span className={`truncate ${chat.title === "New chat" ? "italic text-faint" : ""}`}>{displayTitle(chat.title)}</span>
                    </button>
                    <span className={`flex shrink-0 gap-1 ${active ? "flex" : "hidden group-hover:flex"}`}>
                      <button
                        type="button"
                        aria-label="Rename chat"
                        onClick={() => {
                          setEditing(chat.id);
                          setDraft(chat.title);
                        }}
                        className="text-faint hover:text-fg"
                      >
                        <Pencil size={13} />
                      </button>
                      <button
                        type="button"
                        aria-label="Delete chat"
                        onClick={() => {
                          if (window.confirm(`Delete "${displayTitle(chat.title)}"?`)) onDelete(chat.id);
                        }}
                        className="text-faint hover:text-red-300"
                      >
                        <Trash2 size={13} />
                      </button>
                    </span>
                  </div>
                );
              })}
            </div>
          ))}
        </nav>

        <Link
          href="/ops"
          className="mx-2 mb-3 flex items-center gap-2 rounded-lg px-3 py-2 text-sm text-muted transition hover:bg-surface hover:text-fg"
        >
          <Activity size={15} /> Operations
        </Link>
      </aside>
    </>
  );
}

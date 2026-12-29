"use client";

import { usePathname, useRouter } from "next/navigation";
import {
  type ComponentProps,
  createContext,
  type ReactNode,
  useCallback,
  useContext,
  useEffect,
  useState,
} from "react";

import { Sidebar } from "@/components/chat/sidebar";
import { CommandPalette } from "@/components/shell/command-palette";
import { UpdateNotice } from "@/components/shell/update-notice";
import { SettingsSidebar } from "@/components/settings/settings-sidebar";
import { WorkspaceSwitcher } from "@/components/workspace/workspace-switcher";
import { api, type ConversationSummary, setupApi, type Workspace } from "@/lib/api";

export const WORKSPACE_KEY = "aiorch.workspace";

type SidebarProps = ComponentProps<typeof Sidebar>;

const Publish = createContext<(props: SidebarProps | null) => void>(() => {});

/**
 * La chat governa la barra laterale (conversazione aperta, nuova chat, workspace): pubblica le
 * sue props a ogni render e le ritira quando la pagina si chiude.
 */
export function useChatSidebar(props: SidebarProps) {
  const publish = useContext(Publish);
  useEffect(() => {
    publish(props);
  });
  useEffect(() => () => publish(null), [publish]);
}

/** Fuori dalla chat la barra carica da sola workspace e conversazioni; un clic riapre la chat. */
function useStandaloneSidebar(active: boolean): SidebarProps {
  const router = useRouter();
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [now, setNow] = useState(() => new Date(0));

  const load = useCallback(async () => {
    const list = await api.conversations();
    setNow(new Date());
    setConversations(list);
  }, []);

  useEffect(() => {
    if (!active) return;
    void (async () => {
      try {
        const list = await api.workspaces();
        setWorkspaces(list);
        const stored = window.localStorage.getItem(WORKSPACE_KEY);
        const id = list.some((w) => w.id === stored) ? stored : null;
        setWorkspaceId(id);
        await load();
      } catch {
        setConversations([]);
      }
    })();
  }, [active, load]);

  const select = (id: string | null) => {
    setWorkspaceId(id);
    if (id) window.localStorage.setItem(WORKSPACE_KEY, id);
    else window.localStorage.removeItem(WORKSPACE_KEY);
  };

  return {
    conversations,
    workspaces,
    workspaceId,
    now,
    activeId: null,
    onSelect: (id) => router.push(`/?c=${id}`),
    onNew: () => router.push("/"),
    onRename: (id, title) => void api.rename(id, title).then(load),
    onDelete: (id) => void api.remove(id).then(load),
    top: (
      <WorkspaceSwitcher
        workspaces={workspaces}
        activeId={workspaceId}
        onSelect={select}
        onCreated={(w) => {
          setWorkspaces((list) => [...list, w].sort((a, b) => a.name.localeCompare(b.name)));
          select(w.id);
        }}
        onRemoved={(id) => {
          setWorkspaces((list) => list.filter((w) => w.id !== id));
          select(null);
        }}
      />
    ),
  };
}

/**
 * Cornice di tutte le sezioni: la barra laterale resta montata navigando (stato, larghezza,
 * scorrimento), la pagina occupa il resto.
 */
export function AppShell({ children }: { children: ReactNode }) {
  const [published, setPublished] = useState<SidebarProps | null>(null);
  // Nelle impostazioni la barra laterale è il loro menu (con «Indietro»), non le conversazioni.
  const inSettings = usePathname().startsWith("/settings");
  // Installazione nuova: la prima apertura porta alla configurazione guidata.
  const router = useRouter();
  const home = usePathname() === "/";
  useEffect(() => {
    if (!home) return;
    setupApi.get().then((s) => { if (s.pending) router.replace("/benvenuto"); }, () => {});
  }, [home, router]);
  const standalone = useStandaloneSidebar(published === null && !inSettings);
  return (
    <Publish.Provider value={setPublished}>
      <div className="flex h-dvh overflow-hidden">
        {inSettings ? <SettingsSidebar /> : <Sidebar {...(published ?? standalone)} />}
        <div className="flex min-w-0 flex-1 flex-col overflow-hidden">
          <UpdateNotice />
          <div className="min-h-0 flex-1 overflow-hidden">{children}</div>
        </div>
        <CommandPalette />
      </div>
    </Publish.Provider>
  );
}

"use client";

import { AlertTriangle, PencilLine } from "lucide-react";
import { createContext, useCallback, useContext, useRef, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

type ConfirmOptions = {
  title: string;
  description?: ReactNode;
  confirmLabel?: string;
  cancelLabel?: string;
  /** Azione che toglie qualcosa: bottone e icona rossi. */
  destructive?: boolean;
};

type PromptOptions = {
  title: string;
  description?: ReactNode;
  label?: string;
  initial?: string;
  placeholder?: string;
  confirmLabel?: string;
  destructive?: boolean;
};

type Request =
  | ({ kind: "confirm" } & ConfirmOptions & { resolve: (ok: boolean) => void })
  | ({ kind: "prompt" } & PromptOptions & { resolve: (value: string | null) => void });

type Api = {
  confirm: (options: ConfirmOptions) => Promise<boolean>;
  prompt: (options: PromptOptions) => Promise<string | null>;
};

const ConfirmContext = createContext<Api | null>(null);

/** Conferme e richieste di testo dell'app, al posto di window.confirm / window.prompt. */
export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<Request | null>(null);
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState("");
  const settled = useRef(false);

  const confirm = useCallback(
    (options: ConfirmOptions) =>
      new Promise<boolean>((resolve) => {
        settled.current = false;
        setRequest({ kind: "confirm", ...options, resolve });
        setOpen(true);
      }),
    [],
  );
  const prompt = useCallback(
    (options: PromptOptions) =>
      new Promise<string | null>((resolve) => {
        settled.current = false;
        setValue(options.initial ?? "");
        setRequest({ kind: "prompt", ...options, resolve });
        setOpen(true);
      }),
    [],
  );

  function finish(accepted: boolean) {
    if (!request || settled.current) return;
    settled.current = true;
    if (request.kind === "confirm") request.resolve(accepted);
    else request.resolve(accepted && value.trim() ? value.trim() : null);
    setOpen(false);
  }

  const destructive = Boolean(request?.destructive);
  const Icon = request?.kind === "prompt" && !destructive ? PencilLine : AlertTriangle;

  return (
    <ConfirmContext.Provider value={{ confirm, prompt }}>
      {children}
      <Dialog open={open} onOpenChange={(next) => !next && finish(false)}>
        <DialogContent showCloseButton={false} className="sm:max-w-md">
          {request ? (
            <form
              className="flex flex-col gap-5"
              onSubmit={(e) => {
                e.preventDefault();
                finish(true);
              }}
            >
              <DialogHeader className="flex-row items-start gap-3.5">
                <span
                  className={cn(
                    "flex size-10 shrink-0 items-center justify-center rounded-full ring-1",
                    destructive
                      ? "bg-destructive/12 text-destructive ring-destructive/25"
                      : "bg-primary/10 text-primary ring-primary/25",
                  )}
                >
                  <Icon className="size-[1.15rem]" />
                </span>
                <div className="flex min-w-0 flex-col gap-1.5 pt-0.5">
                  <DialogTitle className="text-base">{request.title}</DialogTitle>
                  {request.description ? (
                    <DialogDescription className="leading-relaxed">{request.description}</DialogDescription>
                  ) : null}
                </div>
              </DialogHeader>
              {request.kind === "prompt" ? (
                <label className="flex flex-col gap-1.5">
                  {request.label ? <span className="text-xs font-medium text-muted-foreground">{request.label}</span> : null}
                  <Input
                    autoFocus
                    value={value}
                    placeholder={request.placeholder}
                    onChange={(e) => setValue(e.target.value)}
                    onFocus={(e) => e.currentTarget.select()}
                    className="h-10"
                  />
                </label>
              ) : null}
              <DialogFooter className="gap-2">
                <Button type="button" variant="ghost" onClick={() => finish(false)}>
                  {(request.kind === "confirm" && request.cancelLabel) || tr("Annulla")}
                </Button>
                <Button
                  type="submit"
                  autoFocus={request.kind === "confirm"}
                  disabled={request.kind === "prompt" && !value.trim()}
                  className={cn(
                    destructive &&
                      "bg-destructive text-white hover:bg-destructive/85 focus-visible:ring-destructive/40",
                  )}
                >
                  {request.confirmLabel ?? (request.kind === "prompt" ? tr("Salva") : tr("Conferma"))}
                </Button>
              </DialogFooter>
            </form>
          ) : null}
        </DialogContent>
      </Dialog>
    </ConfirmContext.Provider>
  );
}

export function useConfirm(): Api {
  const api = useContext(ConfirmContext);
  if (!api) throw new Error("useConfirm fuori da ConfirmProvider");
  return api;
}

"use client";

import { LoaderCircle, Mic, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

type State = "idle" | "recording" | "transcribing";

const MAX_SECONDS = 300;

function recorderType(): string | undefined {
  if (typeof MediaRecorder === "undefined") return undefined;
  return ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus"].find((t) => MediaRecorder.isTypeSupported(t));
}

/**
 * Microfono della chat: un clic registra, un altro clic ferma. L'audio si trascrive in locale
 * (Whisper sul backend) e il testo finisce nella casella, da rileggere prima di inviarlo.
 */
export function VoiceButton({ disabled, onText }: { disabled?: boolean; onText: (text: string) => void }) {
  const [state, setState] = useState<State>("idle");
  const [seconds, setSeconds] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const timer = useRef<ReturnType<typeof setInterval> | null>(null);

  // Lasciando la pagina mentre registra si spegne il microfono.
  useEffect(
    () => () => {
      if (timer.current) clearInterval(timer.current);
      recorder.current?.stream.getTracks().forEach((t) => t.stop());
    },
    [],
  );

  async function start() {
    setError(null);
    if (!navigator.mediaDevices?.getUserMedia) {
      setError(tr("Il microfono funziona solo da localhost o in HTTPS."));
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setError(tr("Microfono non disponibile o permesso negato dal browser."));
      return;
    }
    const type = recorderType();
    const rec = new MediaRecorder(stream, type ? { mimeType: type } : undefined);
    const chunks: Blob[] = [];
    rec.ondataavailable = (e) => {
      if (e.data.size) chunks.push(e.data);
    };
    rec.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      if (timer.current) clearInterval(timer.current);
      const audio = new Blob(chunks, { type: rec.mimeType || "audio/webm" });
      if (!audio.size) return setState("idle");
      setState("transcribing");
      try {
        const lang = navigator.language?.slice(0, 2);
        const result = await api.transcribe(audio, lang === "it" ? "it" : undefined);
        if (result.text.trim()) onText(result.text.trim());
        else setError(tr("Non ho sentito parole: riprova più vicino al microfono."));
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setState("idle");
      }
    };
    recorder.current = rec;
    rec.start();
    setSeconds(0);
    setState("recording");
    timer.current = setInterval(() => {
      setSeconds((s) => {
        if (s + 1 >= MAX_SECONDS) recorder.current?.stop();
        return s + 1;
      });
    }, 1000);
  }

  const label =
    state === "recording"
      ? tr("Ferma e trascrivi")
      : state === "transcribing"
        ? tr("Trascrivo…")
        : tr("Detta un messaggio (trascritto in locale, l'audio non esce dalla macchina)");

  return (
    <div className="flex items-center gap-1">
      <Button
        size={state === "recording" ? "default" : "icon"}
        variant={state === "recording" ? "secondary" : "ghost"}
        aria-pressed={state === "recording"}
        aria-label={label}
        title={error ?? label}
        disabled={disabled || state === "transcribing"}
        onClick={() => (state === "recording" ? recorder.current?.stop() : void start())}
        className={cn(state === "recording" && "px-3 text-destructive", error && state === "idle" && "text-destructive")}
      >
        {state === "transcribing" ? (
          <LoaderCircle className="animate-spin" />
        ) : state === "recording" ? (
          <>
            <Square className="animate-pulse fill-current" />
            <span className="tabular-nums">
              {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, "0")}
            </span>
          </>
        ) : (
          <Mic />
        )}
      </Button>
      {error && state === "idle" ? <span className="max-w-56 truncate text-xs text-destructive" title={error}>{error}</span> : null}
    </div>
  );
}

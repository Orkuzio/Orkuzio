"use client";

import { Brush, Eraser, LoaderCircle, Trash2, Undo2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cn } from "@/lib/utils";
import { tr } from "@/i18n";

/**
 * Zona da ridisegnare, dipinta sull'immagine. Restituisce una maschera PNG bianco su nero
 * alla risoluzione originale dell'immagine (bianco = da ridisegnare).
 */
export function MaskEditor({
  imageUrl,
  open,
  onClose,
  onSave,
}: {
  imageUrl: string;
  open: boolean;
  onClose: () => void;
  onSave: (mask: Blob) => Promise<void>;
}) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const imageRef = useRef<HTMLImageElement | null>(null);
  const history = useRef<ImageData[]>([]);
  const drawing = useRef(false);
  const last = useRef<{ x: number; y: number } | null>(null);
  const [size, setSize] = useState({ width: 0, height: 0 });
  const [brush, setBrush] = useState(48);
  const [erase, setErase] = useState(false);
  const [painted, setPainted] = useState(false);
  const [saving, setSaving] = useState(false);

  const onImageLoad = useCallback(() => {
    const img = imageRef.current;
    const canvas = canvasRef.current;
    if (!img || !canvas) return;
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    setSize({ width: img.naturalWidth, height: img.naturalHeight });
    history.current = [];
    setPainted(false);
  }, []);

  useEffect(() => {
    if (!open) return;
    // L'immagine può essere già in cache: il load non arriva, si inizializza qui.
    const timer = requestAnimationFrame(() => {
      if (imageRef.current?.complete && imageRef.current.naturalWidth) onImageLoad();
    });
    return () => cancelAnimationFrame(timer);
  }, [open, onImageLoad]);

  function point(e: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    return {
      x: ((e.clientX - rect.left) / rect.width) * canvas.width,
      y: ((e.clientY - rect.top) / rect.height) * canvas.height,
      scale: canvas.width / rect.width,
    };
  }

  function stroke(from: { x: number; y: number }, to: { x: number; y: number }, scale: number) {
    const ctx = canvasRef.current!.getContext("2d")!;
    ctx.globalCompositeOperation = erase ? "destination-out" : "source-over";
    ctx.strokeStyle = "rgba(255, 250, 0, 1)";
    ctx.lineWidth = brush * scale;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.beginPath();
    ctx.moveTo(from.x, from.y);
    ctx.lineTo(to.x, to.y);
    ctx.stroke();
  }

  function down(e: React.PointerEvent<HTMLCanvasElement>) {
    const canvas = canvasRef.current!;
    const ctx = canvas.getContext("2d")!;
    history.current.push(ctx.getImageData(0, 0, canvas.width, canvas.height));
    if (history.current.length > 30) history.current.shift();
    canvas.setPointerCapture(e.pointerId);
    drawing.current = true;
    const p = point(e);
    last.current = p;
    stroke(p, { x: p.x + 0.01, y: p.y }, p.scale);
    setPainted(true);
  }

  function move(e: React.PointerEvent<HTMLCanvasElement>) {
    if (!drawing.current || !last.current) return;
    const p = point(e);
    stroke(last.current, p, p.scale);
    last.current = p;
  }

  function up() {
    drawing.current = false;
    last.current = null;
  }

  function undo() {
    const canvas = canvasRef.current!;
    const previous = history.current.pop();
    if (previous) canvas.getContext("2d")!.putImageData(previous, 0, 0);
    setPainted(history.current.length > 0);
  }

  function clear() {
    const canvas = canvasRef.current!;
    const ctx = canvas.getContext("2d")!;
    history.current.push(ctx.getImageData(0, 0, canvas.width, canvas.height));
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    setPainted(false);
  }

  async function save() {
    const canvas = canvasRef.current!;
    // Bianco dove si è dipinto, nero altrove.
    const out = document.createElement("canvas");
    out.width = canvas.width;
    out.height = canvas.height;
    const ctx = out.getContext("2d")!;
    ctx.fillStyle = "#000";
    ctx.fillRect(0, 0, out.width, out.height);
    const painted = canvas.getContext("2d")!.getImageData(0, 0, canvas.width, canvas.height);
    const mask = ctx.getImageData(0, 0, out.width, out.height);
    for (let i = 0; i < painted.data.length; i += 4) {
      if (painted.data[i + 3] > 32) {
        mask.data[i] = mask.data[i + 1] = mask.data[i + 2] = 255;
      }
    }
    ctx.putImageData(mask, 0, 0);
    setSaving(true);
    try {
      const blob = await new Promise<Blob>((resolve, reject) =>
        out.toBlob((b) => (b ? resolve(b) : reject(new Error(tr("Maschera non creata")))), "image/png"),
      );
      await onSave(blob);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-4xl">
        <DialogHeader>
          <DialogTitle>{tr("Zona da ridisegnare")}</DialogTitle>
          <DialogDescription>{tr("Dipingi la parte da cambiare: il resto dell'immagine resta identico. Poi scrivi nel messaggio cosa mettere lì.")}</DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <div className="flex overflow-hidden rounded-md border border-border">
            {([
              { isErase: false, Icon: Brush, label: tr("Pennello") },
              { isErase: true, Icon: Eraser, label: tr("Gomma") },
            ] as const).map(({ isErase, Icon, label }) => (
              <button
                key={label}
                type="button"
                onClick={() => setErase(isErase)}
                className={cn(
                  "flex items-center gap-1.5 px-2.5 py-1",
                  erase === isErase ? "bg-primary text-primary-foreground" : "text-muted-foreground hover:bg-accent",
                )}
              >
                <Icon className="size-3.5" /> {label}
              </button>
            ))}
          </div>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">{tr("Dimensione")}<input type="range" min={8} max={160} value={brush} onChange={(e) => setBrush(Number(e.target.value))} className="accent-[var(--primary)]" />
          </label>
          <div className="ml-auto flex gap-1">
            <Button size="sm" variant="ghost" onClick={undo} disabled={!painted}>
              <Undo2 />{" "}{tr("Annulla")}</Button>
            <Button size="sm" variant="ghost" onClick={clear} disabled={!painted}>
              <Trash2 />{" "}{tr("Pulisci")}</Button>
          </div>
        </div>
        <div className="relative mx-auto max-h-[65vh] overflow-hidden rounded-lg border border-border bg-black/40">
          {/* eslint-disable-next-line @next/next/no-img-element -- immagine della conversazione */}
          <img
            ref={imageRef}
            src={imageUrl}
            alt=""
            crossOrigin="anonymous"
            onLoad={onImageLoad}
            className="block max-h-[65vh] w-auto select-none"
            draggable={false}
          />
          <canvas
            ref={canvasRef}
            className={cn("absolute inset-0 h-full w-full touch-none opacity-55", erase ? "cursor-cell" : "cursor-crosshair")}
            onPointerDown={down}
            onPointerMove={move}
            onPointerUp={up}
            onPointerLeave={up}
          />
        </div>
        <DialogFooter className="gap-2">
          <span className="mr-auto self-center text-xs text-muted-foreground">
            {size.width ? `${size.width}×${size.height}` : ""}
          </span>
          <Button variant="ghost" onClick={onClose}>{tr("Annulla")}</Button>
          <Button onClick={() => void save()} disabled={!painted || saving}>
            {saving ? <LoaderCircle className="animate-spin" /> : null}{" "}{tr("Usa questa zona")}</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

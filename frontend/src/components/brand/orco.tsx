import Image from "next/image";

const SIZE = { coordina: [752, 536], lavora: [540, 486], dorme: [540, 376] } as const;

/** La mascotte: coordina (primo avvio, piano e sintesi), lavora (agenti all'opera), dorme
 *  (niente da fare). Accompagna un testo che dice già lo stato, quindi per chi legge è decorativa. */
export function Orco({ pose, className }: { pose: keyof typeof SIZE; className?: string }) {
  const [width, height] = SIZE[pose];
  return <Image src={`/brand/orco-${pose}.svg`} width={width} height={height} alt="" unoptimized className={className} />;
}

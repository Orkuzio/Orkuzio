/**
 * Il volto di un agente: un orco della stessa famiglia della mascotte. Testa, orecchie e
 * zanne sono quelle del logo; pelle, capelli, sguardo e accessori vengono dal nome, quindi lo
 * stesso agente ha sempre la stessa faccia. Nessuna immagine da scaricare.
 */

const DARK = "#1b1c21";
const IVORY = "#fcf8ef";
/** [pelle, ombra]: il verde della mascotte e i suoi vicini. */
const SKIN = [
  ["#97c98c", "#5f8a5b"],
  ["#b9dc9f", "#7da169"],
  ["#74a877", "#456b4c"],
  ["#bcc777", "#80894a"],
  ["#84bfab", "#4f8375"],
];
const HAIR = ["#565368", "#6b4634", "#c8793f", "#e0b45c", "#d9d5cb", "#8d4a55"];

type Hair = "ciuffo" | "cresta" | "lunghi" | "chignon" | "ricci" | "corna";
/** Coordinate del logo: il viso va da 140 a 715, la fronte sta a 150. */
const STYLES: Record<Hair, { back?: string; front: string }> = {
  ciuffo: {
    front:
      "M186 214L200 140L292 34L448 52C446 44 435 39 414 10C455 19 500 39 533 68C533 49 530 34 523 21C560 30 590 48 612 66L658 140L672 214Q560 140 428 160Q290 140 186 214Z",
  },
  cresta: { front: "M322 150L300 20L372 62L392 -48L446 40L508 -40L510 62L574 28L536 150Q428 196 322 150Z" },
  lunghi: {
    back: "M428 -6C210 -6 122 130 118 330L84 690H270V200H586V690H772L738 330C734 130 646 -6 428 -6Z",
    front: "M172 330C160 90 230 10 428 10S696 90 684 330Q640 190 470 112Q400 220 172 330Z",
  },
  chignon: {
    back: "M428 -70a104 92 0 1 1 0 184a104 92 0 1 1 0-184Z",
    front: "M176 270C170 90 262 30 428 30S686 90 680 270Q600 138 428 138T176 270Z",
  },
  ricci: {
    front:
      "M176 270C108 236 122 152 180 146C164 74 246 30 296 62C324 -4 412 -8 440 36C480 -10 566 6 574 66C640 44 700 100 676 156C734 170 740 242 680 270Q656 176 566 164Q500 198 428 164Q350 198 290 164Q204 180 176 270Z",
  },
  corna: { front: "M214 172C160 130 150 56 178 -16C204 44 250 70 326 86ZM642 172C696 130 706 56 678 -16C652 44 606 70 530 86Z" },
};
const HAIR_STYLES = Object.keys(STYLES) as Hair[];

type Extra = "occhiali" | "barba" | "orecchino" | null;
type Look = "deciso" | "calmo" | "curioso";
const LOOKS: Look[] = ["deciso", "calmo", "curioso"];

/** Gli agenti predefiniti, scelti perché si distinguano: [pelle, colore dei capelli, taglio, sguardo, accessorio]. */
const PRESET: Record<string, [number, number, Hair, Look, Extra]> = {
  leo: [0, 2, "cresta", "deciso", null],
  max: [2, 0, "corna", "deciso", null],
  vera: [1, 3, "lunghi", "calmo", null],
  rita: [4, 5, "chignon", "curioso", "occhiali"],
  bruno: [2, 1, "ciuffo", "calmo", "barba"],
  ada: [3, 1, "lunghi", "curioso", "orecchino"],
  carla: [4, 0, "ricci", "calmo", "orecchino"],
  dario: [3, 0, "corna", "curioso", "barba"],
  otto: [0, 4, "ricci", "curioso", "occhiali"],
};

/** FNV-1a: piccolo, stabile, abbastanza sparso per scegliere i tratti. */
function hash(text: string): number {
  let h = 2166136261;
  for (const char of text) h = Math.imul(h ^ char.codePointAt(0)!, 16777619);
  return h >>> 0;
}

function traits(name: string): [number, number, Hair, Look, Extra] {
  const key = name.trim().toLowerCase();
  const h = hash(key);
  const style = HAIR_STYLES[(h >>> 9) % HAIR_STYLES.length];
  const extra = (h >>> 17) % 5;
  // La barba con i capelli lunghi o raccolti copre quasi tutto il viso: in piccolo non si legge.
  const beard = style !== "lunghi" && style !== "chignon";
  return (
    PRESET[key] ?? [
      h % SKIN.length,
      (h >>> 4) % HAIR.length,
      style,
      LOOKS[(h >>> 13) % LOOKS.length],
      extra === 0 ? "occhiali" : extra === 1 && beard ? "barba" : extra === 2 ? "orecchino" : null,
    ]
  );
}

const BROWS: Record<Look, string> = {
  deciso: "M222 226L390 262V306L216 276ZM634 226L466 262V306L640 276Z",
  calmo: "M232 236H386V274H232ZM470 236H624V274H470Z",
  curioso: "M222 226L390 262V306L216 276ZM466 214L630 190L638 232L470 254Z",
};

export function AgentFace({ name, shirt }: { name: string; shirt: string }) {
  const [skinIndex, hairIndex, style, look, extra] = traits(name);
  const [skin, shade] = SKIN[skinIndex];
  const hair = style === "corna" ? IVORY : HAIR[hairIndex];
  const { back, front } = STYLES[style];
  return (
    <svg viewBox="-22 -84 900 900" className="size-full" aria-hidden>
      <rect x="-22" y="-84" width="900" height="900" fill="#34353e" />
      {back ? <path d={back} fill={hair} /> : null}
      {/* La giacca scura della mascotte; camicia nel colore della sezione. */}
      <path d="M60 816Q84 668 250 632H606Q772 668 796 816Z" fill={DARK} />
      <path d="M262 620H594L428 816Z" fill={shirt} />
      <path d="M187 243C140 222 90 210 40 205L88 355L136 400L190 380ZM669 243C716 222 766 210 816 205L768 355L720 400L666 380Z" fill={skin} />
      <path d="M90 253L190 290V350L144 344ZM766 253L666 290V350L712 344Z" fill={shade} />
      <path d="M200 157L292 60H564L656 157L676 298L713 505Q714 533 698 548L602 630Q588 640 570 640H290Q272 640 258 630L160 548Q140 530 143 505L180 298Z" fill={skin} />
      {extra === "barba" ? (
        <path d="M160 410L143 505Q140 530 160 548L250 640L330 676L428 720L526 676L606 640L698 548Q714 533 713 505L696 410Q640 380 590 376H266Q216 380 160 410Z" fill={HAIR[hairIndex]} />
      ) : null}
      <path d={front} fill={hair} />
      <path d={BROWS[look]} fill={DARK} />
      <path d="M288 342a33 42 0 1 0 66 0a33 42 0 1 0-66 0ZM502 342a33 42 0 1 0 66 0a33 42 0 1 0-66 0Z" fill={DARK} />
      <path d="M265 388L307 466Q428 482 549 466L591 388C634 420 650 460 648 499H554Q428 521 303 499H209C208 455 222 415 265 388Z" fill={DARK} />
      <path d="M263 396L307 503H226C224 460 239 424 263 396ZM593 396C617 424 632 460 630 503H549Z" fill={IVORY} />
      {extra === "occhiali" ? (
        <g fill="none" stroke={IVORY} strokeWidth="24">
          <circle cx="321" cy="338" r="84" />
          <circle cx="535" cy="338" r="84" />
          <path d="M405 330Q428 314 451 330" />
        </g>
      ) : null}
      {extra === "orecchino" ? <path d="M108 386a30 30 0 1 0 1 0ZM748 386a30 30 0 1 0 1 0Z" fill="none" stroke="#e8b84e" strokeWidth="18" /> : null}
    </svg>
  );
}

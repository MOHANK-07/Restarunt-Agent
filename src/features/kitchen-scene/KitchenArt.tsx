import { memo, type ReactNode, type Ref } from "react";
import { DrinkUnit, FryerUnit, GriddleUnit } from "./DishArt";
import type { DishSpec } from "./kitchenDishes";
import { BELL, COUNTER, KITCHEN_H, KITCHEN_W, PASS, STATIONS, Z, type StationId } from "./kitchenLayout";

/*
 * Original artwork of Baratie's kitchen in the restaurant's style: warm cream
 * walls, wood, brass and red accents, portholes onto the sea. Every SVG id is
 * prefixed "k-": pages hidden by Next's Activity stay in the document, so ids
 * must not clash with the restaurant floor's.
 */

interface SpriteProps {
  x: number;
  y: number;
  left: number;
  top: number;
  width: number;
  height: number;
  z: number;
  className?: string;
  children: ReactNode;
  data?: Record<string, string>;
  ref?: Ref<HTMLDivElement>;
}

/** An SVG drawn around a floor anchor at a fixed stacking level. */
export function KSprite({ x, y, left, top, width, height, z, className, children, data, ref }: SpriteProps) {
  const attributes = Object.fromEntries(Object.entries(data ?? {}).map(([key, value]) => [`data-${key}`, value]));
  return (
    <div
      ref={ref}
      className={`k-sprite ${className ?? ""}`}
      style={{ transform: `translate(${x + left}px, ${y + top}px)`, width, height, zIndex: z }}
      aria-hidden="true"
      {...attributes}
    >
      <svg viewBox={`${left} ${top} ${width} ${height}`} width={width} height={height}>
        {children}
      </svg>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Back wall and back counter (static)

function Porthole({ cx, cy }: { cx: number; cy: number }) {
  return (
    <g transform={`translate(${cx} ${cy})`}>
      <circle r={44} fill="#8C5A2B" />
      <circle r={40} fill="#C9963F" />
      <circle r={34} fill="url(#k-sea-sky)" />
      <clipPath id="k-port-clip">
        <circle r={34} />
      </clipPath>
      <g clipPath="url(#k-port-clip)">
        <circle cx={12} cy={-8} r={7} fill="#FFE7A8" />
        <path d="M-40,4 Q-30,0 -20,4 T0,4 T20,4 T40,4 L40,40 L-40,40 Z" fill="#3E8FB4" />
        <path className="k-waves" d="M-60,11 Q-50,8 -40,11 T-20,11 T0,11 T20,11 T40,11 T60,11" stroke="#9FD4E6" strokeWidth={1.6} fill="none" />
        <path className="k-waves slow" d="M-60,20 Q-50,17 -40,20 T-20,20 T0,20 T20,20 T40,20 T60,20" stroke="#7CC0DA" strokeWidth={1.4} fill="none" />
        <g className="k-gull">
          <path d="M-14,-14 q3,-3 6,0 q3,-3 6,0" stroke="#5A6770" strokeWidth={1.2} fill="none" strokeLinecap="round" />
        </g>
        <path d="M-26,-22 C-14,-34 6,-36 20,-28" stroke="rgba(255,255,255,0.55)" strokeWidth={4} fill="none" strokeLinecap="round" />
      </g>
      {[0, 60, 120, 180, 240, 300].map((angle) => (
        <circle key={angle} cx={Math.cos((angle * Math.PI) / 180) * 37} cy={Math.sin((angle * Math.PI) / 180) * 37} r={2} fill="#8C5A2B" />
      ))}
    </g>
  );
}

function PendantLamp({ x, drop }: { x: number; drop: number }) {
  return (
    <g className="k-lamp" style={{ transformOrigin: `${x}px 0px` }}>
      <path d={`M${x},0 L${x},${drop}`} stroke="#4A3022" strokeWidth={1.6} />
      <path d={`M${x - 15},${drop + 16} Q${x - 13},${drop} ${x},${drop} Q${x + 13},${drop} ${x + 15},${drop + 16} Z`} fill="#E64A35" />
      <path d={`M${x - 15},${drop + 16} L${x + 15},${drop + 16}`} stroke="#C83927" strokeWidth={2} />
      <ellipse cx={x} cy={drop + 17} rx={6} ry={3} fill="#FFE9B0" />
      <ellipse cx={x} cy={drop + 44} rx={50} ry={36} fill="url(#k-lamp-glow)" />
    </g>
  );
}

function Hood() {
  return (
    <g>
      <path d="M226,16 L506,16 L538,124 L194,124 Z" fill="url(#k-copper)" />
      <path d="M226,16 L246,16 L216,124 L194,124 Z" fill="#E7A25F" opacity={0.45} />
      {[0, 1, 2, 3, 4, 5].map((i) => (
        <path key={i} d={`M${282 + i * 34},40 L${282 + i * 34},92`} stroke="#9A5228" strokeWidth={3} strokeLinecap="round" opacity={0.45} />
      ))}
      <rect x={186} y={122} width={360} height={14} rx={4} fill="#B9C1C7" />
      <rect x={186} y={122} width={360} height={4} rx={2} fill="#E3E8EB" />
      <rect x={206} y={136} width={320} height={4} rx={2} fill="#FFF3CF" />
      <path d="M206,140 L526,140 L556,180 L176,180 Z" fill="#FFF3CF" opacity={0.18} />
    </g>
  );
}

function SpiceShelf() {
  const jars = ["#E9B44C", "#C8553D", "#6BA368", "#F2E2C4", "#9A3B1E", "#E0912F"];
  return (
    <g>
      <rect x={560} y={100} width={144} height={6} rx={2} fill="#8C5A2B" />
      <path d="M572,106 L578,116 M692,106 L686,116" stroke="#6E4127" strokeWidth={3} strokeLinecap="round" />
      {jars.map((fill, i) => (
        <g key={i} transform={`translate(${572 + i * 22} 100)`}>
          <rect x={-8} y={-24} width={16} height={24} rx={3} fill="rgba(255,255,255,0.55)" stroke="#D9CBB6" strokeWidth={0.8} />
          <rect x={-7} y={-16} width={14} height={15} rx={2} fill={fill} />
          <rect x={-8.5} y={-28} width={17} height={5} rx={1.6} fill="#7A4A2A" />
        </g>
      ))}
    </g>
  );
}

function Plaque() {
  return (
    <g>
      <path d="M752,40 L768,22 M832,40 L816,22 M768,22 L816,22" stroke="#4A3022" strokeWidth={1.2} fill="none" />
      <circle cx={792} cy={22} r={2.4} fill="#4A3022" />
      <rect x={732} y={40} width={120} height={54} rx={10} fill="#7A4A2A" />
      <rect x={737} y={45} width={110} height={44} rx={7} fill="#9A6337" stroke="#C9963F" strokeWidth={1.5} />
      <text x={792} y={68} textAnchor="middle" fontSize={20} fill="#FFF3DC" fontFamily="var(--font-display)" fontWeight={600}>
        Baratie
      </text>
      <text x={792} y={82} textAnchor="middle" fontSize={7.5} fill="#F5B942" fontFamily="var(--font-sans)" fontWeight={700} letterSpacing={2.4}>
        KITCHEN
      </text>
    </g>
  );
}

function UtensilRail() {
  return (
    <g>
      <rect x={576} y={164} width={214} height={5} rx={2.5} fill="#9AA3A9" />
      <circle cx={580} cy={166.5} r={4} fill="#7E878D" />
      <circle cx={786} cy={166.5} r={4} fill="#7E878D" />
      {/* ladle, spatula, whisk, sieve, small pan */}
      <g stroke="#8E959B" strokeLinecap="round" fill="none">
        <path d="M604,168 L604,210" strokeWidth={2.4} />
        <path d="M636,168 L636,204" strokeWidth={2.4} />
        <path d="M668,168 L668,192" strokeWidth={2} />
        <path d="M706,168 L706,186" strokeWidth={2} />
        <path d="M752,168 L752,180" strokeWidth={2.4} />
      </g>
      <ellipse cx={604} cy={214} rx={7} ry={5} fill="#C9CFD3" stroke="#8E959B" strokeWidth={1} />
      <rect x={629} y={203} width={14} height={18} rx={3} fill="#C9CFD3" stroke="#8E959B" strokeWidth={1} />
      <path d="M662,192 C658,208 678,208 674,192" stroke="#B9C1C7" strokeWidth={1.4} fill="none" />
      <path d="M664,192 C662,204 674,204 672,192" stroke="#B9C1C7" strokeWidth={1.2} fill="none" />
      <circle cx={706} cy={198} r={12} fill="none" stroke="#9AA3A9" strokeWidth={2} />
      <circle cx={706} cy={198} r={10} fill="#E9EDF0" opacity={0.6} />
      <path d="M698,192 L714,204 M714,192 L698,204" stroke="#B9C1C7" strokeWidth={0.8} />
      <circle cx={752} cy={198} r={18} fill="#3A3A3A" />
      <circle cx={752} cy={198} r={13} fill="#4A4646" />
      <path d="M742,190 C746,186 752,185 756,186" stroke="#6A6464" strokeWidth={2} fill="none" strokeLinecap="round" />
    </g>
  );
}

function TicketRail() {
  return (
    <g>
      <rect x={870} y={146} width={160} height={7} rx={3.5} fill="#B9C1C7" />
      <rect x={870} y={146} width={160} height={2.4} rx={1.2} fill="#E3E8EB" />
      {[890, 924, 958, 992].map((x) => (
        <circle key={x} cx={x} cy={153} r={2.4} fill="#8E959B" />
      ))}
      {/* the ticket printer */}
      <rect x={1028} y={112} width={58} height={50} rx={7} fill="#3A3F45" />
      <rect x={1032} y={116} width={50} height={8} rx={3} fill="#4C535A" />
      <rect x={1036} y={156} width={42} height={4} rx={2} fill="#1E2226" />
      <circle className="k-printer-led" cx={1078} cy={132} r={3} fill="#7FD3B0" />
      <text x={1050} y={144} textAnchor="middle" fontSize={7} fontWeight={700} fill="#C9CFD3" fontFamily="var(--font-sans)" letterSpacing={1}>
        ORDERS
      </text>
    </g>
  );
}

function BackCounter() {
  return (
    <g>
      <rect x={0} y={240} width={KITCHEN_W} height={52} fill="#EDE6DA" />
      <rect x={0} y={240} width={KITCHEN_W} height={4} fill="#D9D0C2" />
      <rect x={0} y={286} width={KITCHEN_W} height={6} fill="#C9C2B4" />
      <rect x={0} y={292} width={KITCHEN_W} height={40} fill="#8C552E" />
      {Array.from({ length: 14 }, (_, i) => (
        <g key={i}>
          <rect x={10 + i * 78} y={298} width={70} height={28} rx={3} fill="none" stroke="#6E4127" strokeWidth={1.4} />
          <rect x={41 + i * 78} y={302} width={8} height={2.6} rx={1.3} fill="#C9963F" />
        </g>
      ))}
      <rect x={0} y={330} width={KITCHEN_W} height={6} fill="rgba(90,45,18,0.25)" />

      {/* plate rack */}
      <g>
        <rect x={34} y={226} width={120} height={8} rx={3} fill="#8C5A2B" />
        <rect x={34} y={258} width={120} height={8} rx={3} fill="#8C5A2B" />
        <rect x={34} y={226} width={6} height={40} fill="#7A4A2A" />
        <rect x={148} y={226} width={6} height={40} fill="#7A4A2A" />
        {Array.from({ length: 9 }, (_, i) => (
          <ellipse key={i} cx={52 + i * 11.5} cy={244} rx={4} ry={17} fill="#FFFDF8" stroke="#E2D6C6" strokeWidth={0.9} />
        ))}
      </g>
      {/* tumblers and a cutlery jar */}
      <g>
        {[0, 1, 2].map((i) => (
          <path key={i} d={`M${174 + i * 15},264 L${176 + i * 15},244 L${186 + i * 15},244 L${188 + i * 15},264 Z`} fill="#CBD2D7" stroke="#9AA3A9" strokeWidth={0.8} />
        ))}
        <rect x={222} y={242} width={22} height={24} rx={4} fill="#C8553D" />
        <path d="M228,242 L226,226 M233,242 L234,222 M239,242 L242,228" stroke="#9AA3A9" strokeWidth={2} strokeLinecap="round" />
        <ellipse cx={226} cy={225} rx={2.4} ry={3} fill="#9AA3A9" />
      </g>
      {/* rice and dal tins */}
      {[0, 1, 2].map((i) => (
        <g key={i} transform={`translate(${350 + i * 40} 266)`}>
          <rect x={-16} y={-30} width={32} height={30} rx={4} fill="#D7DCE0" stroke="#9AA3A9" strokeWidth={0.8} />
          <rect x={-17} y={-33} width={34} height={6} rx={2} fill="#B9C1C7" />
          <rect x={-10} y={-20} width={20} height={9} rx={2} fill={["#F5E9D3", "#F2C94C", "#E8743B"][i]} />
        </g>
      ))}
      {/* cutting board with vegetables */}
      <g>
        <rect x={566} y={252} width={98} height={22} rx={5} fill="#C68A58" />
        <rect x={566} y={252} width={98} height={5} rx={2.5} fill="#D9A068" />
        <circle cx={588} cy={256} r={8} fill="#C2456B" />
        <path d="M588,248 L588,244" stroke="#4E9160" strokeWidth={2} strokeLinecap="round" />
        <circle cx={606} cy={258} r={7} fill="#E64A35" />
        <path d="M620,258 C628,252 638,252 646,258" stroke="#3E9A5E" strokeWidth={3} fill="none" strokeLinecap="round" />
        <path d="M624,262 C632,256 642,257 652,262" stroke="#C83927" strokeWidth={2.6} fill="none" strokeLinecap="round" />
        <path d="M612,268 L648,264" stroke="#9AA3A9" strokeWidth={3} strokeLinecap="round" />
        <path d="M648,264 L660,262" stroke="#4A3022" strokeWidth={4} strokeLinecap="round" />
      </g>
      {/* coconut basket */}
      <g>
        <path d="M694,266 L700,246 L760,246 L766,266 Z" fill="#B87A45" />
        <path d="M698,254 L762,254 M697,260 L763,260" stroke="#8C5A2B" strokeWidth={1.2} />
        <circle cx={716} cy={242} r={10} fill="#6E4127" />
        <circle cx={738} cy={240} r={11} fill="#7A4A2A" />
        <circle cx={752} cy={245} r={8} fill="#6E4127" />
      </g>
      {/* banana leaves */}
      <g>
        <path d="M790,266 C800,240 840,236 860,262 Z" fill="#4E9160" />
        <path d="M796,266 C810,248 838,246 852,264" stroke="#3E7B4F" strokeWidth={1.2} fill="none" />
      </g>
      {/* clean plates and cutlery */}
      <g>
        {[0, 1, 2, 3, 4].map((i) => (
          <ellipse key={i} cx={918} cy={264 - i * 3.4} rx={26} ry={8} fill="#FFFDF8" stroke="#E2D6C6" strokeWidth={0.9} />
        ))}
        <rect x={958} y={240} width={26} height={26} rx={4} fill="#9A6337" />
        <path d="M964,240 L962,224 M970,240 L971,222 M977,240 L979,226" stroke="#C9CFD3" strokeWidth={2} strokeLinecap="round" />
      </g>
      {/* spice tins */}
      {[0, 1, 2].map((i) => (
        <g key={i} transform={`translate(${1018 + i * 24} 266)`}>
          <rect x={-10} y={-22} width={20} height={22} rx={3} fill={["#C8553D", "#E9B44C", "#2F8F5B"][i]} />
          <rect x={-11} y={-25} width={22} height={5} rx={2} fill="#B9C1C7" />
        </g>
      ))}
    </g>
  );
}

/** Walls, back counter and floor. */
export const KitchenBackdrop = memo(function KitchenBackdrop() {
  return (
    <svg className="k-backdrop" viewBox={`0 0 ${KITCHEN_W} ${KITCHEN_H}`} width={KITCHEN_W} height={KITCHEN_H} aria-hidden="true">
      <defs>
        <linearGradient id="k-wall" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#F8EBDB" />
          <stop offset="1" stopColor="#F0DCC4" />
        </linearGradient>
        <linearGradient id="k-sea-sky" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#B6DDF0" />
          <stop offset="0.6" stopColor="#FBE3C6" />
          <stop offset="1" stopColor="#FBE3C6" />
        </linearGradient>
        <linearGradient id="k-copper" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#D98C4A" />
          <stop offset="0.55" stopColor="#C97A3B" />
          <stop offset="1" stopColor="#B5652E" />
        </linearGradient>
        <pattern id="k-tiles" width="28" height="16" patternUnits="userSpaceOnUse">
          <rect width="28" height="16" fill="#F7F3EC" />
          <path d="M0,0.5 L28,0.5 M0,8.5 L28,8.5 M0.5,0 L0.5,8 M14.5,8 L14.5,16" stroke="#E2DACD" strokeWidth={1} />
        </pattern>
        <pattern id="k-floor" width="56" height="56" patternUnits="userSpaceOnUse">
          <rect width="56" height="56" fill="#EBDAC4" />
          <rect width="28" height="28" fill="#DFB592" />
          <rect x="28" y="28" width="28" height="28" fill="#DFB592" />
          <path d="M0,0.5 L56,0.5 M0,28.5 L56,28.5 M0.5,0 L0.5,56 M28.5,0 L28.5,56" stroke="#CFA07C" strokeWidth={1} opacity={0.5} />
        </pattern>
        <pattern id="k-planks" width="240" height="44" patternUnits="userSpaceOnUse">
          <rect width="240" height="44" fill="#D9A26C" />
          <rect y="22" width="240" height="22" fill="#D49C66" />
          <path d="M0,0.5 L240,0.5 M0,22.5 L240,22.5" stroke="#B9814E" strokeWidth={1.2} />
          <path d="M80,0 L80,22 M200,0 L200,22 M30,22 L30,44 M150,22 L150,44" stroke="#BE8653" strokeWidth={1.2} />
        </pattern>
        <linearGradient id="k-floor-depth" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#5A2F14" stopOpacity={0.26} />
          <stop offset="0.2" stopColor="#5A2F14" stopOpacity={0.04} />
          <stop offset="1" stopColor="#5A2F14" stopOpacity={0.1} />
        </linearGradient>
        <radialGradient id="k-lamp-glow">
          <stop offset="0" stopColor="#FFE2A0" stopOpacity={0.55} />
          <stop offset="1" stopColor="#FFE2A0" stopOpacity={0} />
        </radialGradient>
        <radialGradient id="k-warm">
          <stop offset="0" stopColor="#FFE3B0" stopOpacity={0.35} />
          <stop offset="1" stopColor="#FFE3B0" stopOpacity={0} />
        </radialGradient>
      </defs>

      <rect x={0} y={0} width={KITCHEN_W} height={240} fill="url(#k-wall)" />
      <path
        d={`M0,30 ${Array.from({ length: 22 }, (_, i) => `Q${i * 50 + 25},24 ${(i + 1) * 50},30`).join(" ")}`}
        stroke="#E7CBAE"
        strokeWidth={2}
        fill="none"
      />
      <rect x={0} y={0} width={KITCHEN_W} height={16} fill="#7A4A2A" />
      <rect x={0} y={16} width={KITCHEN_W} height={4} fill="#5A3520" opacity={0.35} />
      <rect x={0} y={150} width={KITCHEN_W} height={90} fill="url(#k-tiles)" />
      <rect x={0} y={146} width={KITCHEN_W} height={5} fill="#B9C1C7" />

      <Porthole cx={92} cy={84} />
      <Hood />
      <SpiceShelf />
      <Plaque />
      <UtensilRail />
      <TicketRail />
      <PendantLamp x={904} drop={22} />
      <PendantLamp x={1004} drop={30} />

      <BackCounter />

      {/* Kitchen floor, then the restaurant floor in front of the line */}
      <rect x={0} y={336} width={KITCHEN_W} height={240} fill="url(#k-floor)" />
      <rect x={0} y={336} width={KITCHEN_W} height={240} fill="url(#k-floor-depth)" />
      <ellipse cx={560} cy={420} rx={520} ry={110} fill="url(#k-warm)" />
      <rect x={0} y={566} width={KITCHEN_W} height={74} fill="url(#k-planks)" />
      <rect x={0} y={566} width={KITCHEN_W} height={74} fill="rgba(90,45,18,0.06)" />
      <rect x={0} y={622} width={KITCHEN_W} height={18} fill="#8F5A33" />
      <rect x={0} y={620} width={KITCHEN_W} height={5} fill="#B07443" />
    </svg>
  );
});

// ---------------------------------------------------------------------------
// The cooking line and the pass (static, above the cooks' legs)

function Knob({ x }: { x: number }) {
  return (
    <g transform={`translate(${x} 536)`}>
      <circle r={5.4} fill="#3A3F45" />
      <circle r={3.6} fill="#5A6168" />
      <path d="M0,-3.4 L0,-1" stroke="#E3E8EB" strokeWidth={1.4} strokeLinecap="round" />
    </g>
  );
}

function Burner({ x, y, rx }: { x: number; y: number; rx: number }) {
  return (
    <g>
      <ellipse cx={x} cy={y + 4} rx={rx + 6} ry={(rx + 6) * 0.3} fill="rgba(40,30,20,0.2)" />
      <ellipse cx={x} cy={y} rx={rx} ry={rx * 0.3} fill="#2F3337" />
      <ellipse cx={x} cy={y - 1} rx={rx * 0.72} ry={rx * 0.21} fill="none" stroke="#4C535A" strokeWidth={2} />
    </g>
  );
}

export const KitchenCounter = memo(function KitchenCounter() {
  const top = COUNTER.back;
  const front = COUNTER.front;
  const floor = COUNTER.floor;
  return (
    <KSprite x={0} y={0} left={0} top={top - 6} width={KITCHEN_W} height={floor - top + 14} z={Z.counter} className="k-counter">
      <defs>
        <linearGradient id="k-line-top" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#DCD5C8" />
          <stop offset="1" stopColor="#ECE7DD" />
        </linearGradient>
        <linearGradient id="k-steel" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#C3CBD0" />
          <stop offset="1" stopColor="#E4E9EC" />
        </linearGradient>
      </defs>
      {/* line: stone top, wooden front with oven doors and knobs */}
      <rect x={COUNTER.left} y={top} width={PASS.left - COUNTER.left} height={front - top} fill="url(#k-line-top)" />
      <rect x={COUNTER.left} y={top} width={PASS.left - COUNTER.left} height={3} fill="#C9C2B4" />
      <rect x={COUNTER.left} y={front - 4} width={PASS.left - COUNTER.left} height={6} rx={2} fill="#C9C2B4" />
      <rect x={COUNTER.left} y={front + 2} width={PASS.left - COUNTER.left} height={floor - front - 2} fill="#8C552E" />
      <rect x={COUNTER.left} y={front + 2} width={PASS.left - COUNTER.left} height={4} fill="#6E4127" opacity={0.6} />
      {[
        [26, 120],
        [152, 200],
        [358, 160],
        [524, 132],
        [662, 98],
      ].map(([x, width]) => (
        <g key={x}>
          <rect x={x + 4} y={front + 12} width={width - 8} height={floor - front - 18} rx={4} fill="none" stroke="#6E4127" strokeWidth={1.6} />
          <rect x={x + width / 2 - 16} y={front + 18} width={32} height={3} rx={1.5} fill="#C9963F" />
        </g>
      ))}
      {[222, 288, 404, 470, 568, 616].map((x) => (
        <Knob key={x} x={x} />
      ))}
      {/* burners (the pans sit on them) */}
      <Burner x={STATIONS.tawa.x} y={490} rx={46} />
      <Burner x={STATIONS.stove.x - 40} y={496} rx={24} />
      <Burner x={STATIONS.stove.x + 42} y={492} rx={26} />
      <Burner x={STATIONS.fryer.x} y={492} rx={30} />

      {/* the pass: steel top, brass rail, dark wood front with its sign */}
      <rect x={PASS.left} y={top - 2} width={PASS.right - PASS.left} height={front - top + 4} fill="url(#k-steel)" />
      <rect x={PASS.left} y={top - 2} width={PASS.right - PASS.left} height={3} fill="#9AA3A9" />
      <rect x={PASS.left} y={front - 4} width={PASS.right - PASS.left} height={7} rx={3} fill="#C9963F" />
      <rect x={PASS.left} y={front + 3} width={PASS.right - PASS.left} height={floor - front - 3} fill="#6E4127" />
      <rect x={PASS.left - 3} y={top - 4} width={5} height={floor - top + 4} rx={2} fill="#5A3520" />
      <rect x={862} y={front + 14} width={124} height={24} rx={6} fill="#C9963F" />
      <rect x={865} y={front + 17} width={118} height={18} rx={4} fill="#7A4A2A" />
      <text x={924} y={front + 30} textAnchor="middle" fontSize={11} fontWeight={800} fill="#FFF3DC" fontFamily="var(--font-sans)" letterSpacing={3}>
        SERVICE
      </text>
      {/* clean plates waiting at the pass */}
      {[0, 1, 2].map((i) => (
        <ellipse key={i} cx={1062} cy={512 - i * 3} rx={18} ry={6} fill="#FFFDF8" stroke="#E2D6C6" strokeWidth={0.9} />
      ))}
      {/* heat-lamp strip along the back of the pass */}
      <rect x={PASS.left + 6} y={top - 1} width={PASS.right - PASS.left - 12} height={5} rx={2.5} fill="#E64A35" opacity={0.85} />
      <rect x={PASS.left + 6} y={top + 4} width={PASS.right - PASS.left - 12} height={10} fill="#FFB35C" opacity={0.16} />
      <rect x={0} y={floor} width={KITCHEN_W} height={6} fill="rgba(90,45,18,0.22)" />
    </KSprite>
  );
});

// ---------------------------------------------------------------------------
// Stations. Each has `data-station` and gets `data-state` (off, cooking,
// ready, served) and `--p` (cooking progress) from the director; every unit
// in a pan has `data-unit-dish` and is hidden once its dish is plated.

export interface StationUnitArt {
  dish: number;
  spec: DishSpec;
}

function Flames({ x, y, spread, count = 7 }: { x: number; y: number; spread: number; count?: number }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <g className="k-flames">
      {Array.from({ length: count }, (_, i) => {
        const fx = (i - (count - 1) / 2) * ((spread * 2) / (count - 1));
        const fy = Math.sqrt(Math.max(0, 1 - (fx / (spread * 1.08)) ** 2)) * spread * 0.3;
        return (
          <g key={i} transform={`translate(${fx.toFixed(1)} ${fy.toFixed(1)})`}>
            <g className="k-flame" style={{ animationDelay: `${-((i * 0.23) % 1)}s` }}>
              <path d="M-3.4,0 C-3.6,-5 -0.6,-7 0,-12 C1,-7 3.8,-5 3.4,0 Z" fill="#F5893B" />
              <path d="M-1.8,0 C-2,-3 -0.3,-4.4 0,-7.4 C0.6,-4.4 2.2,-3 1.8,0 Z" fill="#FFD166" />
              <path d="M-3.4,0 C-2,1.4 2,1.4 3.4,0" fill="#5DA9E9" />
            </g>
          </g>
        );
      })}
      </g>
    </g>
  );
}

function Steam({ x, y, scale = 1, className = "" }: { x: number; y: number; scale?: number; className?: string }) {
  return (
    <g className={`k-steam ${className}`} transform={`translate(${x} ${y}) scale(${scale})`}>
      {[0, 1, 2].map((i) => (
        <path
          key={i}
          className="k-steam-puff"
          style={{ animationDelay: `${i * 0.75}s` }}
          d={`M${(i - 1) * 9},0 C${(i - 1) * 9 - 7},-12 ${(i - 1) * 9 + 7},-20 ${(i - 1) * 9},-34`}
          stroke="rgba(255,255,255,0.9)"
          strokeWidth={4}
          strokeLinecap="round"
          fill="none"
        />
      ))}
    </g>
  );
}

function unitsFor(units: StationUnitArt[], limit: number) {
  return units.slice(0, limit);
}

function SteamerArt({ units }: { units: StationUnitArt[] }) {
  const idlis = unitsFor(units, 8);
  const ring = idlis.map((unit, i) => {
    const angle = (i / Math.max(1, idlis.length)) * Math.PI * 2 + 0.4;
    const r = idlis.length <= 1 ? 0 : idlis.length <= 4 ? 10 : 15;
    return { unit, x: Math.cos(angle) * r, y: Math.sin(angle) * r * 0.32 };
  });
  return (
    <g>
      <ellipse cx={0} cy={2} rx={40} ry={11} fill="rgba(40,30,20,0.22)" />
      <ellipse cx={0} cy={0} rx={34} ry={10} fill="#2F3337" />
      <Flames x={0} y={-2} spread={30} />
      <path d="M-30,-58 L-30,-6 C-30,2 30,2 30,-6 L30,-58 Z" fill="#C9D0D4" />
      <path d="M-30,-58 L-30,-6 C-30,2 -18,1.6 -16,1.4 L-16,-58 Z" fill="#E6EBEE" opacity={0.8} />
      <path d="M18,-58 L18,1 C24,0 30,-2 30,-6 L30,-58 Z" fill="#AEB7BD" />
      <path d="M-30,-40 C-30,-36 30,-36 30,-40 M-30,-23 C-30,-19 30,-19 30,-23" stroke="#9AA3A9" strokeWidth={1.6} fill="none" />
      <path d="M-30,-48 C-38,-48 -38,-38 -30,-38 M30,-48 C38,-48 38,-38 30,-38" stroke="#8E959B" strokeWidth={2.4} fill="none" />
      <ellipse cx={0} cy={-58} rx={30} ry={9} fill="#B9C1C7" />
      <g className="k-tray">
        <ellipse cx={0} cy={-58} rx={27} ry={7.6} fill="#E3E8EB" />
        {ring.map(({ unit, x, y }, i) => (
          <g key={i} data-unit-dish={unit.dish} className="k-unit">
            <ellipse cx={x} cy={-58 + y + 1} rx={5.6} ry={2} fill="rgba(60,40,20,0.12)" />
            <path d={`M${x - 5.4},${-58 + y} C${x - 5.4},${-62.4 + y} ${x + 5.4},${-62.4 + y} ${x + 5.4},${-58 + y} Z`} fill="#FFFAF0" stroke="#E6DCCB" strokeWidth={0.5} />
          </g>
        ))}
      </g>
      <g className="k-lid">
        <path d="M-31,-58 C-31,-78 31,-78 31,-58 C31,-54 -31,-54 -31,-58 Z" fill="#D7DCE0" />
        <path d="M-24,-64 C-18,-72 -6,-75 4,-75" stroke="#F2F5F7" strokeWidth={3} fill="none" strokeLinecap="round" />
        <rect x={-6} y={-82} width={12} height={7} rx={3} fill="#3A3F45" />
      </g>
    </g>
  );
}

function TawaArt({ units }: { units: StationUnitArt[] }) {
  const shown = unitsFor(units, 2);
  return (
    <g>
      <Flames x={0} y={6} spread={44} count={9} />
      <ellipse cx={0} cy={2} rx={76} ry={23} fill="#1E1C1B" />
      <ellipse cx={0} cy={0} rx={74} ry={21.5} fill="#2E2B2A" />
      <ellipse cx={0} cy={-0.6} rx={67} ry={18.6} fill="#3B3735" />
      <path d="M-52,-8 C-30,-16 20,-17 46,-10" stroke="#5A5552" strokeWidth={2.4} fill="none" strokeLinecap="round" opacity={0.7} />
      <rect x={-104} y={-4} width={32} height={7} rx={3.5} fill="#4A3022" />
      {shown.map((unit, i) => (
        <g key={i} data-unit-dish={unit.dish} className="k-unit" transform={`translate(${shown.length === 1 ? 0 : i === 0 ? -31 : 31} ${shown.length === 1 ? -1 : 0}) scale(${shown.length === 1 ? 1.15 : 0.95})`}>
          <GriddleUnit art={unit.spec.art} color={unit.spec.color} accent={unit.spec.accent} />
        </g>
      ))}
    </g>
  );
}

function StoveArt({ units }: { units: StationUnitArt[] }) {
  const pot = units.find((unit) => unit.spec.vessel !== "wok");
  const wok = units.find((unit) => unit.spec.vessel === "wok");
  return (
    <g>
      {/* pot (handi) on the left burner */}
      <g transform="translate(-40 4)">
        <g className={pot ? "k-flames-on" : "k-flames-off"}>
          <Flames x={0} y={-1} spread={20} count={5} />
        </g>
        <path d="M-25,-30 C-30,-14 -26,-2 -14,0 L14,0 C26,-2 30,-14 25,-30 Z" fill="#C97A3B" />
        <path d="M-25,-30 C-30,-14 -26,-2 -14,0 L-8,0 C-18,-4 -22,-16 -19,-30 Z" fill="#E7A25F" opacity={0.7} />
        <ellipse cx={0} cy={-30} rx={25} ry={7} fill="#9A5228" />
        <ellipse cx={0} cy={-30} rx={21} ry={5.4} fill="#5A3520" />
        {pot ? (
          <g data-unit-dish={pot.dish} className="k-unit">
            <ellipse cx={0} cy={-29.6} rx={20} ry={5} fill={pot.spec.color} />
            <g className="k-bubbles">
              <circle cx={-7} cy={-30} r={1.6} fill="#FFFFFF" opacity={0.55} />
              <circle cx={5} cy={-29} r={1.3} fill="#FFFFFF" opacity={0.55} />
              <circle cx={11} cy={-31} r={1} fill="#FFFFFF" opacity={0.55} />
            </g>
          </g>
        ) : null}
        <path d="M-27,-24 C-34,-24 -34,-16 -27,-16 M27,-24 C34,-24 34,-16 27,-16" stroke="#9A5228" strokeWidth={2.4} fill="none" />
      </g>
      {/* wok on the right burner */}
      <g transform="translate(42 0)">
        <g className={wok ? "k-flames-on" : "k-flames-off"}>
          <Flames x={0} y={-1} spread={22} count={5} />
        </g>
        <g className={wok ? "k-toss" : undefined}>
          <path d="M-30,-14 C-28,0 28,0 30,-14 Z" fill="#2E2B2A" />
          <ellipse cx={0} cy={-14} rx={30} ry={7} fill="#1E1C1B" />
          <ellipse cx={0} cy={-13.6} rx={26} ry={5.6} fill="#3B3735" />
          {wok ? (
            <g data-unit-dish={wok.dish} className="k-unit">
              <ellipse cx={0} cy={-13} rx={19} ry={4.2} fill={wok.spec.color} />
              <g fill={wok.spec.accent}>
                <circle cx={-8} cy={-14} r={1.6} />
                <circle cx={3} cy={-15} r={1.4} />
                <circle cx={10} cy={-12.6} r={1.3} />
              </g>
            </g>
          ) : null}
          <path d="M30,-15 L46,-19" stroke="#4A3022" strokeWidth={4} strokeLinecap="round" />
          <path d="M-30,-15 C-36,-17 -36,-11 -30,-11" stroke="#2E2B2A" strokeWidth={2} fill="none" />
        </g>
      </g>
    </g>
  );
}

const OIL_SPOTS = [
  [-17, -2],
  [1, -4.5],
  [18, -2],
  [-8, 3.5],
  [10, 3.5],
];

function FryerArt({ units }: { units: StationUnitArt[] }) {
  const shown = unitsFor(units, OIL_SPOTS.length);
  return (
    <g>
      <Flames x={0} y={4} spread={28} />
      <path d="M-46,-6 C-44,14 44,14 46,-6 Z" fill="#1E1C1B" />
      <ellipse cx={0} cy={-6} rx={46} ry={14} fill="#2E2B2A" />
      <ellipse cx={0} cy={-5} rx={40} ry={11} fill="#E9B44C" />
      <ellipse cx={-8} cy={-8} rx={20} ry={4} fill="#F6D27A" opacity={0.7} />
      <g className="k-oil-bubbles">
        {[
          [-26, -4],
          [-4, 0],
          [22, -6],
          [8, -9],
          [-16, 2],
          [28, 0],
        ].map(([x, y], i) => (
          <circle key={i} cx={x} cy={y} r={1.6} fill="#FFF3C8" style={{ animationDelay: `${-i * 0.17}s` }} />
        ))}
      </g>
      {shown.map((unit, i) => (
        <g key={i} data-unit-dish={unit.dish} className="k-unit" transform={`translate(${OIL_SPOTS[i][0]} ${OIL_SPOTS[i][1] - 5})`}>
          <FryerUnit art={unit.spec.art} color={unit.spec.color} />
        </g>
      ))}
      <path d="M-46,-8 C-54,-10 -54,-2 -46,-2 M46,-8 C54,-10 54,-2 46,-2" stroke="#2E2B2A" strokeWidth={2.4} fill="none" />
    </g>
  );
}

function DrinksArt({ units }: { units: StationUnitArt[] }) {
  const shown = unitsFor(units, 3);
  const offsets = [26, 6, -14];
  return (
    <g>
      {/* coffee filter and milk pot */}
      <g transform="translate(-40 -8)">
        <ellipse cx={0} cy={2} rx={12} ry={3.6} fill="rgba(60,40,20,0.18)" />
        <rect x={-10} y={-20} width={20} height={22} rx={3} fill="#C9D0D4" />
        <rect x={-9} y={-38} width={18} height={18} rx={3} fill="#D7DCE0" />
        <rect x={-5} y={-44} width={10} height={6} rx={2} fill="#9AA3A9" />
        <path d="M-10,-20 L10,-20" stroke="#9AA3A9" strokeWidth={1.4} />
      </g>
      <g transform="translate(-14 -16)">
        <path d="M-9,-4 C-10,6 10,6 9,-4 Z" fill="#B87333" />
        <ellipse cx={0} cy={-4} rx={9} ry={2.6} fill="#F4E9D8" />
      </g>
      <path className="k-stream" d={`M${offsets[0]},-56 L${offsets[0]},-22`} stroke="#C08048" strokeWidth={2.2} strokeLinecap="round" />
      {shown.map((unit, i) => (
        <g key={i} data-unit-dish={unit.dish} className="k-unit" transform={`translate(${offsets[i]} 8) scale(0.92)`}>
          <DrinkUnit art={unit.spec.art} color={unit.spec.color} accent={unit.spec.accent} />
        </g>
      ))}
    </g>
  );
}

/** One station as a sprite at its place on the line; tall ones stand in front of the cook. */
export function Station({ id, units, ref }: { id: StationId; units: StationUnitArt[]; ref?: Ref<HTMLDivElement> }) {
  const x = STATIONS[id].x;
  switch (id) {
    case "steamer":
      return (
        <KSprite x={x} y={500} left={-50} top={-90} width={100} height={104} z={Z.tall} className="k-station" data={{ station: id, state: "off" }} ref={ref}>
          <SteamerArt units={units} />
        </KSprite>
      );
    case "tawa":
      return (
        <KSprite x={x} y={488} left={-108} top={-40} width={196} height={70} z={Z.counter + 2} className="k-station" data={{ station: id, state: "off" }} ref={ref}>
          <TawaArt units={units} />
        </KSprite>
      );
    case "stove":
      return (
        <KSprite x={x} y={492} left={-84} top={-52} width={176} height={70} z={Z.counter + 2} className="k-station" data={{ station: id, state: "off" }} ref={ref}>
          <StoveArt units={units} />
        </KSprite>
      );
    case "fryer":
      return (
        <KSprite x={x} y={492} left={-58} top={-36} width={116} height={60} z={Z.counter + 2} className="k-station" data={{ station: id, state: "off" }} ref={ref}>
          <FryerArt units={units} />
        </KSprite>
      );
    case "drinks":
      return (
        <KSprite x={x} y={500} left={-56} top={-64} width={100} height={84} z={Z.counter + 2} className="k-station" data={{ station: id, state: "off" }} ref={ref}>
          <DrinksArt units={units} />
        </KSprite>
      );
  }
}

/** Steam rising in front of the cook from each station. */
export function StationSteam({ id, ref }: { id: StationId; ref?: Ref<HTMLDivElement> }) {
  const x = STATIONS[id].x;
  const at: Record<StationId, { x: number; y: number; scale: number }> = {
    steamer: { x, y: 420, scale: 1.2 },
    tawa: { x, y: 478, scale: 1.1 },
    stove: { x: x - 40, y: 462, scale: 1 },
    fryer: { x, y: 480, scale: 1 },
    drinks: { x: x + 20, y: 482, scale: 0.7 },
  };
  const spot = at[id];
  return (
    <KSprite x={spot.x} y={spot.y} left={-40} top={-70} width={80} height={76} z={Z.effects} className="k-fx" data={{ fx: id, state: "off" }} ref={ref}>
      <Steam x={0} y={0} scale={spot.scale} />
      {id === "stove" ? <Steam x={82} y={10} scale={0.8} className="k-steam-wok" /> : null}
    </KSprite>
  );
}

export function Bell({ ref }: { ref?: Ref<HTMLDivElement> }) {
  return (
    <KSprite x={BELL.x} y={BELL.y} left={-26} top={-34} width={52} height={42} z={Z.placedPlate + 1} className="k-bell" data={{ state: "idle" }} ref={ref}>
      <ellipse cx={0} cy={1.6} rx={13} ry={3.6} fill="rgba(60,40,20,0.2)" />
      <ellipse cx={0} cy={0} rx={12} ry={3.2} fill="#8C5A2B" />
      <g className="k-bell-dome">
        <path d="M-10,-1 C-10,-14 10,-14 10,-1 Z" fill="#E3B65C" />
        <path d="M-6,-4 C-6,-10 0,-12 3,-11" stroke="#FFE7A8" strokeWidth={1.6} fill="none" strokeLinecap="round" />
        <rect x={-1.8} y={-17} width={3.6} height={4} rx={1.4} fill="#C9963F" />
      </g>
      <g className="k-bell-ring" stroke="#F5B942" strokeWidth={1.8} strokeLinecap="round" fill="none">
        <path d="M-15,-16 L-19,-21 M15,-16 L19,-21 M0,-22 L0,-28" />
      </g>
    </KSprite>
  );
}

/** The order ticket: printed, then hung on the rail. Its text is decorative; the panel lists the order. */
export function Ticket({ table, lines, more, ref }: { table: string; lines: string[]; more: number; ref?: Ref<HTMLDivElement> }) {
  return (
    <div ref={ref} className="k-ticket" style={{ zIndex: 300 }} aria-hidden="true" data-state="hidden">
      <svg viewBox="-26 0 52 80" width={52} height={80}>
        <path d="M-24,0 L24,0 L24,72 L18,76 L12,72 L6,76 L0,72 L-6,76 L-12,72 L-18,76 L-24,72 Z" fill="#FFFDF6" stroke="#E2D6C6" strokeWidth={0.8} />
        <rect x={-4} y={-3} width={8} height={7} rx={1.5} fill="#8E959B" />
        <text x={0} y={17} textAnchor="middle" fontSize={11} fontWeight={800} fill="#27221F" fontFamily="var(--font-sans)">
          {table}
        </text>
        <path d="M-18,22 L18,22" stroke="#E64A35" strokeWidth={1.2} />
        {lines.slice(0, 5).map((line, i) => (
          <text key={i} x={-18} y={32 + i * 8.4} fontSize={6.4} fontWeight={600} fill="#4A413B" fontFamily="var(--font-sans)">
            {line.length > 15 ? `${line.slice(0, 14)}…` : line}
          </text>
        ))}
        {more > 0 ? (
          <text x={-18} y={32 + Math.min(5, lines.length) * 8.4} fontSize={6.4} fontWeight={700} fill="#756D66" fontFamily="var(--font-sans)">
            +{more} more
          </text>
        ) : null}
      </svg>
    </div>
  );
}

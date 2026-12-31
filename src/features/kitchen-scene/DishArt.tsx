import type { ReactNode } from "react";
import { countsPieces, PIECE_LIMIT, type DishArt, type DishSpec } from "./kitchenDishes";

/*
 * Original flat illustrations of Baratie's dishes, drawn around (0, 0): the
 * centre of the plate on the counter, seen from the same three-quarter view as
 * the restaurant. Plates are about 60 units wide.
 */

const PLATE = "#FFFDF8";
const PLATE_RIM = "#E2D6C6";
const STEEL = "#DCE1E4";
const STEEL_DARK = "#B9C1C7";
const LEAF = "#4E9160";
const LEAF_DARK = "#3E7B4F";
const SHADOW = "rgba(60,40,20,0.18)";

function Plate({ rx = 28, steel = false, leaf = false }: { rx?: number; steel?: boolean; leaf?: boolean }) {
  const ry = rx * 0.38;
  return (
    <g>
      <ellipse cx={0} cy={2.5} rx={rx + 1.5} ry={ry + 1.5} fill={SHADOW} />
      <ellipse cx={0} cy={0} rx={rx} ry={ry} fill={steel ? STEEL : PLATE} stroke={steel ? STEEL_DARK : PLATE_RIM} strokeWidth={0.9} />
      <ellipse cx={0} cy={0.6} rx={rx * 0.78} ry={ry * 0.74} fill={steel ? "#EEF1F3" : "#FFFFFF"} opacity={0.85} />
      {leaf ? (
        <g>
          <path d={`M${-rx * 0.86},0.5 C${-rx * 0.5},${-ry * 1.05} ${rx * 0.5},${-ry * 1.05} ${rx * 0.86},0.5 C${rx * 0.5},${ry * 1.05} ${-rx * 0.5},${ry * 1.05} ${-rx * 0.86},0.5 Z`} fill={LEAF} />
          <path d={`M${-rx * 0.8},0.5 L${rx * 0.8},0.5`} stroke={LEAF_DARK} strokeWidth={0.7} />
        </g>
      ) : null}
    </g>
  );
}

/** Small round bowl (katori) of sambar, chutney or curry. */
function Katori({ x, y, r = 6, fill, steel = true }: { x: number; y: number; r?: number; fill: string; steel?: boolean }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <path d={`M${-r},0 C${-r},${r * 0.9} ${r},${r * 0.9} ${r},0 Z`} fill={steel ? STEEL_DARK : "#C8553D"} />
      <ellipse cx={0} cy={0} rx={r} ry={r * 0.38} fill={steel ? STEEL : "#D9694F"} />
      <ellipse cx={0} cy={0.2} rx={r * 0.8} ry={r * 0.28} fill={fill} />
    </g>
  );
}

function Dollop({ x, y, fill, r = 3.6 }: { x: number; y: number; fill: string; r?: number }) {
  return <ellipse cx={x} cy={y} rx={r} ry={r * 0.62} fill={fill} />;
}

/** Positions for `n` small pieces on a plate, in rows from the back. */
function grid(n: number, spacing: number, rowGap: number): { x: number; y: number }[] {
  const rows = n <= 3 ? 1 : n <= 8 ? 2 : 3;
  const perRow = Math.ceil(n / rows);
  const points: { x: number; y: number }[] = [];
  for (let i = 0; i < n; i++) {
    const row = Math.floor(i / perRow);
    const inRow = Math.min(perRow, n - row * perRow);
    const col = i - row * perRow;
    points.push({ x: (col - (inRow - 1) / 2) * spacing + (row % 2 ? spacing * 0.25 : 0), y: (row - (rows - 1) / 2) * rowGap });
  }
  return points;
}

function Idli({ x, y }: { x: number; y: number }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={1.4} rx={6.6} ry={2.6} fill="rgba(60,40,20,0.12)" />
      <path d="M-6.4,0.6 C-6.4,-4.6 6.4,-4.6 6.4,0.6 C6.4,2.4 -6.4,2.4 -6.4,0.6 Z" fill="#FFFAF0" stroke="#E6DCCB" strokeWidth={0.6} />
      <ellipse cx={-1.6} cy={-1.9} rx={2.4} ry={0.9} fill="#FFFFFF" />
    </g>
  );
}

function Vada({ x, y, color }: { x: number; y: number; color: string }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={1.2} rx={7.6} ry={3} fill="rgba(60,40,20,0.14)" />
      <ellipse cx={0} cy={0} rx={7.4} ry={4.4} fill={color} />
      <ellipse cx={0} cy={-0.6} rx={5.8} ry={3.2} fill="#D99A44" opacity={0.7} />
      <ellipse cx={0} cy={-0.2} rx={2.2} ry={1.2} fill="#7A4A22" />
    </g>
  );
}

function Poori({ x, y, color }: { x: number; y: number; color: string }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={1.4} rx={9} ry={3} fill="rgba(60,40,20,0.12)" />
      <path d="M-9,0.8 C-9,-6.4 9,-6.4 9,0.8 C9,2.6 -9,2.6 -9,0.8 Z" fill={color} />
      <path d="M-5,-2.6 C-2,-4.4 2,-4.4 4.5,-3" stroke="#F8D98C" strokeWidth={1.4} fill="none" strokeLinecap="round" />
      <circle cx={3} cy={-1} r={0.8} fill="#C98A2E" />
    </g>
  );
}

function Flatbread({ x, y, color, accent, layered }: { x: number; y: number; color: string; accent: string; layered: boolean }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={0} rx={15} ry={5.6} fill={color} stroke={accent} strokeWidth={0.6} />
      {layered ? (
        <path d="M-9,0 C-9,-3 9,-3 9,0 C9,2.4 -6,2.4 -6,0 C-6,-1.6 6,-1.6 6,0 C6,1 -3,1 -3,0" stroke={accent} strokeWidth={0.8} fill="none" />
      ) : (
        <g fill={accent} opacity={0.7}>
          <ellipse cx={-6} cy={-1} rx={1.8} ry={0.8} />
          <ellipse cx={4} cy={-2} rx={1.4} ry={0.6} />
          <ellipse cx={7} cy={1.4} rx={1.6} ry={0.7} />
          <ellipse cx={-2} cy={2} rx={1.2} ry={0.5} />
        </g>
      )}
    </g>
  );
}

function Chunks({ color, accent, count = 9, spread = 15 }: { color: string; accent: string; count?: number; spread?: number }) {
  const spots = [
    [-8, -1, 4.4], [0, -3.2, 4.8], [8, -1.4, 4.2], [-4, 2, 4.6], [5, 2.2, 4.4], [-11, 2.6, 3.6], [11, 2.4, 3.6], [1, -6.4, 3.8], [-5.5, -5.5, 3.4],
  ];
  const scale = spread / 15;
  return (
    <g>
      {spots.slice(0, count).map(([x, y, r], i) => (
        <g key={i}>
          <ellipse cx={x * scale} cy={y * scale} rx={r} ry={r * 0.78} fill={color} />
          <ellipse cx={x * scale - r * 0.3} cy={y * scale - r * 0.3} rx={r * 0.4} ry={r * 0.25} fill="#FFFFFF" opacity={0.22} />
        </g>
      ))}
      <path d="M-6,-3 l2.5,-2 M3,0 l2.2,-2.4 M-1,3 l2,-2" stroke={accent} strokeWidth={1.6} strokeLinecap="round" />
    </g>
  );
}

function OnionRings() {
  return (
    <g fill="none" stroke="#F6E9F0" strokeWidth={1.1}>
      <ellipse cx={-17} cy={4} rx={4} ry={1.8} />
      <ellipse cx={-14} cy={6} rx={3} ry={1.4} />
    </g>
  );
}

function Lemon({ x, y }: { x: number; y: number }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <path d="M-4,0 A4,2.6 0 0 0 4,0 Z" fill="#F4E36A" stroke="#D9C43A" strokeWidth={0.6} />
    </g>
  );
}

function RiceMound({ color, accent, rx = 18, topping }: { color: string; accent: string; rx?: number; topping?: ReactNode }) {
  return (
    <g>
      <path d={`M${-rx},1 C${-rx},${-rx * 0.62} ${rx},${-rx * 0.62} ${rx},1 C${rx},3 ${-rx},3 ${-rx},1 Z`} fill={color} />
      <g fill={accent}>
        <circle cx={-8} cy={-3} r={1.2} />
        <circle cx={-2} cy={-6} r={1.1} />
        <circle cx={5} cy={-4} r={1.3} />
        <circle cx={10} cy={-1} r={1} />
        <circle cx={-12} cy={0} r={1} />
        <circle cx={1} cy={-1} r={1.2} />
      </g>
      <g fill="#FFFFFF" opacity={0.5}>
        <ellipse cx={-5} cy={-7} rx={1.6} ry={0.6} />
        <ellipse cx={3} cy={-8} rx={1.4} ry={0.5} />
        <ellipse cx={8} cy={-5} rx={1.2} ry={0.5} />
      </g>
      {topping}
    </g>
  );
}

function Tumbler({ x = 0, y = 0, liquid, froth }: { x?: number; y?: number; liquid: string; froth: string }) {
  // The South Indian coffee set: a steel tumbler standing in its dabarah.
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={2.4} rx={11} ry={3.6} fill={SHADOW} />
      <path d="M-11,-2 C-11,3.4 11,3.4 11,-2 L9,-6 L-9,-6 Z" fill={STEEL_DARK} />
      <ellipse cx={0} cy={-6} rx={9.4} ry={2.8} fill={STEEL} />
      <path d="M-5.6,-6 L-4.6,-22 L4.6,-22 L5.6,-6 Z" fill="#CBD2D7" />
      <path d="M-4.4,-6 L-3.6,-21 L-2,-21 L-2.6,-6 Z" fill="#FFFFFF" opacity={0.45} />
      <ellipse cx={0} cy={-22} rx={4.6} ry={1.4} fill={liquid} />
      <ellipse cx={0} cy={-22.3} rx={3.4} ry={0.9} fill={froth} />
    </g>
  );
}

function Glass({ x = 0, y = 0, liquid, accent, straw = true }: { x?: number; y?: number; liquid: string; accent: string; straw?: boolean }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={1.5} rx={7} ry={2.4} fill={SHADOW} />
      {straw ? <path d="M2,-27 L4.5,-34 L7.5,-34" stroke={accent} strokeWidth={1.4} fill="none" strokeLinecap="round" /> : null}
      <path d="M-6.4,-26 L-5.2,0 C-5.2,1.6 5.2,1.6 5.2,0 L6.4,-26 Z" fill="rgba(230,243,242,0.75)" stroke="#BFDCDD" strokeWidth={0.7} />
      <path d="M-6,-21 L-5.1,-0.4 C-5,1 5,1 5.1,-0.4 L6,-21 Z" fill={liquid} />
      <ellipse cx={0} cy={-21} rx={6} ry={1.6} fill={liquid} />
      <ellipse cx={0} cy={-21} rx={6} ry={1.6} fill="#FFFFFF" opacity={0.25} />
      <path d="M-4.6,-19 L-3.9,-2" stroke="#FFFFFF" strokeWidth={1.1} opacity={0.5} strokeLinecap="round" />
    </g>
  );
}

function TeaCup({ x = 0, y = 0, liquid }: { x?: number; y?: number; liquid: string }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      <ellipse cx={0} cy={1.6} rx={11} ry={3.6} fill={SHADOW} />
      <ellipse cx={0} cy={0} rx={10.6} ry={3.6} fill={PLATE} stroke={PLATE_RIM} strokeWidth={0.6} />
      <path d="M-6.4,-12 L-5.2,-1 C-5.2,0.8 5.2,0.8 5.2,-1 L6.4,-12 Z" fill="rgba(235,244,244,0.85)" stroke="#BFDCDD" strokeWidth={0.6} />
      <path d="M-6,-9.6 L-5.1,-1 C-5,0.4 5,0.4 5.1,-1 L6,-9.6 Z" fill={liquid} />
      <ellipse cx={0} cy={-9.6} rx={6} ry={1.5} fill="#D9A26C" />
    </g>
  );
}

function Bowl({ fill, accent, r = 13, garnish }: { fill: string; accent: string; r?: number; garnish?: ReactNode }) {
  return (
    <g>
      <ellipse cx={0} cy={r * 0.62} rx={r + 2} ry={r * 0.34} fill={SHADOW} />
      <path d={`M${-r},0 C${-r},${r * 0.95} ${r},${r * 0.95} ${r},0 Z`} fill={STEEL_DARK} />
      <ellipse cx={0} cy={0} rx={r} ry={r * 0.38} fill={STEEL} />
      <ellipse cx={0} cy={0.4} rx={r * 0.84} ry={r * 0.29} fill={fill} />
      <path d={`M${-r * 0.4},-0.6 C${-r * 0.1},${-r * 0.18} ${r * 0.25},${-r * 0.16} ${r * 0.45},0.4`} stroke={accent} strokeWidth={1.2} fill="none" strokeLinecap="round" opacity={0.85} />
      {garnish}
    </g>
  );
}

/** One serving or plateful, without the "+N" / "×N" badge. */
function DishBody({ art, color, accent, count }: { art: DishArt; color: string; accent: string; count: number }) {
  switch (art) {
    case "idli":
      return (
        <g>
          <Plate rx={30} steel leaf />
          <Katori x={22} y={-6} r={6} fill="#D9822B" />
          {grid(count, 11.5, 6.4).map((p, i) => (
            <Idli key={i} x={p.x - 3} y={p.y + 0.5} />
          ))}
          <Dollop x={-24} y={3} fill="#F6F1E4" r={3.2} />
        </g>
      );
    case "dosa":
      return (
        <g>
          <Plate rx={28} />
          <Katori x={18} y={6} r={5} fill="#D9822B" />
          <Dollop x={-20} y={5} fill="#F6F1E4" />
          <Dollop x={-13} y={7} fill="#D9543A" r={2.8} />
          <g transform="rotate(-10)">
            <rect x={-30} y={-7} width={58} height={9} rx={4.5} fill={color} />
            <rect x={-30} y={-7} width={58} height={4} rx={2} fill="#F0BE68" />
            <path d="M-24,-4 l4,0 M-12,-5 l5,0 M2,-4 l5,0 M14,-5 l4,0" stroke={accent} strokeWidth={0.9} strokeLinecap="round" />
            <ellipse cx={27} cy={-2.5} rx={2.6} ry={4.4} fill="#D69A44" />
          </g>
        </g>
      );
    case "masala-dosa":
      return (
        <g>
          <Plate rx={28} />
          <Katori x={19} y={6} r={5} fill="#D9822B" />
          <Dollop x={-21} y={5} fill="#F6F1E4" />
          <Dollop x={-14} y={7} fill="#D9543A" r={2.8} />
          <path d="M-24,1 C-22,-14 18,-16 24,1 Z" fill={color} />
          <path d="M-16,1 C-12,-4 10,-5 16,1 Z" fill={accent} />
          <circle cx={-6} cy={-1} r={1.1} fill="#E8743B" />
          <circle cx={4} cy={-1.6} r={1} fill="#4E9160" />
          <path d="M-18,-6 C-10,-11 8,-12 18,-6" stroke="#F0C070" strokeWidth={1.2} fill="none" opacity={0.8} />
          <path d="M-24,1 L24,1" stroke="#C9822E" strokeWidth={1.2} />
        </g>
      );
    case "ghee-roast":
      return (
        <g>
          <Plate rx={28} />
          <Dollop x={-20} y={5} fill="#F6F1E4" />
          <Katori x={20} y={5} r={5} fill="#D9822B" />
          <path d="M-14,2 L0,-36 L14,2 C8,5 -8,5 -14,2 Z" fill={color} />
          <path d="M-8,1 L0,-30 L2,0 Z" fill={accent} opacity={0.7} />
          <path d="M-10,-6 L8,-6 M-6,-16 L5,-16" stroke="#B9701F" strokeWidth={0.8} opacity={0.7} />
        </g>
      );
    case "uttapam":
      return (
        <g>
          <Plate rx={28} />
          <Katori x={21} y={5} r={4.6} fill="#D9822B" />
          <ellipse cx={-2} cy={1.4} rx={20} ry={7.6} fill="#C98A3E" />
          <ellipse cx={-2} cy={-0.6} rx={20} ry={7.4} fill={color} />
          <g fill={accent}>
            <ellipse cx={-10} cy={-1} rx={2} ry={1} />
            <ellipse cx={0} cy={-3} rx={1.8} ry={0.9} />
            <ellipse cx={6} cy={1} rx={2} ry={1} />
            <ellipse cx={-4} cy={2.6} rx={1.6} ry={0.8} />
          </g>
          <g fill="#4E9160">
            <circle cx={-6} cy={-3.4} r={0.9} />
            <circle cx={9} cy={-2} r={0.9} />
            <circle cx={2} cy={2} r={0.8} />
          </g>
        </g>
      );
    case "parotta":
    case "chapati":
      return (
        <g>
          <Plate rx={28} />
          <Katori x={20} y={5} r={5.4} fill={art === "parotta" ? "#C8692B" : "#D9A04A"} />
          {Array.from({ length: count }, (_, i) => (
            <Flatbread key={i} x={-5 + (i % 2) * 2} y={2 - i * 2.6} color={color} accent={accent} layered={art === "parotta"} />
          ))}
        </g>
      );
    case "pongal":
      return (
        <Bowl
          fill={color}
          accent="#FFF3C8"
          garnish={
            <g>
              <circle cx={-4} cy={-0.5} r={0.8} fill="#2A1E18" />
              <circle cx={3} cy={0.6} r={0.7} fill="#2A1E18" />
              <circle cx={6} cy={-0.8} r={0.7} fill="#2A1E18" />
              <path d="M-1,-1.4 a2.2,1.6 0 1 1 3,1" stroke={accent} strokeWidth={1.4} fill="none" />
            </g>
          }
        />
      );
    case "poori":
      return (
        <g>
          <Plate rx={30} />
          <Katori x={20} y={-5} r={6.4} fill={accent} />
          {grid(count, 12.5, 6).map((p, i) => (
            <Poori key={i} x={p.x - 4} y={p.y + 1} color={color} />
          ))}
        </g>
      );
    case "vada":
      return (
        <g>
          <Plate rx={28} />
          <Dollop x={20} y={4} fill="#F6F1E4" />
          <Katori x={19} y={-5} r={4.6} fill="#D9822B" />
          {grid(count, 13, 6).map((p, i) => (
            <Vada key={i} x={p.x - 5} y={p.y + 0.5} color={color} />
          ))}
        </g>
      );
    case "fritters":
      return (
        <g>
          <Plate rx={28} />
          <OnionRings />
          <Lemon x={17} y={4} />
          <g transform="translate(-1 -1)">
            <Chunks color={color} accent={accent} />
          </g>
        </g>
      );
    case "fish":
      return (
        <g>
          <Plate rx={29} />
          <OnionRings />
          <Lemon x={19} y={5} />
          {grid(count, 14, 6).map((p, i) => (
            <g key={i} transform={`translate(${p.x - 3} ${p.y}) rotate(-14)`}>
              <rect x={-7.5} y={-3.6} width={15} height={7.2} rx={3.4} fill={color} />
              <path d="M-4,-1.6 l2,3 M0,-2 l2,3 M4,-1.6 l1.6,2.6" stroke="#7A2A12" strokeWidth={1} strokeLinecap="round" />
            </g>
          ))}
        </g>
      );
    case "prawns":
      return (
        <g>
          <Plate rx={28} />
          <Lemon x={18} y={4} />
          {[
            [-9, -1, -20],
            [0, -3, 10],
            [8, 0, -30],
            [-3, 3, 30],
            [6, -5, 0],
          ].map(([x, y, r], i) => (
            <g key={i} transform={`translate(${x} ${y}) rotate(${r})`}>
              <path d="M-4,-2 A4.4,4.4 0 1 1 3.6,2.6" stroke={color} strokeWidth={3.2} fill="none" strokeLinecap="round" />
              <path d="M-4,-2 A4.4,4.4 0 1 1 3.6,2.6" stroke="#F6A06A" strokeWidth={1} fill="none" strokeLinecap="round" opacity={0.8} />
            </g>
          ))}
          <g fill={accent}>
            <circle cx={-5} cy={-4} r={0.8} />
            <circle cx={3} cy={1} r={0.8} />
            <circle cx={9} cy={-3} r={0.7} />
          </g>
        </g>
      );
    case "meals":
      return (
        <g>
          <ellipse cx={0} cy={3} rx={33} ry={12} fill={SHADOW} />
          <path d="M-34,1 C-26,-14 26,-15 34,-1 C26,13 -26,14 -34,1 Z" fill={LEAF} />
          <path d="M-33,1 L33,-1" stroke={LEAF_DARK} strokeWidth={0.8} />
          <path d="M-14,3 C-14,-7 4,-7 4,3 C4,5 -14,5 -14,3 Z" fill="#FFFDF6" />
          <Katori x={14} y={-5} r={5.4} fill={color} />
          <Katori x={22} y={3} r={5} fill="#D9822B" />
          <Katori x={8} y={5} r={4.4} fill="#F2E7C9" />
          <ellipse cx={-23} cy={-3} rx={7} ry={3} fill="#F4D9A0" />
          <circle cx={-22} cy={4} r={2} fill="#B8471F" />
        </g>
      );
    case "fried-rice":
      return (
        <g>
          <Plate rx={28} />
          <g transform="translate(-2 1)">
            <RiceMound color={color} accent={accent} />
          </g>
          <g stroke="#5FA36C" strokeWidth={1.2} strokeLinecap="round">
            <path d="M14,3 l4,-1.4" />
            <path d="M17,5 l3.4,-0.6" />
          </g>
        </g>
      );
    case "biryani": {
      const topping =
        accent === "#FFFDF6" ? (
          <g>
            <ellipse cx={-5} cy={-6} rx={4} ry={3} fill="#FFFDF6" stroke="#E6DCCB" strokeWidth={0.5} />
            <circle cx={-5} cy={-6} r={1.7} fill="#F2B33D" />
            <ellipse cx={5} cy={-4.5} rx={4} ry={3} fill="#FFFDF6" stroke="#E6DCCB" strokeWidth={0.5} />
            <circle cx={5} cy={-4.5} r={1.7} fill="#F2B33D" />
          </g>
        ) : accent === "#A8521F" ? (
          <g transform="translate(2 -6) rotate(-24)">
            <ellipse cx={0} cy={0} rx={6} ry={4} fill={accent} />
            <rect x={4} y={-1} width={7} height={2.2} rx={1} fill="#F3E3C8" />
          </g>
        ) : accent === "#6B3A22" ? (
          <g fill={accent}>
            <rect x={-6} y={-8} width={5} height={4} rx={1.4} />
            <rect x={2} y={-7} width={5} height={4} rx={1.4} />
          </g>
        ) : (
          <g>
            <circle cx={-4} cy={-6} r={1.3} fill="#5FA36C" />
            <rect x={2} y={-7} width={3} height={1.6} rx={0.6} fill="#E8743B" />
          </g>
        );
      return (
        <g>
          <Plate rx={29} />
          <Katori x={21} y={4} r={5.2} fill="#FBF6EA" />
          <g transform="translate(-4 1)">
            <RiceMound color="#FBF1DA" accent="#E8A33C" topping={topping} />
            <path d="M-12,-3 C-7,-6 -3,-1 2,-4" stroke={color} strokeWidth={3} fill="none" strokeLinecap="round" opacity={0.85} />
          </g>
          <path d="M-24,5 a3,1.6 0 1 1 5,1" stroke="#C2456B" strokeWidth={1} fill="none" />
        </g>
      );
    }
    case "curry":
      return (
        <Bowl
          fill={color}
          accent="#FFF4DC"
          garnish={
            <g fill={accent}>
              <rect x={-6} y={-1.6} width={3.4} height={2.6} rx={0.6} />
              <rect x={1} y={-0.6} width={3.4} height={2.6} rx={0.6} />
              <rect x={5} y={-2.4} width={3} height={2.2} rx={0.6} />
              <circle cx={-1} cy={-2.4} r={0.9} fill="#4E9160" />
            </g>
          }
        />
      );
    case "payasam":
      return (
        <Bowl
          fill={color}
          accent="#FFFFFF"
          garnish={
            <g>
              <path d="M-4,-0.6 a2,1.4 0 1 1 2.6,0.8" stroke={accent} strokeWidth={1.3} fill="none" />
              <circle cx={3} cy={0} r={1} fill="#6B2A3A" />
              <circle cx={6} cy={-1.4} r={0.9} fill="#6B2A3A" />
            </g>
          }
        />
      );
    case "coffee":
      return <Tumbler liquid={color} froth={accent} />;
    case "tea":
      return <TeaCup liquid={color} />;
    case "glass":
      return <Glass liquid={color} accent={accent} />;
    case "ice-cream":
      return (
        <g>
          <ellipse cx={0} cy={3} rx={12} ry={3.6} fill={SHADOW} />
          <path d="M-10,-4 C-10,4 10,4 10,-4 Z" fill={STEEL_DARK} />
          <rect x={-3} y={1} width={6} height={3} fill={STEEL_DARK} />
          <ellipse cx={0} cy={4} rx={6} ry={1.8} fill={STEEL} />
          <ellipse cx={0} cy={-4} rx={10} ry={3.2} fill={STEEL} />
          <circle cx={-3.6} cy={-8} r={5.4} fill={color} />
          <circle cx={3.8} cy={-8.6} r={5.4} fill={accent} />
          <circle cx={-5} cy={-10} r={1.4} fill="#FFFFFF" opacity={0.6} />
          <path d="M6,-16 L10,-6 L12,-7 Z" fill="#E7B566" />
        </g>
      );
    case "jamun":
      return (
        <Bowl
          fill="#E9B04A"
          accent="#F6CF7A"
          r={15}
          garnish={
            <g>
              {grid(count, 7.4, 3.2).map((p, i) => (
                <g key={i}>
                  <circle cx={p.x} cy={p.y - 1.4} r={3.4} fill={color} />
                  <circle cx={p.x - 1} cy={p.y - 2.6} r={1} fill="#FFFFFF" opacity={0.4} />
                </g>
              ))}
            </g>
          }
        />
      );
  }
}

/** Servings beyond these are summarised as "×N". */
const SERVING_COPIES: Partial<Record<DishArt, number>> = { coffee: 3, tea: 3, glass: 3, "ice-cream": 2, dosa: 2, "masala-dosa": 2, "ghee-roast": 2 };

/** How many pieces or servings a plate shows, and the badge for the rest. */
export function plateCounts(art: DishArt, pieces: number): { drawn: number; copies: number; badge: string | null } {
  if (countsPieces(art)) {
    const limit = PIECE_LIMIT[art] ?? pieces;
    const drawn = Math.min(pieces, limit);
    return { drawn, copies: 1, badge: pieces > drawn ? `+${pieces - drawn}` : null };
  }
  const copies = Math.min(pieces, SERVING_COPIES[art] ?? 1);
  return { drawn: 1, copies, badge: pieces > 1 ? `×${pieces}` : null };
}

/** A plated dish (or several servings side by side) with its count badge. */
export function PlatedDish({ spec, pieces }: { spec: Pick<DishSpec, "art" | "color" | "accent">; pieces: number }) {
  const { drawn, copies, badge } = plateCounts(spec.art, pieces);
  const step = spec.art === "coffee" || spec.art === "tea" || spec.art === "glass" ? 15 : 8;
  return (
    <g>
      {Array.from({ length: copies }, (_, i) => {
        const offset = (i - (copies - 1) / 2) * step;
        // Several dosas or drinks overlap a little, the back ones higher up.
        return (
          <g key={i} transform={`translate(${offset} ${copies > 1 && step === 8 ? -i * 5 : 0})`}>
            <DishBody art={spec.art} color={spec.color} accent={spec.accent} count={drawn} />
          </g>
        );
      })}
      {badge ? (
        <g transform="translate(24 -24)" className="k-badge">
          <rect x={-11} y={-8} width={22} height={15} rx={7.5} fill="#27221F" opacity={0.86} />
          <text x={0} y={3.2} textAnchor="middle" fontSize={10} fontWeight={800} fill="#FFFFFF" fontFamily="var(--font-sans)">
            {badge}
          </text>
        </g>
      ) : null}
    </g>
  );
}

// ---------------------------------------------------------------------------
// In the pans

/** A dosa, uttapam or flatbread on the griddle: batter spreads, then browns, then is folded. */
export function GriddleUnit({ art, color, accent }: { art: DishArt; color: string; accent: string }) {
  const batter = art === "parotta" || art === "chapati" ? "#F3E2BE" : "#F6EEDB";
  const rx = art === "uttapam" ? 22 : art === "parotta" || art === "chapati" ? 20 : 27;
  const ry = rx * 0.34;
  const folds = art === "dosa" || art === "masala-dosa" || art === "ghee-roast";
  return (
    <g>
      <g className={folds ? "k-spread k-foldable" : "k-spread"}>
        <ellipse cx={0} cy={0} rx={rx} ry={ry} fill={batter} />
        <ellipse className="k-brown" cx={0} cy={0} rx={rx} ry={ry} fill={color} />
        <g className="k-brown">
          {art === "uttapam" ? (
            <g fill={accent}>
              <ellipse cx={-8} cy={-1} rx={2} ry={1} />
              <ellipse cx={4} cy={-2} rx={2} ry={1} />
              <ellipse cx={8} cy={1.6} rx={1.8} ry={0.9} />
              <circle cx={-2} cy={2} r={0.9} fill="#4E9160" />
            </g>
          ) : art === "parotta" ? (
            <path d="M-11,0 C-11,-3.6 11,-3.6 11,0 C11,3 -7,3 -7,0 C-7,-2 7,-2 7,0" stroke={accent} strokeWidth={0.9} fill="none" />
          ) : art === "chapati" ? (
            <g fill={accent} opacity={0.7}>
              <ellipse cx={-6} cy={-1} rx={1.8} ry={0.8} />
              <ellipse cx={5} cy={1.4} rx={1.6} ry={0.7} />
            </g>
          ) : (
            <path d={`M${-rx * 0.6},${-ry * 0.2} C${-rx * 0.2},${-ry * 0.8} ${rx * 0.3},${-ry * 0.7} ${rx * 0.6},${-ry * 0.1} M${-rx * 0.5},${ry * 0.4} C${-rx * 0.1},${ry * 0.1} ${rx * 0.3},${ry * 0.3} ${rx * 0.55},${ry * 0.45}`} stroke={accent} strokeWidth={0.8} fill="none" opacity={0.8} />
          )}
        </g>
      </g>
      {folds ? (
        <g className="k-fold">
          <path d={`M${-rx},0 C${-rx * 0.9},${-ry * 2.4} ${rx * 0.9},${-ry * 2.4} ${rx},0 Z`} fill={color} />
          {art === "masala-dosa" ? <path d={`M${-rx * 0.6},0 C${-rx * 0.4},${-ry} ${rx * 0.4},${-ry} ${rx * 0.6},0 Z`} fill={accent} /> : null}
          <path d={`M${-rx},0 L${rx},0`} stroke="#B9701F" strokeWidth={1} />
        </g>
      ) : null}
    </g>
  );
}

/** Something frying in the kadai: pale, then golden. */
export function FryerUnit({ art, color }: { art: DishArt; color: string }) {
  const shape = (fill: string) => {
    switch (art) {
      case "vada":
        return (
          <g>
            <ellipse cx={0} cy={0} rx={6.6} ry={3.6} fill={fill} />
            <ellipse cx={0} cy={-0.2} rx={2} ry={1} fill="#8A5A2B" />
          </g>
        );
      case "poori":
        return <path d="M-7,0.6 C-7,-5 7,-5 7,0.6 C7,2 -7,2 -7,0.6 Z" fill={fill} />;
      case "fish":
        return <rect x={-6.5} y={-2.8} width={13} height={5.6} rx={2.8} fill={fill} transform="rotate(-10)" />;
      default:
        return (
          <g fill={fill}>
            <ellipse cx={-2.6} cy={0} rx={3.6} ry={2.6} />
            <ellipse cx={2.8} cy={-0.8} rx={3.2} ry={2.4} />
          </g>
        );
    }
  };
  return (
    <g className="k-fry">
      {shape("#EED9A8")}
      <g className="k-brown">{shape(color)}</g>
    </g>
  );
}

/** A drink or dessert being filled at the drinks counter. */
export function DrinkUnit({ art, color, accent }: { art: DishArt; color: string; accent: string }) {
  switch (art) {
    case "coffee":
      return <Tumbler liquid={color} froth={accent} />;
    case "tea":
      return <TeaCup liquid={color} />;
    case "glass":
      return (
        <g>
          <path d="M-6.4,-26 L-5.2,0 C-5.2,1.6 5.2,1.6 5.2,0 L6.4,-26 Z" fill="rgba(230,243,242,0.75)" stroke="#BFDCDD" strokeWidth={0.7} />
          <g className="k-fill">
            <path d="M-6,-21 L-5.1,-0.4 C-5,1 5,1 5.1,-0.4 L6,-21 Z" fill={color} />
          </g>
        </g>
      );
    case "ice-cream":
    case "jamun":
    case "payasam":
      return (
        <g transform="scale(0.8)">
          <PlatedDish spec={{ art, color, accent }} pieces={art === "jamun" ? 2 : 1} />
        </g>
      );
    default:
      return null;
  }
}

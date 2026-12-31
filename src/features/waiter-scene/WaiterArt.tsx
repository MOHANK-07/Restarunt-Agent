import type { ReactNode, Ref } from "react";
import { PlatedDish } from "@/features/kitchen-scene/DishArt";
import type { DishSpec } from "@/features/kitchen-scene/kitchenDishes";
import { STAFF_LOOKS } from "@/features/restaurant-scene/characterLooks";
import { CharacterArt, CHARACTER_VIEWBOX, type CharacterExtras } from "@/features/restaurant-scene/GuestCharacter";
import type { ServiceKind } from "@/types/assistantTurn";

/*
 * Original artwork for the waiter scene, drawn in the restaurant's style. The
 * waiter is the restaurant's own articulated character, dressed in his
 * waistcoat in every view. Items are drawn around (0, 0) at "plate" size
 * (about 60 units wide for a plate) and scaled by the director.
 */

const VEST = "#7A2E2E";
const VEST_SHADE = "#5F2222";

const WAITER_EXTRAS: CharacterExtras = {
  torso: {
    front: (
      <g>
        <path d="M-11.5,-43 L-5,-47 L0,-36 L5,-47 L11.5,-43 L10.6,-24 L-10.6,-24 Z" fill={VEST} />
        <path d="M-4,-47.5 L0,-45 L4,-47.5 L4,-43.5 L0,-46 L-4,-43.5 Z" fill="#1E1A1A" />
        <circle cx={0} cy={-31} r={0.9} fill="#F5B942" />
        <circle cx={0} cy={-27} r={0.9} fill="#F5B942" />
        <path d="M-9,-30 L-5,-30" stroke="#F5B942" strokeWidth={0.8} strokeLinecap="round" />
      </g>
    ),
    back: (
      <g>
        <path d="M-11.6,-44.5 C-8,-47.5 8,-47.5 11.6,-44.5 L10.8,-24 L-10.8,-24 Z" fill={VEST} />
        <path d="M-6,-27 L6,-27" stroke={VEST_SHADE} strokeWidth={1.6} strokeLinecap="round" />
        <circle cx={0} cy={-27} r={1.1} fill="#C9963F" />
      </g>
    ),
    side: (
      <g>
        <path d="M-6.8,-42 C-6.8,-46 -3,-47.4 1,-47.2 L4,-38 L7.2,-41 L7,-24 L-7,-24 Z" fill={VEST} />
        <path d="M2.4,-46.8 L6.6,-45.4 L4.6,-43.6 Z" fill="#1E1A1A" />
        <circle cx={5.4} cy={-31} r={0.8} fill="#F5B942" />
      </g>
    ),
  },
};

export function WaiterSprite({ ref }: { ref?: Ref<HTMLDivElement> }) {
  return (
    <div ref={ref} className="waiter-agent" data-facing="down" data-pose="stand" data-action="idle" data-tray="low" aria-hidden="true">
      <svg viewBox={CHARACTER_VIEWBOX} width={60} height={100} className="char-svg">
        <CharacterArt look={STAFF_LOOKS.waiter} extras={WAITER_EXTRAS} />
      </svg>
    </div>
  );
}

export function TraySprite({ ref }: { ref?: Ref<HTMLDivElement> }) {
  return (
    <div ref={ref} className="w-tray" data-pose="stand" aria-hidden="true">
      <svg viewBox="-20 -8 40 16" width={40} height={16}>
        <ellipse cx={0} cy={1.6} rx={16.5} ry={4.6} fill="rgba(60,40,20,0.16)" />
        <ellipse cx={0} cy={0.6} rx={16} ry={4.6} fill="#9AA3A9" />
        <ellipse cx={0} cy={0} rx={16} ry={4.6} fill="#D7DCE0" />
        <ellipse cx={0} cy={-0.2} rx={13.6} ry={3.6} fill="#E9EDF0" />
        <path d="M-10,-2.2 C-6,-3.4 2,-3.6 7,-2.8" stroke="#FFFFFF" strokeWidth={1} fill="none" strokeLinecap="round" opacity={0.8} />
      </svg>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Items

/** A glass of water; on the table its level follows `data-fill` (low until poured). */
function WaterGlass() {
  return (
    <g>
      <ellipse cx={0} cy={2} rx={9} ry={3} fill="rgba(60,40,20,0.16)" />
      <path d="M-8,-30 L-6.4,0 C-6.4,2 6.4,2 6.4,0 L8,-30 Z" fill="rgba(230,243,242,0.75)" stroke="#AFCFD1" strokeWidth={0.9} />
      <g className="w-level">
        <path d="M-7.6,-22 L-6.3,-0.6 C-6.2,1.2 6.2,1.2 6.3,-0.6 L7.6,-22 Z" fill="#9FD4E6" opacity={0.85} />
        <ellipse cx={0} cy={-22} rx={7.6} ry={2} fill="#C4E6F1" />
      </g>
      <path d="M-5.4,-26 L-4.4,-3" stroke="#FFFFFF" strokeWidth={1.4} opacity={0.6} strokeLinecap="round" />
      <ellipse cx={0} cy={-30} rx={8} ry={2.2} fill="none" stroke="#AFCFD1" strokeWidth={0.9} />
    </g>
  );
}

function Jug() {
  return (
    <g className="w-jug">
      <ellipse cx={0} cy={2} rx={14} ry={4} fill="rgba(60,40,20,0.16)" />
      <path d="M-11,-34 L-12,-2 C-12,2 12,2 12,-2 L11,-30 L16,-38 L-11,-38 Z" fill="#C9D0D4" stroke="#8E959B" strokeWidth={0.9} />
      <path d="M-9,-24 L-10,-3 C-10,0 10,0 10,-3 L9.4,-24 Z" fill="#9FD4E6" opacity={0.8} />
      <path d="M-7,-34 L-8,-6" stroke="#FFFFFF" strokeWidth={2} opacity={0.6} strokeLinecap="round" />
      <path d="M-11,-30 C-22,-30 -22,-8 -11,-10" stroke="#8E959B" strokeWidth={3} fill="none" />
      <path className="w-stream" d="M16,-38 C22,-34 22,-20 21,-4" stroke="#9FD4E6" strokeWidth={2.6} fill="none" strokeLinecap="round" />
    </g>
  );
}

function Tissues() {
  return (
    <g>
      <ellipse cx={0} cy={2} rx={22} ry={5} fill="rgba(60,40,20,0.16)" />
      <path d="M-20,-14 L20,-14 L20,0 L-20,0 Z" fill="#E9F2F7" stroke="#B7CBD6" strokeWidth={0.9} />
      <path d="M-20,-14 L-14,-20 L26,-20 L20,-14 Z" fill="#F6FAFC" stroke="#B7CBD6" strokeWidth={0.9} />
      <path d="M20,-14 L26,-20 L26,-6 L20,0 Z" fill="#CFE0EA" stroke="#B7CBD6" strokeWidth={0.9} />
      <path d="M-16,-7 C-10,-11 -4,-3 2,-7 C8,-11 12,-3 16,-7" stroke="#5BB8E0" strokeWidth={1.2} fill="none" />
      <path d="M-2,-18 C-6,-30 6,-34 8,-26 C12,-30 14,-22 8,-17 Z" fill="#FFFFFF" stroke="#DDE6EC" strokeWidth={0.8} />
    </g>
  );
}

function Cutlery() {
  return (
    <g>
      <ellipse cx={0} cy={2} rx={7} ry={3} fill="rgba(60,40,20,0.14)" />
      <g transform="rotate(-62)">
        <rect x={-21} y={-5.5} width={42} height={11} rx={5} fill="#FFFFFF" stroke="#E2D6C6" strokeWidth={0.8} />
        <rect x={-4} y={-6} width={8} height={12} rx={1.6} fill="#C8553D" />
        <path d="M21,-2.4 L31,-3 M21,2 L30,2.4" stroke="#B9C1C7" strokeWidth={2.4} strokeLinecap="round" />
        <path d="M-21,-1 L-30,-2" stroke="#B9C1C7" strokeWidth={3} strokeLinecap="round" />
      </g>
    </g>
  );
}

function Bill() {
  return (
    <g>
      <ellipse cx={0} cy={2} rx={22} ry={5} fill="rgba(60,40,20,0.16)" />
      <path d="M-20,-4 L18,-6 L22,0 L-16,2 Z" fill="#5A2A22" />
      <path d="M-19,-5 L17,-7 L20,-2 L-16,0 Z" fill="#7A3B2B" />
      <path d="M-10,-6 L-8,-24 L12,-25 L12,-7 Z" fill="#FFFDF6" stroke="#E2D6C6" strokeWidth={0.8} />
      <path d="M-6,-20 L8,-21 M-6,-16 L8,-16.6 M-6,-12 L4,-12.4" stroke="#B9A894" strokeWidth={1} />
      <path d="M-14,-3 L14,-4.6" stroke="#C9963F" strokeWidth={1} />
    </g>
  );
}

function Cloth() {
  return (
    <g className="w-cloth">
      <ellipse cx={0} cy={2} rx={16} ry={4} fill="rgba(60,40,20,0.14)" />
      <path d="M-16,-6 C-10,-12 6,-10 16,-6 C12,0 -8,2 -16,-6 Z" fill="#5BB8E0" />
      <path d="M-12,-6 L12,-6 M-10,-3 L10,-3" stroke="#FFFFFF" strokeWidth={1.2} opacity={0.7} />
    </g>
  );
}

export type ItemArtKind = "dish" | "glass" | "cutlery" | "tissues" | "bill" | "jug" | "cloth";

/** One item, drawn around its anchor; `data-state` and the scale come from the director. */
export function ItemSprite({
  art,
  dish,
  table = false,
  ref,
  id,
}: {
  art: ItemArtKind;
  dish?: { spec: DishSpec; pieces: number; foodId: string };
  table?: boolean;
  ref?: Ref<HTMLDivElement>;
  id: string;
}) {
  let body: ReactNode = null;
  switch (art) {
    case "dish":
      body = dish ? <PlatedDish spec={dish.spec} pieces={dish.pieces} /> : null;
      break;
    case "glass":
      body = <WaterGlass />;
      break;
    case "cutlery":
      body = <Cutlery />;
      break;
    case "tissues":
      body = <Tissues />;
      break;
    case "bill":
      body = <Bill />;
      break;
    case "jug":
      body = <Jug />;
      break;
    case "cloth":
      body = <Cloth />;
      break;
  }
  return (
    <div
      ref={ref}
      className={table ? "w-item w-table-item" : "w-item"}
      data-item={id}
      data-art={art}
      data-food-id={dish?.foodId}
      data-state={table ? "off" : "hidden"}
      aria-hidden="true"
    >
      <svg viewBox="-50 -66 100 84" width={100} height={84}>
        {body}
      </svg>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Effects and labels

function ServiceIcon({ kind }: { kind: ServiceKind | "delivery" | "smile" }) {
  const stroke = { stroke: "currentColor", strokeWidth: 2, fill: "none", strokeLinecap: "round" as const, strokeLinejoin: "round" as const };
  switch (kind) {
    case "delivery":
      return (
        <g {...stroke}>
          <path d="M4,16 L20,16 M6,16 C6,10 9,7 12,7 C15,7 18,10 18,16" />
          <path d="M12,5 L12,7" />
        </g>
      );
    case "water":
      return <path {...stroke} d="M7,5 L17,5 L15.5,19 L8.5,19 Z M8,10 L16,10" />;
    case "tissues":
      return <path {...stroke} d="M5,12 L19,12 L19,19 L5,19 Z M10,12 C9,7 13,5 14,9 C16,8 17,11 15,12" />;
    case "cutlery":
      return <path {...stroke} d="M8,4 L8,20 M6,4 L6,9 C6,11 10,11 10,9 L10,4 M16,20 L16,4 C19,6 19,11 16,12" />;
    case "cleaning":
      return <path {...stroke} d="M5,15 C8,11 14,11 19,15 C16,19 9,19 5,15 Z M14,4 L15,7 L18,8 L15,9 L14,12 L13,9 L10,8 L13,7 Z" />;
    case "bill":
      return <path {...stroke} d="M7,4 L17,4 L17,20 L14.5,18.5 L12,20 L9.5,18.5 L7,20 Z M10,9 L14,9 M10,13 L14,13" />;
    case "smile":
      return <path {...stroke} d="M12,3 A9,9 0 1 1 11.9,3 M8.5,14 C10,16.5 14,16.5 15.5,14 M9,9.5 L9,10 M15,9.5 L15,10" />;
  }
}

/** The notification above the waiter; the director sets its text, icon and position. */
export function Bubble({ ref }: { ref?: Ref<HTMLDivElement> }) {
  const icons: (ServiceKind | "delivery" | "smile")[] = ["delivery", "water", "tissues", "cutlery", "cleaning", "bill", "smile"];
  return (
    <div ref={ref} className="w-bubble" data-show="false" data-icon="delivery" aria-hidden="true">
      <span className="w-bubble-icon">
        <svg viewBox="0 0 24 24" width={18} height={18}>
          {icons.map((icon) => (
            <g key={icon} data-icon-for={icon}>
              <ServiceIcon kind={icon} />
            </g>
          ))}
        </svg>
      </span>
      <span />
    </div>
  );
}

export function PassBell({ x, y, ref }: { x: number; y: number; ref?: Ref<HTMLDivElement> }) {
  return (
    <div ref={ref} className="w-fx w-bell" data-state="idle" style={{ transform: `translate(${x}px, ${y}px)`, zIndex: 360 }} aria-hidden="true">
      <svg viewBox="-24 -30 48 30" width={48} height={30}>
        <g stroke="#F5B942" strokeWidth={2} strokeLinecap="round" fill="none">
          <path d="M-12,-14 L-18,-20 M12,-14 L18,-20 M0,-18 L0,-27" />
        </g>
      </svg>
    </div>
  );
}

export function Sparkle({ ref }: { ref?: Ref<HTMLDivElement> }) {
  const stars = [
    [-34, -8, 1],
    [-8, -18, 0.8],
    [22, -6, 1.1],
    [40, -16, 0.7],
    [4, 4, 0.9],
  ];
  return (
    <div ref={ref} className="w-fx w-sparkle" data-state="off" aria-hidden="true">
      <svg viewBox="-60 -30 120 46" width={120} height={46}>
        {stars.map(([x, y, s], i) => (
          <path
            key={i}
            className="w-star"
            style={{ animationDelay: `${i * 0.18}s` }}
            transform={`translate(${x} ${y}) scale(${s})`}
            d="M0,-7 L1.6,-1.6 L7,0 L1.6,1.6 L0,7 L-1.6,1.6 L-7,0 L-1.6,-1.6 Z"
            fill="#FFFFFF"
            stroke="#F5B942"
            strokeWidth={0.8}
          />
        ))}
      </svg>
    </div>
  );
}

/** "Table 3" over the guests' table. */
export function TableTag({ x, y, label }: { x: number; y: number; label: string }) {
  return (
    <div className="w-table-tag" style={{ transform: `translate(${x}px, ${y}px) translate(-50%, -100%)`, zIndex: 930 }} aria-hidden="true">
      {label}
    </div>
  );
}

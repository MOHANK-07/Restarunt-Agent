import { memo } from "react";
import { TABLE_IDS, type TableId } from "@/types/restaurant";
import { TABLE_POSITIONS } from "./restaurantLayout";
import { Sprite } from "./Sprite";

const WOOD = "#B0703F";
const WOOD_LIGHT = "#C98852";
const WOOD_DARK = "#7C4825";
const CUSHION = "#D9573E";
const CUSHION_LIGHT = "#E8775C";

function Plate({ cx, cy, rotate = 0 }: { cx: number; cy: number; rotate?: number }) {
  return (
    <g transform={`translate(${cx} ${cy}) rotate(${rotate})`}>
      <ellipse cx={0} cy={0.8} rx={11.5} ry={6.6} fill="rgba(80,40,15,0.18)" />
      <ellipse cx={0} cy={0} rx={11} ry={6.2} fill="#FFFDF8" stroke="#E6D9C8" strokeWidth={0.8} />
      <ellipse cx={0} cy={0} rx={6.8} ry={3.7} fill="#F6EEE2" />
      <path d="M-15,-3.6 L-15,3.6" stroke="#C9C2B8" strokeWidth={1.4} strokeLinecap="round" />
      <path d="M15,-3.6 L15,3.6" stroke="#C9C2B8" strokeWidth={1.4} strokeLinecap="round" />
    </g>
  );
}

/** A wooden table for four, with runner, place settings, a brass lamp and flowers. */
const TableArt = memo(function TableArt() {
  return (
    <>
      {/* front legs */}
      <rect x={-63} y={6} width={6} height={32} rx={2} fill={WOOD_DARK} />
      <rect x={57} y={6} width={6} height={32} rx={2} fill={WOOD_DARK} />
      <rect x={-46} y={8} width={4} height={22} rx={2} fill="#6A3C1E" opacity={0.7} />
      <rect x={42} y={8} width={4} height={22} rx={2} fill="#6A3C1E" opacity={0.7} />
      {/* thickness + top */}
      <rect x={-70} y={-54} width={140} height={68} rx={14} fill={WOOD_DARK} />
      <rect x={-70} y={-62} width={140} height={68} rx={14} fill="url(#table-top)" />
      <rect x={-64} y={-57} width={128} height={58} rx={10} fill="none" stroke="rgba(255,235,205,0.28)" strokeWidth={1.2} />
      <rect className="table-outline" x={-71.5} y={-63.5} width={143} height={79} rx={15} fill="none" stroke="#F5B942" strokeWidth={3} />
      {/* runner */}
      <path d="M-15,-62 L15,-62 L15,12 L11,15 L7,12 L3,15 L-1,12 L-5,15 L-9,12 L-13,15 L-15,12 Z" fill="#E9C9A0" />
      <path d="M-11.5,-62 L-11.5,11 M11.5,-62 L11.5,11" stroke="#C8553D" strokeWidth={1.6} opacity={0.75} />
      <path d="M-8,-62 L-8,11 M8,-62 L8,11" stroke="#FFF3E0" strokeWidth={0.9} opacity={0.7} />
      <Plate cx={0} cy={-49} />
      <Plate cx={0} cy={-6} />
      <Plate cx={-49} cy={-27} />
      <Plate cx={49} cy={-27} />
      {/* brass diya */}
      <g transform="translate(-30 -40)">
        <ellipse cx={0} cy={2.5} rx={6.5} ry={2.4} fill="rgba(80,40,15,0.22)" />
        <path d="M-6,-1 Q0,5 6,-1 Z" fill="#C9963F" />
        <ellipse cx={0} cy={-1} rx={6} ry={1.8} fill="#E3B65C" />
        <path className="flame" d="M0,-9 C2.6,-5.5 2.2,-2.4 0,-1.6 C-2.2,-2.4 -2.6,-5.5 0,-9 Z" fill="#FFB33B" />
      </g>
      {/* flower bowl */}
      <g transform="translate(30 -41)">
        <ellipse cx={0} cy={3} rx={6.5} ry={2.4} fill="rgba(80,40,15,0.22)" />
        <path d="M-6,-1 Q-5.5,5 0,5 Q5.5,5 6,-1 Z" fill="#3E7CA8" />
        <circle cx={-2.8} cy={-2.4} r={2.6} fill="#F59A23" />
        <circle cx={2.6} cy={-2.8} r={2.6} fill="#F7B733" />
        <circle cx={0} cy={-4.6} r={2.4} fill="#E8692B" />
        <circle cx={0} cy={-3} r={1} fill="#8A4B12" />
      </g>
    </>
  );
});

function ChairSeat() {
  return (
    <>
      <rect x={-16.5} y={-1} width={4} height={14} rx={1.5} fill={WOOD_DARK} />
      <rect x={12.5} y={-1} width={4} height={14} rx={1.5} fill={WOOD_DARK} />
      <rect x={-18} y={-6} width={36} height={7} rx={3} fill={WOOD_DARK} />
      <rect x={-18} y={-27} width={36} height={24} rx={6} fill={WOOD} />
      <rect x={-15} y={-25.5} width={30} height={19.5} rx={5} fill={CUSHION} />
      <rect x={-13} y={-24.5} width={22} height={6} rx={3} fill={CUSHION_LIGHT} opacity={0.6} />
    </>
  );
}

/** Chair north of a table: backrest away from the viewer. */
function ChairNorth() {
  return (
    <>
      <rect x={-16} y={-58} width={4.5} height={33} rx={2} fill={WOOD_DARK} />
      <rect x={11.5} y={-58} width={4.5} height={33} rx={2} fill={WOOD_DARK} />
      <rect x={-18} y={-61} width={36} height={9} rx={4.5} fill={WOOD_LIGHT} />
      <rect x={-12} y={-46} width={24} height={5} rx={2.5} fill={WOOD} />
      <ChairSeat />
    </>
  );
}

/** Backrest of a chair south of a table, drawn in front of the seated guest. */
function ChairSouthBack() {
  return (
    <>
      <rect x={-17} y={-34} width={4.5} height={47} rx={2} fill={WOOD_DARK} />
      <rect x={12.5} y={-34} width={4.5} height={47} rx={2} fill={WOOD_DARK} />
      <rect x={-18.5} y={-37} width={37} height={9.5} rx={4.75} fill={WOOD_LIGHT} />
      <rect x={-18.5} y={-31} width={37} height={3.5} rx={1.75} fill={WOOD} opacity={0.7} />
      <rect x={-13} y={-22} width={26} height={5} rx={2.5} fill={WOOD} />
    </>
  );
}

/** Chair beside a table. Backrest on the outer side (west when mirrored = false). */
function ChairSide({ mirrored }: { mirrored: boolean }) {
  return (
    <g transform={mirrored ? "scale(-1 1)" : undefined}>
      <rect x={-16} y={-27} width={32} height={24} rx={6} fill={WOOD} />
      <rect x={-13} y={-25.5} width={27} height={19.5} rx={5} fill={CUSHION} />
      <rect x={-11} y={-24.5} width={20} height={6} rx={3} fill={CUSHION_LIGHT} opacity={0.6} />
      <rect x={-16} y={-6} width={32} height={6} rx={3} fill={WOOD_DARK} />
      <rect x={-14.5} y={-1} width={4} height={14} rx={1.5} fill={WOOD_DARK} />
      <rect x={10.5} y={-1} width={4} height={14} rx={1.5} fill={WOOD_DARK} />
      {/* backrest panel */}
      <path d="M-21,-58 C-21,-61 -18,-62 -16,-61 L-13,-58 L-13,-3 L-21,-6 Z" fill={WOOD_DARK} />
      <path d="M-19,-56 L-15,-54 L-15,-8 L-19,-10 Z" fill={WOOD_LIGHT} opacity={0.75} />
      <path d="M-19,-44 L-15,-42 M-19,-32 L-15,-30 M-19,-20 L-15,-18" stroke={WOOD_DARK} strokeWidth={1.2} />
    </g>
  );
}

function TableGroup({ tableId, selected }: { tableId: TableId; selected: boolean }) {
  const { x, y } = TABLE_POSITIONS[tableId];
  return (
    <>
      <Sprite x={x} y={y - 58} depth={y - 72} left={-22} top={-64} width={44} height={80}>
        <ChairNorth />
      </Sprite>
      <Sprite x={x} y={y + 58} depth={y + 50} left={-22} top={-30} width={44} height={46}>
        <ChairSeat />
      </Sprite>
      <Sprite x={x} y={y + 58} depth={y + 72} left={-22} top={-40} width={44} height={56}>
        <ChairSouthBack />
      </Sprite>
      <Sprite x={x - 84} y={y + 2} depth={y + 1} left={-24} top={-64} width={46} height={80}>
        <ChairSide mirrored={false} />
      </Sprite>
      <Sprite x={x + 84} y={y + 2} depth={y + 1} left={-22} top={-64} width={46} height={80}>
        <ChairSide mirrored />
      </Sprite>
      <Sprite
        x={x}
        y={y}
        left={-76}
        top={-70}
        width={152}
        height={112}
        className={selected ? "table-sprite is-selected" : "table-sprite"}
      >
        <TableArt />
      </Sprite>
    </>
  );
}

/** All seven tables with their chairs, as depth-sorted sprites. */
export const RestaurantTables = memo(function RestaurantTables({ selectedTableId }: { selectedTableId: TableId | null }) {
  return (
    <>
      {TABLE_IDS.map((id) => (
        <TableGroup key={id} tableId={id} selected={id === selectedTableId} />
      ))}
    </>
  );
});

/** Floor-level glow under the selected (and hovered) table. */
export function TableHighlights({ selectedTableId, hoveredTableId }: { selectedTableId: TableId | null; hoveredTableId: TableId | null }) {
  return (
    <svg className="floor-highlights" viewBox="0 0 1000 900" width={1000} height={900} aria-hidden="true">
      <defs>
        <radialGradient id="seat-glow" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stopColor="#FFD36B" stopOpacity={0.75} />
          <stop offset="60%" stopColor="#F5B942" stopOpacity={0.35} />
          <stop offset="100%" stopColor="#F5B942" stopOpacity={0} />
        </radialGradient>
      </defs>
      {TABLE_IDS.map((id) => {
        const { x, y } = TABLE_POSITIONS[id];
        const state = id === selectedTableId ? "selected" : id === hoveredTableId ? "hovered" : "off";
        return (
          <g key={id} className="table-glow" data-state={state} transform={`translate(${x} ${y + 4})`}>
            <ellipse rx={150} ry={112} fill="url(#seat-glow)" />
            <ellipse className="table-glow-ring" rx={128} ry={96} fill="none" stroke="#F5B942" strokeWidth={3} strokeDasharray="10 9" />
          </g>
        );
      })}
    </svg>
  );
}

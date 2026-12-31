import type { CSSProperties, Ref } from "react";
import { STAFF_LOOKS, type CharacterLook } from "@/features/restaurant-scene/characterLooks";
import { CharacterArt, CHARACTER_VIEWBOX, type CharacterExtras } from "@/features/restaurant-scene/GuestCharacter";
import { COOK_BOX, type ChefId } from "./kitchenLayout";

/*
 * The kitchen brigade: the restaurant's head chef and two cooks, drawn with the
 * same articulated characters as the guests. The KitchenDirector moves them and
 * sets their facing, pose, action and tool; kitchen.css poses the joints.
 */

const COAT = "#FBFAF6";
const COAT_SHADE = "#E7E1D6";

export const COOK_LOOKS: Record<ChefId, CharacterLook> = {
  head: STAFF_LOOKS.chef,
  cookA: {
    skin: "#C98E62", skinShade: "#B47A50", hair: "#18110D", hairStyle: "bun",
    top: COAT, topShade: COAT_SHADE, accent: "#27864A", bottom: "#3A3636", bottomShade: "#2C2929", shoe: "#222",
    accessory: "earrings",
  },
  cookB: {
    skin: "#8E5B3C", skinShade: "#7A4B30", hair: "#120D0A", hairStyle: "short",
    top: COAT, topShade: COAT_SHADE, accent: "#F5B942", bottom: "#33384A", bottomShade: "#282C3B", shoe: "#1F1A18",
  },
};

const TOQUE = "M-10.5,-67 L-10,-75 C-15.5,-76 -15,-85 -8,-84.5 C-6,-90 4,-90.5 6,-85 C13,-86 15.5,-77 10,-75 L10.5,-67 Z";

function Toque({ dx = 0 }: { dx?: number }) {
  return (
    <g transform={`translate(${dx} 0)`}>
      <path d={TOQUE} fill="#FFFFFF" stroke="#E5DED5" strokeWidth={0.8} />
      <path d="M-4,-84 C-3,-80 -3,-76 -4,-72 M4,-84 C3.4,-80 3.4,-76 4,-72" stroke="#ECE6DD" strokeWidth={0.8} fill="none" />
      <rect x={-11} y={-69} width={22} height={4.5} rx={1.5} fill="#F1ECE4" />
    </g>
  );
}

function Bandana({ dx = 0, knot }: { dx?: number; knot?: "back" | "left" }) {
  return (
    <g transform={`translate(${dx} 0)`}>
      <path d="M-13,-61 C-13.6,-73 13.6,-73 13,-61 C8,-64.6 -8,-64.6 -13,-61 Z" fill="#E64A35" />
      <g fill="#FFE3C8">
        <circle cx={-6} cy={-67} r={0.9} />
        <circle cx={1} cy={-69} r={0.9} />
        <circle cx={7} cy={-66.4} r={0.9} />
      </g>
      {knot === "back" ? <path d="M-2,-60 L-6,-53 L-1,-55 Z M2,-60 L6,-53 L1,-55 Z" fill="#C83927" /> : null}
      {knot === "left" ? <path d="M-11,-62 L-17,-57 L-12,-56 Z" fill="#C83927" /> : null}
    </g>
  );
}

function Cap({ dx = 0 }: { dx?: number }) {
  return (
    <g transform={`translate(${dx} 0)`}>
      <path d="M-12.4,-63 C-13,-73 -6.6,-76.4 0,-76.4 C6.6,-76.4 13,-73 12.4,-63 Z" fill="#FFFFFF" stroke="#E5DED5" strokeWidth={0.7} />
      <rect x={-12.8} y={-65.6} width={25.6} height={3.6} rx={1.4} fill="#F1ECE4" />
    </g>
  );
}

function Apron({ color, view }: { color: string; view: "front" | "back" | "side" }) {
  if (view === "front") {
    return (
      <g>
        <path d="M-8.4,-39.5 L8.4,-39.5 L10.2,-23.6 L-10.2,-23.6 Z" fill={color} />
        <path d="M-6,-39.5 L-4.4,-47 M6,-39.5 L4.4,-47" stroke={color} strokeWidth={1.4} />
        <rect x={-3.6} y={-34} width={7.2} height={4} rx={1} fill="#000000" opacity={0.12} />
      </g>
    );
  }
  if (view === "back") {
    return (
      <g>
        <path d="M-10.6,-29.5 L10.6,-29.5" stroke={color} strokeWidth={1.8} />
        <path d="M0,-29.5 L-4,-25 M0,-29.5 L4,-25.4" stroke={color} strokeWidth={1.6} strokeLinecap="round" />
        <path d="M-7,-46 L7,-31 M7,-46 L-7,-31" stroke={color} strokeWidth={1.2} opacity={0.8} />
      </g>
    );
  }
  return <path d="M3,-40 L7.2,-40 L7,-23.4 L3.6,-23.4 Z" fill={color} />;
}

/** Tools in the front-view hands; kitchen.css shows the one for the current station. */
const RIGHT_HAND_TOOLS = (
  <>
    <g className="tool tool-ladle">
      <path d="M13.5,-25 L11.4,-8" stroke="#8E959B" strokeWidth={1.3} strokeLinecap="round" />
      <ellipse cx={11.2} cy={-7} rx={3.4} ry={1.7} fill="#C9CFD3" stroke="#8E959B" strokeWidth={0.6} />
    </g>
    <g className="tool tool-spoon">
      <path d="M13.5,-25 L12.2,-8.6" stroke="#A8683A" strokeWidth={1.8} strokeLinecap="round" />
      <ellipse cx={12} cy={-7.6} rx={2.2} ry={1.4} fill="#B87A45" />
    </g>
    <g className="tool tool-skimmer">
      <path d="M13.5,-25 L12,-9.4" stroke="#8E959B" strokeWidth={1.2} strokeLinecap="round" />
      <ellipse cx={11.8} cy={-7.8} rx={3.6} ry={1.8} fill="none" stroke="#8E959B" strokeWidth={0.9} />
      <path d="M9,-7.8 L14.6,-7.8 M11.8,-9.4 L11.8,-6.2" stroke="#8E959B" strokeWidth={0.5} />
    </g>
    <g className="tool tool-jug">
      <path d="M10.4,-30 L16.6,-30 L16,-21 L11,-21 Z" fill="#C9CFD3" stroke="#8E959B" strokeWidth={0.6} />
      <path d="M10.4,-30 L8.6,-31.6" stroke="#8E959B" strokeWidth={1.2} strokeLinecap="round" />
    </g>
  </>
);

const EXTRAS: Record<ChefId, CharacterExtras> = {
  head: {
    headwear: { front: <Toque />, back: <Toque />, side: <Toque dx={0.8} /> },
    torso: {
      front: (
        <g>
          <path d="M-5,-46.5 L0,-41 L5,-46.5" stroke="#E64A35" strokeWidth={2.4} fill="none" strokeLinejoin="round" />
          <circle cx={-3.5} cy={-37} r={1} fill="#C9C2B8" />
          <circle cx={3.5} cy={-37} r={1} fill="#C9C2B8" />
          <circle cx={-3.5} cy={-31} r={1} fill="#C9C2B8" />
          <circle cx={3.5} cy={-31} r={1} fill="#C9C2B8" />
        </g>
      ),
      side: <path d="M3,-47 C5,-45 6.4,-43 7.2,-41.6" stroke="#E64A35" strokeWidth={2.2} fill="none" strokeLinecap="round" />,
    },
    hands: { right: RIGHT_HAND_TOOLS },
  },
  cookA: {
    headwear: { front: <Bandana />, back: <Bandana knot="back" />, side: <Bandana dx={0.8} knot="left" /> },
    torso: { front: <Apron color="#2F8F5B" view="front" />, back: <Apron color="#2F8F5B" view="back" />, side: <Apron color="#2F8F5B" view="side" /> },
    hands: { right: RIGHT_HAND_TOOLS },
  },
  cookB: {
    headwear: { front: <Cap />, back: <Cap />, side: <Cap dx={0.8} /> },
    torso: { front: <Apron color="#B5652E" view="front" />, back: <Apron color="#B5652E" view="back" />, side: <Apron color="#B5652E" view="side" /> },
    hands: { right: RIGHT_HAND_TOOLS },
  },
};

/** One member of the brigade, positioned by the director. */
export function Cook({ id, ref }: { id: ChefId; ref?: Ref<HTMLDivElement> }) {
  const delay = { head: 0, cookA: 1.7, cookB: 3.1 }[id];
  const style = { "--blink-delay": `${-delay}s`, "--sway-delay": `${-delay * 1.3}s`, width: COOK_BOX.width, height: COOK_BOX.height } as CSSProperties;
  return (
    <div ref={ref} className="cook" data-cook={id} data-facing="down" data-pose="stand" data-action="idle" data-zone="floor" style={style} aria-hidden="true">
      <svg viewBox={CHARACTER_VIEWBOX} width={COOK_BOX.width} height={COOK_BOX.height} className="char-svg">
        <CharacterArt look={COOK_LOOKS[id]} extras={EXTRAS[id]} />
      </svg>
    </div>
  );
}

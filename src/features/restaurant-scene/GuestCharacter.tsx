import type { CSSProperties, ReactNode, Ref } from "react";
import { GUEST_LOOKS, type CharacterLook, type HairStyle } from "./characterLooks";

/*
 * Articulated 2D characters. Coordinates are relative to the feet (0, 0);
 * the figure stands about 74 units tall. Each view (front, back, side) has
 * separate leg / arm / upper-body groups that CSS animates by pose:
 * walk cycles, sitting (thighs fold, body lowers), blinking and idle sway.
 */

export const CHARACTER_VIEWBOX = "-30 -94 60 100";
export const CHARACTER_WIDTH = 60;
export const CHARACTER_HEIGHT = 100;

/**
 * Optional additions for staff such as cooks. Every part is drawn inside the
 * view it belongs to, so it moves with the head, torso or arm under it.
 */
export interface CharacterExtras {
  /** Over the hair of each view, e.g. a chef's hat. */
  headwear?: { front?: ReactNode; back?: ReactNode; side?: ReactNode };
  /** Over the torso of each view, e.g. an apron. */
  torso?: { front?: ReactNode; back?: ReactNode; side?: ReactNode };
  /** Held in the front view's hands; they swing with the arms. */
  hands?: { left?: ReactNode; right?: ReactNode };
}

const EYE = "#2A1E18";
const MOUTH = "#7A3B2B";
const BLUSH = "#F08C7A";

const TORSO_FRONT =
  "M-12,-40.5 C-12,-45.5 -9.5,-47.5 -6,-47.5 L6,-47.5 C9.5,-47.5 12,-45.5 12,-40.5 L11,-25.5 C11,-24 10,-23.2 8.6,-23.2 L-8.6,-23.2 C-10,-23.2 -11,-24 -11,-25.5 Z";
const TORSO_FRONT_SHADE =
  "M7,-47.4 C9.8,-47 12,-45 12,-40.5 L11,-25.5 C11,-24 10,-23.2 8.6,-23.2 L7.4,-23.2 C8.3,-30 8.5,-40 7,-47.4 Z";
const TORSO_SIDE =
  "M-6.8,-41.5 C-6.8,-46 -4,-47.6 0,-47.6 C4.6,-47.6 7.3,-46 7.3,-41.5 L7,-25.5 C7,-23.9 5.8,-23.1 4.5,-23.1 L-4.7,-23.1 C-6.1,-23.1 -7,-23.9 -7,-25.5 Z";
const TORSO_SIDE_SHADE =
  "M-6.8,-41.5 C-6.8,-46 -4,-47.6 -1.5,-47.6 C-3.4,-40 -3.6,-30 -2.2,-23.1 L-4.7,-23.1 C-6.1,-23.1 -7,-23.9 -7,-25.5 Z";

type Circle = [number, number, number];

const CURLY: Record<"front" | "back" | "side", Circle[]> = {
  front: [[-12.6, -56.5, 3.8], [-10.6, -62.2, 5.4], [-7, -68, 5.8], [-1, -71, 6.2], [5.5, -69.5, 5.8], [10.6, -63.6, 5.2], [12.6, -57.5, 3.8]],
  back: [[-10, -60, 6.2], [-6, -68, 6.4], [1, -71, 6.6], [7.5, -67.5, 6.4], [11, -60, 6.2], [0, -61, 9], [-7.5, -54.5, 5.2], [7.5, -54.5, 5.2]],
  side: [[-9, -55.5, 5.6], [-9.6, -64, 6], [-4, -70, 6.2], [3, -71.6, 6], [9, -68.2, 5.4], [12.2, -63.6, 3.8], [-4.5, -60, 6.5]],
};

const circles = (list: Circle[], fill: string) =>
  list.map(([cx, cy, r], i) => <circle key={i} cx={cx} cy={cy} r={r} fill={fill} />);

function hairFront(style: HairStyle, color: string): { behind?: ReactNode; front: ReactNode } {
  const fringe = (
    <path
      d="M-12.9,-56 C-13.2,-69.5 -5,-73.8 0,-73.6 C6,-73.4 13.4,-69.5 12.9,-56 C11,-61.6 6.5,-64.6 0.5,-64.8 C-5.5,-64.8 -10.8,-61.8 -12.9,-56 Z"
      fill={color}
    />
  );
  switch (style) {
    case "short":
      return {
        front: (
          <path
            d="M-12.8,-57 C-13.6,-68 -6,-73.5 1,-73 C8.5,-72.5 13.8,-67 12.8,-57 C11.5,-61.5 8,-64.8 3,-64.5 C-1,-64.3 -2.5,-62 -5,-62.2 C-8.5,-62.4 -11.2,-60.5 -12.8,-57 Z"
            fill={color}
          />
        ),
      };
    case "long":
      return {
        behind: <path d="M-13.8,-60 C-15,-73 15,-73 13.8,-60 L14.8,-41.5 C10.5,-39 -10.5,-39 -14.8,-41.5 Z" fill={color} />,
        front: fringe,
      };
    case "wavy":
      return {
        behind: (
          <path
            d="M-14,-60 C-15.5,-73 15.5,-73 14,-60 C15.5,-55 13,-51 15,-46 C12,-43 9,-45 8.5,-48 L-8.5,-48 C-9,-45 -12,-43 -15,-46 C-13,-51 -15.5,-55 -14,-60 Z"
            fill={color}
          />
        ),
        front: (
          <path
            d="M-12.9,-55 C-13.4,-69.5 -4,-74 1,-73.6 C7,-73.2 13.4,-69 12.9,-55 C11.6,-60.5 8.6,-64 4,-65 C1.5,-62.5 -4,-61 -12.9,-55 Z"
            fill={color}
          />
        ),
      };
    case "bun":
      return { behind: <circle cx={0} cy={-74.6} r={6} fill={color} />, front: fringe };
    case "ponytail":
      return { front: fringe };
    case "curly":
      return { front: <g>{circles(CURLY.front, color)}</g> };
  }
}

function hairBack(style: HairStyle, color: string, accent: string): ReactNode {
  const short = (
    <path d="M-12.9,-54.5 C-14,-70.5 -6,-73.8 0,-73.8 C6,-73.8 14,-70.5 12.9,-54.5 C10,-50.8 -10,-50.8 -12.9,-54.5 Z" fill={color} />
  );
  switch (style) {
    case "short":
      return short;
    case "long":
      return <path d="M-13.8,-60 C-15,-74 15,-74 13.8,-60 L14.8,-40 C9.5,-36.5 -9.5,-36.5 -14.8,-40 Z" fill={color} />;
    case "wavy":
      return (
        <path
          d="M-14,-60 C-15.5,-74 15.5,-74 14,-60 C15.5,-55 13,-50 15,-45.5 C9,-42.5 -9,-42.5 -15,-45.5 C-13,-50 -15.5,-55 -14,-60 Z"
          fill={color}
        />
      );
    case "bun":
      return (
        <g>
          {short}
          <circle cx={0} cy={-73.6} r={6.2} fill={color} />
          <rect x={-3.4} y={-69.4} width={6.8} height={2} rx={1} fill={accent} />
        </g>
      );
    case "ponytail":
      return (
        <g>
          {short}
          <path d="M-3.4,-61 C-6.5,-54 -5.5,-47 0,-42 C5.5,-47 6.5,-54 3.4,-61 Z" fill={color} />
          <circle cx={0} cy={-61} r={2} fill={accent} />
        </g>
      );
    case "curly":
      return <g>{circles(CURLY.back, color)}</g>;
  }
}

function hairSide(style: HairStyle, color: string, accent: string): { behind?: ReactNode; front: ReactNode } {
  const short = (
    <path
      d="M-11.6,-52.5 C-14.6,-62 -10.2,-72.8 0.5,-73.4 C8,-73.6 13,-69.6 13.4,-63.4 C9.2,-66.2 4.6,-65.6 1.8,-62.6 C0.2,-59.4 -1.4,-55.8 -4.6,-53.6 C-6.8,-52.2 -9.6,-51.8 -11.6,-52.5 Z"
      fill={color}
    />
  );
  const long = (
    <path
      d="M-12.2,-60 C-12.6,-71.5 -4,-74.2 2,-73.8 C9,-73.4 13.6,-68.6 13.4,-62.6 C9.2,-65.6 4.2,-65.2 1.2,-62.2 C-0.8,-59.2 -0.8,-52 -1.8,-46 C-2.8,-41 -6.6,-39.4 -10.6,-40.4 C-13.6,-41.4 -14.2,-45 -13.4,-49 C-12.8,-53 -12,-56 -12.2,-60 Z"
      fill={color}
    />
  );
  switch (style) {
    case "short":
      return { front: short };
    case "long":
    case "wavy":
      return { front: long };
    case "bun":
      return { behind: <circle cx={-6.6} cy={-70.6} r={5.8} fill={color} />, front: short };
    case "ponytail":
      return {
        behind: (
          <g>
            <path d="M-10,-62 C-17.5,-60 -19.5,-50 -15.5,-44 C-13.5,-49 -11.8,-54 -8.2,-57.5 Z" fill={color} />
            <circle cx={-10.4} cy={-60.4} r={1.9} fill={accent} />
          </g>
        ),
        front: short,
      };
    case "curly":
      return { front: <g>{circles(CURLY.side, color)}</g> };
  }
}

function FrontFace({ look }: { look: CharacterLook }) {
  return (
    <>
      <g className="eyes">
        <ellipse cx={-4.6} cy={-57} rx={1.6} ry={1.95} fill={EYE} />
        <ellipse cx={4.6} cy={-57} rx={1.6} ry={1.95} fill={EYE} />
      </g>
      <ellipse cx={-7.6} cy={-53.4} rx={2.2} ry={1.3} fill={BLUSH} opacity={0.45} />
      <ellipse cx={7.6} cy={-53.4} rx={2.2} ry={1.3} fill={BLUSH} opacity={0.45} />
      {look.accessory === "beard" ? (
        <path
          d="M-9.6,-56 C-9.6,-48.5 -4.5,-45.2 0,-45.2 C4.5,-45.2 9.6,-48.5 9.6,-56 C7.4,-51.6 4.2,-50.8 0,-50.8 C-4.2,-50.8 -7.4,-51.6 -9.6,-56 Z"
          fill={look.hair}
        />
      ) : null}
      <path d="M-3,-52.6 Q0,-50 3,-52.6" stroke={look.accessory === "beard" ? "#F2D8C4" : MOUTH} strokeWidth={1.25} fill="none" strokeLinecap="round" />
      {look.accessory === "glasses" ? (
        <g fill="none" stroke="#3A2A24" strokeWidth={1}>
          <circle cx={-4.6} cy={-57} r={3.3} />
          <circle cx={4.6} cy={-57} r={3.3} />
          <path d="M-1.3,-57.3 L1.3,-57.3" />
        </g>
      ) : null}
    </>
  );
}

function FrontView({ look, children, headwear, hands }: { look: CharacterLook; children?: ReactNode; headwear?: ReactNode; hands?: CharacterExtras["hands"] }) {
  const hair = hairFront(look.hairStyle, look.hair);
  return (
    <g className="cv cv-front">
      <g className="legs">
        <g className="leg leg-l">
          <rect x={-8.6} y={-25} width={7} height={21.5} rx={3.2} fill={look.bottom} />
          <ellipse cx={-5.3} cy={-3} rx={4.4} ry={2.6} fill={look.shoe} />
        </g>
        <g className="leg leg-r">
          <rect x={1.6} y={-25} width={7} height={21.5} rx={3.2} fill={look.bottomShade} />
          <ellipse cx={5.3} cy={-3} rx={4.4} ry={2.6} fill={look.shoe} />
        </g>
      </g>
      <g className="upper">
        <g className="arm arm-l">
          <rect x={-16.4} y={-45.5} width={5.8} height={18.5} rx={2.9} fill={look.top} />
          <circle cx={-13.5} cy={-26.4} r={2.9} fill={look.skin} />
        </g>
        <g className="arm arm-r">
          <rect x={10.6} y={-45.5} width={5.8} height={18.5} rx={2.9} fill={look.topShade} />
          <circle cx={13.5} cy={-26.4} r={2.9} fill={look.skinShade} />
        </g>
        <rect x={-10.8} y={-28} width={21.6} height={6} rx={2.4} fill={look.bottom} />
        <path d={TORSO_FRONT} fill={look.top} />
        <path d={TORSO_FRONT_SHADE} fill={look.topShade} />
        <path d="M-4.2,-47.4 L0,-42.6 L4.2,-47.4 Z" fill={look.skinShade} />
        <path d="M-4.8,-47.4 L0,-41.8 L4.8,-47.4" stroke={look.accent} strokeWidth={1.3} fill="none" strokeLinejoin="round" />
        <rect x={-3} y={-51} width={6} height={5} rx={2} fill={look.skinShade} />
        {children}
        {hands ? (
          // Same classes as the arms, so they turn with them, but drawn over the torso:
          // a hand brought forward stays visible with what it holds.
          <>
            <g className="arm arm-l hand">
              <circle cx={-13.5} cy={-26.4} r={2.9} fill={look.skin} />
              {hands.left}
            </g>
            <g className="arm arm-r hand">
              <circle cx={13.5} cy={-26.4} r={2.9} fill={look.skinShade} />
              {hands.right}
            </g>
          </>
        ) : null}
        <g className="head">
          {hair.behind}
          <circle cx={-12.3} cy={-57.2} r={2.5} fill={look.skinShade} />
          <circle cx={12.3} cy={-57.2} r={2.5} fill={look.skinShade} />
          {look.accessory === "earrings" ? (
            <>
              <circle cx={-12.6} cy={-53.9} r={1.25} fill="#F5B942" />
              <circle cx={12.6} cy={-53.9} r={1.25} fill="#F5B942" />
            </>
          ) : null}
          <circle cx={0} cy={-58} r={12.5} fill={look.skin} />
          {hair.front}
          <FrontFace look={look} />
          {headwear}
        </g>
      </g>
    </g>
  );
}

function BackView({ look, headwear, torso }: { look: CharacterLook; headwear?: ReactNode; torso?: ReactNode }) {
  return (
    <g className="cv cv-back">
      <g className="legs">
        <g className="leg leg-l">
          <rect x={-8.6} y={-25} width={7} height={21.5} rx={3.2} fill={look.bottomShade} />
          <ellipse cx={-5.3} cy={-2.6} rx={4.2} ry={2.4} fill={look.shoe} />
        </g>
        <g className="leg leg-r">
          <rect x={1.6} y={-25} width={7} height={21.5} rx={3.2} fill={look.bottom} />
          <ellipse cx={5.3} cy={-2.6} rx={4.2} ry={2.4} fill={look.shoe} />
        </g>
      </g>
      <g className="upper">
        <g className="arm arm-l">
          <rect x={-16.4} y={-45.5} width={5.8} height={18.5} rx={2.9} fill={look.topShade} />
          <circle cx={-13.5} cy={-26.4} r={2.9} fill={look.skinShade} />
        </g>
        <g className="arm arm-r">
          <rect x={10.6} y={-45.5} width={5.8} height={18.5} rx={2.9} fill={look.top} />
          <circle cx={13.5} cy={-26.4} r={2.9} fill={look.skin} />
        </g>
        <rect x={-10.8} y={-28} width={21.6} height={6} rx={2.4} fill={look.bottomShade} />
        <path d={TORSO_FRONT} fill={look.top} />
        <path d="M-7,-47.4 C-9.8,-47 -12,-45 -12,-40.5 L-11,-25.5 C-11,-24 -10,-23.2 -8.6,-23.2 L-7.4,-23.2 C-8.3,-30 -8.5,-40 -7,-47.4 Z" fill={look.topShade} />
        {torso}
        <rect x={-3} y={-51} width={6} height={5} rx={2} fill={look.skinShade} />
        <g className="head">
          <circle cx={-12.3} cy={-57.2} r={2.5} fill={look.skinShade} />
          <circle cx={12.3} cy={-57.2} r={2.5} fill={look.skinShade} />
          <circle cx={0} cy={-58} r={12.5} fill={look.skin} />
          {hairBack(look.hairStyle, look.hair, look.accent)}
          {headwear}
        </g>
      </g>
    </g>
  );
}

function SideView({ look, headwear, torso }: { look: CharacterLook; headwear?: ReactNode; torso?: ReactNode }) {
  const hair = hairSide(look.hairStyle, look.hair, look.accent);
  const leg = (cls: string, fill: string) => (
    <g className={`thigh ${cls}`}>
      <rect x={-3.3} y={-25} width={6.6} height={13.6} rx={3.2} fill={fill} />
      <g className="shin">
        <rect x={-3.3} y={-13.2} width={6.6} height={10.8} rx={3.2} fill={fill} />
        <ellipse cx={1.8} cy={-2.8} rx={4.9} ry={2.6} fill={look.shoe} />
      </g>
    </g>
  );
  return (
    <g className="cv cv-side">
      <g className="flip">
        <g className="upper">
          <g className="arm arm-b">
            <rect x={-2.8} y={-45.6} width={5.6} height={18.4} rx={2.8} fill={look.topShade} />
            <circle cx={0} cy={-26.6} r={2.8} fill={look.skinShade} />
          </g>
        </g>
        <g className="legs">
          {leg("thigh-b", look.bottomShade)}
          {leg("thigh-f", look.bottom)}
        </g>
        <g className="upper">
          <rect x={-7.2} y={-28} width={14.4} height={6} rx={2.4} fill={look.bottom} />
          <path d={TORSO_SIDE} fill={look.top} />
          <path d={TORSO_SIDE_SHADE} fill={look.topShade} />
          <path d="M2.6,-47.4 C4.4,-44 5.6,-42 7.2,-41.6" stroke={look.accent} strokeWidth={1.3} fill="none" strokeLinecap="round" />
          {torso}
          <rect x={-2.6} y={-51} width={5.2} height={5} rx={2} fill={look.skinShade} />
          <g className="head">
            {hair.behind}
            <circle cx={0.8} cy={-58} r={12.3} fill={look.skin} />
            <circle cx={12.8} cy={-55.6} r={1.9} fill={look.skin} />
            <circle cx={-1.6} cy={-57.4} r={2.5} fill={look.skinShade} />
            {look.accessory === "earrings" ? <circle cx={-1.8} cy={-54.2} r={1.25} fill="#F5B942" /> : null}
            {hair.front}
            <g className="eyes">
              <ellipse cx={7} cy={-57.6} rx={1.5} ry={1.9} fill={EYE} />
            </g>
            <ellipse cx={5.6} cy={-53.6} rx={2.1} ry={1.2} fill={BLUSH} opacity={0.45} />
            {look.accessory === "beard" ? (
              <path
                d="M-1,-54 C0,-48 4,-45.5 8,-46 C11,-46.5 12.6,-49 12.7,-52 C10,-50.5 7,-50 4.5,-51 C2.5,-52 1,-53.5 -1,-54 Z"
                fill={look.hair}
              />
            ) : null}
            <path d="M7,-52.4 Q8.8,-51 10.4,-52.8" stroke={look.accessory === "beard" ? "#F2D8C4" : MOUTH} strokeWidth={1.2} fill="none" strokeLinecap="round" />
            {look.accessory === "glasses" ? (
              <g fill="none" stroke="#3A2A24" strokeWidth={1}>
                <circle cx={7.4} cy={-57.6} r={3.3} />
                <path d="M4.1,-58 L-1,-58.6" />
              </g>
            ) : null}
            {headwear}
          </g>
          <g className="arm arm-f">
            <rect x={-2.9} y={-45.8} width={5.8} height={18.6} rx={2.9} fill={look.top} />
            <circle cx={0} cy={-26.6} r={2.9} fill={look.skin} />
          </g>
        </g>
      </g>
    </g>
  );
}

/** All three views of a character inside one <svg>; CSS shows the right one. */
export function CharacterArt({ look, shadow = true, extras }: { look: CharacterLook; shadow?: boolean; extras?: CharacterExtras }) {
  return (
    <>
      {shadow ? <ellipse className="char-shadow" cx={0} cy={0} rx={12} ry={3.6} fill="rgba(70,35,15,0.22)" /> : null}
      <FrontView look={look} headwear={extras?.headwear?.front} hands={extras?.hands}>
        {extras?.torso?.front}
      </FrontView>
      <BackView look={look} headwear={extras?.headwear?.back} torso={extras?.torso?.back} />
      <SideView look={look} headwear={extras?.headwear?.side} torso={extras?.torso?.side} />
    </>
  );
}

/** Front-facing figure for staff; `children` draws over the torso, `headwear` over the hair. */
export function FrontCharacter({ look, children, headwear }: { look: CharacterLook; children?: ReactNode; headwear?: ReactNode }) {
  return (
    <FrontView look={look} headwear={headwear}>
      {children}
    </FrontView>
  );
}

interface GuestSpriteProps {
  look: number;
  ref?: Ref<HTMLDivElement>;
}

/** A guest positioned and animated by the SeatingController. */
export function GuestSprite({ look, ref }: GuestSpriteProps) {
  const appearance = GUEST_LOOKS[look % GUEST_LOOKS.length];
  // Desynchronise blinking and idle sway between guests.
  const style = { "--blink-delay": `${-(look * 1.37) % 5}s`, "--sway-delay": `${-(look * 0.91) % 4.8}s` } as CSSProperties;
  return (
    <div ref={ref} className="guest" data-facing="down" data-pose="stand" data-phase="entering" style={style} aria-hidden="true">
      <svg viewBox={CHARACTER_VIEWBOX} width={CHARACTER_WIDTH} height={CHARACTER_HEIGHT} className="char-svg">
        <CharacterArt look={appearance} />
      </svg>
    </div>
  );
}

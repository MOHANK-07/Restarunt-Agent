import { memo } from "react";
import { TABLE_IDS } from "@/types/restaurant";
import { STAFF_LOOKS } from "./characterLooks";
import { FrontCharacter } from "./GuestCharacter";
import { TABLE_POSITIONS } from "./restaurantLayout";

function Porthole({ cx, cy }: { cx: number; cy: number }) {
  return (
    <g transform={`translate(${cx} ${cy})`}>
      <circle r={44} fill="#8C5A2B" />
      <circle r={40} fill="#C9963F" />
      <circle r={34} fill="url(#sea-sky)" />
      <clipPath id={`port-${cx}`}>
        <circle r={34} />
      </clipPath>
      <g clipPath={`url(#port-${cx})`}>
        <circle className="sun" cx={-12} cy={-6} r={7} fill="#FFE7A8" />
        <path d="M-40,4 Q-30,0 -20,4 T0,4 T20,4 T40,4 L40,40 L-40,40 Z" fill="#3E8FB4" />
        <path className="waves" d="M-60,10 Q-50,7 -40,10 T-20,10 T0,10 T20,10 T40,10 T60,10" stroke="#9FD4E6" strokeWidth={1.6} fill="none" />
        <path className="waves slow" d="M-60,19 Q-50,16 -40,19 T-20,19 T0,19 T20,19 T40,19 T60,19" stroke="#7CC0DA" strokeWidth={1.4} fill="none" />
        <g className="boat">
          <path d="M8,3 L22,3 L19,7 L11,7 Z" fill="#7A4A2A" />
          <path d="M15,3 L15,-11 L22,1 Z" fill="#FFF6E8" />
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
    <g className="lamp" style={{ transformOrigin: `${x}px 0px` }}>
      <path d={`M${x},0 L${x},${drop}`} stroke="#4A3022" strokeWidth={1.6} />
      <path d={`M${x - 15},${drop + 16} Q${x - 13},${drop} ${x},${drop} Q${x + 13},${drop} ${x + 15},${drop + 16} Z`} fill="#E64A35" />
      <path d={`M${x - 15},${drop + 16} L${x + 15},${drop + 16}`} stroke="#C83927" strokeWidth={2} />
      <ellipse className="lamp-bulb" cx={x} cy={drop + 17} rx={6} ry={3} fill="#FFE9B0" />
      <ellipse className="lamp-glow" cx={x} cy={drop + 40} rx={46} ry={34} fill="url(#lamp-glow)" />
    </g>
  );
}

function Fish({ className, color, fin }: { className: string; color: string; fin: string }) {
  return (
    <g className={`fish ${className}`}>
      <ellipse cx={0} cy={0} rx={7} ry={4} fill={color} />
      <path d="M-6,0 L-12,-4.5 L-12,4.5 Z" fill={fin} />
      <circle cx={3.6} cy={-1} r={1} fill="#1E2A30" />
    </g>
  );
}

function Door() {
  return (
    <g>
      <rect x={44} y={44} width={112} height={156} rx={8} fill="#6E4127" />
      <rect x={52} y={52} width={96} height={144} fill="#FCEBD2" />
      {/* outside view, visible when the doors open */}
      <rect x={52} y={52} width={96} height={100} fill="#CFEAF2" />
      <path d="M52,152 L148,152 L148,196 L52,196 Z" fill="#E9D4B6" />
      <circle cx={130} cy={78} r={10} fill="#FFE6A6" opacity={0.9} />
      <path d="M58,152 C62,128 78,120 86,152 Z" fill="#5FA36C" />
      <path d="M108,152 C112,134 130,126 142,152 Z" fill="#4E9160" />
      <g className="door-panel door-left">
        <rect x={52} y={52} width={48} height={144} fill="url(#glass)" stroke="#7C4A2A" strokeWidth={5} />
        <path d="M60,62 L76,62 L60,96 Z" fill="rgba(255,255,255,0.5)" />
        <rect x={90} y={112} width={4} height={22} rx={2} fill="#C9963F" />
      </g>
      <g className="door-panel door-right">
        <rect x={100} y={52} width={48} height={144} fill="url(#glass)" stroke="#7C4A2A" strokeWidth={5} />
        <path d="M108,62 L124,62 L108,96 Z" fill="rgba(255,255,255,0.5)" />
        <rect x={106} y={112} width={4} height={22} rx={2} fill="#C9963F" />
      </g>
      <rect x={40} y={36} width={120} height={12} rx={4} fill="#7C4A2A" />
      <rect x={70} y={22} width={60} height={14} rx={3} fill="#27864A" />
      <text x={100} y={32.5} textAnchor="middle" fontSize={9} fontWeight={700} fill="#FFF7E8" letterSpacing={1.6} fontFamily="var(--font-sans)">
        WELCOME
      </text>
    </g>
  );
}

function Plaque() {
  return (
    <g>
      <rect x={180} y={62} width={116} height={52} rx={10} fill="#7A4A2A" />
      <rect x={185} y={67} width={106} height={42} rx={7} fill="#9A6337" stroke="#C9963F" strokeWidth={1.5} />
      <text x={238} y={95} textAnchor="middle" fontSize={21} fill="#FFF3DC" fontFamily="var(--font-display)" fontWeight={600}>
        Baratie
      </text>
      <path d="M206,102 Q222,98 238,102 T270,102" stroke="#F5B942" strokeWidth={1.4} fill="none" />
      <path d="M200,62 L210,44 M276,62 L266,44" stroke="#4A3022" strokeWidth={1.2} />
      <circle cx={238} cy={44} r={2.4} fill="#4A3022" />
      <path d="M210,44 L238,44 L266,44" stroke="#4A3022" strokeWidth={1.2} />
    </g>
  );
}

function Aquarium() {
  return (
    <g>
      <rect x={466} y={58} width={128} height={86} rx={8} fill="#4A3022" />
      <rect x={472} y={64} width={116} height={74} rx={4} fill="url(#aquarium-water)" />
      <path d="M472,128 Q500,122 530,128 T588,126 L588,138 L472,138 Z" fill="#E9D2A6" />
      <path className="weed" d="M486,130 C482,118 492,110 486,96" stroke="#3E9A5E" strokeWidth={3} fill="none" strokeLinecap="round" />
      <path className="weed slow" d="M496,131 C500,118 492,112 498,102" stroke="#2F8550" strokeWidth={2.6} fill="none" strokeLinecap="round" />
      <path className="weed" d="M572,129 C568,116 578,108 572,92" stroke="#3E9A5E" strokeWidth={3} fill="none" strokeLinecap="round" />
      <circle cx={552} cy={128} r={5} fill="#C9B38A" />
      <g transform="translate(0 0)">
        <Fish className="fish-a" color="#F5893B" fin="#E0662A" />
        <Fish className="fish-b" color="#F5D04B" fin="#E8B02F" />
        <Fish className="fish-c" color="#5BB8E0" fin="#3D96C0" />
      </g>
      <circle className="bubble" cx={540} cy={120} r={2} fill="rgba(255,255,255,0.7)" />
      <circle className="bubble b2" cx={543} cy={124} r={1.4} fill="rgba(255,255,255,0.7)" />
      <path d="M478,70 L500,70 L478,92 Z" fill="rgba(255,255,255,0.22)" />
      <rect x={462} y={144} width={136} height={6} rx={3} fill="#7A4A2A" />
    </g>
  );
}

function Chalkboard() {
  return (
    <g>
      <rect x={686} y={56} width={86} height={86} rx={6} fill="#8C5A2B" />
      <rect x={692} y={62} width={74} height={74} rx={3} fill="#2F3B34" />
      <text x={729} y={80} textAnchor="middle" fontSize={8.5} fill="#F5E9D3" fontFamily="var(--font-sans)" fontWeight={700} letterSpacing={0.8}>
        TODAY
      </text>
      <text x={729} y={98} textAnchor="middle" fontSize={11} fill="#F5B942" fontFamily="var(--font-display)">
        Ghee Roast
      </text>
      <text x={729} y={113} textAnchor="middle" fontSize={8} fill="#F5E9D3" fontFamily="var(--font-sans)">
        &amp; Filter Coffee
      </text>
      <path d="M708,124 Q729,119 750,124" stroke="#F5E9D3" strokeWidth={1} fill="none" opacity={0.7} />
    </g>
  );
}

function Kitchen() {
  return (
    <g>
      <rect x={782} y={44} width={198} height={152} rx={6} fill="#6E4127" />
      <rect x={790} y={52} width={182} height={140} fill="url(#kitchen-tiles)" />
      <rect x={790} y={52} width={182} height={140} fill="rgba(255,196,120,0.12)" />
      {/* shelf with jars */}
      <rect x={798} y={84} width={60} height={4} rx={2} fill="#8C5A2B" />
      <rect x={802} y={72} width={10} height={12} rx={2} fill="#E9B44C" />
      <rect x={816} y={70} width={10} height={14} rx={2} fill="#C8553D" />
      <rect x={830} y={73} width={10} height={11} rx={2} fill="#6BA368" />
      <rect x={844} y={71} width={10} height={13} rx={2} fill="#F2E2C4" />
      {/* hanging pans */}
      <path d="M912,52 L912,64 M934,52 L934,62 M954,52 L954,66" stroke="#555" strokeWidth={1.2} />
      <circle cx={912} cy={72} r={8} fill="#3A3A3A" />
      <circle cx={934} cy={69} r={6} fill="#B87333" />
      <path d="M954,66 L954,92" stroke="#9AA0A6" strokeWidth={2.4} strokeLinecap="round" />
      <ellipse cx={954} cy={94} rx={4} ry={3} fill="#9AA0A6" />
      {/* chef behind the pass */}
      <g className="staff-chef" transform="translate(878 178)">
        <FrontCharacter
          look={STAFF_LOOKS.chef}
          headwear={
            <g>
              <path d="M-10.5,-67 L-10,-75 C-15.5,-76 -15,-85 -8,-84.5 C-6,-90 4,-90.5 6,-85 C13,-86 15.5,-77 10,-75 L10.5,-67 Z" fill="#FFFFFF" stroke="#E5DED5" strokeWidth={0.8} />
              <rect x={-11} y={-69} width={22} height={4.5} rx={1.5} fill="#F1ECE4" />
            </g>
          }
        >
          <path d="M-5,-46.5 L0,-41 L5,-46.5" stroke="#E64A35" strokeWidth={2.4} fill="none" strokeLinejoin="round" />
          <circle cx={-3.5} cy={-37} r={1} fill="#C9C2B8" />
          <circle cx={3.5} cy={-37} r={1} fill="#C9C2B8" />
          <circle cx={-3.5} cy={-31} r={1} fill="#C9C2B8" />
          <circle cx={3.5} cy={-31} r={1} fill="#C9C2B8" />
        </FrontCharacter>
      </g>
      <rect x={782} y={150} width={198} height={10} fill="#7A4A2A" />
      <text x={881} y={40} textAnchor="middle" fontSize={9} fontWeight={700} fill="#7A4A2A" letterSpacing={2} fontFamily="var(--font-sans)">
        OPEN KITCHEN
      </text>
    </g>
  );
}

/** The static room: walls, windows, door, kitchen pass, floor, rugs and shadows. */
export const SceneBackdrop = memo(function SceneBackdrop() {
  return (
    <svg className="scene-backdrop" viewBox="0 0 1000 900" width={1000} height={900} aria-hidden="true">
      <defs>
        <linearGradient id="table-top" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#D9A068" />
          <stop offset="1" stopColor="#C2834D" />
        </linearGradient>
        <linearGradient id="wall-grad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#F8EBDB" />
          <stop offset="1" stopColor="#F0DCC4" />
        </linearGradient>
        <linearGradient id="sea-sky" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#B6DDF0" />
          <stop offset="0.6" stopColor="#FBE3C6" />
          <stop offset="1" stopColor="#FBE3C6" />
        </linearGradient>
        <linearGradient id="aquarium-water" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#8EDBDD" />
          <stop offset="1" stopColor="#2F8FA3" />
        </linearGradient>
        <linearGradient id="glass" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#E6F3F2" stopOpacity={0.92} />
          <stop offset="1" stopColor="#BFDCDD" stopOpacity={0.92} />
        </linearGradient>
        <pattern id="kitchen-tiles" width="14" height="14" patternUnits="userSpaceOnUse">
          <rect width="14" height="14" fill="#F4F1EA" />
          <path d="M0,0 L14,0 M0,0 L0,14" stroke="#D8D2C6" strokeWidth={1} />
        </pattern>
        <pattern id="floor-planks" width="240" height="44" patternUnits="userSpaceOnUse">
          <rect width="240" height="44" fill="#D9A26C" />
          <rect y="22" width="240" height="22" fill="#D49C66" />
          <path d="M0,0.5 L240,0.5 M0,22.5 L240,22.5" stroke="#B9814E" strokeWidth={1.2} />
          <path d="M80,0 L80,22 M200,0 L200,22 M30,22 L30,44 M150,22 L150,44" stroke="#BE8653" strokeWidth={1.2} />
          <path d="M8,10 Q40,8 70,11 M110,14 Q150,12 190,15 M40,33 Q80,31 120,34 M170,30 Q200,28 235,31" stroke="#C99260" strokeWidth={0.8} fill="none" opacity={0.7} />
        </pattern>
        <linearGradient id="floor-depth" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#5A2F14" stopOpacity={0.28} />
          <stop offset="0.08" stopColor="#5A2F14" stopOpacity={0.05} />
          <stop offset="0.85" stopColor="#5A2F14" stopOpacity={0} />
          <stop offset="1" stopColor="#5A2F14" stopOpacity={0.14} />
        </linearGradient>
        <linearGradient id="side-shade-l" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0" stopColor="#5A2F14" stopOpacity={0.22} />
          <stop offset="1" stopColor="#5A2F14" stopOpacity={0} />
        </linearGradient>
        <linearGradient id="side-shade-r" x1="1" y1="0" x2="0" y2="0">
          <stop offset="0" stopColor="#5A2F14" stopOpacity={0.22} />
          <stop offset="1" stopColor="#5A2F14" stopOpacity={0} />
        </linearGradient>
        <radialGradient id="lamp-glow">
          <stop offset="0" stopColor="#FFE2A0" stopOpacity={0.6} />
          <stop offset="1" stopColor="#FFE2A0" stopOpacity={0} />
        </radialGradient>
        <radialGradient id="warm-pool">
          <stop offset="0" stopColor="#FFE3B0" stopOpacity={0.4} />
          <stop offset="1" stopColor="#FFE3B0" stopOpacity={0} />
        </radialGradient>
        <linearGradient id="sunbeam" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#FFF1CF" stopOpacity={0.5} />
          <stop offset="1" stopColor="#FFF1CF" stopOpacity={0} />
        </linearGradient>
      </defs>

      {/* Back wall */}
      <rect x={0} y={0} width={1000} height={200} fill="url(#wall-grad)" />
      <path d="M0,30 Q25,24 50,30 T100,30 T150,30 T200,30 T250,30 T300,30 T350,30 T400,30 T450,30 T500,30 T550,30 T600,30 T650,30 T700,30 T750,30 T800,30 T850,30 T900,30 T950,30 T1000,30" stroke="#E7CBAE" strokeWidth={2} fill="none" />
      <rect x={0} y={0} width={1000} height={16} fill="#7A4A2A" />
      <rect x={0} y={16} width={1000} height={4} fill="#5A3520" opacity={0.35} />
      <rect x={0} y={146} width={1000} height={6} fill="#A8683A" />
      <rect x={0} y={152} width={1000} height={40} fill="#C68A58" />
      {Array.from({ length: 17 }, (_, i) => (
        <rect key={i} x={8 + i * 60} y={158} width={50} height={28} rx={3} fill="none" stroke="#B37543" strokeWidth={1.4} />
      ))}
      <rect x={0} y={190} width={1000} height={10} fill="#6E4127" />

      <Door />
      <Plaque />
      <Porthole cx={410} cy={96} />
      <Aquarium />
      <Porthole cx={638} cy={96} />
      <Chalkboard />
      <Kitchen />
      <PendantLamp x={352} drop={30} />
      <PendantLamp x={530} drop={22} />
      <PendantLamp x={754} drop={26} />

      {/* Floor */}
      <rect x={0} y={200} width={1000} height={700} fill="url(#floor-planks)" />
      <rect x={0} y={200} width={1000} height={700} fill="url(#floor-depth)" />
      <polygon className="sunbeam" points="380,200 440,200 520,520 360,520" fill="url(#sunbeam)" />
      <polygon className="sunbeam slow" points="608,200 668,200 740,520 580,520" fill="url(#sunbeam)" />
      <ellipse cx={500} cy={560} rx={420} ry={260} fill="url(#warm-pool)" />
      <rect x={0} y={0} width={22} height={900} fill="#E7CFB4" />
      <rect x={22} y={200} width={40} height={700} fill="url(#side-shade-l)" />
      <rect x={978} y={0} width={22} height={900} fill="#E7CFB4" />
      <rect x={938} y={200} width={40} height={700} fill="url(#side-shade-r)" />

      {/* Door mat */}
      <rect x={66} y={202} width={68} height={22} rx={6} fill="#A2462F" />
      <rect x={71} y={206} width={58} height={14} rx={4} fill="none" stroke="#E6A66F" strokeWidth={1.2} strokeDasharray="3 3" />

      {/* Rugs and furniture shadows */}
      {TABLE_IDS.map((id) => {
        const { x, y } = TABLE_POSITIONS[id];
        return (
          <g key={id} transform={`translate(${x} ${y + 4})`}>
            <ellipse rx={132} ry={98} fill="#E8B98C" opacity={0.55} />
            <ellipse rx={122} ry={89} fill="none" stroke="#C97B4F" strokeWidth={2} strokeDasharray="2 7" strokeLinecap="round" opacity={0.7} />
            <ellipse cx={0} cy={12} rx={86} ry={32} fill="rgba(90,45,18,0.20)" />
            <ellipse cx={0} cy={-52} rx={22} ry={8} fill="rgba(90,45,18,0.16)" />
            <ellipse cx={0} cy={66} rx={22} ry={8} fill="rgba(90,45,18,0.16)" />
            <ellipse cx={-84} cy={10} rx={20} ry={8} fill="rgba(90,45,18,0.16)" />
            <ellipse cx={84} cy={10} rx={20} ry={8} fill="rgba(90,45,18,0.16)" />
          </g>
        );
      })}

      {/* Front ledge */}
      <rect x={0} y={878} width={1000} height={22} fill="#8F5A33" />
      <rect x={0} y={876} width={1000} height={6} fill="#B07443" />
    </svg>
  );
});

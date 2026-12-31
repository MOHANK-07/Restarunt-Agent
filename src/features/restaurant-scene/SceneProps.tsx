import { memo } from "react";
import { STAFF_LOOKS } from "./characterLooks";
import { FrontCharacter } from "./GuestCharacter";
import { Sprite } from "./Sprite";

function Steam({ x, y, delay = 0 }: { x: number; y: number; delay?: number }) {
  return (
    <g transform={`translate(${x} ${y})`}>
      {[0, 1, 2].map((i) => (
        <path
          key={i}
          className="steam"
          style={{ animationDelay: `${delay + i * 0.9}s` }}
          d={`M${(i - 1) * 6},0 C${(i - 1) * 6 - 5},-8 ${(i - 1) * 6 + 5},-14 ${(i - 1) * 6},-22`}
          stroke="rgba(255,255,255,0.85)"
          strokeWidth={2.6}
          strokeLinecap="round"
          fill="none"
        />
      ))}
    </g>
  );
}

function ReceptionCounter() {
  return (
    <>
      <rect x={-64} y={-40} width={128} height={40} rx={4} fill="#8C552E" />
      <rect x={-58} y={-34} width={36} height={28} rx={3} fill="none" stroke="#6E4127" strokeWidth={1.5} />
      <rect x={-18} y={-34} width={36} height={28} rx={3} fill="none" stroke="#6E4127" strokeWidth={1.5} />
      <rect x={22} y={-34} width={36} height={28} rx={3} fill="none" stroke="#6E4127" strokeWidth={1.5} />
      <circle cx={0} cy={-20} r={7} fill="none" stroke="#F5B942" strokeWidth={1.6} />
      <path d="M0,-27 L0,-13 M-7,-20 L7,-20 M-5,-25 L5,-15 M5,-25 L-5,-15" stroke="#F5B942" strokeWidth={1.2} />
      <rect x={-68} y={-74} width={136} height={36} rx={6} fill="#C68A58" />
      <rect x={-68} y={-44} width={136} height={6} rx={3} fill="#A8683A" />
      {/* register */}
      <rect x={-46} y={-80} width={26} height={16} rx={3} fill="#3A3F45" />
      <rect x={-43} y={-78} width={20} height={6} rx={1.5} fill="#7FD3B0" />
      {/* bell + menu cards */}
      <path d="M6,-62 Q12,-74 18,-62 Z" fill="#E3B65C" />
      <rect x={4} y={-62} width={16} height={2.5} rx={1} fill="#C9963F" />
      <rect x={30} y={-70} width={16} height={11} rx={2} fill="#FFF3DC" transform="rotate(-8 38 -64)" />
      <rect x={40} y={-68} width={16} height={11} rx={2} fill="#F7D9B5" transform="rotate(6 48 -62)" />
    </>
  );
}

function Plant({ big = false }: { big?: boolean }) {
  const s = big ? 1.25 : 1;
  return (
    <g transform={`scale(${s})`}>
      <ellipse cx={0} cy={0} rx={22} ry={6} fill="rgba(70,35,15,0.22)" />
      <g className="leaves">
        <path d="M0,-30 C-30,-50 -40,-82 -20,-104 C-10,-80 -4,-58 0,-30 Z" fill="#2F8550" />
        <path d="M0,-30 C26,-52 42,-80 26,-108 C12,-82 6,-56 0,-30 Z" fill="#3E9A5E" />
        <path d="M0,-30 C-8,-62 -2,-96 8,-120 C14,-92 10,-60 0,-30 Z" fill="#4FAE6B" />
        <path d="M0,-30 C-24,-36 -46,-52 -50,-70 C-30,-64 -14,-52 0,-30 Z" fill="#378F56" />
        <path d="M0,-30 C22,-34 44,-46 52,-62 C32,-60 14,-50 0,-30 Z" fill="#2F8550" />
        <path d="M-20,-104 C-14,-80 -8,-58 0,-30 M26,-108 C14,-82 6,-56 0,-30 M8,-120 C8,-90 4,-60 0,-30" stroke="#246B40" strokeWidth={1} fill="none" opacity={0.6} />
      </g>
      <path d="M-18,-32 L18,-32 L14,0 L-14,0 Z" fill="#C8553D" />
      <rect x={-20} y={-36} width={40} height={7} rx={3} fill="#D9694F" />
      <path d="M-12,-20 L12,-20" stroke="#E7845F" strokeWidth={2} opacity={0.6} />
    </g>
  );
}

function KitchenCounter({ platedDishes = true }: { platedDishes?: boolean }) {
  return (
    <>
      <rect x={-96} y={-40} width={192} height={40} rx={4} fill="#8C552E" />
      {Array.from({ length: 6 }, (_, i) => (
        <rect key={i} x={-90 + i * 31} y={-34} width={26} height={28} rx={3} fill="none" stroke="#6E4127" strokeWidth={1.4} />
      ))}
      <rect x={-98} y={-90} width={196} height={52} rx={6} fill="#E9E4DA" />
      <rect x={-98} y={-44} width={196} height={6} rx={3} fill="#C9C2B4" />
      {/* steaming pots */}
      <g transform="translate(-60 -66)">
        <ellipse cx={0} cy={8} rx={15} ry={5} fill="rgba(60,40,20,0.18)" />
        <path d="M-14,-6 L14,-6 L12,8 L-12,8 Z" fill="#B87333" />
        <ellipse cx={0} cy={-6} rx={14} ry={4.5} fill="#8E5A2E" />
        <ellipse cx={0} cy={-6} rx={11} ry={3.2} fill="#E9A53A" />
      </g>
      <Steam x={-60} y={-76} />
      <g transform="translate(-22 -68)">
        <ellipse cx={0} cy={8} rx={14} ry={5} fill="rgba(60,40,20,0.18)" />
        <path d="M-13,-4 L13,-4 L11,8 L-11,8 Z" fill="#7C8B93" />
        <ellipse cx={0} cy={-4} rx={13} ry={4} fill="#5E6B72" />
        <ellipse cx={0} cy={-4} rx={10} ry={3} fill="#F3EEE4" />
      </g>
      <Steam x={-22} y={-76} delay={0.5} />
      {/* plated dishes waiting to be served */}
      {platedDishes ? (
        <>
          <g transform="translate(22 -62)">
            <ellipse cx={0} cy={2} rx={15} ry={6} fill="rgba(60,40,20,0.16)" />
            <ellipse cx={0} cy={0} rx={14} ry={5.5} fill="#FFFDF8" stroke="#E2D6C6" strokeWidth={0.8} />
            <path d="M-10,0 C-6,-6 6,-6 10,0 C6,2 -6,2 -10,0 Z" fill="#E9B15A" />
          </g>
          <g transform="translate(56 -64)">
            <ellipse cx={0} cy={2} rx={15} ry={6} fill="rgba(60,40,20,0.16)" />
            <ellipse cx={0} cy={0} rx={14} ry={5.5} fill="#FFFDF8" stroke="#E2D6C6" strokeWidth={0.8} />
            <circle cx={-4} cy={-1} r={4} fill="#FFF8EA" stroke="#E6DCCB" strokeWidth={0.6} />
            <circle cx={4} cy={-1} r={4} fill="#FFF8EA" stroke="#E6DCCB" strokeWidth={0.6} />
          </g>
        </>
      ) : null}
      <g transform="translate(82 -70)">
        <path d="M-5,-8 Q0,-16 5,-8 Z" fill="#E3B65C" />
        <rect x={-6} y={-8} width={12} height={2.4} rx={1} fill="#C9963F" />
      </g>
    </>
  );
}

function Host() {
  return (
    <g className="staff-host">
      <FrontCharacter look={STAFF_LOOKS.host}>
        <path d="M-11,-46 C-4,-38 4,-32 11,-24" stroke="#F5B942" strokeWidth={4} fill="none" strokeLinecap="round" />
      </FrontCharacter>
    </g>
  );
}

function Waiter() {
  return (
    <g className="staff-waiter">
      <ellipse cx={0} cy={0} rx={12} ry={3.6} fill="rgba(70,35,15,0.22)" />
      <FrontCharacter look={STAFF_LOOKS.waiter}>
        <path d="M-11.5,-43 L-5,-47 L0,-36 L5,-47 L11.5,-43 L10.6,-24 L-10.6,-24 Z" fill="#7A2E2E" />
        <path d="M-4,-47.5 L0,-45 L4,-47.5 L4,-43.5 L0,-46 L-4,-43.5 Z" fill="#1E1A1A" />
        <circle cx={0} cy={-31} r={0.9} fill="#F5B942" />
        <circle cx={0} cy={-27} r={0.9} fill="#F5B942" />
        <g className="tray">
          <ellipse cx={14} cy={-27} rx={10} ry={2.8} fill="#C9C2B8" />
          <ellipse cx={14} cy={-27.6} rx={9} ry={2.2} fill="#E9E4DC" />
          <path d="M10,-28 L11,-36 L17,-36 L18,-28 Z" fill="#D7DCE0" />
          <ellipse cx={14} cy={-36} rx={3} ry={1} fill="#8A5A3B" />
        </g>
      </FrontCharacter>
    </g>
  );
}

/**
 * Counters, staff and plants placed as depth-sorted sprites. The experience
 * page's waiter scene animates its own waiter and dishes, so it can leave out
 * the standing waiter and the plates drawn on the kitchen counter.
 */
export const SceneProps = memo(function SceneProps({ standingWaiter = true, platedDishes = true }: { standingWaiter?: boolean; platedDishes?: boolean }) {
  return (
    <>
      <Sprite x={236} y={212} left={-30} top={-94} width={60} height={100} className="staff">
        <Host />
      </Sprite>
      <Sprite x={236} y={252} left={-70} top={-84} width={140} height={86}>
        <ReceptionCounter />
      </Sprite>
      <Sprite x={336} y={228} left={-58} top={-130} width={116} height={136}>
        <Plant />
      </Sprite>
      <Sprite x={882} y={248} left={-100} top={-102} width={200} height={104}>
        <KitchenCounter platedDishes={platedDishes} />
      </Sprite>
      {standingWaiter ? (
        <Sprite x={736} y={252} left={-30} top={-94} width={60} height={100} className="staff">
          <Waiter />
        </Sprite>
      ) : null}
      <Sprite x={50} y={872} depth={880} left={-72} top={-160} width={144} height={168}>
        <Plant big />
      </Sprite>
      <Sprite x={950} y={872} depth={880} left={-72} top={-160} width={144} height={168}>
        <Plant big />
      </Sprite>
    </>
  );
});

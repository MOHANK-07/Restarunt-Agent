"use client";

// The restaurant scene's stylesheet holds the characters' joint origins and walk
// cycles; kitchen.css poses the cooks with them.
import "../restaurant-scene/scene.css";
import "./kitchen.css";
import { useReducedMotion } from "motion/react";
import { memo, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { Cook } from "./Cook";
import { PlatedDish } from "./DishArt";
import { Bell, KitchenBackdrop, KitchenCounter, Station, StationSteam, Ticket } from "./KitchenArt";
import { KitchenDirector } from "./KitchenDirector";
import { CHEF_IDS, KITCHEN_H, KITCHEN_W, NARROW_VIEW_W, PLATE_BOX, PLATE_SCALE, STATION_IDS } from "./kitchenLayout";
import type { KitchenPlan } from "./kitchenPlan";

/** Below this width (CSS px) the camera shows part of the kitchen and follows the cooks. */
const NARROW_BELOW = 560;

/** One director per plan; it keeps its time while the page or tab is hidden. */
export function useKitchenDirector(plan: KitchenPlan) {
  const reducedMotion = useReducedMotion() ?? false;
  const [director] = useState(() => new KitchenDirector(plan, { reducedMotion }));
  useEffect(() => director.setReducedMotion(reducedMotion), [director, reducedMotion]);
  const status = useSyncExternalStore(director.subscribe, director.getStatus, director.getStatus);
  return { director, status, reducedMotion };
}

const KitchenSprites = memo(function KitchenSprites({ director }: { director: KitchenDirector }) {
  const plan = director.plan;
  const unitsFor = (id: (typeof STATION_IDS)[number]) =>
    (plan.stations.find((station) => station.id === id)?.units ?? []).map((unit) => ({ dish: unit.dish, spec: plan.dishes[unit.dish].spec }));
  const ticketLines = plan.dishes.map((dish) => dish.ticketLine);
  return (
    <>
      <KitchenBackdrop />
      <Ticket
        table={plan.order.tableLabel.replace("Table ", "T")}
        lines={ticketLines}
        more={Math.max(0, ticketLines.length - 5)}
        ref={(el) => {
          director.bindTicket(el);
          return () => director.bindTicket(null);
        }}
      />
      <KitchenCounter />
      {STATION_IDS.map((id) => (
        <Station
          key={id}
          id={id}
          units={unitsFor(id)}
          ref={(el) => {
            if (el) director.bindStation(id, el);
            return () => {
              if (el) director.unbindStation(id, el);
            };
          }}
        />
      ))}
      {STATION_IDS.map((id) => (
        <StationSteam
          key={id}
          id={id}
          ref={(el) => {
            if (el) director.bindStation(id, el);
            return () => {
              if (el) director.unbindStation(id, el);
            };
          }}
        />
      ))}
      <Bell
        ref={(el) => {
          director.bindBell(el);
          return () => director.bindBell(null);
        }}
      />
      {CHEF_IDS.map((id) => (
        <Cook
          key={id}
          id={id}
          ref={(el) => {
            director.bindCook(id, el);
            return () => director.bindCook(id, null);
          }}
        />
      ))}
      {plan.plates.map((plate, index) => {
        const dish = plan.dishes[plate.dish];
        return (
          <div
            key={index}
            className="k-plate"
            data-state="hidden"
            data-food-id={dish.foodId}
            data-pieces={dish.pieces}
            data-hot={dish.spec.hot ? "true" : "false"}
            ref={(el) => {
              director.bindPlate(index, el);
              return () => director.bindPlate(index, null);
            }}
            aria-hidden="true"
          >
            <svg viewBox={`${PLATE_BOX.left} ${PLATE_BOX.top} ${PLATE_BOX.width} ${PLATE_BOX.height}`} width={PLATE_BOX.width} height={PLATE_BOX.height}>
              <g className="k-plate-art">
                <g transform={`scale(${PLATE_SCALE})`}>
                  <PlatedDish spec={dish.spec} pieces={dish.pieces} />
                </g>
              </g>
              {dish.spec.hot ? (
                <g className="k-plate-steam">
                  {[0, 1].map((i) => (
                    <path
                      key={i}
                      className="k-steam-puff"
                      style={{ animationDelay: `${i * 1.2 + index * 0.4}s` }}
                      d={`M${i * 12 - 6},-24 C${i * 12 - 13},-36 ${i * 12 + 1},-44 ${i * 12 - 6},-58`}
                      stroke="rgba(255,255,255,0.85)"
                      strokeWidth={3}
                      strokeLinecap="round"
                      fill="none"
                    />
                  ))}
                </g>
              ) : null}
            </svg>
          </div>
        );
      })}
      {plan.bubbles.map((bubble, index) => (
        <div
          key={index}
          className="k-bubble"
          data-show="false"
          ref={(el) => {
            director.bindBubble(index, el);
            return () => director.bindBubble(index, null);
          }}
          aria-hidden="true"
        >
          {bubble.text}
        </div>
      ))}
    </>
  );
});

/**
 * The illustrated kitchen. The stage is drawn at 1100×640 logical units and
 * scaled to the container; the director animates it. `label` describes the
 * scene for assistive technology (the sprites themselves are hidden).
 */
export function KitchenScene({ director, label }: { director: KitchenDirector; label: string }) {
  const rootRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const root = rootRef.current;
    const stage = stageRef.current;
    if (!root || !stage) return;
    director.bindRoot(root);
    director.bindStage(stage);
    const fit = () => {
      const width = root.clientWidth;
      if (width === 0) return;
      const narrow = width < NARROW_BELOW;
      const view = narrow ? NARROW_VIEW_W : KITCHEN_W;
      root.style.aspectRatio = `${view} / ${KITCHEN_H}`;
      root.style.setProperty("--k-scale", String(width / view));
      director.setViewWidth(narrow ? NARROW_VIEW_W : null);
    };
    fit();
    const resize = new ResizeObserver(fit);
    resize.observe(root);
    const visibility = new IntersectionObserver(([entry]) => director.setVisible(entry.isIntersecting));
    visibility.observe(root);
    director.mount();
    return () => {
      resize.disconnect();
      visibility.disconnect();
      director.unmount();
      director.bindRoot(null);
      director.bindStage(null);
    };
  }, [director]);

  return (
    <div ref={rootRef} className="kitchen" role="img" aria-label={label} data-motion="full" data-paused="false">
      <div ref={stageRef} className="kitchen-stage">
        <KitchenSprites director={director} />
      </div>
    </div>
  );
}

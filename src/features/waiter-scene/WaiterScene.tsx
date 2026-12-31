"use client";

import "../restaurant-scene/scene.css";
import "./waiter.css";
import { memo, useLayoutEffect, useRef } from "react";
import { useRestaurantAnimation } from "@/hooks/useRestaurantAnimation";
import { GuestSprite } from "@/features/restaurant-scene/GuestCharacter";
import { SCENE_W, TABLE_POSITIONS } from "@/features/restaurant-scene/restaurantLayout";
import { RestaurantTables, TableHighlights } from "@/features/restaurant-scene/RestaurantTable";
import { SceneBackdrop } from "@/features/restaurant-scene/SceneBackdrop";
import { SceneProps } from "@/features/restaurant-scene/SceneProps";
import { tableLabel } from "@/types/restaurant";
import { Bubble, ItemSprite, PassBell, Sparkle, TableTag, TraySprite, WaiterSprite, type ItemArtKind } from "./WaiterArt";
import { NARROW_VIEW, type WaiterDirector } from "./WaiterDirector";
import { PASS_BELL, tableItemZ } from "./waiterLayout";
import { CARRY_IDS, ITEM_SCALE, shownDishes, TABLE_ITEM_IDS, tableItemPoint, type CarryId, type TableItemId } from "./waiterPlan";

/** Below this width (CSS px) the camera shows part of the floor and follows the waiter. */
const NARROW_BELOW = 560;

const artOf = (id: CarryId | TableItemId): ItemArtKind => (id.includes("-") ? (id.split("-")[0] as ItemArtKind) : (id as ItemArtKind));

const WaiterSprites = memo(function WaiterSprites({ director }: { director: WaiterDirector }) {
  const ctx = director.ctx;
  const dishes = shownDishes(ctx);
  const dishOf = (id: string) => {
    if (!id.startsWith("dish-")) return undefined;
    const index = Number(id.split("-")[1]);
    const dish = dishes[index];
    return dish ? { spec: dish.spec, pieces: dish.pieces, foodId: dish.foodId } : undefined;
  };
  const table = TABLE_POSITIONS[ctx.tableId];
  const z = tableItemZ(ctx.tableId);
  return (
    <>
      <TableTag x={table.x} y={table.y - 128} label={tableLabel(ctx.tableId)} />
      {TABLE_ITEM_IDS.filter((id) => artOf(id) !== "dish" || dishOf(id)).map((id) => {
        const at = tableItemPoint(ctx, id);
        return (
          <div key={`t-${id}`} style={{ position: "absolute", left: 0, top: 0, transform: `translate(${at.x}px, ${at.y}px) scale(${ITEM_SCALE.table})`, transformOrigin: "0 0", zIndex: z }}>
            <ItemSprite
              id={id}
              art={artOf(id)}
              dish={dishOf(id)}
              table
              ref={(el) => {
                director.bindTableItem(id, el);
                return () => director.bindTableItem(id, null);
              }}
            />
          </div>
        );
      })}
      {CARRY_IDS.filter((id) => artOf(id) !== "dish" || dishOf(id)).map((id) => (
        <ItemSprite
          key={`c-${id}`}
          id={id}
          art={artOf(id)}
          dish={dishOf(id)}
          ref={(el) => {
            director.bindCarry(id, el);
            return () => director.bindCarry(id, null);
          }}
        />
      ))}
      <TraySprite
        ref={(el) => {
          director.bindTray(el);
          return () => director.bindTray(null);
        }}
      />
      <WaiterSprite
        ref={(el) => {
          director.bindWaiter(el);
          return () => director.bindWaiter(null);
        }}
      />
      <PassBell
        x={PASS_BELL.x}
        y={PASS_BELL.y}
        ref={(el) => {
          director.bindBell(el);
          return () => director.bindBell(null);
        }}
      />
      <Sparkle
        ref={(el) => {
          director.bindSparkle(el);
          return () => director.bindSparkle(null);
        }}
      />
      <Bubble
        ref={(el) => {
          director.bindBubble(el, el ? (el.lastElementChild as HTMLElement | null) : null);
          return () => director.bindBubble(null, null);
        }}
      />
    </>
  );
});

/**
 * The restaurant floor from the welcome page with the party seated at the
 * confirmed table by the same seating engine, and the animated waiter. The
 * 1000 × 900 stage is scaled to the container; on narrow screens a camera
 * shows part of it and follows the waiter.
 */
export function WaiterScene({ director, label }: { director: WaiterDirector; label: string }) {
  const { tableId, guests } = director.ctx;
  const { controller, guests: seated, status } = useRestaurantAnimation(tableId, guests);
  const rootRef = useRef<HTMLDivElement>(null);
  const stageRef = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const root = rootRef.current;
    const stage = stageRef.current;
    if (!root || !stage) return;
    controller.bindRoot(root);
    director.bindRoot(root);
    director.bindStage(stage);
    const fit = () => {
      const width = root.clientWidth;
      if (width === 0) return;
      const narrow = width < NARROW_BELOW;
      root.style.setProperty("--scene-scale", String(width / (narrow ? NARROW_VIEW.width : SCENE_W)));
      director.setView(narrow ? NARROW_VIEW : null);
    };
    fit();
    const resize = new ResizeObserver(fit);
    resize.observe(root);
    const visibility = new IntersectionObserver(([entry]) => {
      root.dataset.paused = entry.isIntersecting ? "false" : "true";
      director.setVisible(entry.isIntersecting);
    });
    visibility.observe(root);
    director.mount();
    return () => {
      resize.disconnect();
      visibility.disconnect();
      director.unmount();
      director.bindRoot(null);
      director.bindStage(null);
      controller.bindRoot(null);
    };
  }, [controller, director]);

  return (
    <>
      <div ref={rootRef} className="scene waiter-scene" role="img" aria-label={label} data-door="closed" data-host="idle" data-table={tableId} data-guests={guests}>
        <div ref={stageRef} className="scene-stage waiter-stage">
          <SceneBackdrop />
          <TableHighlights selectedTableId={tableId} hoveredTableId={null} />
          <RestaurantTables selectedTableId={tableId} />
          <SceneProps standingWaiter={false} platedDishes={false} />
          {seated.map((guest) => (
            <GuestSprite
              key={guest.id}
              look={guest.look}
              ref={(element) => {
                controller.bindGuest(guest.id, element);
                return () => controller.bindGuest(guest.id, null);
              }}
            />
          ))}
          <WaiterSprites director={director} />
        </div>
      </div>
      <p className="sr-only" aria-live="polite" data-testid="waiter-seating">
        {status.text}
      </p>
    </>
  );
}

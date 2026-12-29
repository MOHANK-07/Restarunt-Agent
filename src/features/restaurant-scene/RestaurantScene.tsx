"use client";

import "./scene.css";
import { useLayoutEffect, useRef, useState } from "react";
import { useRestaurantAnimation } from "@/hooks/useRestaurantAnimation";
import { TABLE_IDS, tableLabel, tableNumber, type GuestCount, type TableId } from "@/types/restaurant";
import { GuestSprite } from "./GuestCharacter";
import { SCENE_H, SCENE_W, TABLE_POSITIONS } from "./restaurantLayout";
import { RestaurantTables, TableHighlights } from "./RestaurantTable";
import { SceneBackdrop } from "./SceneBackdrop";
import { SceneProps } from "./SceneProps";

interface RestaurantSceneProps {
  tableId: TableId | null;
  guestCount: GuestCount;
  onSelectTable: (tableId: TableId) => void;
}

const HIT = { left: -112, top: -132, width: 224, height: 214 };

export function RestaurantScene({ tableId, guestCount, onSelectTable }: RestaurantSceneProps) {
  const { controller, guests, status } = useRestaurantAnimation(tableId, guestCount);
  const [hovered, setHovered] = useState<TableId | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  // Fit the 1000×900 logical stage to the container and pause ambient
  // animation when the scene is off screen.
  useLayoutEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    controller.bindRoot(root);
    const fit = () => root.style.setProperty("--scene-scale", String(root.clientWidth / SCENE_W));
    fit();
    const resize = new ResizeObserver(fit);
    resize.observe(root);
    const visibility = new IntersectionObserver(([entry]) => {
      root.dataset.paused = entry.isIntersecting ? "false" : "true";
    });
    visibility.observe(root);
    return () => {
      resize.disconnect();
      visibility.disconnect();
      controller.bindRoot(null);
    };
  }, [controller]);

  return (
    <div
      ref={rootRef}
      className="scene"
      role="group"
      aria-label="Restaurant floor plan. Seven tables for up to four guests each. Select a table to seat your party."
      data-door="closed"
      data-host="idle"
    >
      <div className="scene-stage">
        <SceneBackdrop />
        <TableHighlights selectedTableId={tableId} hoveredTableId={hovered} />
        <RestaurantTables selectedTableId={tableId} />
        <SceneProps />
        {guests.map((guest) => (
          <GuestSprite
            key={guest.id}
            look={guest.look}
            ref={(element) => {
              controller.bindGuest(guest.id, element);
              return () => controller.bindGuest(guest.id, null);
            }}
          />
        ))}
      </div>

      <div className="absolute inset-0">
        {TABLE_IDS.map((id) => {
          const { x, y } = TABLE_POSITIONS[id];
          return (
            <button
              key={id}
              type="button"
              className="table-hit"
              aria-pressed={id === tableId}
              aria-label={`${tableLabel(id)}, seats up to 4`}
              style={{
                left: `${((x + HIT.left) / SCENE_W) * 100}%`,
                top: `${((y + HIT.top) / SCENE_H) * 100}%`,
                width: `${(HIT.width / SCENE_W) * 100}%`,
                height: `${(HIT.height / SCENE_H) * 100}%`,
              }}
              onClick={() => onSelectTable(id)}
              onPointerEnter={() => setHovered(id)}
              onPointerLeave={() => setHovered((current) => (current === id ? null : current))}
            >
              <span className="table-badge" style={{ top: "45%" }} aria-hidden="true">
                {tableNumber(id)}
              </span>
            </button>
          );
        })}
      </div>

      <p className="sr-only" aria-live="polite">
        {status.text}
      </p>
    </div>
  );
}

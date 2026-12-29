import type { ReactNode } from "react";
import { Z_BASE } from "./MovementController";

interface SpriteProps {
  /** Ground anchor in scene coordinates. */
  x: number;
  y: number;
  /** Depth (floor y) used for painter's ordering. Defaults to `y`. */
  depth?: number;
  /** Drawing box relative to the anchor. */
  left: number;
  top: number;
  width: number;
  height: number;
  className?: string;
  children: ReactNode;
}

/** A depth-sorted piece of the scene: an SVG drawn around a floor anchor. */
export function Sprite({ x, y, depth, left, top, width, height, className, children }: SpriteProps) {
  return (
    <div
      className={`sprite ${className ?? ""}`}
      style={{
        transform: `translate(${x + left}px, ${y + top}px)`,
        width,
        height,
        zIndex: Z_BASE + Math.round(depth ?? y),
      }}
      aria-hidden="true"
    >
      <svg viewBox={`${left} ${top} ${width} ${height}`} width={width} height={height} overflow="visible">
        {children}
      </svg>
    </div>
  );
}

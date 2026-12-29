import { SCENE_H, SCENE_W, type Point, type Rect } from "./restaurantLayout";

/**
 * Lightweight navigation: a 10-unit occupancy grid built once from the floor
 * plan, A* over it, then string-pulling and gentle corner rounding so guests
 * walk in smooth, natural lines without ever crossing furniture or walls.
 */

export const CELL = 10;
const COLS = Math.ceil(SCENE_W / CELL);
const ROWS = Math.ceil(SCENE_H / CELL);
/** Half the width of a walking guest. */
export const GUEST_RADIUS = 11;

export interface NavGrid {
  blocked: Uint8Array;
  obstacles: Rect[];
}

function inflate(rect: Rect, by: number): Rect {
  return { x: rect.x - by, y: rect.y - by, w: rect.w + by * 2, h: rect.h + by * 2 };
}

function insideRect(p: Point, r: Rect): boolean {
  return p.x > r.x && p.x < r.x + r.w && p.y > r.y && p.y < r.y + r.h;
}

export function buildNavGrid(obstacles: Rect[]): NavGrid {
  const inflated = obstacles.map((r) => inflate(r, GUEST_RADIUS));
  const blocked = new Uint8Array(COLS * ROWS);
  for (let row = 0; row < ROWS; row++) {
    for (let col = 0; col < COLS; col++) {
      const center = { x: col * CELL + CELL / 2, y: row * CELL + CELL / 2 };
      if (inflated.some((r) => insideRect(center, r))) blocked[row * COLS + col] = 1;
    }
  }
  return { blocked, obstacles };
}

export function isWalkable(grid: NavGrid, p: Point, radius = GUEST_RADIUS - 1): boolean {
  if (p.x < 0 || p.y < 0 || p.x > SCENE_W || p.y > SCENE_H) return false;
  return !grid.obstacles.some((r) => insideRect(p, inflate(r, radius)));
}

/** Segment vs. rectangle test (Liang–Barsky clipping). */
function segmentHitsRect(a: Point, b: Point, r: Rect): boolean {
  let t0 = 0;
  let t1 = 1;
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const checks: [number, number][] = [
    [-dx, a.x - r.x],
    [dx, r.x + r.w - a.x],
    [-dy, a.y - r.y],
    [dy, r.y + r.h - a.y],
  ];
  for (const [p, q] of checks) {
    if (p === 0) {
      if (q <= 0) return false;
      continue;
    }
    const t = q / p;
    if (p < 0) {
      if (t > t1) return false;
      if (t > t0) t0 = t;
    } else {
      if (t < t0) return false;
      if (t < t1) t1 = t;
    }
  }
  return t1 - t0 > 1e-6;
}

export function lineOfSight(grid: NavGrid, a: Point, b: Point, radius = GUEST_RADIUS - 1): boolean {
  return !grid.obstacles.some((r) => segmentHitsRect(a, b, inflate(r, radius)));
}

const cellIndex = (col: number, row: number) => row * COLS + col;
const toCell = (p: Point) => ({
  col: Math.max(0, Math.min(COLS - 1, Math.floor(p.x / CELL))),
  row: Math.max(0, Math.min(ROWS - 1, Math.floor(p.y / CELL))),
});
const cellCenter = (index: number): Point => ({
  x: (index % COLS) * CELL + CELL / 2,
  y: Math.floor(index / COLS) * CELL + CELL / 2,
});

function nearestFreeCell(grid: NavGrid, p: Point): number {
  const start = toCell(p);
  let best = -1;
  let bestDist = Infinity;
  for (let radius = 0; radius < 12 && best < 0; radius++) {
    for (let row = start.row - radius; row <= start.row + radius; row++) {
      for (let col = start.col - radius; col <= start.col + radius; col++) {
        if (row < 0 || col < 0 || row >= ROWS || col >= COLS) continue;
        const index = cellIndex(col, row);
        if (grid.blocked[index]) continue;
        const c = cellCenter(index);
        const d = Math.hypot(c.x - p.x, c.y - p.y);
        if (d < bestDist) {
          bestDist = d;
          best = index;
        }
      }
    }
  }
  return best;
}

/** Minimal binary heap keyed by f-score. */
class MinHeap {
  private items: number[] = [];
  constructor(private readonly score: Float64Array) {}
  get size() {
    return this.items.length;
  }
  push(value: number) {
    const items = this.items;
    items.push(value);
    let i = items.length - 1;
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (this.score[items[parent]] <= this.score[items[i]]) break;
      [items[parent], items[i]] = [items[i], items[parent]];
      i = parent;
    }
  }
  pop(): number {
    const items = this.items;
    const top = items[0];
    const last = items.pop()!;
    if (items.length > 0) {
      items[0] = last;
      let i = 0;
      for (;;) {
        const l = i * 2 + 1;
        const r = l + 1;
        let smallest = i;
        if (l < items.length && this.score[items[l]] < this.score[items[smallest]]) smallest = l;
        if (r < items.length && this.score[items[r]] < this.score[items[smallest]]) smallest = r;
        if (smallest === i) break;
        [items[smallest], items[i]] = [items[i], items[smallest]];
        i = smallest;
      }
    }
    return top;
  }
}

const NEIGHBOURS: [number, number, number][] = [
  [1, 0, 1],
  [-1, 0, 1],
  [0, 1, 1],
  [0, -1, 1],
  [1, 1, Math.SQRT2],
  [1, -1, Math.SQRT2],
  [-1, 1, Math.SQRT2],
  [-1, -1, Math.SQRT2],
];

function astar(grid: NavGrid, startIndex: number, goalIndex: number): number[] | null {
  const total = COLS * ROWS;
  const g = new Float64Array(total).fill(Infinity);
  const f = new Float64Array(total).fill(Infinity);
  const came = new Int32Array(total).fill(-1);
  const closed = new Uint8Array(total);
  const goalCol = goalIndex % COLS;
  const goalRow = Math.floor(goalIndex / COLS);
  const h = (index: number) => {
    const dx = Math.abs((index % COLS) - goalCol);
    const dy = Math.abs(Math.floor(index / COLS) - goalRow);
    return dx + dy + (Math.SQRT2 - 2) * Math.min(dx, dy);
  };
  const open = new MinHeap(f);
  g[startIndex] = 0;
  f[startIndex] = h(startIndex);
  open.push(startIndex);

  while (open.size > 0) {
    const current = open.pop();
    if (current === goalIndex) {
      const path = [current];
      let node = current;
      while (came[node] >= 0) {
        node = came[node];
        path.push(node);
      }
      return path.reverse();
    }
    if (closed[current]) continue;
    closed[current] = 1;
    const col = current % COLS;
    const row = Math.floor(current / COLS);
    for (const [dc, dr, cost] of NEIGHBOURS) {
      const nc = col + dc;
      const nr = row + dr;
      if (nc < 0 || nr < 0 || nc >= COLS || nr >= ROWS) continue;
      const next = cellIndex(nc, nr);
      if (grid.blocked[next] || closed[next]) continue;
      // No squeezing diagonally between two blocked cells.
      if (dc !== 0 && dr !== 0 && (grid.blocked[cellIndex(col + dc, row)] || grid.blocked[cellIndex(col, row + dr)])) continue;
      const tentative = g[current] + cost;
      if (tentative < g[next]) {
        came[next] = current;
        g[next] = tentative;
        f[next] = tentative + h(next);
        open.push(next);
      }
    }
  }
  return null;
}

/** Removes intermediate points that can be skipped with a clear straight line. */
function stringPull(grid: NavGrid, points: Point[]): Point[] {
  if (points.length <= 2) return points;
  const result = [points[0]];
  let anchor = 0;
  while (anchor < points.length - 1) {
    let next = points.length - 1;
    while (next > anchor + 1 && !lineOfSight(grid, points[anchor], points[next])) next--;
    result.push(points[next]);
    anchor = next;
  }
  return result;
}

/** Replaces sharp corners with short curves when there is room. */
function roundCorners(grid: NavGrid, points: Point[]): Point[] {
  if (points.length <= 2) return points;
  const out: Point[] = [points[0]];
  for (let i = 1; i < points.length - 1; i++) {
    const a = points[i - 1];
    const b = points[i];
    const c = points[i + 1];
    const ab = Math.hypot(b.x - a.x, b.y - a.y);
    const bc = Math.hypot(c.x - b.x, c.y - b.y);
    const d = Math.min(26, ab / 2, bc / 2);
    if (d < 4) {
      out.push(b);
      continue;
    }
    const p1 = { x: b.x + ((a.x - b.x) / ab) * d, y: b.y + ((a.y - b.y) / ab) * d };
    const p2 = { x: b.x + ((c.x - b.x) / bc) * d, y: b.y + ((c.y - b.y) / bc) * d };
    if (!lineOfSight(grid, p1, p2)) {
      out.push(b);
      continue;
    }
    for (let s = 0; s <= 4; s++) {
      const t = s / 4;
      const u = 1 - t;
      out.push({ x: u * u * p1.x + 2 * u * t * b.x + t * t * p2.x, y: u * u * p1.y + 2 * u * t * b.y + t * t * p2.y });
    }
  }
  out.push(points[points.length - 1]);
  return out;
}

/**
 * Finds a walkable path between two floor points. The returned list starts at
 * `from` and ends exactly at `to`.
 */
export function findPath(grid: NavGrid, from: Point, to: Point): Point[] {
  if (lineOfSight(grid, from, to)) return [from, to];
  const start = nearestFreeCell(grid, from);
  const goal = nearestFreeCell(grid, to);
  if (start < 0 || goal < 0) return [from, to];
  const cells = astar(grid, start, goal);
  if (!cells) return [from, to];
  const raw = [from, ...cells.map(cellCenter), to];
  return roundCorners(grid, stringPull(grid, raw));
}

export function pathLength(points: Point[]): number {
  let total = 0;
  for (let i = 1; i < points.length; i++) total += Math.hypot(points[i].x - points[i - 1].x, points[i].y - points[i - 1].y);
  return total;
}

// The way of the cables: right angles, around the nodes, each on its own line.
const GAP = 12, LANES = [18, 32, 46], BEND = 45, CROSS = 70, SHARE = 30, NEAR = 9

/** Sorted, without those too close to the one before; those of the sockets all stay. */
function lines(sockets, others) {
  const kept = new Set(sockets.map(Math.round)), all = [...kept, ...others.map(Math.round)].sort((a, b) => a - b), found = []
  for (const v of all) if (found.at(-1) !== v && (kept.has(v) || !found.length || v - found.at(-1) > 5)) found.push(v)
  return found
}

/** boxes: { x, y, width, height }; cables: { id, from, x1, y1, x2, y2 }, from being the socket it leaves. The points of each cable;
 * those already in "kept" stay as they are. */
export function routes(boxes, cables, kept = {}) {
  const ends = cables.map(c => ({ ...c, ax: Math.round(c.x1 + LANES[0]), ay: Math.round(c.y1), bx: Math.round(c.x2 - LANES[0]), by: Math.round(c.y2) }))
  const xs = lines(ends.flatMap(c => [c.ax, c.bx]), boxes.flatMap(b => LANES.flatMap(l => [b.x - l, b.x + b.width + l])))
  const ys = lines(ends.flatMap(c => [c.ay, c.by]), boxes.flatMap(b => LANES.flatMap(l => [b.y - l, b.y + b.height + l])))
  const W = xs.length, H = ys.length
  const column = new Map(xs.map((x, i) => [x, i])), row = new Map(ys.map((y, j) => [y, j]))
  // What a step to the right, or down, costs besides its length.
  const shut = [new Uint8Array(W * H), new Uint8Array(W * H)]
  for (const b of boxes) {
    const [left, right, top, bottom] = [b.x - GAP, b.x + b.width + GAP, b.y - GAP, b.y + b.height + GAP]
    for (let j = 0; j < H && ys[j] < bottom; j++) for (let i = 0; i < W && xs[i] < right; i++) {
      if (ys[j] > top && i + 1 < W && xs[i + 1] > left) shut[0][j * W + i] = 1
      if (xs[i] > left && j + 1 < H && ys[j + 1] > top) shut[1][j * W + i] = 1
    }
  }
  const drawn = [], found = {}
  const add = (cable, points) => {
    for (let i = 1; i < points.length; i++) drawn.push({ from: cable.from, a: points[i - 1], b: points[i] })
    found[cable.id] = points
  }
  const size = c => Math.abs(c.x2 - c.x1) + Math.abs(c.y2 - c.y1) + (c.x2 < c.x1 ? 1000 : 0)
  for (const c of ends) if (kept[c.id]) add(c, kept[c.id])
  const best = new Float64Array(W * H * 2), before = new Int32Array(W * H * 2)
  for (const c of ends.filter(c => !kept[c.id]).sort((a, b) => size(a) - size(b))) {
    const extra = [new Float32Array(W * H), new Float32Array(W * H)]
    const shared = [new Float32Array(W * H), new Float32Array(W * H)]
    for (const { from, a, b } of drawn) mark(extra, shared, xs, ys, a, b, from === c.from)
    // Cheaper once, however many cables are there: a step that costs less than nothing would be taken in circles, for ever.
    for (const axis of [0, 1]) shared[axis].forEach((length, i) => { if (length) extra[axis][i] -= 0.3 * length })
    add(c, search(c, xs, ys, shut, extra, best, before, [column.get(c.ax), row.get(c.ay)], [column.get(c.bx), row.get(c.by)]))
  }
  return found
}

/** A piece already drawn: crossing it costs, running on it costs more; next to one from the same socket, it is cheaper. */
function mark(extra, shared, xs, ys, a, b, same) {
  const W = xs.length, flat = a[1] === b[1], along = flat ? xs : ys, across = flat ? ys : xs, axis = flat ? 0 : 1
  const at = flat ? a[1] : a[0], low = Math.min(a[axis], b[axis]), high = Math.max(a[axis], b[axis])
  const cell = (n, m) => flat ? m * W + n : n * W + m // n along the piece, m across
  for (let m = 0; m < across.length; m++) {
    const off = Math.abs(across[m] - at)
    if (off >= NEAR || same && off >= 1) continue
    for (let n = 0; n + 1 < along.length; n++) {
      const common = Math.min(along[n + 1], high) - Math.max(along[n], low)
      if (common <= 0) continue
      if (same) shared[axis][cell(n, m)] = Math.max(shared[axis][cell(n, m)], common)
      else extra[axis][cell(n, m)] += SHARE * common
    }
  }
  if (same) return
  for (let m = 0; m + 1 < across.length; m++) if (across[m] < at && across[m + 1] >= at)
    for (let n = 0; n < along.length; n++) if (along[n] > low && along[n] < high) extra[1 - axis][cell(n, m)] += CROSS
}

function search(c, xs, ys, shut, extra, best, before, [si, sj], [gi, gj]) {
  const W = xs.length, H = ys.length, start = (sj * W + si) * 2, goal = (gj * W + gi) * 2
  best.fill(Infinity)
  best[start] = 0
  before[start] = -1
  const keys = [start], costs = [0]
  const swap = (a, b) => { [keys[a], keys[b]] = [keys[b], keys[a]]; [costs[a], costs[b]] = [costs[b], costs[a]] }
  const push = (key, cost) => {
    let i = keys.push(key) - 1
    costs.push(cost)
    while (i && costs[(i - 1) >> 1] > costs[i]) { swap(i, (i - 1) >> 1); i = (i - 1) >> 1 }
  }
  const pop = () => {
    const key = keys[0]
    swap(0, keys.length - 1)
    keys.pop(); costs.pop()
    for (let i = 0; ;) {
      let least = i
      for (const child of [2 * i + 1, 2 * i + 2]) if (child < keys.length && costs[child] < costs[least]) least = child
      if (least === i) return key
      swap(i, least)
      i = least
    }
  }
  const done = new Uint8Array(W * H * 2)
  while (keys.length) {
    const key = pop()
    if (key === goal) break
    if (done[key]) continue
    done[key] = 1
    const upright = key & 1, at = key >> 1, i = at % W, j = (at - i) / W
    for (let way = 0; way < 4; way++) { // right, left, down, up
      const turn = way >> 1, back = way & 1, ni = i + (turn ? 0 : back ? -1 : 1), nj = j + (turn ? back ? -1 : 1 : 0)
      if (ni < 0 || nj < 0 || ni >= W || nj >= H) continue
      if (way === 1 && (at === start >> 1 || nj * W + ni === goal >> 1)) continue // leaves to the right, arrives from the left
      const next = nj * W + ni, piece = back ? next : at
      if (shut[turn][piece]) continue
      const cost = best[key] + (turn ? Math.abs(ys[nj] - ys[j]) : Math.abs(xs[ni] - xs[i])) + extra[turn][piece] + (turn === upright ? 0 : BEND)
      const k = next * 2 + turn
      if (cost >= best[k]) continue
      best[k] = cost
      before[k] = key
      push(k, cost + Math.abs(xs[gi] - xs[ni]) + Math.abs(ys[gj] - ys[nj]) + (turn ? BEND : nj === gj ? 0 : 2 * BEND))
    }
  }
  if (best[goal] === Infinity) { // a node covers a socket: there is no way around
    const x = (c.ax + c.bx) / 2
    return [[c.x1, c.y1], [x, c.y1], [x, c.y2], [c.x2, c.y2]]
  }
  const way = []
  for (let key = goal; key !== -1; key = before[key]) { const at = key >> 1; way.unshift([xs[at % W], ys[Math.floor(at / W)]]) }
  // The sockets are not on whole pixels.
  const all = [[c.x1, c.y1], ...way.map(([x, y]) => [x, y === c.ay ? c.y1 : y === c.by ? c.y2 : y]), [c.x2, c.y2]]
  return all.filter((p, i) => !i || i === all.length - 1 || ![0, 1].some(axis => all[i - 1][axis] === p[axis] && p[axis] === all[i + 1][axis]))
}

/** The ways that still go from one socket to the other, clear of the nodes that moved. */
export function unmoved({ ways, boxes: old }, boxes, cables) {
  const moved = boxes.filter(b => !old.some(o => o.id === b.id && ["x", "y", "width", "height"].every(k => o[k] === b[k])))
  const clear = points => points.slice(1).every((b, i) => moved.every(m => Math.max(points[i][0], b[0]) <= m.x - GAP || Math.min(points[i][0], b[0]) >= m.x + m.width + GAP
    || Math.max(points[i][1], b[1]) <= m.y - GAP || Math.min(points[i][1], b[1]) >= m.y + m.height + GAP))
  return Object.fromEntries(cables.flatMap(({ id, x1, y1, x2, y2 }) => {
    const way = ways[id], last = way?.at(-1)
    return way && way[0][0] === x1 && way[0][1] === y1 && last[0] === x2 && last[1] === y2 && clear(way) ? [[id, way]] : []
  }))
}

/** The line, its corners rounded. */
export function draw(points, radius = 8) {
  return points.map(([x, y], i) => {
    if (!i) return `M${x} ${y}`
    if (i === points.length - 1) return `L${x} ${y}`
    const toward = ([a, b]) => { const l = Math.hypot(a - x, b - y) || 1, r = Math.min(radius, l / 2); return `${x + (a - x) * r / l} ${y + (b - y) * r / l}` }
    return `L${toward(points[i - 1])}Q${x} ${y} ${toward(points[i + 1])}`
  }).join("")
}

/** Where the count of each cable goes: on a long piece, away from the nodes and the other cables. */
export function labels(ways, boxes) {
  const pieces = Object.entries(ways).flatMap(([id, points]) => points.slice(1).map((b, i) => ({ id, a: points[i], b })))
  return Object.fromEntries(Object.entries(ways).map(([id, points]) => {
    const others = pieces.filter(p => p.id !== id)
    let found = points[0], least = Infinity
    for (let i = 1; i < points.length; i++) {
      const [[ax, ay], [bx, by]] = [points[i - 1], points[i]], length = Math.abs(bx - ax) + Math.abs(by - ay), flat = ay === by
      for (let k = 1; k < 10; k++) {
        const x = ax + (bx - ax) * k / 10, y = ay + (by - ay) * k / 10
        const near = others.filter(({ a, b }) => x > Math.min(a[0], b[0]) - 22 && x < Math.max(a[0], b[0]) + 22 && y > Math.min(a[1], b[1]) - 14 && y < Math.max(a[1], b[1]) + 14).length
        const over = boxes.some(b => x > b.x - 24 && x < b.x + b.width + 24 && y > b.y - 12 && y < b.y + b.height + 12)
        const cost = near * 1000 + over * 1500 + Math.abs(k - 5) * 5 - Math.min(length, 200) - (flat && length > 60 ? 80 : 0)
        if (cost < least) { least = cost; found = [x, y] }
      }
    }
    return [id, found]
  }))
}

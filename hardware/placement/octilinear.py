"""Route between exact pad coordinates with horizontal, vertical and 45-degree segments."""
from functools import lru_cache
import heapq
import math

import numpy as np
from shapely import LineString, intersects_xy, prepare

DIRECTIONS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))


def heading(a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    if math.hypot(dx, dy) < 1e-8:
        return None
    if min(abs(dx), abs(dy), abs(abs(dx) - abs(dy))) > 1e-7:
        raise ValueError(f"Non-L45 segment {a} -> {b}")
    return round(math.atan2(dy, dx) / (math.pi / 4)) % 8


def may_turn(before, after):
    return before is None or after is None or (after-before) % 8 in (0, 1, 7)


def clean(points):
    result = []
    for point in points:
        if result and heading(result[-1], point) is None:
            continue
        if len(result) >= 2 and heading(result[-2], result[-1]) == heading(result[-1], point):
            result.pop()
        result.append(tuple(point))
    return result


def bridges(a, b, incoming, outgoing):
    dx, dy = b[0]-a[0], b[1]-a[1]
    m = min(abs(dx), abs(dy))
    u, v = math.copysign(m, dx), math.copysign(m, dy)
    for mid in ((a[0]+u, a[1]+v), (b[0]-u, b[1]-v)):
        points = clean([a, mid, b])
        heads = [incoming, *(heading(p, q) for p, q in zip(points, points[1:])), outgoing]
        if all(may_turn(x, y) for x, y in zip(heads, heads[1:])):
            yield points


def route(start, end, barrier, bounds, pitch, incoming=None, outgoing=None):
    """barrier is already expanded by the required copper radius and clearance."""
    x0, y0, x1, y1 = bounds
    if pitch <= 0 or not all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in (start, end)):
        return None
    prepare(barrier)

    def clear(points):
        return len(points) == 1 or not barrier.intersects(LineString(points))

    for path in bridges(start, end, incoming, outgoing):
        if clear(path):
            return path
    xs = np.arange(math.ceil((x0-start[0])/pitch), math.floor((x1-start[0])/pitch)+1)
    ys = np.arange(math.ceil((y0-start[1])/pitch), math.floor((y1-start[1])/pitch)+1)
    if not len(xs) or not len(ys):
        return None
    xx, yy = np.meshgrid(start[0]+xs*pitch, start[1]+ys*pitch)
    blocked = intersects_xy(barrier, xx, yy)
    near = intersects_xy(barrier.buffer(pitch*0.72), xx, yy)
    def pos(i, j):
        return float(xx[j,i]), float(yy[j,i])

    @lru_cache(None)
    def edge(i, j, ni, nj):
        return not (near[j,i] and near[nj,ni]) or clear([pos(i,j), pos(ni,nj)])

    first = (-int(xs[0]), -int(ys[0]), incoming)
    queue = [(math.dist(start,end), 0., 0, first)]
    serial = 0
    parents, costs = {}, {first: 0.}
    while queue:
        _, cost, _, node = heapq.heappop(queue)
        if cost != costs[node]:
            continue
        i, j, h = node
        pt = pos(i,j)
        if math.dist(pt,end) < max(0.85, 4*pitch):
            for path in bridges(pt,end,h,outgoing):
                if clear(path):
                    points = path[::-1]
                    while node in parents:
                        node = parents[node]
                        points.append(pos(*node[:2]))
                    return clean(reversed(points))
        for k in (range(8) if h is None else ((h-1)%8,h,(h+1)%8)):
            dx, dy = DIRECTIONS[k]
            ni, nj = i+dx,j+dy
            if not (0<=ni<len(xs) and 0<=nj<len(ys)) or blocked[nj,ni] or not edge(i,j,ni,nj):
                continue
            nxt = (ni,nj,k)
            value = cost + pitch*math.hypot(dx,dy) + (0.06 if h is not None and h!=k else 0.)
            if value+1e-9 < costs.get(nxt,math.inf):
                costs[nxt], parents[nxt] = value, node
                serial += 1
                heapq.heappush(queue,(value+math.dist(pos(ni,nj),end),value,serial,nxt))
    return None

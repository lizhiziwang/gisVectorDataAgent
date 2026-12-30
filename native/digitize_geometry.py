from __future__ import annotations

from heapq import heappop, heappush
from math import dist

import shapely
from shapely.geometry import LineString, MultiLineString, Point, Polygon, box
from shapely.strtree import STRtree

from .proj import project


def geometry_paths(geom):
    """返回各部件的坐标序列，面保留外环和所有内环。"""
    if geom is None or geom.is_empty:
        return
    kind = geom.geom_type
    if kind == "Polygon":
        yield list(geom.exterior.coords)
        for ring in geom.interiors:
            yield list(ring.coords)
    elif kind in ("Point", "LineString", "LinearRing"):
        yield list(geom.coords)
    else:
        for part in geom.geoms:
            yield from geometry_paths(part)


def replace_path(geom, path_number, coords):
    """只替换指定顶点序列，保留多部件类型和内环。"""
    paths = iter(coords if i == path_number else path
                 for i, path in enumerate(geometry_paths(geom)))

    def rebuild(part):
        if part.is_empty:
            return part
        kind = part.geom_type
        if kind == "Polygon":
            shell = next(paths)
            holes = [next(paths) for _ in part.interiors]
            return Polygon(shell, holes)
        if kind in ("Point", "LineString"):
            return type(part)(next(paths))
        return type(part)([rebuild(child) for child in part.geoms])

    return rebuild(geom)


def _source_geometries(frame, provider, bbox):
    if frame is None:
        yield from provider.iter_bbox(bbox, columns=[])
        return
    if frame.crs is None:
        return
    from pyproj import Transformer
    bounds = Transformer.from_crs(4326, frame.crs, always_xy=True).transform_bounds(*bbox)
    rows = frame.sindex.query(box(*bounds))
    if len(rows):
        yield frame.geometry.iloc[rows].to_crs(4326).values


class SnapIndex:
    """基于画布坐标的顶点、线段索引，可选的边界连通图。"""

    def __init__(self, sources, bbox, with_trace):
        self.bbox = bbox
        self.with_trace = with_trace
        self.errors = []
        low_x, low_y = project(bbox[0], bbox[3])
        high_x, high_y = project(bbox[2], bbox[1])
        extent = box(low_x, low_y, high_x, high_y)
        vertices = []
        segments = []
        for frame, provider in sources:
            try:
                for batch in _source_geometries(frame, provider, bbox):
                    for geometry in batch:
                        for path in geometry_paths(geometry):
                            points = [project(*coord[:2]) for coord in path]
                            vertices.extend((x, y) for x, y in points
                                            if low_x <= x <= high_x and low_y <= y <= high_y)
                            for a, b in zip(points, points[1:]):
                                if a == b or (max(a[0], b[0]) < low_x
                                              or min(a[0], b[0]) > high_x
                                              or max(a[1], b[1]) < low_y
                                              or min(a[1], b[1]) > high_y):
                                    continue
                                segments.append((a, b))
                            if len(vertices) + len(segments) > 180000:
                                raise OverflowError("当前范围内的顶点过多，请放大地图后使用捕捉")
            except OverflowError:
                raise
            except Exception:
                self.errors.append("部分图层无法用于捕捉")

        self.vertices = STRtree(shapely.points(vertices) if vertices else [])
        self.edges = STRtree(shapely.linestrings(segments) if segments else [])
        self.network = STRtree([])
        self.adjacency = {}
        if with_trace and len(segments) > 25000:
            self.errors.append("当前范围内的边过多，请放大地图后使用跟踪")
        elif with_trace and segments:
            # 只在当前视图附近构建连通图，精确保留相交处和共享端点。
            clipped = shapely.intersection(self.edges.geometries, extent)
            clipped = [g for g in clipped if not g.is_empty and g.geom_type == "LineString"]
            noded = shapely.node(MultiLineString(clipped))
            edges = []
            for path in geometry_paths(noded):
                for a, b in zip(path, path[1:]):
                    length = dist(a, b)
                    if length:
                        edges.append(LineString([a, b]))
                        self.adjacency.setdefault(a, []).append((length, b))
                        self.adjacency.setdefault(b, []).append((length, a))
            self.network = STRtree(edges)

    def snap(self, point, tolerance, mode):
        query = Point(point)
        for kind, tree in (("vertex", self.vertices), ("edge", self.edges)):
            if mode not in ("both", kind):
                continue
            indices = tree.query_nearest(query, max_distance=tolerance, all_matches=False)
            if len(indices):
                geometry = tree.geometries[indices[0]]
                snapped = (geometry if kind == "vertex"
                           else geometry.interpolate(geometry.project(query)))
                return tuple(snapped.coords[0]), kind
        return point, None

    def trace(self, start, end, tolerance):
        """沿连通边返回最短路径。起点和终点可以位于边的中段。"""
        if not self.adjacency or start == end:
            return []
        matches = []
        for coord in (start, end):
            point = Point(coord)
            hits = self.network.query_nearest(point, max_distance=tolerance,
                                               all_matches=False)
            if not len(hits):
                return []
            edge = self.network.geometries[hits[0]]
            nearest = tuple(edge.interpolate(edge.project(point)).coords[0])
            matches.append((hits[0], tuple(edge.coords), nearest))
        (start_edge, origins, a), (end_edge, ends, b) = matches
        if start_edge == end_edge:
            return [start, end]
        costs = {origin: dist(origin, a) for origin in origins}
        queue = [(cost, node) for node, cost in costs.items()]
        queue.sort()
        parents = {}
        goal = None
        best = float("inf")
        while queue:
            distance, node = heappop(queue)
            if distance != costs[node]:
                continue
            if distance >= best:
                break
            if node in ends and distance + dist(node, b) < best:
                goal, best = node, distance + dist(node, b)
            for length, neighbor in self.adjacency[node]:
                candidate = distance + length
                if candidate < costs.get(neighbor, float("inf")):
                    costs[neighbor] = candidate
                    parents[neighbor] = node
                    heappush(queue, (candidate, neighbor))
        if goal is None:
            return []
        path = [goal]
        while path[-1] in parents:
            path.append(parents[path[-1]])
        path = [start, *reversed(path), end]
        return [point for i, point in enumerate(path) if not i or point != path[i - 1]]
